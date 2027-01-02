"""Build typed caller/consumer plans from explicit sample and family identities."""
from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
import re

from newpat.errors import ValidationError
from newpat.experiments.bam_indexes import bind_indexes
from newpat.experiments.mounts import INPUT_ROOT, InputMounts
from newpat.experiments.workflow_inputs import (
    ReviewedReference, bind_alignment, bind_reference, sample_presentation, select_cpi_cutoffs,
)
from newpat_scientific.chromosomes import chromosome_region
from newpat_scientific.errors import LocalizedValidationError
from newpat.validation.files import FileIdentities, require_file, require_snp_pileup
from newpat_scientific.files import FrequencyAlleles, alignment_suffix, require_count_input
from newpat_scientific.panels import read_dnp_list, read_position_panel, read_regional_panel, read_snp_list

_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,47}\Z")
_CONSUMERS = ("contamination", "cpi", "cpin")
_CALLERS = {"dnp": ("DNP",), "snp": ("SNP",), "both": ("DNP", "SNP"), "tables": ()}
FAMILY_ROLES = {"cpi": ("mother", "father"), "cpin": ("mother", "father", "child")}


def active_analysis_branches(
    caller: str, analyses: list[str], dnp_analyses: list[str] | None = None,
    snp_analyses: list[str] | None = None, *, table_markers: Collection[str] = (),
) -> dict[str, list[str]]:
    """Select callers and imports whose counts go into a downstream analysis."""
    if caller not in _CALLERS:
        raise ValidationError("Caller: scegliere dnp, snp, both oppure tables.")
    overrides = {"DNP": dnp_analyses, "SNP": snp_analyses}
    for selected in (analyses, *(value for value in overrides.values() if value is not None)):
        if (not isinstance(selected, list) or any(not isinstance(name, str) for name in selected)
                or len(selected) != len(set(selected)) or set(selected) - set(_CONSUMERS)):
            raise ValidationError("Analisi: scegliere una combinazione senza ripetizioni di contamination, cpi e cpin.")
    branches = {}
    for marker, override in overrides.items():
        selected = analyses if override is None else override
        if marker in _CALLERS[caller] or (marker in table_markers and selected):
            branches[marker] = selected
        elif override:
            raise ValidationError(f"Analisi {marker} richieste senza conteggi {marker} disponibili.")
    return branches


def validate_families(entries, roles: tuple[str, ...], branch_samples: Collection[str], marker: str, *,
                      language: str = "it") -> None:
    """Check explicit IDs and consistent role assignments within one analysis."""
    english = language == "en"
    ids = set()
    assignments = {}
    combinations = set()
    for entry in entries:
        if not isinstance(entry, (tuple, list)) or len(entry) != len(roles) + 1:
            raise ValidationError("Incomplete family roles." if english else "Ruoli familiari incompleti.")
        identifier, *members = entry
        if not isinstance(identifier, str) or not _ID.fullmatch(identifier) or identifier.casefold() in ids:
            raise ValidationError(("Invalid or duplicate family ID: " if english else "ID famiglia non valido o duplicato: ")
                                  + str(identifier))
        ids.add(identifier.casefold())
        for member in members:
            if not isinstance(member, str) or member not in branch_samples:
                raise ValidationError(f"{identifier}: sample {member} is unavailable in the {marker} branch. Check family assignments."
                                      if english else f"{identifier}: campione {member} non disponibile nel ramo {marker}.")
        if len(set(members)) != len(members):
            raise ValidationError(f"{identifier}: use a different sample for each role in a family."
                                  if english else f"{identifier}: i ruoli della stessa famiglia richiedono campioni distinti.")
        if tuple(members) in combinations:
            raise ValidationError(f"{identifier}: duplicate family in the {marker} branch."
                                  if english else f"{identifier}: famiglia duplicata nel ramo {marker}.")
        combinations.add(tuple(members))
        for role, member in zip(roles, members):
            if member in assignments and assignments[member] != role:
                raise ValidationError(f"{member}: incompatible roles in different families of the same analysis."
                                      if english else f"{member}: ruoli biologici incompatibili fra famiglie della stessa analisi.")
            assignments[member] = role


