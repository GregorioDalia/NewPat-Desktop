"""Build typed caller/consumer plans from explicit sample and family identities."""
from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
import re

from newpat.errors import ValidationError
from newpat.experiments.mounts import INPUT_ROOT, InputMounts
from newpat.validation.files import FileIdentities, require_file, require_snp_pileup
from newpat_scientific.files import alignment_suffix, require_count_input, require_population_frequencies
from newpat_scientific.panels import read_dnp_list, read_position_panel, read_regional_panel, read_snp_positions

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


def validate_families(entries, roles: tuple[str, ...], branch_samples: Collection[str], marker: str) -> None:
    """Check explicit IDs and consistent role assignments within one analysis."""
    ids = set()
    assignments = {}
    for entry in entries:
        if not isinstance(entry, (tuple, list)) or len(entry) != len(roles) + 1:
            raise ValidationError("Ruoli familiari incompleti.")
        identifier, *members = entry
        if not isinstance(identifier, str) or not _ID.fullmatch(identifier) or identifier.casefold() in ids:
            raise ValidationError("ID famiglia non valido o duplicato: " + str(identifier))
        ids.add(identifier.casefold())
        for member in members:
            if not isinstance(member, str) or member not in branch_samples:
                raise ValidationError(f"{identifier}: campione {member} non disponibile nel ramo {marker}.")
        if len(set(members)) != len(members):
            raise ValidationError(f"{identifier}: i ruoli della stessa famiglia richiedono campioni distinti.")
        for role, member in zip(roles, members):
            if member in assignments and assignments[member] != role:
                raise ValidationError(f"{member}: ruoli biologici incompatibili fra famiglie della stessa analisi.")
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


