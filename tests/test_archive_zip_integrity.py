"""Desktop ZIP exports preserve verified results and isolate support bundles."""
import json
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

import pytest

from newpat.desktop.app import DesktopApplication
from newpat.desktop.diagnostics import write_bundle
from newpat.errors import DesktopMessageError, ValidationError
from test_gui_results import make_run, write_json
from test_result_receipts import sealed_run


@pytest.fixture
def desktop():
    from test_gui_snapshot_restore import SnapshotRestoreTests

    fixture = SnapshotRestoreTests()
    fixture.setUp()
    app = DesktopApplication.__new__(DesktopApplication)
    app.service = fixture.service()
    app.host = SimpleNamespace(save_file=lambda *_: app.host.destination)
    try:
        yield fixture, app
    finally:
        fixture.doCleanups()


@pytest.mark.parametrize("damage", [
    "empty", "equal_size", "invalid_inventory", "empty_steps", "inventory_after_check", "zip_write",
])
def test_changed_results_cannot_replace_a_complete_archive(desktop, monkeypatch, damage):
    fixture, app = desktop
    store = app.service._results()
    run = fixture._run_trio("Original", 4.1)
    inventory = run / "output/workflow/workflow-state.json"
    detail = next(run.rglob("trio_sites.txt"))
    summary = next(item for item in store.files(run.name) if item["name"] == "Summary_Postnatal_CPI.txt")
    source = detail.read_bytes()
    target = app.host.destination = fixture.root / "results.zip"
    params = {"run_id": run.name, "run_token": store.selection_token(run.name)}
    app.export_run(params)
    previous = target.read_bytes()
    with zipfile.ZipFile(target) as archive:
        assert archive.read(detail.relative_to(run).as_posix()) == source
        recovery = archive.read(summary["relative_path"])
    changed = source.replace(b"chr1", b"chr2")
    assert len(changed) == len(source) and changed != source

    if damage == "empty":
        detail.write_bytes(b"")
    elif damage == "equal_size":
        detail.write_bytes(changed)
    elif damage in {"invalid_inventory", "empty_steps"}:
        detail.unlink()
        inventory.write_bytes(b'{"steps":[' if damage == "invalid_inventory" else b'{"schema_version":1,"steps":[]}')
    elif damage == "inventory_after_check":
        describe = store._file_descriptors

        def replace_inventory(*args, **kwargs):
            files = describe(*args, **kwargs)
            inventory.write_bytes(b"{}")
            return files

        monkeypatch.setattr(store, "_file_descriptors", replace_inventory)
    else:
        write = zipfile.ZipFile.write

        def substitute(archive, path, name):
            if path == detail:
                return archive.writestr(name, changed)  # Valid CRC, identical name and size.
            return write(archive, path, name)

        monkeypatch.setattr(zipfile.ZipFile, "write", substitute)
    with pytest.raises(ValidationError, match="ZIP"):
        app.export_run(params)
    assert target.read_bytes() == previous
    app.host.destination = fixture.root / "recovered.txt"
    app.export_file({**params, "file_id": summary["id"]})
    assert app.host.destination.read_bytes() == recovery


@pytest.mark.parametrize("damage", ["changed", "replaced_inventory", "missing_receipt", "removed_flag"])
def test_imported_standalone_checks_original_receipt_and_output(tmp_path, damage):
    import shutil
    from test_gui_results import artifact, validation

    original, store, summary, details = sealed_run(tmp_path)
    run = shutil.copytree(original, tmp_path / "imported")
    key, = store.register_run(run)["imported"]
    target = tmp_path / "export.zip"
    app = DesktopApplication.__new__(DesktopApplication)
    app.service = SimpleNamespace(_results=lambda: store)
    app.host = SimpleNamespace(save_file=lambda *_: target)
    app.export_run({"run_id": key})
    previous = target.read_bytes()
    if damage == "missing_receipt":
        store.receipts.unlink()
    elif damage == "removed_flag":
        record = run / "run.json"
        metadata = json.loads(record.read_bytes())
        del metadata["result_receipt"]
        write_json(record, metadata)
    else:
        (run / details).write_bytes(b"")
        if damage == "replaced_inventory":
            validation(run, "contamination", {"summary": artifact(run, summary), "sites": artifact(run, details)})
    with pytest.raises(ValidationError, match="ZIP"):
        app.export_run({"run_id": key})
    assert target.read_bytes() == previous