def bind_fetal_sex_tables(mounts: InputMounts, autosomes=None, x=None, y=None, *, dnp=None,
                          sample_id=None, project_regions=False, language="en"):
    """Bind the original count tables and retain one maternal sample identity."""
    from newpat_scientific.fetal_sex import validate_inputs

    paths = {"autosomes": autosomes, "x": x, "dnp": dnp, "y": y}
    tables = {role: Path(path).expanduser().resolve() for role, path in paths.items() if path is not None}
    region_markers = validate_inputs(**tables, project_regions=project_regions, language=language)
    checked = []
    for path in tables.values():
        if any(path.samefile(previous) for previous in checked):
            raise ValidationError("Each maternal role requires a separate count table." if language == "en" else
                                  "Ogni ruolo materno richiede una tabella di conteggi distinta.")
        checked.append(path)
    biological_id = sample_id or tables["dnp" if dnp is not None else "autosomes"].stem
    prefixes = {"autosomes": "fsa", "x": "fsx", "dnp": "fsd", "y": "fsy"}
    mapping = []
    for role, source in tables.items():
        target = mounts.bind_file(source, target=INPUT_ROOT / "fetal-sex" / role / source.name)
        mapping.append({"sample_id": f"{prefixes[role]}_{sample_id or 'maternal'}",
                        "biological_id": biological_id,
                        "fetal_sex_role": role, "original_path": str(source),
                        **({"marker_type": region_markers[role]} if dnp is None else {}),
                        "container_path": str(target)})
    return mapping


def fetal_sex_metadata(mapping: list[dict]) -> dict:
    markers = {item["fetal_sex_role"]: item["marker_type"] for item in mapping if "marker_type" in item}
    return {"sample_id": mapping[0]["biological_id"],
            **{item["fetal_sex_role"]: item["original_path"] for item in mapping},
            **({"region_markers": markers} if markers and markers != {"autosomes": "DNP", "x": "DNP", "y": "SNP"} else {})}


@dataclass(frozen=True)
class _Branch:
    """Inputs for one marker type. Never infer one branch's files from the other."""
    marker: str
    panel: Path | None
    frequencies: Path | None
    contamination_panel: Path | None
    cutoffs: list[tuple[str, Path]] | None
    postnatal_panel: Path | None


def _validate_selection(caller, analyses, branches, samples, pileups, reference, pairs, trios, fetal_sex):
    if caller == "tables" and (samples or pileups or reference):
        raise ValidationError("La modalita' tables usa tabelle esistenti, senza BAM, pileup o FASTA.")
    if caller != "tables" and not samples and not pileups:
        raise ValidationError("Indicare almeno un campione BAM oppure pileup SNP.")
    if caller in {"dnp", "both"} and not samples:
        raise ValidationError("DNPcall richiede almeno un campione BAM.")
    if pileups and caller not in {"snp", "both"}:
        raise ValidationError("I pileup esistenti si usano con SNPcall.")
    if samples and reference is None:
        raise ValidationError("I BAM richiedono un FASTA indicizzato (--reference).")
    if not samples and reference is not None:
        raise ValidationError("Il FASTA si usa soltanto con campioni BAM.")
    if caller == "tables" and not branches and (fetal_sex is None or analyses):
        raise ValidationError("Per tabelle esistenti selezionare almeno un ramo con tabelle e una analisi.")
    planned_analyses = set().union(*branches.values())
    if pairs and "cpi" not in planned_analyses:
        raise ValidationError("Le coppie richiedono l'analisi CPI prenatale.")
    if trios and "cpin" not in planned_analyses:
        raise ValidationError("I trii richiedono l'analisi CPI postnatale.")
    if "cpi" in planned_analyses and not pairs:
        raise ValidationError("CPI richiede coppie esplicite: ID, campione cfDNA materno, padre.")
    if "cpin" in planned_analyses and not trios:
        raise ValidationError("CPI postnatale richiede trii espliciti: ID, madre, padre, figlio.")


