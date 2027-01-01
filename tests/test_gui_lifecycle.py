"""Crash recovery is observational; list removal never deletes scientific files."""
from contextlib import contextmanager, nullcontext
import os
import json
from pathlib import Path
from types import SimpleNamespace
import threading
import time
from unittest.mock import Mock

import pytest

from newpat.errors import DesktopMessageError, ValidationError
from newpat.desktop.app import DesktopApplication
from newpat.desktop.lifecycle import RunObserver
from newpat.desktop.results import ResultsStore
from newpat.desktop.service import GuiService
from newpat.paths import ProjectLayout
from newpat.preferences import PreferencesStore
from newpat.resources import _resource_lock


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.fixture
def recorded(tmp_path):
    root = tmp_path / "runs"
    run = root / "example"
    metadata = {"schema_version": 1, "workflow": "dnp-call", "status": "running",
                "commands": [], "parameters": {}, "source": {}, "run_name": "testgrafico1"}
    write(run / "run.json", metadata)
    os.utime(run / "run.json", (time.time() - 10,) * 2)
    (run / "output").mkdir()
    (run / "output" / "result.tsv").write_text("original\n")
    project = tmp_path / "project"
    project.mkdir()
    layout = ProjectLayout(project, tmp_path, tmp_path / "data", root, project / "compose.yaml")
    return run, metadata, layout


def observer(recorded, report=None, jobs=None, **kwargs):
    _, _, layout = recorded
    jobs = jobs or SimpleNamespace(active=lambda: {"active": False, "jobs": []})
    return RunObserver(lambda: layout, jobs, runner_factory=lambda _: object(),
                       reconcile=Mock(return_value=report or {"backend_matches": True, "containers": []}),
                       guard=kwargs.pop("guard", nullcontext), **kwargs)


def test_confirmed_abandonment_never_rewrites_run_or_promotes_step_success(recorded):
    run, metadata, _ = recorded
    write(run / "output/workflow/workflow-state.json", {"schema_version": 1, "status": "succeeded", "steps": []})
    original = (run / "run.json").read_bytes()
    observation = observer(recorded).inspect(run, metadata)
    assert observation == {"status": "interrupted", "recorded_status": "running",
                           "status_reason": "abandoned", "can_remove": True}
    assert (run / "run.json").read_bytes() == original


def test_missing_record_during_background_refresh_stays_unverified(recorded):
    run, metadata, _ = recorded
    (run / "run.json").unlink()
    check = observer(recorded)
    observation = check.observe(run, metadata)
    assert observation["status"] == "unknown" and not observation["can_remove"]
    check.reconcile.assert_not_called()


def test_observation_worker_can_retry_after_thread_start_failure(recorded, monkeypatch):
    run, metadata, _ = recorded
    check = observer(recorded)
    start = Mock(side_effect=RuntimeError("cannot create worker"))
    monkeypatch.setattr(threading.Thread, "start", start)
    for _ in range(2):
        observation = check.observe(run, metadata)
        assert observation["status_reason"] == "unavailable" and not observation["can_remove"]
        assert not check._pending
    assert start.call_count == 2


def test_unusable_container_identity_is_not_an_abandoned_run(recorded):
    from newpat.experiments.runner import DockerComposeRunner
    from newpat.experiments.transport import DockerTransport

    run, metadata, layout = recorded
    metadata.update(transport={"backend": "native"}, commands=[{"container_name": "truncated"}])
    write(run / "run.json", metadata)
    jobs = SimpleNamespace(active=lambda: {"jobs": []})
    check = RunObserver(lambda: layout, jobs, guard=nullcontext,
                        runner_factory=lambda current: DockerComposeRunner(current, transport=DockerTransport()))
    assert check.inspect(run, metadata) == {
        "status": "unknown", "recorded_status": "running", "status_reason": "unavailable", "can_remove": False,
    }