def build_analysis_plan(*, layout, caller: str, analyses: list[str],
                        samples=None, pileups=None, dnp_tables=None, snp_tables=None,
                        dnp_analyses=None, snp_analyses=None,
                        pairs=None, trios=None, reference=None,
                        dnp_panel=None, snp_panel=None, dnp_popfreq=None, snp_popfreq=None,
                        dnp_contamination_panel=None, snp_contamination_panel=None,
                        dnp_cpi_cutoffs=None, snp_cpi_cutoffs=None,
                        dnp_cpin_panel=None, snp_cpin_panel=None, fetal_sex=None, fetal_table_selection=None,
                        fetal_panels=None, locus_reviews=None,
                        language="it"):
    from newpat.experiments.workflows import _bind_bam, _bind_reference, _select_cpi_cutoffs
    from newpat_scientific.fetal_sex import chromosome_region

    table_markers = [marker for marker, tables in (("DNP", dnp_tables), ("SNP", snp_tables)) if tables]
    branch_analyses = active_analysis_branches(caller, analyses, dnp_analyses, snp_analyses,
                                               table_markers=table_markers)
    samples, pileups = list(samples or []), list(pileups or [])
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
    if caller == "tables" and not branch_analyses and (fetal_sex is None or analyses):
        raise ValidationError("Per tabelle esistenti selezionare almeno un ramo con tabelle e una analisi.")
    planned_analyses = set().union(*branch_analyses.values())
    if pairs and "cpi" not in planned_analyses:
        raise ValidationError("Le coppie richiedono l'analisi CPI prenatale.")
    if trios and "cpin" not in planned_analyses:
        raise ValidationError("I trii richiedono l'analisi CPI postnatale.")
    if "cpi" in planned_analyses and not pairs:
        raise ValidationError("CPI richiede coppie esplicite: ID, campione cfDNA materno, padre.")
    if "cpin" in planned_analyses and not trios:
        raise ValidationError("CPI postnatale richiede trii espliciti: ID, madre, padre, figlio.")

    mounts = InputMounts(layout)
    sex_tables = []
    maternal_bam = None
    project_regions = False
    if fetal_panels is not None:
        if (not isinstance(fetal_panels, dict) or set(fetal_panels) != {"autosomes", "x", "y"}
                or fetal_panels["autosomes"] not in _CALLERS[caller]
                or not isinstance(fetal_sex, (tuple, list)) or len(fetal_sex) != 1):
            raise ValidationError("Per i tre pannelli regionali scegliere il BAM materno e il ramo autosomico SNP o DNP attivo.")
        for role in ("x", "y"):
            choice = fetal_panels[role]
            if (not isinstance(choice, dict) or set(choice) != {"marker", "path"}
                    or choice["marker"] not in ("DNP", "SNP") or not choice["path"]):
                raise ValidationError(f"Selezionare tipo e file del pannello del cromosoma {role.upper()}.")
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
            project_regions = fetal_table_selection is not None
            sex_tables = bind_fetal_sex_tables(mounts, sample_id=fetal_sex[0], project_regions=project_regions, language=language,
                                              **dict(zip(roles, fetal_sex[1:], strict=True)))
    input_files, mapping, plan_samples, steps = [], [], [], []
    references = {"DNP": {}, "SNP": {}}
    known_ids = set()
    file_ids = FileIdentities()
    sex_by_file = {file_ids.key(Path(item["original_path"])): item for item in sex_tables}

    def bind(source, label, relative, validator=None):
        path = require_file(Path(source), label, language=language)
        if validator:
            validator(path)
        input_files.append(path)
        return str(mounts.bind_file(path, target=INPUT_ROOT / relative))

    def identified(entries, kind, branch=None):
        collected = []
        branch_ids = {key.casefold() for key in references.get(branch, {})}
        seen_files = {}
        for entry in entries:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                raise ValidationError("Ogni campione richiede ID e percorso.")
            identifier, source = entry
            if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
                raise ValidationError("ID campione: 1-48 lettere ASCII, numeri, '-' o '_', iniziando con una lettera.")
            if identifier.casefold() in branch_ids:
                raise ValidationError(f"ID campione duplicato nella stessa analisi: {identifier}")
            branch_ids.add(identifier.casefold())
            # External tables have separate plan identities; biological IDs are
            # shared between SNP and DNP branches only by explicit declaration.
            plan_id = f"{branch.lower()}_{identifier}" if branch else identifier
            if plan_id.casefold() in known_ids:
                raise ValidationError(f"ID campione ambiguo: {identifier}")
            known_ids.add(plan_id.casefold())
            label = "Sample " if language == "en" else "Campione "
            path = require_file(Path(source), label + identifier, language=language)
            file_id = file_ids.key(path)
            shared = sex_by_file.get(file_id)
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
            if kind == "bam":
                target = INPUT_ROOT / "bams" / f"sample_{len(collected) + 1:04d}{alignment_suffix(path)}"
                input_files.extend(_bind_bam(mounts, path, target))
            elif kind == "snp-pileup":
                require_snp_pileup(path)
                target = INPUT_ROOT / "pileups" / f"{plan_id}.txt"
                mounts.bind_file(path, target=target)
                input_files.append(path)
            else:
                require_count_input(path, branch, cpi=bool(set(branch_analyses[branch]) & {"cpi", "cpin"}),
                                    language=language)
                if shared:
                    target = shared["container_path"]
                else:
                    target = INPUT_ROOT / "tables" / f"{plan_id}.txt"
                    mounts.bind_file(path, target=target)
                input_files.append(path)
                references[branch][identifier] = {"sample": plan_id}
            plan_samples.append({"id": plan_id, "kind": kind, "path": str(target)})
            if shared:
                shared.update(sample_id=plan_id, shared_fetal_sex_table=True)
            else:
                mapping.append({"sample_id": plan_id, "biological_id": identifier,
                                "original_path": str(path), "container_path": str(target)})
            collected.append(identifier)
        return collected

    bam_ids = identified(samples, "bam")
    if maternal_bam is not None and maternal_bam not in bam_ids:
        raise ValidationError(f"Il campione materno {maternal_bam} deve essere uno dei BAM selezionati.")
    pileup_ids = identified(pileups, "snp-pileup")
    reference_target = None
    if samples:
        reference_target, reference_inputs = _bind_reference(mounts, Path(reference))
        input_files.extend(reference_inputs)
    panels = {"DNP": None, "SNP": None}
    if caller in {"dnp", "both"}:
        if dnp_panel is None:
            raise ValidationError("DNPcall richiede --dnp-panel.")
        panels["DNP"] = bind(dnp_panel, "DNP panel" if language == "en" else "Pannello DNP", "dnp-panel.txt")
        steps.append({"id": "dnp", "workflow": "dnp-call", "inputs": {
            "samples": bam_ids, "reference": str(reference_target), "panel": panels["DNP"]},
            "parameters": {"parallel": False}})
        references["DNP"].update({sid: {"step": "dnp", "output": "dnp-tables", "sample": sid}
                                   for sid in bam_ids})
    if caller in {"snp", "both"}:
        if snp_panel is None:
            raise ValidationError("SNPcall richiede --snp-panel.")
        panels["SNP"] = bind(snp_panel, "SNP panel" if language == "en" else "Pannello SNP", "snp-panel.tsv")
        for number, sid in enumerate([*bam_ids, *pileup_ids], 1):
            step_id = f"snp_{number:04d}"
            is_bam = sid in bam_ids
            steps.append({"id": step_id, "workflow": "snp-call", "inputs": {
                "sample": sid, "reference": str(reference_target) if is_bam else None,
                "panel": panels["SNP"]}, "parameters": {"mode": "bam" if is_bam else "pileup"}})
            references["SNP"][sid] = {"step": step_id, "output": "snp-tables", "sample": sid}
    for marker, tables in (("DNP", dnp_tables), ("SNP", snp_tables)):
        if branch_analyses.get(marker) and tables:
            identified(tables, f"{marker.lower()}-table", marker)

    def family(entries, roles, marker):
        refs = references[marker]
        validate_families(entries, roles, refs, marker)
        return [{"id": identifier, **{role: refs[member] for role, member in zip(roles, members)}}
                for identifier, *members in entries]

    legacy_fetal_bam = maternal_bam is not None and fetal_panels is None
    autosomal_callers = set()
    for marker, selected_analyses in branch_analyses.items():
        refs = references[marker]
        prefix = marker.lower()
        freq = dnp_popfreq if marker == "DNP" else snp_popfreq
        popfreq_target = None
        prenatal = family(pairs, FAMILY_ROLES["cpi"], marker) if "cpi" in selected_analyses else []
        postnatal = family(trios, FAMILY_ROLES["cpin"], marker) if "cpin" in selected_analyses else []
        if set(selected_analyses) & {"cpi", "cpin"}:
            if not legacy_fetal_bam:
                for family_refs in [*prenatal, *postnatal]:
                    for role in ("mother", "father", "child"):
                        ref = family_refs.get(role, {})
                        if "step" in ref:
                            autosomal_callers.add(ref["step"])
            if freq is None:
                raise ValidationError(f"CPI prenatale o postnatale richiede --{prefix}-popfreq per il ramo {marker}.")
            label = f"{marker} frequencies" if language == "en" else "Frequenze " + marker
            popfreq_target = bind(freq, label, f"{prefix}-population.tsv",
                                  lambda path: require_population_frequencies(path, marker, language=language))
        if "contamination" in selected_analyses:
            selected_panel = dnp_contamination_panel if marker == "DNP" else snp_contamination_panel
            target = panels[marker]
            if selected_panel is not None:
                label = f"{marker} Contamination panel" if language == "en" else "Pannello Contamination " + marker
                target = bind(selected_panel, label,
                              f"{prefix}-contamination-panel.tsv", lambda path: read_position_panel(path, marker))
            if target is None:
                raise ValidationError(f"Le tabelle importate richiedono --{prefix}-contamination-panel.")
            eligible = {pair["father"]["sample"] for pair in prenatal}
            eligible.update(trio[role]["sample"] for trio in postnatal for role in FAMILY_ROLES["cpin"])
            selected = [ref for ref in refs.values() if not eligible or ref["sample"] in eligible]
            steps.append({"id": f"{prefix}_contamination", "workflow": "contamination",
                          "inputs": {"samples": selected, "panel": target},
                          "parameters": {"marker_type": marker}})
        if "cpi" in selected_analyses:
            cutoff_spec = dnp_cpi_cutoffs if marker == "DNP" else snp_cpi_cutoffs
            cutoff_mode, cutoffs = _select_cpi_cutoffs(panel=None, cutoffs=cutoff_spec,
                                                       cutoff_map=None, marker_type=marker)
            cutoff_label = "CPI cutoff" if language == "en" else "Cutoff CPI"
            mapped_cutoffs = [{"label": label, "path": bind(path, cutoff_label, f"{prefix}-cutoffs/{i}.tsv")}
                              for i, (label, path) in enumerate(cutoffs, 1)]
            steps.append({"id": f"{prefix}_cpi", "workflow": "cpi", "inputs": {
                "pairs": prenatal,
                "popfreq": popfreq_target, "cutoffs": mapped_cutoffs},
                "parameters": {"cutoff_mode": cutoff_mode, "marker_type": marker, "panel_region": "autosomes"}})
        if "cpin" in selected_analyses:
            marker_panel = dnp_cpin_panel if marker == "DNP" else snp_cpin_panel
            def check_cpin_panel(path):
                records = read_position_panel(path, marker, region="autosomes")
                if any(not record.reference or not record.alternative for record in records):
                    raise ValidationError("The postnatal CPI panel also requires REF and ALT alleles."
                                          if language == "en" else
                                          "Il pannello CPI postnatale richiede anche gli alleli REF e ALT.")
            label = f"{marker} postnatal CPI panel" if language == "en" else "Pannello CPI postnatale " + marker
            target = (bind(marker_panel, label, f"{prefix}-cpin-panel.tsv",
                           check_cpin_panel) if marker_panel is not None else None)
            steps.append({"id": f"{prefix}_cpin", "workflow": "cpin", "inputs": {
                "trios": postnatal,
                "popfreq": popfreq_target, "markers": target}, "parameters": {"marker_type": marker, "panel_region": "autosomes"}})
    # Only callers actually supplying a CPI family must use autosomal panels.
    # An archived combined maternal DNP/Y plan retains its historical input contract.
    for marker, source in (("DNP", dnp_panel), ("SNP", snp_panel)):
        if panels[marker] is None:
            continue
        required = [step for step in steps if step["id"] in autosomal_callers
                    and step["workflow"] == marker.lower() + "-call"]
        if required or (fetal_panels and fetal_panels["autosomes"] == marker):
            read_regional_panel(Path(source).expanduser(), marker, "autosomes")
            for step in required:
                step["parameters"]["panel_region"] = "autosomes"
        elif marker == "DNP":
            records = read_dnp_list(Path(source).expanduser())
            if legacy_fetal_bam and not {"autosomes", "x"}.issubset(chromosome_region(r.chromosome) for r in records):
                raise ValidationError("Il sesso fetale richiede marcatori autosomici e X nel pannello DNP.")
        else:
            positions = read_snp_positions(Path(source).expanduser(), for_bed=bool(bam_ids))
            if legacy_fetal_bam and not any(chromosome_region(chromosome) == "y" for chromosome, _ in positions):
                raise ValidationError("Il sesso fetale richiede marcatori Y nel pannello SNP.")
    if fetal_panels:
        autosomal_type = fetal_panels["autosomes"]
        region_markers = {"autosomes": autosomal_type}
        region_refs = {"autosomes": references[autosomal_type][maternal_bam]}
        for region in ("x", "y"):
            marker = fetal_panels[region]["marker"]
            label = f"{region.upper()} panel" if language == "en" else f"Pannello {region.upper()}"
            panel = bind(fetal_panels[region]["path"], label, f"fetal-sex/{region}/{marker.lower()}-panel.tsv",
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
        roles = {}
        for item in sex_tables:
            sid, role = item["sample_id"], item["fetal_sex_role"]
            roles[role] = sid
            if item.get("shared_fetal_sex_table"):
                continue
            if sid.casefold() in known_ids:
                raise ValidationError(f"ID campione ambiguo: {sid}")
            plan_samples.append({"id": sid, "kind": item.get("marker_type", "SNP" if role == "y" else "DNP").lower() + "-table",
                                 "path": item["container_path"]})
            input_files.append(Path(item["original_path"]))
        mapping.extend(sex_tables)
        parameters = {"project_regions": True} if project_regions else {}
        table_types = {item["fetal_sex_role"]: item["marker_type"] for item in sex_tables if "marker_type" in item}
        if table_types and table_types != {"autosomes": "DNP", "x": "DNP", "y": "SNP"}:
            parameters["region_markers"] = table_types
        steps.append({"id": "fetal_sex", "workflow": "fetal-sex", "inputs": roles, "parameters": parameters})
    if locus_reviews is not None:
        if not isinstance(locus_reviews, dict) or set(locus_reviews) - {step["id"] for step in steps}:
            raise ValidationError("Una selezione di loci appartiene a un’analisi rimossa. Rivedi le esclusioni."
                                  if language == "it" else "A locus selection belongs to a removed analysis. Review the exclusions.")
        for step in steps:
            if step["id"] in locus_reviews:
                step["parameters"]["locus_reviews"] = locus_reviews[step["id"]]
    presentation = {"samples": {item["sample_id"]: Path(item["original_path"]).name for item in mapping}, "pairs": {}}
    return ({"schema_version": 1, "samples": plan_samples, "steps": steps,
             "presentation": presentation}, mounts, list(dict.fromkeys(input_files)), mapping, branch_analyses)