def _maternal_inputs(mounts, caller, fetal_sex, fetal_panels, project_regions, language):
    sex_tables = []
    maternal_bam = None
    if fetal_panels is not None:
        if (not isinstance(fetal_panels, dict) or set(fetal_panels) != {"autosomes", "x", "y"}
                or fetal_panels["autosomes"] not in _CALLERS[caller]
                or not isinstance(fetal_sex, (tuple, list)) or len(fetal_sex) != 1):
            raise ValidationError(
                "For the three regional panels, select the maternal BAM and an active SNP or DNP autosomal branch."
                if language == "en" else
                "Per i tre pannelli regionali scegliere il BAM materno e il ramo autosomico SNP o DNP attivo."
            )
        for role in ("x", "y"):
            choice = fetal_panels[role]
            if (not isinstance(choice, dict) or set(choice) != {"marker", "path"}
                    or choice["marker"] not in ("DNP", "SNP") or not choice["path"]):
                raise ValidationError(
                    f"Select the marker type and panel file for chromosome {role.upper()}." if language == "en" else
                    f"Selezionare tipo e file del pannello del cromosoma {role.upper()}."
                )
    if fetal_sex is not None:
        if (not isinstance(fetal_sex, (tuple, list)) or len(fetal_sex) not in (1, 3, 4)
                or not isinstance(fetal_sex[0], str) or not _ID.fullmatch(fetal_sex[0])):
            raise ValidationError("Indicare l’ID del BAM materno oppure l’ID seguito da due o tre tabelle.")
        if len(fetal_sex) == 1:
            maternal_bam = fetal_sex[0]
            if fetal_panels is None and caller != "both":
                raise ValidationError("Il sesso fetale da BAM richiede DNPcall e SNPcall.")
        else:
            roles = ("dnp", "y") if len(fetal_sex) == 3 else ("autosomes", "x", "y")
            sex_tables = bind_fetal_sex_tables(mounts, sample_id=fetal_sex[0], project_regions=project_regions, language=language,
                                              **dict(zip(roles, fetal_sex[1:], strict=True)))
    return maternal_bam, sex_tables


