"""Convert the desktop form into the existing, validated scientific plan.

The GUI owns presentation names only. All scientific validation and execution
remain in the same adapters used by the CLI.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from newpat.errors import InputValidationError, ValidationError
from newpat.experiments.analysis_plan import build_analysis_plan, family_review_steps
from newpat.experiments.options import ExecutionOptions
from newpat.experiments.tracking import input_stat_snapshot
from newpat.desktop.calling_review import draft_digest
from newpat.desktop.igv import LocalIGV
from newpat.desktop.marker_panels import check_marker_selection, marker_digest
from newpat.desktop.references import identify_assembly, indexed_reference_identity, reference_files
from newpat.paths import ProjectLayout
from newpat.preferences import Preferences
from newpat.scientific_options import effective_config, normalize_config
from newpat_scientific.files import detect_marker_type
from newpat_scientific.locus_review import cpi_loci, filter_counts, imported_table_ids, required_regions
from newpat_scientific.panels import read_dnp_list, read_snp_positions
from newpat_scientific.plan import validate_plan

_DRAFT_FIELDS = {"review_after_calling", "calling_run", "calling_source", "name", "caller", "samples", "branches",
                 "reference", "resources", "dnp_frequency_acknowledgement", "custom_panel_assembly",
                 "detected_panel_assembly", "families", "fetal_sex", "locus_reviews", "locus_review_families",
                 "scientific_settings", "execution", "reference_id", "reference_genome"}
_RESOURCE_FIELDS = {"panel", "popfreq", "contamination_panel", "cpi_cutoffs", "cpin_panel"}
_KINDS = {"bam": "samples", "snp-pileup": "pileups", "dnp-table": "dnp_tables",
          "snp-table": "snp_tables"}


def _object(value: Any, label: str, allowed: set[str] | None = None) -> dict:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValidationError(f"{label}: configurazione non valida.")
    if allowed is not None and set(value) - allowed:
        raise ValidationError(f"{label}: sono presenti opzioni non riconosciute.")
    return value


def _text(value: Any, label: str, *, maximum: int = 8192) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or any(ord(c) < 32 for c in value)):
        raise ValidationError(f"{label}: inserire un valore valido.")
    return value.strip()


def _path(value: Any, label: str) -> Path | None:
    if value in (None, ""):
        return None
    raw = _text(value, label)
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ValidationError(f"{label}: selezionare un percorso assoluto.")
    return path.resolve()


def _rows(value: Any, label: str, maximum: int = 10000) -> list:
    if not isinstance(value, list) or len(value) > maximum:
        raise ValidationError(f"{label}: elenco non valido o troppo grande.")
    return value


@dataclass(frozen=True)
class PreparedAnalysis:
    draft: dict
    inputs: dict
    layout: ProjectLayout
    scientific_settings: dict
    execution: ExecutionOptions
    preview: dict
    evidence: tuple[tuple[Path, dict[str, int]], ...]
    marker_digests: dict[Path, str]
    language: str = "it"

    def _input_changed(self, path: Path) -> InputValidationError:
        message = (f"The file {path.name} has changed. Review it before retrying." if self.language == "en"
                   else f"Il file {path.name} è cambiato. Controllalo prima di riprovare.")
        return InputValidationError("input_changed", message, filename=path.name)

    def assert_panels_unchanged(self) -> None:
        for path, digest in self.marker_digests.items():
            if marker_digest(path, self.language) != digest:
                raise self._input_changed(path)

    def assert_inputs_unchanged(self) -> None:
        for path, expected in self.evidence:
            try:
                current = input_stat_snapshot(path.stat())
            except OSError as exc:
                filename = path.name
                message = (f"Input unavailable. Check the file {filename}." if self.language == "en"
                           else f"Input non disponibile. Controlla il file {filename}.")
                raise InputValidationError("input_unavailable", message, filename=filename) from exc
            if current != expected:
                raise self._input_changed(path)
        self.assert_panels_unchanged()


def _check_named_reference(entry, inputs, caller, language, panel_build=None):
    checker = LocalIGV(None, language=language)
    fasta, fai = Path(entry["fasta"]), Path(entry["index"])
    chromosomes = checker.fasta_index(fasta, fai, expected_sha256=entry["index_sha256"])
    if panel_build and entry["build"] == "custom":
        identify_assembly(chromosomes, panel_build, language)
    lengths = {item["name"]: item["length"] for item in chromosomes}
    def panel_targets(marker, path):
        if marker == "DNP":
            windows = ((r.chromosome, r.pos1 - 1, r.pos2 + 1) for r in read_dnp_list(path, contigs=lengths))
        else:
            windows = ((chrom, pos - 1, pos + 1) for chrom, pos in read_snp_positions(path, contigs=lengths))
        targets = set()
        for chromosome, first, last in windows:
            if first < 1 or last > lengths.get(chromosome, 0):
                region = f"{chromosome}:{first}-{last}"
                checker.fail(f"La finestra {region} del pannello non rientra nel FASTA {fasta.name}.",
                             f"Panel window {region} is outside FASTA {fasta.name}.")
            targets.add(chromosome)
        return targets

    targets, maternal_targets = set(), set()
    for marker in ("DNP", "SNP"):
        if caller in (marker.lower(), "both"):
            targets.update(panel_targets(marker, inputs[marker.lower() + "_panel"]))
    if regional := inputs.get("fetal_panels"):
        for role in ("x", "y"):
            choice = regional[role]
            maternal_targets.update(panel_targets(choice["marker"], choice["path"]))
    for sample, path in inputs["samples"]:
        # The host BAM reader cannot decode a CRAM dictionary. The engine
        # validates it with samtools and the selected local FASTA before calling.
        if path.suffix.lower() != ".cram":
            required = targets | maternal_targets if regional and sample == inputs["fetal_sex"][0] else targets
            checker.check_bam_reference(path, fasta, fai, lengths, exact_names=True, targets=required)


def _fetal_inputs(fetal, language, inputs, registered):
    fetal = _object(fetal, "Fetal sex", {"id", "source", "dnp", "autosomes", "x", "y", "downstream_dnp", "panels", "regional"})
    sample_id = _text(fetal.get("id"), "Maternal cfDNA sample ID" if language == "en" else
                      "ID del campione di cfDNA materno", maximum=48)
    use_registered = fetal.get("source") == "sample-tables"
    if "source" in fetal and not use_registered:
        if fetal["source"] != "bam" or set(fetal) - {"id", "source", "panels"}:
            raise ValidationError("Choose a maternal BAM or count tables." if language == "en" else
                                  "Seleziona un BAM materno oppure le tabelle di conteggi.")
        if "panels" in fetal:
            panels = _object(fetal["panels"], "Fetal Sex", {"autosomes", "x", "y"})
            choices = {"autosomes": panels.get("autosomes")}
            for role in ("x", "y"):
                row = _object(panels.get(role), f"Fetal Sex {role.upper()}", {"marker", "path"})
                choices[role] = {"marker": row.get("marker"), "path": _path(row.get("path"), role)}
            inputs["fetal_panels"] = choices
        return (sample_id,)
    if "panels" in fetal or ("regional" in fetal and (fetal["regional"] is not True or "dnp" in fetal)):
        raise ValidationError("Invalid regional Fetal Sex input.")
    if "downstream_dnp" in fetal and (not use_registered or "dnp" in fetal):
        raise ValidationError("Choose a downstream DNP table only for separate registered DNP tables."
                              if language == "en" else "La scelta della tabella DNP per le altre analisi richiede due tabelle DNP separate.")
    if "dnp" in fetal and ("autosomes" in fetal or "x" in fetal):
        raise ValidationError("Choose either a combined DNP table or separate autosomal and X tables."
                              if language == "en" else
                              "Scegli una tabella DNP unica oppure due tabelle DNP separate per autosomi e X.")
    roles = ("dnp", "y") if "dnp" in fetal else ("autosomes", "x", "y")
    paths = [_path(fetal.get(role), role) for role in roles]
    if any(path is None for path in paths):
        if "dnp" in fetal:
            raise ValidationError("Choose the combined autosomal and X DNP table and the Y SNP table."
                                  if language == "en" else
                                  "Seleziona la tabella DNP di autosomi e X e la tabella SNP del cromosoma Y.")
        if fetal.get("regional"):
            raise ValidationError("Choose a count table each for autosomes, X and Y." if language == "en" else
                                  "Seleziona una tabella di conteggi per gli autosomi, una per X e una per Y.")
        raise ValidationError("Choose the autosomal DNP, X DNP and Y SNP count tables."
                              if language == "en" else
                              "Seleziona le tre tabelle di conteggi: DNP autosomici, DNP X e SNP Y.")
    if use_registered:
        fetal_only_roles = []
        for role, path in zip(roles, paths, strict=True):
            rows = registered.get(path, [])
            kind = ("snp-table" if role == "y" else "dnp-table")
            if fetal.get("regional"):
                kind = detect_marker_type(path, language=language).lower() + "-table"
            if len(rows) != 1 or rows[0][:2] != (sample_id, kind):
                raise ValidationError(
                    f"Select a {kind} registered once for the maternal sample {sample_id}: {path.name}."
                    if language == "en" else
                    f"Seleziona una tabella {kind[:3].upper()} caricata una sola volta per il campione materno {sample_id}: {path.name}.")
            if fetal.get("regional") and role != "autosomes" and not rows[0][2]:
                inputs[kind[:3] + "_tables"].remove((sample_id, path))
            if rows[0][2]:
                fetal_only_roles.append(role)
        options = {"fetal_only_roles": fetal_only_roles}
        if fetal.get("regional"):
            options["regional"] = True
        if "x" in roles and not fetal.get("regional"):
            eligible = {"autosomes", "x"} - set(fetal_only_roles)
            choice = fetal.get("downstream_dnp")
            if choice is not None and (not isinstance(choice, str) or choice not in eligible):
                raise ValidationError("Invalid DNP table for the other analyses." if language == "en" else
                                      "La tabella DNP scelta per le altre analisi non è disponibile.")
            if eligible == {"autosomes", "x"} and inputs["dnp_analyses"]:
                if choice is None:
                    raise ValidationError("Choose which maternal DNP table to use for the other DNP analyses."
                                          if language == "en" else
                                          "Scegli quale tabella DNP materna usare per le altre analisi DNP.")
                other = paths[1] if choice == "autosomes" else paths[0]
                inputs["dnp_tables"].remove((sample_id, other))
            if choice is not None:
                options["downstream_dnp"] = choice
        inputs["fetal_table_selection"] = options
    return (sample_id, *paths)


def _review_targets(plan, mapping, language):
    origins = {row["sample_id"]: row for row in mapping}
    sample_kinds = {row["id"]: row["kind"] for row in plan["samples"]}
    targets = []
    for step in (unit for batch in plan["steps"] for unit in family_review_steps(batch)):
        workflow, fields = step["workflow"], step["inputs"]
        families = fields.get("pairs", fields.get("trios", []))
        if any("step" in ref for family in families for role, ref in family.items() if role != "id"):
            # Reviewing a whole CPI requires the counts of all participating individuals.
            continue
        family_loci = cpi_loci(step)
        for sid in sorted(imported_table_ids(workflow, fields)):
            origin = origins[sid]
            path = Path(origin["original_path"])
            marker = sample_kinds[sid][:3].upper()
            review = step["parameters"].get("locus_reviews", {}).get(sid)
            if review:
                filter_counts(path, marker, review, required_regions=required_regions(step, sid),
                              family_loci=family_loci, language=language)
            targets.append({"step": step["id"], "module": workflow, "sample": sid, "marker": marker,
                            "name": path.name, "biological_id": origin.get("biological_id", sid),
                            "families": [f["id"] for f in families], "family_scope": families,
                            "regions": required_regions(step, sid)})
    return targets


def prepare_analysis(draft: dict, layout: ProjectLayout,
                     preferences: Preferences | None = None, *, language: str = "it",
                     reference_catalog=None) -> PreparedAnalysis:
    draft = deepcopy(_object(draft, "Esperimento", _DRAFT_FIELDS))
    preferences = preferences or Preferences()
    name = _text(draft.get("name"), "Nome dell’esperimento", maximum=160)
    caller = draft.get("caller")
    if caller not in {"dnp", "snp", "both", "tables"}:
        raise ValidationError("Scegliere DNP, SNP, entrambi oppure tabelle esistenti.")
    inputs: dict[str, Any] = {value: [] for value in _KINDS.values()}
    registered = {}
    for row in _rows(draft.get("samples", []), "Campioni"):
        row = _object(row, "Campione", {"id", "path", "kind", "fetal_only"})
        kind = row.get("kind")
        if kind not in _KINDS:
            raise ValidationError("Scegliere un formato valido per ogni campione.")
        path = _path(row.get("path"), "File del campione")
        if path is None:
            raise ValidationError("Associare un file a ogni campione.")
        identifier = _text(row.get("id"), "Nome campione", maximum=48)
        fetal_only = row.get("fetal_only", False)
        if type(fetal_only) is not bool or (fetal_only and kind not in {"dnp-table", "snp-table"}):
            raise ValidationError("Only count tables can be reserved for fetal sex." if language == "en" else
                                  "Solo le tabelle di conteggi possono essere riservate al sesso fetale.")
        registered.setdefault(path, []).append((identifier, kind, fetal_only))
        if not fetal_only:
            inputs[_KINDS[kind]].append((identifier, path))
    branches = _object(draft.get("branches", {}), "Analisi", {"DNP", "SNP"})
    for marker in ("DNP", "SNP"):
        inputs[marker.lower() + "_analyses"] = _rows(branches.get(marker, []), "Analisi", 3)
    inputs["reference"] = _path(draft.get("reference"), "Riferimento FASTA")
    initial_reference = {}
    if inputs["samples"] and inputs["reference"]:
        for path in reference_files(inputs["reference"]):
            try:
                initial_reference[path] = input_stat_snapshot(path.stat())
            except FileNotFoundError:
                initial_reference[path] = None
    # A reopened draft can carry a historical label. Only the selected local
    # entry can establish the identity of the FASTA for this new experiment.
    draft.pop("reference_genome", None)
    draft.pop("detected_panel_assembly", None)
    reference_id = draft.pop("reference_id", None)
    if reference_id is not None:
        if not inputs["samples"] or reference_catalog is None:
            raise ValidationError("Select a local reference for the BAM samples." if language == "en"
                                  else "Seleziona un riferimento locale per i campioni BAM.")
        entry = reference_catalog.resolve(_text(reference_id, "ID FASTA", maximum=128))
        if Path(entry["fasta"]) != inputs["reference"]:
            raise ValidationError("The selected FASTA differs from the catalog entry. Select the reference again."
                                  if language == "en" else
                                  "Il FASTA selezionato è diverso da quello in catalogo. Seleziona di nuovo il riferimento.")
        draft["reference_id"] = entry["id"]
        draft["reference_genome"] = {key: entry[key] for key in
                                     ("id", "build", "label", "fasta", "index", "naming", "index_sha256", "fasta_sha256",
                                      "gzi_sha256") if key in entry}
    resources = _object(draft.get("resources", {}), "Pannelli e frequenze", {"DNP", "SNP"})
    for marker in ("DNP", "SNP"):
        fields = _object(resources.get(marker, {}), "Risorse " + marker, _RESOURCE_FIELDS)
        for key in _RESOURCE_FIELDS - {"cpi_cutoffs"}:
            inputs[marker.lower() + "_" + key] = _path(fields.get(key), marker + " " + key)
        cutoffs = []
        for row in _rows(fields.get("cpi_cutoffs", []), "Pannelli CPI", 1000):
            row = _object(row, "Pannello CPI", {"label", "path"})
            path = _path(row.get("path"), "Pannello CPI")
            if path is None:
                raise ValidationError("Selezionare il file di ogni pannello CPI.")
            cutoffs.append((_text(row.get("label"), "Nome del pannello CPI", maximum=100), path))
        inputs[marker.lower() + "_cpi_cutoffs"] = cutoffs or None
    families = _object(draft.get("families", {}), "Famiglie", {"cpi", "cpin"})
    for module, key, roles in (("cpi", "pairs", ("mother", "father")),
                               ("cpin", "trios", ("mother", "father", "child"))):
        rows = []
        for row in _rows(families.get(module, []), "Famiglie"):
            row = _object(row, "Famiglia", {"id", *roles})
            rows.append(tuple(_text(row.get(k), "Famiglia: " + k, maximum=48)
                              for k in ("id", *roles)))
        inputs[key] = rows
    if draft.get("fetal_sex") is not None:
        inputs["fetal_sex"] = _fetal_inputs(draft["fetal_sex"], language, inputs, registered)
        draft["fetal_sex"]["id"] = inputs["fetal_sex"][0]
    marker_digests = {}
    panel_build = check_marker_selection(inputs, draft.get("reference_genome"),
                                         draft.get("dnp_frequency_acknowledgement"), language,
                                         custom_assembly=draft.get("custom_panel_assembly"), caller=caller,
                                         digests=marker_digests)
    settings = deepcopy(preferences.scientific_settings)
    for module, values in normalize_config(draft.get("scientific_settings", {})).items():
        settings.setdefault(module, {}).update(values)
    settings = normalize_config(settings)
    execution_values = {**preferences.execution,
                        **_object(draft.get("execution", {}), "Risorse dell’analisi",
                                  set(ExecutionOptions.__dataclass_fields__))}
    execution = ExecutionOptions(**execution_values)
    if "locus_reviews" in draft:
        inputs["locus_reviews"] = _object(draft["locus_reviews"], "Loci")
    plan, _mounts, files, mapping, analyses = build_analysis_plan(
        layout=layout, caller=caller, analyses=[], language=language, **inputs)
    if inputs["samples"] and inputs["reference"] and not reference_id:
        fasta = inputs["reference"]
        fai = Path(str(fasta) + ".fai")
        gzi = Path(str(fasta) + ".gzi") if fasta.suffix.lower() in (".gz", ".bgz", ".bgzf") else None
        draft["reference_genome"] = {"fasta": str(fasta), "index": str(fai), "build": "custom",
                                     **indexed_reference_identity(fasta, fai, gzi=gzi, language=language)}
    reference = draft.get("reference_genome")
    if reference and (panel_build or reference["build"] in ("grch37", "grch38")):
        _check_named_reference(reference, inputs, caller, language, panel_build)
    for step in plan["steps"]:
        step.setdefault("parameters", {})["scientific_settings"] = deepcopy(
            settings.get(step["workflow"], {}))
    plan = validate_plan(plan)["plan"]
    # Store the actual reviewed values, never preferences that can later change.
    normalized_draft = {**draft, "name": name, "scientific_settings": effective_config(settings),
                        "execution": execution.as_dict()}
    # Keep the effective assembly for subsequent use of these counts, separately
    # from any user declaration. A fresh calling draft always recomputes it.
    if caller != "tables":
        build = panel_build or (reference or {}).get("build")
        if build in ("grch37", "grch38"):
            normalized_draft["detected_panel_assembly"] = build
    evidence = tuple((path, input_stat_snapshot(path.stat())) for path in files)
    if any(path in initial_reference and initial_reference[path] != stamp for path, stamp in evidence):
        raise ValidationError("The reference changed during verification." if language == "en" else
                              "Il riferimento è cambiato durante il controllo.")
    preview = {"name": name, "caller": caller, "steps": deepcopy(plan["steps"]),
               "samples": mapping, "analyses_by_marker": analyses,
               "effective_settings": effective_config(settings), "execution": execution.as_dict(),
               "input_count": len(files), "results_dir": str(layout.runs_dir)}
    preview["reviewable_tables"] = _review_targets(plan, mapping, language)
    reviewed_families = _object(draft.get("locus_review_families", {}), "CPI")
    for step in plan["steps"]:
        if step["workflow"] in {"cpi", "cpin"} and step["parameters"].get("locus_reviews"):
            families = step["inputs"].get("pairs", step["inputs"].get("trios"))
            if reviewed_families.get(step["id"]) != families:
                raise ValidationError("Le famiglie del CPI sono cambiate. Rimuovi le esclusioni e rivedi i loci."
                                      if language == "it" else "The CPI families have changed. Clear the exclusions and review the loci again.")
    if "custom_panel_assembly" in draft:
        preview["custom_panel_assembly"] = draft["custom_panel_assembly"]
    if "reference_genome" in draft:
        preview["reference_genome"] = deepcopy(draft["reference_genome"])
    if "calling_run" in draft:
        _text(draft["calling_run"], "Calling", maximum=256)
    pause = draft.get("review_after_calling", False)
    if type(pause) is not bool:
        raise ValidationError("Invalid review option." if language == "en" else "Opzione di revisione non valida.")
    if pause:
        deferred = [s for s in preview["steps"] if s["workflow"] not in {"dnp-call", "snp-call"}]
        if not deferred or len(deferred) == len(preview["steps"]) or draft.get("locus_reviews"):
            raise ValidationError("Choose calling and a subsequent analysis. Review the loci after calling."
                                  if language == "en" else
                                  "Scegli il calling e almeno un’analisi successiva. Rivedi i loci dopo il calling.")
        inputs["review_draft_sha256"] = draft_digest(normalized_draft)
        preview["after_review"] = [s["workflow"] for s in deferred]
        preview["steps"] = [s for s in preview["steps"] if s["workflow"] in {"dnp-call", "snp-call"}]
        preview["reviewable_tables"] = []
    prepared = PreparedAnalysis(normalized_draft, inputs, layout, settings, execution, preview, evidence,
                                marker_digests, language)
    # Marker recognition occurs before sample validation. Pin the bytes of
    # that check even if a replacement kept the same size and timestamp.
    prepared.assert_panels_unchanged()
    return prepared
