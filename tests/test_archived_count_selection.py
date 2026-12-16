"""Restrict a linked draft to recorded counts, including the maternal roles."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import test_calling_review
from test_fetal_sex_gui import maternal_draft, registered_draft
from test_gui_results import artifact, validation, write_json

from newpat.errors import ValidationError
from newpat.experiments import tracking
from newpat.experiments.result_receipts import receipt_database, record_receipt
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.transport import DockerTransport
from newpat.experiments.workflows import Workflows


@pytest.fixture
def case():
    fixture = test_calling_review.CallingReviewTests()
    fixture.setUp()
    try:
        yield fixture
    finally:
        fixture.doCleanups()


def maternal_calling(case, marker):
    draft = case.draft(marker.lower(), **{marker.lower(): ["cpi"]})
    panel = case.dnp_panel if marker == "DNP" else case.snp_panel
    x = case.file("x.tsv", panel.read_text().replace("chr1", "chrX"))
    y = case.file("y.tsv", case.snp_panel.read_text().replace("chr1", "chrY"))
    draft["fetal_sex"] = {"id": "Plasma", "source": "bam", "panels": {
        "autosomes": marker, "x": {"marker": marker, "path": str(x)},
        "y": {"marker": "SNP", "path": str(y)}}}
    return case.stage(draft)


def reseal(case, run):
    # Simulate another version's recorded inventory, not a damaged receipt.
    metadata = json.loads((run / "run.json").read_bytes())
    metadata["run_id"] = "previous-version"
    write_json(run / "run.json", metadata)
    record_receipt(receipt_database(case.layout.data_dir), run, metadata)


@pytest.mark.parametrize("marker,role", [("DNP", "y"), ("SNP", "autosomes"), ("SNP", "x"), ("SNP", "y")])
def test_unlisted_backup_is_visible_but_never_becomes_a_verified_input(case, marker, role):
    run = maternal_calling(case, marker)
    service = case.service()
    expected = service.run_prepare(run.name, "fetal-sex", from_calling_tables=True)
    table = Path(expected["fetal_sex"][role])
    backup = table.parent / "backup" / table.name
    backup.parent.mkdir()
    original = table.read_bytes()
    backup.write_bytes(original.replace(b"50\t50", b"49\t51"))
    assert backup.read_bytes() != original
    assert any(row["relative_path"] == backup.relative_to(run).as_posix()
               for row in service.call("runs.files", {"run_id": run.name}))

    linked = service.run_prepare(run.name, "fetal-sex", from_calling_tables=True)
    assert linked == expected
    assert service.review_calling(run.name)["fetal_sex"][role] == str(table)
    preview = service.plan_preview(linked)
    with patch.object(service.jobs, "start") as launch:
        service.analysis_start(preview["preview_id"])
        assert launch.call_args.args[0].draft["fetal_sex"][role] == str(table)
        # Replacing the inventoried counts remains an error even with the backup present.
        preview = service.plan_preview(linked)
        table.write_bytes(backup.read_bytes())
        with pytest.raises(ValidationError, match="Integrità"):
            service.analysis_start(preview["preview_id"])
        launch.assert_called_once()


@pytest.mark.parametrize("change", ["duplicate", "missing-hash", "unlisted"])
def test_sealed_count_selection_requires_one_recorded_digest_per_role(case, change):
    run = maternal_calling(case, "DNP")
    workflow = run / "output/workflow"
    inventory = workflow / "workflow-state.json"
    state = json.loads(inventory.read_bytes())
    step = next(s for s in state["steps"] if s["id"] == "fetal_x_dnp")
    entries = step["artifacts"]["dnp-tables"]
    if change == "duplicate":
        original = workflow / entries[0]["path"]
        second = original.parent / "extra" / original.name
        second.parent.mkdir()
        second.write_bytes(original.read_bytes())
        entries.append(artifact(workflow, second.relative_to(workflow).as_posix(), sample="Plasma"))
    elif change == "missing-hash":
        del entries[0]["sha256"]
    else:
        step["artifacts"]["unrelated"] = step["artifacts"].pop("dnp-tables")
    write_json(inventory, state)
    # Historical engines could seal an inventory that would now be rejected at completion.
    digest = hashlib.sha256(inventory.read_bytes()).hexdigest()
    with patch("newpat.experiments.result_receipts.completed_workflow_digest", return_value=digest):
        reseal(case, run)
    service = case.service()
    assert not service.call("runs.get", {"run_id": run.name})["warnings"]
    with pytest.raises(ValidationError):
        service.run_prepare(run.name, "fetal-sex", from_calling_tables=True)
    with pytest.raises(ValidationError):
        service.review_calling(run.name)


@pytest.mark.parametrize("marker", ["DNP", "SNP"])
def test_linked_autosomal_table_can_be_shared_without_releasing_x_or_y(case, marker):
    run = maternal_calling(case, marker)
    service = case.service()
    draft = service.run_prepare(run.name, "fetal-sex", from_calling_tables=True)
    fetal = draft["fetal_sex"]
    autosomal = next(row for row in draft["samples"] if row["path"] == fetal["autosomes"])
    autosomal["fetal_only"] = False
    panel = case.dnp_panel if marker == "DNP" else case.snp_panel
    draft.update(branches={marker: ["contamination"]}, resources={marker: {"contamination_panel": str(panel)}})
    preview = service.plan_preview(draft)
    steps = {step["workflow"]: step for step in preview["steps"]}
    assert steps["contamination"]["inputs"]["samples"] == [{"sample": steps["fetal-sex"]["inputs"]["autosomes"]}]
    with patch.object(service.jobs, "start") as launch:
        service.analysis_start(preview["preview_id"])
        launch.assert_called_once()
    for role in ("x", "y"):
        changed = deepcopy(draft)
        next(row for row in changed["samples"] if row["path"] == fetal[role])["fetal_only"] = False
        with pytest.raises(ValidationError):
            service.plan_preview(changed)
    # Leaving the fetal module must not free a sex-chromosome table for another branch.
    without_sex = {k: v for k, v in draft.items() if k != "fetal_sex"}
    without_sex["samples"] = [autosomal]
    assert [s["workflow"] for s in service.plan_preview(without_sex)["steps"]] == ["contamination"]
    without_sex["samples"] = [{**autosomal, "path": fetal["x"]}]
    with pytest.raises(ValidationError):
        service.plan_preview(without_sex)


def test_removing_maternal_assignment_does_not_release_imported_regional_tables(case):
    draft = case.draft("dnp", ["cpi"])
    imported = registered_draft(case.root, False)
    # Older drafts can omit fetal_only. The regional assignment itself reserves X/Y.
    draft["samples"] += [{**row, "id": "Other"} for row in imported["samples"]]
    draft["fetal_sex"] = {**imported["fetal_sex"], "id": "Other", "regional": True}
    run = case.stage(draft)
    service = case.service()
    linked = service.run_prepare(run.name, "fetal-sex")
    assert service.plan_preview(linked)["steps"][0]["workflow"] == "fetal-sex"
    fetal = linked.pop("fetal_sex")
    for role, marker, panel in (("x", "DNP", case.dnp_panel), ("y", "SNP", case.snp_panel)):
        changed = dict(linked, branches={marker: ["contamination"]},
                       resources={marker: {"contamination_panel": str(panel)}},
                       samples=[row for row in linked["samples"] if row["path"] == fetal[role]])
        with pytest.raises(ValidationError, match="Riapri"):
            service.plan_preview(changed)


@pytest.mark.parametrize("combined", [False, True])
def test_standalone_linked_fetal_inputs_checked_against_receipt(case, combined):
    roles = maternal_draft(case.root / "combined.txt" if combined else None)["fetal_sex"]
    inputs = {role: case.file(role + ".tsv", Path(path).read_text())
              for role, path in roles.items() if role != "id"}
    runner = DockerComposeRunner(case.layout, dry_run=True, transport=DockerTransport(dry_run=True))
    with patch.object(tracking, "HASH_LIMIT_BYTES", 1):
        run = Workflows(case.layout, runner).fetal_sex(**inputs)
    summary = "output/Fetal_sex_summary.txt"
    (run / summary).write_text("Sample\tFetal_sex\nPlasma\tF\n")
    validation(run, "fetal-sex", {"summary": artifact(run, summary)})
    metadata = json.loads((run / "run.json").read_bytes())
    metadata.update(status="succeeded", result_receipt=1)
    write_json(run / "run.json", metadata)
    record_receipt(receipt_database(case.layout.data_dir), run, metadata)
    service = case.service()
    linked = service.run_prepare(run.name, "fetal-sex")
    assert linked["calling_source"]["run_id"] == run.name
    assert "calling_source" not in service.run_reuse(run.name)
    # The standalone result is not bound to a separate, editable GUI draft.
    write_json(run / "gui.json", {"schema_version": 1, "draft": maternal_draft()})
    assert service.run_prepare(run.name, "fetal-sex") == linked
    with patch.object(service.jobs, "start") as launch:
        evidence = {Path(item["path"]): item["sha256"] for item in metadata["inputs"]}
        for path in inputs.values():
            original = path.read_bytes()
            assert evidence[path] == hashlib.sha256(original).hexdigest()
            preview = service.plan_preview(linked)
            path.write_bytes(original + b"\n")
            with pytest.raises(ValueError, match=path.name):
                service.run_prepare(run.name, "fetal-sex")
            with pytest.raises(ValueError, match=path.name):
                service.plan_preview(linked)
            with pytest.raises(ValueError, match=path.name):
                service.analysis_start(preview["preview_id"])
            path.write_bytes(original)
        launch.assert_not_called()
        service.analysis_start(service.plan_preview(linked)["preview_id"])
        launch.assert_called_once()

    evidence = next(item for item in metadata["inputs"] if Path(item["path"]) == inputs["y"])
    evidence["sha256"] = None
    write_json(run / "run.json", metadata)
    reseal(case, run)
    with pytest.raises(ValidationError, match=inputs["y"].name):
        service.run_prepare(run.name, "fetal-sex")
    (run / "gui.json").unlink()
    assert "calling_source" not in service.run_reuse(run.name)