def test_saved_outcome_changed_before_inspection_is_not_reported_as_abandoned(recorded):
    run, metadata, _ = recorded
    check = observer(recorded, {"backend_matches": True, "recorded_status": "succeeded", "containers": []})
    result = check.inspect(run, metadata)
    assert result["status"] == "unknown" and not result["can_remove"]
    current = {**metadata, "status": "succeeded"}
    write(run / "run.json", current)
    assert check.observe(run, current)["status"] == "succeeded"


def test_save_during_slow_runtime_inspection_invalidates_observation(recorded):
    run, metadata, _ = recorded
    check = observer(recorded)
    current = {**metadata, "status": "succeeded"}

    def finish(*args, **kwargs):
        write(run / "run.json", current)
        return {"backend_matches": True, "recorded_status": "running", "containers": []}

    check.reconcile.side_effect = finish
    observation = check.inspect(run, metadata)
    assert observation["status_reason"] == "checking" and not observation["can_remove"]
    assert check.observe(run, current)["status"] == "succeeded"


@pytest.mark.parametrize("report,expected", [
    ({"backend_matches": False, "containers": []}, "unknown"),
    ({"backend_matches": True, "containers": [{"state": "unavailable"}]}, "unknown"),
    ({"backend_matches": True, "containers": [{"state": "identity_mismatch"}]}, "unknown"),
    ({"backend_matches": True, "containers": [{"state": "running", "owned": True}]}, "running"),
    ({"backend_matches": True, "containers": [{"state": "running", "owned": False}]}, "unknown"),
    ({"backend_matches": True, "containers": [{"state": "exited", "owned": False}]}, "unknown"),
    ({"backend_matches": True, "containers": [{"state": "dead"}]}, "unknown"),
    ({"backend_matches": True, "containers": [{"state": "unexpected"}]}, "unknown"),
])
def test_inconclusive_or_live_runtime_never_allows_removal(recorded, report, expected):
    run, metadata, _ = recorded
    result = observer(recorded, report).inspect(run, metadata)
    assert result["status"] == expected and result["can_remove"] is False


def test_absent_or_finished_containers_with_free_client_lock_confirm_interruption(recorded):
    run, metadata, _ = recorded
    check = observer(recorded, {"backend_matches": True, "containers": [
        {"state": "absent", "owned": False, "error": "No such container"},
        {"state": "exited", "owned": True}, {"state": "dead", "owned": True}]})
    assert check.inspect(run, metadata)["status"] == "interrupted"
    assert check.reconcile.call_args.kwargs == {"stop": False}


@pytest.mark.parametrize("containers,expected,reason", [
    ([], "unknown", "unavailable"),
    ([{"state": "absent", "owned": False}], "unknown", "unavailable"),
    ([{"state": "exited", "owned": True}], "unknown", "unavailable"),
    ([{"state": "running", "owned": False}], "unknown", "unavailable"),
    ([{"state": "unavailable"}, {"state": "running", "owned": True}], "running", "external_active"),
])
def test_busy_backend_only_confirms_a_verified_live_container(recorded, tmp_path, containers, expected, reason):
    run, metadata, _ = recorded
    check = observer(recorded, {"backend_matches": True, "containers": containers},
                     guard=lambda: _resource_lock(tmp_path, "native", exclusive=True))
    with _resource_lock(tmp_path, "native", exclusive=False):
        result = check.inspect(run, metadata)
    assert (result["status"], result["status_reason"], result["can_remove"]) == (expected, reason, False)
    assert check.reconcile.call_args.kwargs == {"stop": False}


def test_other_guard_failures_do_not_inspect_the_runtime(recorded):
    run, metadata, _ = recorded
    check = observer(recorded, guard=Mock(side_effect=OSError("Permission denied")))
    result = check.inspect(run, metadata)
    assert result["status"] == "unknown" and not result["can_remove"]
    check.reconcile.assert_not_called()


