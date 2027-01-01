"""Restrict a linked draft to recorded counts, including the maternal roles."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import test_calling_review
from test_fetal_sex_gui import maternal_draft, registered_draft
from test_gui_results import artifact, make_run, validation, write_json

from newpat.desktop import results
from newpat.errors import DesktopMessageError, ValidationError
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


def test_review_checkpoint_identifies_regional_callers_in_results_and_reports(case):
    from newpat.desktop.analysis_report import build_report, report_cases

    run = maternal_calling(case, "SNP")
    store = case.service()._results()
    references = []
    for language, regions in (("en", ("Autosomes", "Chromosome X", "Chromosome Y")),
                              ("it", ("Autosomi", "Cromosoma X", "Cromosoma Y"))):
        store.language = language
        group, = store.overview(run.name)["modules"]
        entries = {e["region"]: e for e in group["entries"] if e["sample_id"] == "Plasma"}
        assert set(entries) == {"autosomes", "x", "y"}
        cases = {c["file_id"]: c for c in report_cases(store, run.name)}
        refs = set()
        for role, name in zip(("autosomes", "x", "y"), regions, strict=True):
            entry = entries[role]
            choice = cases[entry["file_id"]]
            ref = choice["id"][:12]
            refs.add(ref)
            report = build_report(store, run.name, choice["id"], detailed=True)
            assert all(token in report["subject"] for token in ("Plasma", name))
            assert report["archive_entry"] == entry["label"]
            assert all(token in entry["label"] and token in choice["label"] for token in ("Plasma", name, ref))
        assert len(refs) == 3
        references.append(refs)
    assert references[0] == references[1]


def reseal(case, run):
    # Simulate another version's recorded inventory, not a damaged receipt.
    metadata = json.loads((run / "run.json").read_bytes())
    metadata["run_id"] = "previous-version"
    write_json(run / "run.json", metadata)
    record_receipt(receipt_database(case.layout.data_dir), run, metadata)


@pytest.mark.parametrize("review", [False, True])
def test_each_reuse_action_checks_one_inventory_without_building_the_result_view(case, review):
    source = case.draft("both", ["cpin"], ["cpin"])
    run = case.stage(source)
    service = case.service()
    store = service._results()
    with (patch.object(store, "_run_details", side_effect=AssertionError("Unneeded result view")),
          patch.object(results, "read_workflow_state", wraps=results.read_workflow_state) as read,
          patch.object(results, "check_receipt", wraps=results.check_receipt) as check,
          patch.object(service.jobs, "start") as launch):
        draft = (service.review_calling(run.name) if review else
                 service.run_prepare(run.name, "cpin", from_calling_tables=True))
        assert read.call_count == check.call_count == 1
        assert draft["families"] == source["families"]
        assert len(draft["samples"]) == 8
        preview = service.plan_preview(draft)
        assert read.call_count == check.call_count == 2
        assert [s["workflow"] for s in preview["steps"]] == ["cpin", "cpin"]
        service.analysis_start(preview["preview_id"])
        assert read.call_count == check.call_count == 3
        assert launch.call_args.args[0].draft["samples"] == draft["samples"]


@pytest.mark.parametrize("relative", ["run.json", "gui.json", "output/workflow/workflow-state.json"])
def test_replacing_parent_during_table_selection_prevents_submission(case, relative):
    run = case.stage(case.draft("dnp", ["cpin"]))
    service = case.service()
    draft = service.run_prepare(run.name, "cpin", from_calling_tables=True)
    preview = service.plan_preview(draft)
    store = service._results()
    verify = store.verify_count_table
    target = run / relative
    replacement = run / "replacement.json"
    replacement.write_bytes(target.read_bytes() + b"\n")

    def restore(*args):
        verify(*args)
        if replacement.exists():
            replacement.replace(target)

    with (patch.object(store, "verify_count_table", side_effect=restore),
          patch.object(service.jobs, "start") as launch):
        with pytest.raises(DesktopMessageError) as changed:
            service.analysis_start(preview["preview_id"])
        assert changed.value.code == "archive_changed"
        launch.assert_not_called()


def test_legacy_family_fallback_keeps_roles_without_resolving_display_files(case):
    tables = case.tables["DNP"][1:]
    mapping = [{"sample_id": row["id"], "original_path": row["path"]} for row in tables]
    run = make_run(case.layout.runs_dir, "cpin", mapping=mapping)
    write_json(run / "gui.json", {"schema_version": 1, "draft": {"samples": tables}})
    roles = {"mother": "Mother", "father": "Father", "child": "Child"}
    trio = {"trio": "Family", "native_trio": "Family_DNPs",
            **{role: {"sample": name} for role, name in roles.items()},
            "sites": {"path": "output/archived_sites.tsv"}}
    validation(run, "cpin", {"cpin-trios": [trio, trio]})
    with patch("newpat.desktop.result_files.scoped_path", side_effect=AssertionError("Display file")):
        draft = case.service().run_prepare(run.name, "cpin", from_calling_tables=True)
    assert draft["families"]["cpin"] == [{"id": "Family", **roles}]
    assert draft["samples"] == tables


def test_reuse_still_checks_parent_outputs_that_are_not_child_inputs(case):
    run = case.stage(case.draft("dnp", ["cpin"]))
    root = run / "output/workflow"
    state = json.loads((root / "workflow-state.json").read_bytes())
    step, = state["steps"]
    relative = f"steps/{step['id']}/output/scientific-settings.json"
    settings = root / relative
    settings.write_bytes(b'{"limit":1}')
    step["artifacts"]["scientific-settings"] = artifact(root, relative)
    write_json(root / "workflow-state.json", state)
    reseal(case, run)
    service = case.service()
    draft = service.run_prepare(run.name, "cpin", from_calling_tables=True)
    preview = service.plan_preview(draft)
    settings.write_bytes(b'{"limit":2}')
    with patch.object(service.jobs, "start") as launch:
        with pytest.raises(ValidationError, match="scientific-settings"):
            service.plan_preview(draft)
        with pytest.raises(ValidationError, match="scientific-settings"):
            service.analysis_start(preview["preview_id"])
        launch.assert_not_called()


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
    assert any(w["code"] == "archive.integrity" for w in service.call("runs.get", {"run_id": run.name})["warnings"])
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


def dnp_inventory(case, standalone):
    """Two distinct sample results with the paths used by the bundled caller."""
    if standalone:
        runner = DockerComposeRunner(case.layout, dry_run=True, transport=DockerTransport(dry_run=True))
        run = Workflows(case.layout, runner).dnp_call(
            bams=[Path(s["path"]) for s in case.samples[:2]], reference=case.reference, panel=case.dnp_panel)
        metadata = json.loads((run / "run.json").read_bytes())
        tables = []
        for n, row in enumerate(metadata["parameters"]["sample_mapping"], 1):
            name = row["sample_id"]
            path = f"output/individual_outputs/full_output_{name}.txt"
            (run / path).parent.mkdir(exist_ok=True)
            (run / path).write_bytes(Path(case.tables["DNP"][n - 1]["path"]).read_bytes())
            tables.append(artifact(run, path, sample=name, native_name=name))
        validation(run, "dnp-call", {"dnp-tables": tables})
        inventory = run / "work/scientific-validation.json"
        state = json.loads(inventory.read_bytes())
        step = state
    else:
        draft = case.draft("dnp", ["contamination"])
        draft["samples"] = draft["samples"][:2]
        run = case.stage(draft)
        metadata = json.loads((run / "run.json").read_bytes())
        inventory = run / "output/workflow/workflow-state.json"
        state = json.loads(inventory.read_bytes())
        step, = state["steps"]
    metadata.update(result_receipt=1, run_id="controlled", status="succeeded")
    write_json(run / "run.json", metadata)
    return run, metadata, inventory, state, step["artifacts"]["dnp-tables"]


@pytest.mark.parametrize("standalone", [False, True])
@pytest.mark.parametrize("change", ["control", "swap", "swap-with-alias", "wrong-alias", "omitted"])
def test_dnp_identity_bound_before_receipt_and_rechecked_when_reopening(case, standalone, change):
    from newpat.desktop.analysis_report import report_cases
    from newpat.errors import RuntimeExecutionError

    # Distinct table contents keep the digest associated with each physical file.
    maternal = Path(case.tables["DNP"][0]["path"])
    maternal.write_bytes(maternal.read_bytes().replace(b"50\t50", b"49\t51"))
    run, metadata, inventory, state, tables = dnp_inventory(case, standalone)
    first, second = tables
    assert first["sha256"] != second["sha256"]
    root = run if standalone else inventory.parent
    if change == "omitted":
        (root / first["path"]).unlink()
        tables.pop(0)
    elif change == "wrong-alias":
        first["native_name"] = second["native_name"]
    elif change.startswith("swap"):
        for key in ["path", "sha256"] + (["native_name"] if change == "swap-with-alias" else []):
            first[key], second[key] = second[key], first[key]
    write_json(inventory, state)
    service = case.service()
    store = service._results()
    if change == "control":
        record_receipt(store.receipts, run, metadata)
        assert not store.get_run(run.name)["warnings"]
        assert len(report_cases(store, run.name)) == 2
        draft = service.run_prepare(run.name, "contamination", from_calling_tables=True)
        assert {s["id"]: Path(s["path"]) for s in draft["samples"]} == {
            table["sample"]: root / table["path"] for table in tables}
        return
    with pytest.raises(RuntimeExecutionError) as error:
        record_receipt(store.receipts, run, metadata)
    assert error.value.code == "unverified"
    # Simulate the same malformed inventory accepted by an earlier writer.
    target = "completed_standalone_digest" if standalone else "completed_workflow_digest"
    with patch("newpat.experiments.result_receipts." + target,
               return_value=hashlib.sha256(inventory.read_bytes()).hexdigest()):
        record_receipt(store.receipts, run, metadata)
    record = store.get_run(run.name)
    assert any(w["code"] == "archive.integrity" for w in record["warnings"])
    assert not report_cases(store, run.name)
    assert not store.overview(run.name)["modules"][0]["entries"]
    with pytest.raises(ValidationError):
        service.run_prepare(run.name, "contamination", from_calling_tables=True)
    with pytest.raises(ValidationError):
        list(store.caller_count_tables(run.name, {record["steps"][0]["id"]},
                                       {r["id"] for r in record["samples"]}))


@pytest.mark.parametrize("standalone", [False, True])
@pytest.mark.parametrize("change", ["delete-file", "replace-file", "truncate-inventory", "during-insert"])
def test_inventory_and_hashed_outputs_must_remain_stable_until_registration(case, standalone, change, monkeypatch):
    import sqlite3

    from newpat.errors import RuntimeExecutionError
    from newpat.experiments.result_receipts import check_receipt

    run, metadata, inventory, state, tables = dnp_inventory(case, standalone)
    root = run if standalone else inventory.parent
    first, second = [root / t["path"] for t in tables]
    db = receipt_database(case.layout.data_dir)
    digest = hashlib.file_digest
    connect = sqlite3.connect
    changes = []

    def during_hash(stream, *args, **kwargs):
        if Path(stream.name) == second and change != "during-insert":
            if change == "delete-file":
                first.unlink()
            elif change == "replace-file":
                replacement = first.with_suffix(".replacement")
                replacement.write_bytes(b"X" * first.stat().st_size)
                replacement.replace(first)
            else:
                inventory.write_bytes(b"{")
            changes.append(change)
        return digest(stream, *args, **kwargs)

    def during_insert(query):
        if query.startswith("INSERT INTO receipts"):
            inventory.write_bytes(b"{")
            changes.append(change)

    def observed_connect(*args, **kwargs):
        connection = connect(*args, **kwargs)
        if change == "during-insert":
            connection.set_trace_callback(during_insert)
        return connection

    monkeypatch.setattr(hashlib, "file_digest", during_hash)
    monkeypatch.setattr(sqlite3, "connect", observed_connect)
    with pytest.raises(RuntimeExecutionError) as error:
        record_receipt(db, run, metadata)
    assert changes == [change]
    assert error.value.code == "unverified"
    assert check_receipt(db, run, metadata) == (True, "receipt")