class _PlanInputs:
    """Keep the plan IDs, host files and read-only mounts aligned for one request."""

    def __init__(self, mounts: InputMounts, sex_tables: list[dict], language: str):
        self.mounts = mounts
        self.language = language
        self.files: list[Path] = []
        self.mapping: list[dict] = []
        self.samples: list[dict] = []
        self.table_paths: dict[str, Path] = {}
        self.caller_frequencies: dict[str, FrequencyAlleles] = {}
        self.references: dict[str, dict[str, dict]] = {"DNP": {}, "SNP": {}}
        self._known_ids: set[str] = set()
        self._file_ids = FileIdentities()
        self._sex_by_file = {self._file_ids.key(Path(item["original_path"])): item for item in sex_tables}

    def bind(self, source, label, relative, validator=None):
        path = require_file(Path(source), label, language=self.language)
        if validator:
            validator(path)
        self.files.append(path)
        return str(self.mounts.bind_file(path, target=INPUT_ROOT / relative))

    def _sample(self, entry, branch, branch_ids, seen_files):
        language = self.language
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise ValidationError("Ogni campione richiede ID e percorso.")
        identifier, source = entry
        if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
            raise LocalizedValidationError(
                "sample.invalid_id", language,
                it="ID campione: 1-48 lettere ASCII, numeri, '-' o '_', iniziando con una lettera.",
                en="Sample ID: use 1–48 ASCII letters, digits, '-' or '_', starting with a letter.")
        if identifier.casefold() in branch_ids:
            raise LocalizedValidationError(
                "sample.duplicate_id", language,
                it=f"ID campione duplicato nella stessa analisi: {identifier}",
                en=f"Duplicate sample ID in the same analysis: {identifier}")
        branch_ids.add(identifier.casefold())
        # External tables have separate plan identities; biological IDs are
        # shared between SNP and DNP branches only by explicit declaration.
        plan_id = f"{branch.lower()}_{identifier}" if branch else identifier
        if plan_id.casefold() in self._known_ids:
            raise ValidationError(f"ID campione ambiguo: {identifier}")
        self._known_ids.add(plan_id.casefold())
        label = "Sample " if language == "en" else "Campione "
        path = require_file(Path(source), label + identifier, language=language)
        file_id = self._file_ids.key(path)
        shared = self._sex_by_file.get(file_id)
        if shared:
            marker = shared.get("marker_type", "SNP" if shared["fetal_sex_role"] == "y" else "DNP")
            if shared["biological_id"] != identifier or branch != marker:
                raise ValidationError(f"La tabella cfDNA {path.name} è già assegnata al campione "
                                      f"{shared['biological_id']}: riutilizzare lo stesso ID e il ramo {marker}.")
        if file_id in seen_files:
            previous = seen_files[file_id]
            raise ValidationError(f"Samples {previous} and {identifier} use the same file. "
                                  "Select a separate file for each individual." if language == "en" else
                                  f"I campioni {previous} e {identifier} usano lo stesso file. "
                                  "Assegnare un file distinto a ciascun individuo.")
        seen_files[file_id] = identifier
        return identifier, plan_id, path, shared

    def add_samples(self, entries, kind: str, *, branch: str | None = None, cpi: bool = False) -> list[str]:
        collected = []
        branch_ids = {key.casefold() for key in self.references.get(branch, {})}
        seen_files = {}
        for entry in entries:
            identifier, plan_id, path, shared = self._sample(entry, branch, branch_ids, seen_files)
            if kind == "bam":
                target = INPUT_ROOT / "bams" / f"sample_{len(collected) + 1:04d}{alignment_suffix(path)}"
                self.files.extend(bind_alignment(self.mounts, path, target))
            elif kind == "snp-pileup":
                require_snp_pileup(path)
                target = INPUT_ROOT / "pileups" / f"{plan_id}.txt"
                self.mounts.bind_file(path, target=target)
                self.files.append(path)
            else:
                # CPI tables are scanned once the selected family and its population are known.
                if not cpi:
                    require_count_input(path, branch, cpi=False, language=self.language)
                self.table_paths[plan_id] = path
                if shared:
                    target = shared["container_path"]
                else:
                    target = INPUT_ROOT / "tables" / f"{plan_id}.txt"
                    self.mounts.bind_file(path, target=target)
                self.files.append(path)
                self.references[branch][identifier] = {"sample": plan_id}
            self.samples.append({"id": plan_id, "kind": kind, "path": str(target)})
            if shared:
                shared.update(sample_id=plan_id, shared_fetal_sex_table=True)
            else:
                self.mapping.append({"sample_id": plan_id, "biological_id": identifier,
                                     "original_path": str(path), "container_path": str(target)})
            collected.append(identifier)
        return collected

    def maternal_tables_step(self, sex_tables, project_regions):
        roles = {}
        for item in sex_tables:
            sid, role = item["sample_id"], item["fetal_sex_role"]
            roles[role] = sid
            if item.get("shared_fetal_sex_table"):
                continue
            if sid.casefold() in self._known_ids:
                raise ValidationError(f"ID campione ambiguo: {sid}")
            self.samples.append({"id": sid, "kind": item.get("marker_type", "SNP" if role == "y" else "DNP").lower() + "-table",
                                 "path": item["container_path"]})
            self.files.append(Path(item["original_path"]))
        self.mapping.extend(sex_tables)
        parameters = {"project_regions": True} if project_regions else {}
        table_types = {item["fetal_sex_role"]: item["marker_type"] for item in sex_tables if "marker_type" in item}
        if table_types and table_types != {"autosomes": "DNP", "x": "DNP", "y": "SNP"}:
            parameters["region_markers"] = table_types
        return {"id": "fetal_sex", "workflow": "fetal-sex", "inputs": roles, "parameters": parameters}