def test_removing_old_interrupted_card_during_another_run_preserves_its_files(recorded, tmp_path):
    run, metadata, layout = recorded
    metadata["status"] = "interrupted"
    write(run / "run.json", metadata)
    original = (run / "run.json").read_bytes()
    check = observer(recorded, guard=lambda: _resource_lock(tmp_path, "native", exclusive=True))
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "prefs.json"), run_observer=check)
    with _resource_lock(tmp_path, "native", exclusive=False):
        assert service.run_remove(run.name)["outputs_preserved"]
    assert service.call("runs.list")["total"] == 0
    assert (run / "run.json").read_bytes() == original
    check.reconcile.assert_not_called()


def test_active_job_stays_protected_through_final_report_persistence(recorded):
    run, metadata, layout = recorded
    metadata["status"] = "succeeded"
    jobs = SimpleNamespace(active=lambda: {"active": True, "jobs": [
        {"run_id": run.name, "results_root": str(layout.runs_dir)}]})
    check = observer(recorded, jobs=jobs)
    assert not check.inspect(run, metadata)["can_remove"]
    assert not check.observe(run, metadata)["can_remove"]
    check.reconcile.assert_not_called()


def test_imported_incomplete_run_is_not_declared_inactive(recorded, tmp_path):
    run, metadata, _ = recorded
    outside = tmp_path / "other-computer" / "experiment"
    write(outside / "run.json", metadata)
    value = observer(recorded).inspect(outside, metadata)
    assert value["status"] == "unknown" and value["status_reason"] == "external"
    assert not value["can_remove"]


def test_background_observation_does_not_block_archive_and_refreshes_on_metadata_change(recorded):
    run, metadata, _ = recorded
    check = observer(recorded)
    gate, started = threading.Event(), threading.Event()
    def inspect(*args, **kwargs):
        started.set()
        assert gate.wait(5)
        return {"backend_matches": True, "containers": []}
    check.reconcile.side_effect = inspect
    first = check.observe(run, metadata)
    assert first["status"] == "unknown"
    assert started.wait(1)
    # Even with a runtime observation pending, the archive responds immediately.
    assert check.observe(run, metadata)["status"] == "unknown"
    gate.set()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        value = check.observe(run, metadata)
        if value["status"] == "interrupted":
            break
        threading.Event().wait(.005)
    assert value["status"] == "interrupted"
    metadata["status"] = "failed"
    write(run / "run.json", metadata)
    assert check.observe(run, metadata)["status"] == "failed"


def test_hidden_runs_preserve_every_input_output_and_can_be_reimported(recorded, tmp_path):
    run, metadata, layout = recorded
    source = tmp_path / "sample.bam"
    source.write_bytes(b"unaltered input")
    metadata["parameters"]["sample_mapping"] = [{"sample_id": "A", "original_path": str(source)}]
    write(run / "run.json", metadata)
    store = ResultsStore(layout.runs_dir, registry_path=tmp_path / "preferences/gui-imports.json")
    originals = {path: path.read_bytes() for path in [source, run / "run.json", run / "output/result.tsv"]}
    assert store.list_runs()["total"] == 1
    assert store.remove_run(run.name)["outputs_preserved"]
    assert store.list_runs()["total"] == 0
    assert all(path.read_bytes() == content for path, content in originals.items())
    assert store.get_run(run.name)["id"] == run.name  # Hidden is not deletion/access revocation.
    assert store.register_run(run)["count"] == 1
    assert store.list_runs()["total"] == 1
    assert all(path.read_bytes() == content for path, content in originals.items())


@pytest.mark.parametrize("external", [False, True])
def test_hidden_result_survives_restart_without_hiding_a_reused_name(recorded, tmp_path, external):
    run, metadata, layout = recorded
    store = ResultsStore(layout.runs_dir)
    if external:
        run = run.rename(tmp_path / "elsewhere")
    write(run / "run.json", {**metadata, "run_id": "A"})
    identifier, = store.register_run(run)["imported"]
    store.remove_run(identifier)
    reopened = ResultsStore(layout.runs_dir)
    assert reopened.list_runs()["total"] == 0
    write(run / "run.json", {**metadata, "run_id": "B"})
    assert reopened.list_runs()["archive_total"] == 1
    reopened.remove_run(identifier)
    assert store.list_runs()["total"] == 0
    # Explicit registration restores B alone, including after another restart.
    reopened.register_run(run)
    assert store.list_runs()["total"] == 1
    write(run / "run.json", {**metadata, "run_id": "A"})
    assert ResultsStore(layout.runs_dir).list_runs()["total"] == 0
    store.register_run(run)
    assert reopened.list_runs()["total"] == 1


