"""Reopen the verified caller phase for a new, tables-only calculation."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

from newpat.desktop.marker_panels import historical_calling_build
from newpat.errors import ValidationError


def draft_digest(draft):
    # The receipt protects run parameters. Bind the separate GUI draft to them.
    data = json.dumps(draft, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def legacy_count_snapshot(store, draft):
    """Pin older tables from draft opening, without claiming their original provenance."""
    paths = {row["path"] for row in draft["samples"]}
    fetal = draft.get("fetal_sex") or {}
    paths.update(fetal[key] for key in ("autosomes", "x", "dnp", "y") if fetal.get(key))
    digests = {}
    for raw in sorted(paths):
        path = Path(raw).expanduser()
        store.require_count_table(path)
        with path.open("rb") as stream:
            digests[raw] = hashlib.file_digest(stream, "sha256").hexdigest()
    return draft_digest(digests)


def verify_imported_counts(store, metadata, samples, fetal, language):
    """Keep only imported tables actually bound by the archived analysis plan.

    Compare against the recorded, already resolved paths. Re-resolving those
    paths now would silently follow a new link at the old location.
    """
    params = metadata["parameters"]
    # Standalone fetal runs have a role mapping but no multi-module plan.
    standalone = metadata.get("workflow") == "fetal-sex"
    kinds = {} if standalone else {s["id"]: s["kind"] for s in params["plan"]["samples"]
                                   if s["kind"] in {"dnp-table", "snp-table"}}
    sources = {}
    roles = {}
    for row in params.get("sample_mapping", []):
        sid = row["sample_id"]
        if not standalone and sid not in kinds:
            continue
        path = Path(row["original_path"])
        identifier = row.get("biological_id", sid)
        if not standalone:
            sources.setdefault((identifier, kinds[sid]), set()).add(path)
        if role := row.get("fetal_sex_role"):
            roles[identifier, role] = path
    inputs = {Path(item["path"]): item for item in metadata.get("inputs", [])}
    checked = set()

    def verify(raw, expected):
        source = Path(raw.strip()).expanduser()
        store.require_count_table(source)
        path = source.resolve()
        evidence = inputs.get(path, {})
        if path not in expected or not evidence.get("sha256"):
            raise ValidationError(
                f"Cannot verify the original count table {source.name}. Import the tables in a new experiment."
                if language == "en" else
                f"Impossibile verificare la tabella di conteggi originale {source.name}. "
                "Importa le tabelle in un nuovo esperimento.")
        if path not in checked:
            store.verify_count_table(path, evidence["sha256"], evidence.get("size_bytes"))
            checked.add(path)

    selected = []
    for sample in samples:
        if not isinstance(sample, dict) or sample.get("kind") not in ("dnp-table", "snp-table"):
            continue
        expected = sources.get((sample["id"].strip(), sample["kind"]))
        if expected:
            verify(sample["path"], expected)
            selected.append(sample)
    if fetal and fetal.get("source") != "bam":
        # A maternal table can be used solely by one region, without a
        # separate sample row, or shared with a family calculation.
        for role in ("autosomes", "x", "dnp", "y"):
            if fetal.get(role):
                verify(fetal[role], {roles.get((fetal["id"], role))})
    return selected


def resume_calling_review(store, run_id, language):
    """Keep family IDs, marker branches, settings and the exact maternal producers."""
    with store.reuse_snapshot(run_id) as (run, context):
        return _review_draft(store, run, context, language)


def _review_draft(store, run, context, language):
    run_id, metadata = run["id"], context["metadata"]
    en = language == "en"
    invalid = ("Reopen the completed calling experiment with its original files to review the loci." if en else
               "Per rivedere i loci riapri il calling completato con i suoi file originali.")
    params = run.get("recorded_parameters") or {}
    pending = params.get("calling_review")
    draft = deepcopy(run.get("draft"))
    if (run.get("status") != "succeeded" or not run.get("integrity_required")
            or not isinstance(draft, dict) or not isinstance(pending, dict)
            or pending.get("draft_sha256") != draft_digest(draft)):
        raise ValidationError(invalid)
    for warning in run.get("warnings", []):
        if warning.get("code") == "archive.integrity":
            raise ValidationError(warning["message"])

    # Read the original X/Y panel selections before replacing maternal BAMs.
    build = historical_calling_build(draft, language, params)
    draft.pop("detected_panel_assembly", None)
    if build:
        draft["custom_panel_assembly"] = build

    steps = params["plan"]["steps"]
    completed = {s["id"] for s in run["steps"] if s["status"] == "succeeded"}
    if not steps or completed != {s["id"] for s in steps}:
        raise ValidationError(invalid)
    labels = {s["sample_id"]: s.get("biological_id", s["sample_id"]) for s in params["sample_mapping"]}
    outputs = {}
    for entry, path in store.caller_count_tables(run_id, completed, labels, context=context):
        key = (entry["step_id"], entry["sample_id"])
        if key in outputs or not entry.get("recorded_sha256"):
            raise ValidationError(invalid)
        outputs[key] = (entry["marker"], str(path))

    # Mixed runs can also use tables supplied before calling. They retain their
    # original IDs and any separate X/Y assignment. Never rerun BAMs or pileups.
    samples = verify_imported_counts(store, metadata, draft.get("samples", []),
                                     draft.get("fetal_sex"), language)
    roles = pending.get("maternal_tables", {})
    by_output = {(ref["step"], ref["sample"]): role for role, ref in roles.items()}
    for step in steps:
        fields = step["inputs"]
        ids = fields["samples"] if step["workflow"] == "dnp-call" else [fields["sample"]]
        for sid in ids:
            key = (step["id"], sid)
            marker, path = outputs.get(key, (None, None))
            if not path or step["workflow"] != marker.lower() + "-call":
                raise ValidationError(invalid)
            role = by_output.get(key)
            # With regional panels the X/Y tables must never enter a CPI or
            # contamination calculation. The legacy two-table mode shares Y.
            regional = role in ("x", "y") and "autosomes" in roles
            row = {"id": labels[sid], "kind": marker.lower() + "-table", "path": path}
            if regional or not draft.get("branches", {}).get(marker):
                if not role:
                    continue
                row["fetal_only"] = True
            samples.append(row)
    if roles:
        if not by_output.keys() <= outputs.keys():
            raise ValidationError(invalid)
        fetal = {"id": draft["fetal_sex"]["id"], "source": "sample-tables"}
        if "autosomes" in roles:
            fetal["regional"] = True
        for key, role in by_output.items():
            fetal[role] = outputs[key][1]
        draft["fetal_sex"] = fetal

    for marker, resources in draft.get("resources", {}).items():
        if "contamination" in draft.get("branches", {}).get(marker, []) and not resources.get("contamination_panel"):
            resources["contamination_panel"] = resources.get("panel")
        resources.pop("panel", None)
    for field in ("reference", "reference_id", "reference_genome", "review_after_calling"):
        draft.pop(field, None)
    suffix = " · after review" if en else " · dopo la revisione"
    # The archive ID alone can be reused. Pin the UUID and directory from
    # the checked snapshot, including when a restored copy has the same UUID.
    store.verify_selection(run_id, run["run_token"])
    draft.update(name=draft["name"][:120 - len(suffix)].rstrip() + suffix,
                 caller="tables", samples=samples, calling_run=run_id, calling_run_token=run["run_token"])
    return draft