def _caller_steps(inputs, branches, caller, bam_ids, pileup_ids, reference, verified_reference):
    """Allocate producer IDs before any family looks up a sample."""
    steps, panels = [], {"DNP": None, "SNP": None}
    language = inputs.language
    references = inputs.references
    reference_target = None
    if bam_ids:
        reference_target, reference_inputs = bind_reference(
            inputs.mounts, Path(reference), language=language, verified=verified_reference)
        inputs.files.extend(reference_inputs)
    if caller in {"dnp", "both"}:
        if branches["DNP"].panel is None:
            raise ValidationError("DNPcall richiede --dnp-panel.")
        panels["DNP"] = inputs.bind(branches["DNP"].panel, "DNP panel" if language == "en" else "Pannello DNP", "dnp-panel.txt")
        steps.append({"id": "dnp", "workflow": "dnp-call", "inputs": {
            "samples": bam_ids, "reference": str(reference_target), "panel": panels["DNP"]},
            "parameters": {"parallel": False}})
        references["DNP"].update({sid: {"step": "dnp", "output": "dnp-tables", "sample": sid}
                                   for sid in bam_ids})
    if caller in {"snp", "both"}:
        if branches["SNP"].panel is None:
            raise ValidationError("SNPcall richiede --snp-panel.")
        panels["SNP"] = inputs.bind(branches["SNP"].panel, "SNP panel" if language == "en" else "Pannello SNP", "snp-panel.tsv")
        for number, sid in enumerate([*bam_ids, *pileup_ids], 1):
            step_id = f"snp_{number:04d}"
            is_bam = number <= len(bam_ids)
            steps.append({"id": step_id, "workflow": "snp-call", "inputs": {
                "sample": sid, "reference": str(reference_target) if is_bam else None,
                "panel": panels["SNP"]}, "parameters": {"mode": "bam" if is_bam else "pileup"}})
            references["SNP"][sid] = {"step": step_id, "output": "snp-tables", "sample": sid}
    return steps, panels, reference_target


def _families(entries, roles, refs, marker, language):
    validate_families(entries, roles, refs, marker, language=language)
    return [{"id": identifier, **{role: refs[member] for role, member in zip(roles, members, strict=True)}}
            for identifier, *members in entries]


def _check_postnatal_panel(path, marker, language, frequencies):
    records = read_position_panel(path, marker, region="autosomes", language=language)
    frequencies.check_panel(path, records)
    if any(not record.reference or not record.alternative for record in records):
        raise ValidationError("The postnatal CPI panel also requires REF and ALT alleles."
                              if language == "en" else
                              "Il pannello CPI postnatale richiede anche gli alleli REF e ALT.")


def _contamination_samples(refs, prenatal, postnatal):
    """Keep the producer order even when families share the same sample."""
    eligible = {pair["father"]["sample"] for pair in prenatal}
    eligible.update(trio[role]["sample"] for trio in postnatal for role in FAMILY_ROLES["cpin"])
    return [ref for ref in refs.values() if not eligible or ref["sample"] in eligible]