def test_legacy_path_only_dismissal_does_not_claim_a_new_uuid(recorded):
    run, metadata, layout = recorded
    store = ResultsStore(layout.runs_dir)
    write(store.registry_path, {"schema_version": 1, "imports": {}, "hidden": [str(run)]})
    assert store.list_runs()["total"] == 0
    write(run / "run.json", {**metadata, "run_id": "replacement"})
    assert store.list_runs()["total"] == 1
    store.remove_run(run.name)
    assert store.list_runs()["total"] == 0


def test_removal_rechecks_identity_after_activity_inspection(recorded, tmp_path):
    run, metadata, layout = recorded
    write(run / "run.json", {**metadata, "run_id": "A", "status": "succeeded"})

    def replace_before_removal(path, checked):
        assert checked["run_id"] == "A"
        write(path / "run.json", {**checked, "run_id": "B"})
        return {"can_remove": True}

    check = observer(recorded)
    check.inspect = replace_before_removal
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "prefs.json"), run_observer=check)
    card, = service.call("runs.list")["runs"]
    with pytest.raises(DesktopMessageError) as changed:
        service.run_remove(run.name, run_token=card["run_token"])
    assert changed.value.code == "archive_changed"
    replacement, = service.call("runs.list")["runs"]
    assert replacement["run_token"] != card["run_token"]


def test_hidden_imported_run_is_not_reintroduced_by_listing(recorded, tmp_path):
    _, metadata, layout = recorded
    external = tmp_path / "external/example"
    write(external / "run.json", metadata)
    store = ResultsStore(layout.runs_dir)
    imported = store.register_run(external)["imported"][0]
    store.remove_run(imported)
    assert imported not in [row["id"] for row in store.list_runs()["runs"]]
    assert (external / "run.json").is_file()
    assert store.register_run(external)["imported"] == [imported]
    assert imported in [row["id"] for row in store.list_runs()["runs"]]


def test_service_removal_checks_fresh_activity_and_rejects_frontend_path(recorded, tmp_path):
    run, metadata, layout = recorded
    check = observer(recorded)
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "prefs.json"), run_observer=check)
    check.reconcile.return_value = {"backend_matches": True, "containers": [{"state": "running", "owned": True}]}
    with pytest.raises(ValidationError):
        service.call("runs.remove", {"run_id": run.name})
    assert service.call("runs.list")["total"] == 1
    with pytest.raises(ValueError):
        service.call("runs.remove", {"run_id": "../outside"})
    check.reconcile.return_value = {"backend_matches": True, "containers": [{"state": "absent"}]}
    assert service.call("runs.remove", {"run_id": run.name})["removed"]
    assert service.call("runs.list")["total"] == 0


def test_repeat_preserves_recorded_masks_when_a_legacy_draft_is_sparse(recorded, tmp_path):
    run, metadata, layout = recorded
    settings = {"dnp-call": {"excluded_flags": 1796}, "snp-call": {"excluded_flags": 1796}}
    metadata["parameters"]["scientific_settings_effective"] = settings
    draft = {"name": "historical", "scientific_settings": {"dnp-call": {"min_base_quality": 20}}}
    write(run / "run.json", metadata)
    write(run / "gui.json", {"schema_version": 1, "name": "historical", "draft": draft})
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "prefs.json"), run_observer=observer(recorded))
    repeat = service.call("run.reuse", {"run_id": run.name})
    assert repeat["scientific_settings"] == {
        "dnp-call": {"min_base_quality": 20, "excluded_flags": 1796},
        "snp-call": {"excluded_flags": 1796},
    }
    repeat["scientific_settings"]["snp-call"]["excluded_flags"] = 3844
    assert json.loads((run / "gui.json").read_text())["draft"] == draft
    assert json.loads((run / "run.json").read_text()) == metadata