def test_interrupted_experiment_can_export_partial_evidence(tmp_path):
    from newpat.desktop.results import ResultsStore

    run = make_run(tmp_path / "runs")
    record = run / "run.json"
    write_json(record, {**json.loads(record.read_bytes()), "status": "interrupted", "result_receipt": 1})
    (run / "execution.log").write_bytes(b"stopped")
    store = ResultsStore(run.parent, data_dir=tmp_path / "data")
    assert {name for _, name in store.export_paths(run.name)} == {"run.json", "execution.log"}


@pytest.mark.parametrize("application_only", [False, True])
def test_diagnostics_never_written_into_another_registered_run(desktop, application_only):
    fixture, app = desktop
    first = make_run(fixture.layout.runs_dir, name="first")
    (first / "execution.log").write_bytes(b"first log marker")
    second = make_run(fixture.root / "external", name="second")
    store = app.service._results()
    key, = store.register_run(second)["imported"]
    params = {} if application_only else {"run_id": first.name, "run_token": store.selection_token(first.name)}
    target = app.host.destination = second / "output/support.zip"
    with patch("newpat.desktop.diagnostics.tempfile.NamedTemporaryFile", side_effect=AssertionError):
        with pytest.raises(DesktopMessageError) as error:
            app.export_diagnostics(params)
    assert error.value.code == "diagnostics_folder" and not target.exists()
    # Protect the registered location even during a partial restore.
    meta = second / "run.json"
    contents = meta.read_bytes()
    meta.unlink()
    with pytest.raises(DesktopMessageError) as error:
        app.export_diagnostics(params)
    assert error.value.code == "diagnostics_folder" and not target.exists()
    meta.write_bytes(contents)
    app.host.destination = fixture.root / "support.zip"
    app.export_diagnostics(params)
    with zipfile.ZipFile(app.host.destination) as archive:
        assert ("experiment/execution.log" in archive.namelist()) == (not application_only)
    app.host.destination = fixture.root / "second.zip"
    app.export_run({"run_id": key})
    with zipfile.ZipFile(app.host.destination) as archive:
        assert "output/support.zip" not in archive.namelist()
        assert b"first log marker" not in b"".join(archive.read(item) for item in archive.infolist())


@pytest.mark.parametrize("marker", ["run.json", "gui.json"])
def test_diagnostic_collection_skips_nested_experiments_at_any_depth(desktop, marker):
    fixture, _ = desktop
    run = make_run(fixture.layout.runs_dir)
    steps = run / "output/workflow/steps"
    write_json(steps / "legitimate/work/input-validation.json", {"data": "selected"})
    write_json(steps / "foreign" / marker, {})
    write_json(steps / "foreign/work/input-validation.json", {"data": "foreign validation"})
    write_json(run / "performance" / marker, {})
    write_json(run / "performance/engine/summary.json", {"data": "foreign performance"})
    target = fixture.root / "support.zip"
    write_bundle(target, fixture.layout, resources={}, run_dir=run)
    with zipfile.ZipFile(target) as archive:
        assert b"selected" in archive.read("experiment/output/workflow/steps/legitimate/work/input-validation.json")
        assert b"foreign" not in b"".join(archive.read(item) for item in archive.infolist())


def test_application_diagnostics_still_isolate_external_roots_with_invalid_settings(desktop):
    fixture, app = desktop
    other = make_run(fixture.root / "external")
    app.service._results().register_run(other)
    (other / "run.json").unlink()
    app.service._ui_path().write_bytes(b"{")
    fixture.store.path.write_bytes(b"{")
    app.host.destination = other / "output" / "support.zip"
    with pytest.raises(DesktopMessageError) as error:
        app.export_diagnostics({})
    assert error.value.code == "diagnostics_folder" and not app.host.destination.exists()
    app.host.destination = fixture.root / "support.zip"
    app.export_diagnostics({})
    with zipfile.ZipFile(app.host.destination) as archive:
        assert json.loads(archive.read("diagnostics.json"))["experiment"] is None