def _consumer_steps(inputs: _PlanInputs, branch: _Branch, analyses, caller_panel, pairs, trios) -> list[dict]:
    marker = branch.marker
    prefix = marker.lower()
    refs = inputs.references[marker]
    language = inputs.language
    steps = []
    prenatal = _families(pairs, FAMILY_ROLES["cpi"], refs, marker, language) if "cpi" in analyses else []
    postnatal = _families(trios, FAMILY_ROLES["cpin"], refs, marker, language) if "cpin" in analyses else []
    if "cpi" in analyses or "cpin" in analyses:
        freq = branch.frequencies
        if freq is None:
            raise ValidationError(f"CPI prenatale o postnatale richiede --{prefix}-popfreq per il ramo {marker}.")
        label = f"{marker} frequencies" if language == "en" else "Frequenze " + marker
        popfreq_target = inputs.bind(freq, label, f"{prefix}-population.tsv")
        frequencies = FrequencyAlleles(Path(freq).expanduser().resolve(), marker, language=language)
        used = {ref["sample"] for family in (*prenatal, *postnatal)
                for role, ref in family.items() if role != "id"}
        for ref in refs.values():
            sid = ref["sample"]
            if "step" in ref:
                if sid in used:
                    inputs.caller_frequencies[marker] = frequencies
            else:
                require_count_input(inputs.table_paths[sid], marker, language=language,
                                    frequencies=frequencies if sid in used else None)
    if "contamination" in analyses:
        selected_panel = branch.contamination_panel
        target = caller_panel
        if selected_panel is not None:
            label = f"{marker} Contamination panel" if language == "en" else "Pannello Contamination " + marker
            target = inputs.bind(selected_panel, label, f"{prefix}-contamination-panel.tsv",
                                 lambda path: read_position_panel(path, marker, language=language))
        if target is None:
            raise ValidationError(f"Le tabelle importate richiedono --{prefix}-contamination-panel.")
        selected = _contamination_samples(refs, prenatal, postnatal)
        # Shared tables already passed the whitespace-based CPI reader. Check
        # the TSV contract only for imports actually sent to Contamination.
        if prenatal or postnatal:
            for ref in selected:
                if "step" not in ref:
                    require_count_input(inputs.table_paths[ref["sample"]], marker, cpi=False, language=language)
        steps.append({"id": f"{prefix}_contamination", "workflow": "contamination",
                      "inputs": {"samples": selected, "panel": target},
                      "parameters": {"marker_type": marker}})
    if "cpi" in analyses:
        cutoff_mode, cutoffs = select_cpi_cutoffs(panel=None, cutoffs=branch.cutoffs,
                                                 cutoff_map=None, marker_type=marker, language=language,
                                                 frequencies=frequencies)
        cutoff_label = "CPI cutoff" if language == "en" else "Cutoff CPI"
        mapped_cutoffs = [{"label": label, "path": inputs.bind(path, cutoff_label, f"{prefix}-cutoffs/{i}.tsv")}
                          for i, (label, path) in enumerate(cutoffs, 1)]
        steps.append({"id": f"{prefix}_cpi", "workflow": "cpi", "inputs": {
            "pairs": prenatal,
            "popfreq": popfreq_target, "cutoffs": mapped_cutoffs},
            "parameters": {"cutoff_mode": cutoff_mode, "marker_type": marker, "panel_region": "autosomes"}})
    if "cpin" in analyses:
        target = None
        if branch.postnatal_panel is not None:
            label = f"{marker} postnatal CPI panel" if language == "en" else "Pannello CPI postnatale " + marker
            target = inputs.bind(branch.postnatal_panel, label, f"{prefix}-cpin-panel.tsv",
                                 lambda path: _check_postnatal_panel(path, marker, language, frequencies))
        steps.append({"id": f"{prefix}_cpin", "workflow": "cpin", "inputs": {
            "trios": postnatal,
            "popfreq": popfreq_target, "markers": target}, "parameters": {"marker_type": marker, "panel_region": "autosomes"}})
    return steps


def _family_producers(steps) -> set[str]:
    producers = set()
    for step in steps:
        roles = FAMILY_ROLES.get(step["workflow"])
        if roles:
            field = "pairs" if step["workflow"] == "cpi" else "trios"
            for family in step["inputs"][field]:
                producers.update(family[role]["step"] for role in roles if "step" in family[role])
    return producers