def test_result_igv_uses_recorded_sources_and_rerun_returns_independent_draft(recorded, tmp_path):
    run, _, layout = recorded
    reference, bam = tmp_path / "reference.fa", tmp_path / "sample.bam"
    draft = {"name": "testgrafico1", "reference": str(reference), "samples": [
        {"id": "SampleA", "kind": "bam", "path": str(bam)},
        {"id": "Table", "kind": "dnp-table", "path": str(tmp_path / "table.tsv")}]}
    write(run / "gui.json", {"schema_version": 1, "name": "testgrafico1", "draft": draft})
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "prefs.json"), run_observer=observer(recorded))
    result = service.call("run.igv", {"run_id": run.name, "locus": "1:100-200"})
    assert result == {"reference": {"fasta": str(reference), "index": "", "historical_identity_incomplete": True}, "tracks": [
        {"name": "SampleA", "path": str(bam), "archive_input": {}}], "locus": "1:100-200"}
    assert service.call("runs.get", {"run_id": run.name})["has_igv_inputs"]
    repeat = service.call("run.reuse", {"run_id": run.name})
    assert repeat["samples"] == draft["samples"]
    assert repeat["name"] != draft["name"]
    repeat["samples"].clear()
    assert json.loads((run / "gui.json").read_text())["draft"] == draft
    with pytest.raises(ValidationError):
        service.call("run.igv", {"run_id": run.name, "locus": "http://remote.example"})


def test_observed_interruption_is_consistent_between_run_and_unfinished_module(recorded):
    run, metadata, layout = recorded
    original = (run / "run.json").read_bytes()
    check = observer(recorded)
    store = ResultsStore(layout.runs_dir, status_observer=check.inspect)
    value = store.get_run(run.name)
    assert value["status"] == "interrupted"
    assert value["steps"][0]["status"] == "interrupted"
    assert store.overview(run.name)["modules"][0]["status"] == "interrupted"
    assert value["recorded_status"] == "running"
    assert value["status_note"] and value["can_remove"]
    assert (run / "run.json").read_bytes() == original


def test_runtime_observation_does_not_hold_global_analysis_lock(recorded):
    run, metadata, _ = recorded
    held = False
    @contextmanager
    def guard():
        nonlocal held
        held = True
        try:
            yield
        finally:
            held = False
    check = observer(recorded, guard=guard)
    def reconcile(*args, **kwargs):
        assert not held
        return {"backend_matches": True, "containers": []}
    check.reconcile.side_effect = reconcile
    assert check.inspect(run, metadata)["status"] == "interrupted"


def test_fresh_startup_record_is_not_probed_or_declared_abandoned(recorded):
    run, metadata, _ = recorded
    metadata["status"] = "preparing"
    write(run / "run.json", metadata)
    check = observer(recorded)
    result = check.observe(run, metadata)
    assert result["status"] == "unknown" and result["status_reason"] == "checking"
    assert not check._pending
    check.reconcile.assert_not_called()


