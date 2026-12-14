"""Reopen the verified caller phase for a new, tables-only calculation."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

from newpat.errors import ValidationError


def draft_digest(draft):
    # The receipt protects run parameters. Bind the separate GUI draft to them.
    data = json.dumps(draft, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def resume_calling_review(store, run_id, language):
    """Keep family IDs, marker branches, settings and the exact maternal producers."""
    en = language == "en"
    invalid = ("Reopen the completed calling experiment with its original files to review the loci." if en else
               "Per rivedere i loci riapri il calling completato con i suoi file originali.")
    run = store.get_run(run_id)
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

    steps = params["plan"]["steps"]
    completed = {s["id"] for s in run["steps"] if s["status"] == "succeeded"}
    if not steps or completed != {s["id"] for s in steps}:
        raise ValidationError(invalid)
    labels = {s["sample_id"]: s.get("biological_id", s["sample_id"]) for s in params["sample_mapping"]}
    outputs = {}
    for entry, path in store.caller_count_tables(run_id, completed, labels):
        key = (entry["step_id"], entry["sample_id"])
        if key in outputs:
            raise ValidationError(invalid)
        outputs[key] = (entry["marker"], str(path))

    # Mixed runs can also use tables supplied before calling. They retain their
    # original IDs and any separate X/Y assignment. Never rerun BAMs or pileups.
    samples = [s for s in draft.get("samples", []) if s["kind"].endswith("-table")]
    if samples:
        inputs = {Path(item["path"]): item for item in store.metadata(run_id).get("inputs", [])}
        for sample in samples:
            path = Path(sample["path"]).resolve()
            evidence = inputs.get(path)
            if evidence:
                store.require_count_table(path)
                store.verify_count_table(path, evidence.get("sha256"), evidence.get("size_bytes"))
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
    draft.update(name=draft["name"][:120 - len(suffix)].rstrip() + suffix,
                 caller="tables", samples=samples, calling_run=run_id)
    return draft