def _validate_caller_panels(steps, branches, panels, bam_ids, legacy_fetal_bam, fetal_panels, caller_frequencies):
    # Keep the combined DNP/Y contract for archived maternal plans.
    autosomal_callers = set() if legacy_fetal_bam else _family_producers(steps)
    for marker, branch in branches.items():
        source = branch.panel
        if panels[marker] is None:
            continue
        required = [step for step in steps if step["id"] in autosomal_callers
                    and step["workflow"] == marker.lower() + "-call"]
        if required or (fetal_panels and fetal_panels["autosomes"] == marker):
            records = read_regional_panel(Path(source).expanduser(), marker, "autosomes")
            for step in required:
                step["parameters"]["panel_region"] = "autosomes"
        elif marker == "DNP":
            records = read_dnp_list(Path(source).expanduser())
            if legacy_fetal_bam and not {"autosomes", "x"}.issubset(chromosome_region(r.chromosome) for r in records):
                raise ValidationError("Il sesso fetale richiede marcatori autosomici e X nel pannello DNP.")
        else:
            records = read_snp_list(Path(source).expanduser(), for_bed=bool(bam_ids))
            if legacy_fetal_bam and not any(chromosome_region(r.chromosome) == "y" for r in records):
                raise ValidationError("Il sesso fetale richiede marcatori Y nel pannello SNP.")
        if marker in caller_frequencies:
            caller_frequencies[marker].check_panel(Path(source), records)


def _append_maternal_steps(steps, inputs, maternal_bam, sex_tables, fetal_panels, reference_target, project_regions):
    references = inputs.references
    language = inputs.language
    if fetal_panels:
        autosomal_type = fetal_panels["autosomes"]
        region_markers = {"autosomes": autosomal_type}
        region_refs = {"autosomes": references[autosomal_type][maternal_bam]}
        for region in ("x", "y"):
            marker = fetal_panels[region]["marker"]
            label = f"{region.upper()} panel" if language == "en" else f"Pannello {region.upper()}"
            panel = inputs.bind(fetal_panels[region]["path"], label, f"fetal-sex/{region}/{marker.lower()}-panel.tsv",
                                lambda path: read_regional_panel(path, marker, region))
            step_id = f"fetal_{region}_{marker.lower()}"
            alignment = {"reference": str(reference_target), "panel": panel}
            if marker == "DNP":
                alignment["samples"] = [maternal_bam]
                parameters = {"parallel": False}
            else:
                alignment["sample"] = maternal_bam
                parameters = {"mode": "bam"}
            steps.append({"id": step_id, "workflow": f"{marker.lower()}-call", "inputs": alignment,
                          "parameters": parameters})
            region_refs[region] = {"step": step_id, "output": f"{marker.lower()}-tables", "sample": maternal_bam}
            region_markers[region] = marker
        steps.append({"id": "fetal_sex", "workflow": "fetal-sex", "inputs": region_refs,
                      "parameters": {"region_markers": region_markers}})
    elif maternal_bam is not None:
        steps.append({"id": "fetal_sex", "workflow": "fetal-sex",
                      "inputs": {"dnp": references["DNP"][maternal_bam], "y": references["SNP"][maternal_bam]},
                      "parameters": {}})
    elif sex_tables:
        steps.append(inputs.maternal_tables_step(sex_tables, project_regions))


def family_review_steps(step):
    """Expose a separate review target for each pair or trio in a CPI batch."""
    field = "pairs" if step["workflow"] == "cpi" else "trios"
    families = step["inputs"].get(field, [])
    if len(families) < 2:
        return [step]
    return [{**step, "id": f"{step['id']}_{family['id']}",
             "inputs": {**step["inputs"], field: [family]}, "parameters": dict(step["parameters"])}
            for family in families]


def _apply_reviews(steps, locus_reviews, language):
    if locus_reviews is None:
        return
    if not isinstance(locus_reviews, dict):
        raise ValidationError("Selezione dei loci non valida." if language == "it" else "Invalid locus selection.")
    # The engine filters a private copy for one step. Isolate reviewed families
    # even if they share a sample. Leave the other families in a single batch.
    scoped = []
    for step in steps:
        units = family_review_steps(step)
        if len(units) == 1 or not any(unit["id"] in locus_reviews for unit in units):
            scoped.append(step)
            continue
        untouched = [unit for unit in units if unit["id"] not in locus_reviews]
        if len(untouched) > 1:
            field = "pairs" if step["workflow"] == "cpi" else "trios"
            step["inputs"][field] = [unit["inputs"][field][0] for unit in untouched]
            scoped.append(step)
            units = [unit for unit in units if unit["id"] in locus_reviews]
        scoped.extend(units)
    steps[:] = scoped
    eligible = {step["id"] for step in steps if len(step["inputs"].get("pairs", step["inputs"].get("trios", []))) <= 1}
    if set(locus_reviews) - eligible:
        raise ValidationError("Una selezione di loci appartiene a un’analisi rimossa. Rivedi le esclusioni."
                              if language == "it" else "A locus selection belongs to a removed analysis. Review the exclusions.")
    for step in steps:
        if step["id"] in locus_reviews:
            step["parameters"]["locus_reviews"] = locus_reviews[step["id"]]