def test_archive_window_pins_every_operation_to_the_selected_experiment(recorded, tmp_path):
    run, metadata, layout = recorded
    metadata.update(status="succeeded", run_id="first")
    write(run / "run.json", metadata)
    other = tmp_path / "other" / run.name
    write(other / "run.json", metadata)
    preferences = PreferencesStore(tmp_path / "prefs.json")
    first = GuiService(layout, preferences_store=preferences)
    second = GuiService(layout, preferences_store=preferences)
    card, = first.call("runs.list")["runs"]
    chosen = {"run_id": card["id"], "run_token": card["run_token"]}
    assert first.call("runs.get", chosen)["name"] == metadata["run_name"]
    file_id = first.call("runs.files", chosen)[0]["id"]
    host = Mock()
    app = DesktopApplication(service=first, host=host)
    try:
        # Even the same run UUID and relative directory in an archive copy
        # must not silently replace the folder currently on screen.
        before = second.preferences_get()
        second.preferences_save({**before, "runs_dir": str(other.parent)}, baseline=before)
        file = {"file_id": file_id}
        for method, extra in [
            ("runs.get", {}), ("runs.overview", {}), ("runs.files", {}), ("runs.resources", {}),
            ("runs.table", file), ("runs.curve", file), ("run.reuse", {}), ("run.review_calling", {}),
            ("run.prepare", {"module": "cpi"}), ("run.igv", {}), ("runs.remove", {}),
            ("files.url", file), ("files.export", file), ("curves.export", file), ("runs.export", {}),
            ("reports.cases", {}), ("reports.prepare", {"kind": "combined"}), ("reports.igv", {}),
            ("reports.save", {"kind": "summary", "case_ids": ["a" * 64], "data_base64": "QQ=="}),
            ("runs.open_directory", {}), ("diagnostics.export", {}),
        ]:
            with pytest.raises(DesktopMessageError) as error:
                app.call(method, {**chosen, **extra})
            assert error.value.code == "archive_changed", method
        host.save_file.assert_not_called()
        fresh, = first.call("runs.list")["runs"]
        assert fresh["run_token"] != card["run_token"]
        reopened = first.call("runs.get", {**chosen, "run_token": fresh["run_token"]})
        assert reopened["run_token"] == fresh["run_token"]

        # Replacing a record in place also invalidates the old selection.
        write(other / "run.json", {**metadata, "run_id": "replacement"})
        with pytest.raises(DesktopMessageError, match="archivio"):
            first.call("runs.get", {**chosen, "run_token": fresh["run_token"]})
    finally:
        app.server.close()


def test_archive_selection_survives_status_changes_but_not_switch_during_save(recorded, tmp_path):
    run, metadata, layout = recorded
    prefs = PreferencesStore(tmp_path / "prefs.json")
    first = GuiService(layout, preferences_store=prefs, run_observer=observer(recorded))
    second = GuiService(layout, preferences_store=prefs)
    current = first.call("runs.get", {"run_id": run.name})
    chosen = {"run_id": run.name, "run_token": current["run_token"]}
    write(run / "run.json", {**metadata, "status": "succeeded"})
    assert first.call("runs.get", chosen)["status"] == "succeeded"
    other = tmp_path / "other" / run.name
    write(other / "run.json", metadata)
    destination = tmp_path / "study.zip"
    destination.write_bytes(b"already saved")

    def change_root(*_):
        before = second.preferences_get()
        second.preferences_save({**before, "runs_dir": str(other.parent)}, baseline=before)
        return destination

    app = DesktopApplication(service=first, host=SimpleNamespace(save_file=change_root))
    try:
        with pytest.raises(DesktopMessageError) as error:
            app.call("runs.export", chosen)
        assert error.value.code == "archive_changed"
        assert destination.read_bytes() == b"already saved"
    finally:
        app.server.close()


def test_external_import_selection_stays_on_its_own_folder_after_switch(recorded, tmp_path):
    _, metadata, layout = recorded
    external = tmp_path / "import" / "example"
    write(external / "run.json", {**metadata, "run_name": "external", "status": "succeeded"})
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "prefs.json"))
    added = service.call("runs.import", {"path": str(external)})
    chosen = {"run_id": added["imported"][0], "run_token": added["first_run_token"]}
    before = service.preferences_get()
    another = tmp_path / "other"
    write(another / "example" / "run.json", metadata)
    service.preferences_save({**before, "runs_dir": str(another)}, baseline=before)
    assert service.call("runs.get", chosen)["name"] == "external"


def test_missing_import_can_be_dismissed_without_touching_moved_data(recorded, tmp_path):
    _, metadata, layout = recorded
    original = tmp_path / "external" / "run"
    write(original / "run.json", metadata)
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "prefs.json"), run_observer=observer(recorded))
    identifier = service.call("runs.import", {"path": str(original)})["imported"][0]
    moved = tmp_path / "moved"
    original.rename(moved)
    rows = service.call("runs.list")["runs"]
    assert next(row for row in rows if row["id"] == identifier)["can_remove"]
    assert service.call("runs.remove", {"run_id": identifier})["outputs_preserved"]
    assert identifier not in {row["id"] for row in service.call("runs.list")["runs"]}
    assert json.loads((moved / "run.json").read_bytes()) == metadata


@pytest.mark.parametrize("restored_id", ["initial", "replacement"])
def test_missing_import_dismissal_must_not_hide_a_returned_record(recorded, tmp_path, restored_id):
    _, metadata, layout = recorded
    external = tmp_path / "external"
    original = {**metadata, "status": "succeeded", "run_id": "initial"}
    write(external / "run.json", original)
    preferences = PreferencesStore(tmp_path / "prefs.json")
    service = GuiService(layout, preferences_store=preferences)
    added = service.call("runs.import", {"path": str(external)})
    identifier, = added["imported"]
    moved = tmp_path / "moved"
    external.rename(moved)
    row, = service.call("runs.list", {"run_id": identifier})["runs"]
    assert row["can_remove"] and not row.get("run_token")

    if restored_id == "initial":
        moved.rename(external)
    else:
        write(external / "run.json", {**original, "run_id": restored_id})
    with pytest.raises(DesktopMessageError) as error:
        service.call("runs.remove", {"run_id": identifier})
    assert error.value.code == "archive_changed"
    reopened = GuiService(layout, preferences_store=preferences)
    current, = reopened.call("runs.list", {"run_id": identifier})["runs"]
    assert current["status"] == "succeeded" and current["run_token"]
    assert reopened.call("runs.remove", {"run_id": identifier, "run_token": current["run_token"]})["removed"]
    assert json.loads((external / "run.json").read_bytes())["run_id"] == restored_id


def test_two_desktop_windows_keep_both_dismissed_cards(recorded, tmp_path, monkeypatch):
    _, metadata, layout = recorded
    registry = tmp_path / "prefs/gui-imports.json"
    left, right = (ResultsStore(layout.runs_dir, registry_path=registry) for _ in range(2))
    a, b = layout.runs_dir / "A", layout.runs_dir / "B"
    write(a / "run.json", metadata)
    write(b / "run.json", metadata)
    writing, second_started = threading.Event(), threading.Event()
    write_registry = left._write_registry
    def delayed_first_write(value):
        writing.set()
        assert second_started.wait(2)
        time.sleep(0.1)
        write_registry(value)
    monkeypatch.setattr(left, "_write_registry", delayed_first_write)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(left.remove_run, "A")
        assert writing.wait(2)
        second = pool.submit(right.remove_run, "B")
        second_started.set()
        assert first.result(timeout=3)["removed"] and second.result(timeout=3)["removed"]
    assert set(left._registry()["hidden"]) == {str(a), str(b)}


def test_linked_registry_is_rejected_before_reading_or_writing(recorded, tmp_path):
    _, _, layout = recorded
    target = tmp_path / "settings.json"
    original = '{"schema_version":1,"imports":{},"hidden":[]}'
    target.write_text(original, encoding="utf-8")
    registry = tmp_path / "gui-imports.json"
    try:
        registry.symlink_to(target)
    except OSError:
        pytest.skip("Creating a file symlink is unavailable on this host")
    store = ResultsStore(layout.runs_dir, registry_path=registry)
    with pytest.raises(ValueError):
        store.list_runs()
    with pytest.raises(ValueError):
        store.hide_path(layout.runs_dir / "run")
    assert target.read_text(encoding="utf-8") == original