def build_analysis_plan(*, layout, caller: str, analyses: list[str],
                        samples=None, bam_indexes=None, pileups=None, dnp_tables=None, snp_tables=None,
                        dnp_analyses=None, snp_analyses=None,
                        pairs=None, trios=None, reference=None,
                        dnp_panel=None, snp_panel=None, dnp_popfreq=None, snp_popfreq=None,
                        dnp_contamination_panel=None, snp_contamination_panel=None,
                        dnp_cpi_cutoffs=None, snp_cpi_cutoffs=None,
                        dnp_cpin_panel=None, snp_cpin_panel=None, fetal_sex=None, fetal_table_selection=None,
                        fetal_panels=None, locus_reviews=None,
                        verified_reference: ReviewedReference | None = None, language="it"):
    """Prepare a plan and its read-only inputs without creating an experiment."""
    branches = {
        "DNP": _Branch("DNP", dnp_panel, dnp_popfreq, dnp_contamination_panel, dnp_cpi_cutoffs, dnp_cpin_panel),
        "SNP": _Branch("SNP", snp_panel, snp_popfreq, snp_contamination_panel, snp_cpi_cutoffs, snp_cpin_panel),
    }
    tables = {"DNP": dnp_tables, "SNP": snp_tables}
    selected = active_analysis_branches(caller, analyses, dnp_analyses, snp_analyses,
                                        table_markers=[marker for marker, rows in tables.items() if rows])
    samples, pileups = list(samples or []), list(pileups or [])
    _validate_selection(caller, analyses, selected, samples, pileups, reference, pairs, trios, fetal_sex)

    mounts = InputMounts(layout)
    project_regions = fetal_table_selection is not None
    maternal_bam, sex_tables = _maternal_inputs(mounts, caller, fetal_sex, fetal_panels, project_regions, language)
    inputs = _PlanInputs(mounts, sex_tables, language)
    bam_ids = inputs.add_samples(samples, "bam")
    bind_indexes(inputs, bam_indexes)
    if maternal_bam is not None and maternal_bam not in bam_ids:
        raise ValidationError(f"Il campione materno {maternal_bam} deve essere uno dei BAM selezionati.")
    pileup_ids = inputs.add_samples(pileups, "snp-pileup")
    steps, panels, reference_target = _caller_steps(
        inputs, branches, caller, bam_ids, pileup_ids, reference, verified_reference)
    for marker, rows in tables.items():
        if selected.get(marker) and rows:
            inputs.add_samples(rows, f"{marker.lower()}-table", branch=marker,
                               cpi=bool(set(selected[marker]) & {"cpi", "cpin"}))
    for marker, modules in selected.items():
        steps.extend(_consumer_steps(inputs, branches[marker], modules, panels[marker], pairs, trios))

    legacy_fetal_bam = maternal_bam is not None and fetal_panels is None
    _validate_caller_panels(steps, branches, panels, bam_ids, legacy_fetal_bam, fetal_panels, inputs.caller_frequencies)
    _append_maternal_steps(steps, inputs, maternal_bam, sex_tables, fetal_panels, reference_target, project_regions)
    _apply_reviews(steps, locus_reviews, language)
    plan = {"schema_version": 1, "samples": inputs.samples, "steps": steps,
            "presentation": sample_presentation(inputs.mapping)}
    return plan, mounts, list(dict.fromkeys(inputs.files)), inputs.mapping, selected
