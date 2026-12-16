"""Cross-experiment isolation in desktop storage, discovery and export."""
import hashlib
from types import SimpleNamespace
import zipfile

import pytest

from newpat.desktop.app import DesktopApplication
from newpat.desktop.results import ResultsStore
from newpat.errors import ValidationError
from newpat.paths import ProjectLayout
from newpat.preferences import Preferences
from test_gui_results import make_run
from test_gui_service import GuiFixture


@pytest.mark.parametrize("role", ["data_dir", "runs_dir"])
@pytest.mark.parametrize("folder", [".", "output", "output/sub/new", "work/data"])
def test_writable_roots_never_inside_an_experiment(tmp_path, role, folder):
    run = make_run(tmp_path / "external")
    path = run / folder
    before = set(run.rglob("*"))
    with pytest.raises(ValidationError, match="esperimenti"):
        ProjectLayout.discover(**{role: path})
    assert set(run.rglob("*")) == before


class TestArchiveDestinations(GuiFixture):
    def test_preferences_reject_nested_roots_and_allow_repair_of_older_settings(self):
        service = self.service()
        external = make_run(self.root / "external")
        service.call("runs.import", {"path": str(external)})
        baseline = service.preferences_get()
        for role in ("runs_dir", "data_dir"):
            with self.assertRaises(ValidationError) as error:
                service.preferences_save({**baseline, role: str(external / "output")}, baseline=baseline)
            self.assertEqual(error.exception.code, "storage_in_experiment")
            self.assertEqual(service.preferences_get(), baseline)
        self.store.save(Preferences(runs_dir=external / "output"))
        reopened = self.service()
        previous = reopened.bootstrap()["preferences"]
        self.assertEqual(previous["runs_dir"], str(external / "output"))
        self.assertEqual(reopened.call("runs.list")["total"], 1)
        with self.assertRaisesRegex(ValidationError, "esperimenti"):
            reopened.plan_preview(self.draft())
        repaired = reopened.preferences_save(baseline, baseline=previous)
        self.assertEqual(repaired, baseline)
        self.assertEqual(reopened.layout.runs_dir, self.layout.runs_dir)

    def test_new_parent_created_after_preview_stops_submission(self):
        service = self.service()
        preview = service.plan_preview(self.draft())
        self.layout.runs_dir.mkdir()
        (self.layout.runs_dir / "run.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValidationError, "esperimenti"):
            service.analysis_start(preview["preview_id"])
        self.assertEqual(service.jobs.list(), [])


@pytest.mark.parametrize("imported", [True, False])
def test_parent_files_and_zip_prune_other_runs_and_receipts(tmp_path, imported):
    archive = tmp_path / "archive"
    store = ResultsStore(archive)
    run = make_run(tmp_path / "elsewhere" if imported else archive)
    output = run / "output"
    (output / "table.tsv").write_bytes(b"selected")
    child = make_run(output / "unrelated", name="child")
    (child / "output/table.tsv").write_bytes(b"unrelated")
    (child / "gui.json").write_bytes(b"{}")
    # A failed queue registration may leave a private draft without run.json.
    pending = output / "pending"
    pending.mkdir()
    (pending / "gui.json").write_bytes(b'{"name":"pending B"}')
    for base in (output, output / "data"):
        receipts = base / "result-integrity"
        receipts.mkdir(parents=True)
        for name in ("receipts.sqlite3", "receipts.sqlite3-shm", "receipts.sqlite3-wal"):
            (receipts / name).write_bytes(b"private")
    token, = store.register_run(run)["imported"]
    assert {item["relative_path"] for item in store.files(token)} == {"output/table.tsv", "run.json"}
    for private in (child / "run.json", child / "output/table.tsv",
                    pending / "gui.json", receipts / "receipts.sqlite3"):
        forged = hashlib.sha256(private.relative_to(run).as_posix().encode()).hexdigest()[:32]
        with pytest.raises(ValueError):
            store.file_path(token, forged)
    app = DesktopApplication.__new__(DesktopApplication)
    app.service = SimpleNamespace(_results=lambda: store)
    dest = tmp_path / "selected.zip"
    app.host = SimpleNamespace(save_file=lambda *_: dest)
    app.export_run({"run_id": token})
    with zipfile.ZipFile(dest) as result:
        assert set(result.namelist()) == {"output/table.tsv", "run.json"}
        assert result.read("output/table.tsv") == b"selected"
    second = make_run(tmp_path / "other")
    dest = second / "output/foreign.zip"
    with pytest.raises(ValidationError, match="esperimenti"):
        app.export_run({"run_id": token})
    assert not dest.exists()


@pytest.mark.parametrize("name", [
    "backup", "imported-archive", "imported-archive/experiment", "output/case",
    "work/case", "inputs/case", "results/case", "one/two/three",
])
@pytest.mark.parametrize("local", [True, False])
def test_explicit_import_remains_visible_after_restart(tmp_path, local, name):
    archive = tmp_path / "runs"
    run = make_run(archive if local else tmp_path / "external", name=name)
    original = (run / "run.json").read_bytes()
    store = ResultsStore(archive)
    token, = store.register_run(run)["imported"]
    reopened = ResultsStore(archive)
    card, = reopened.list_runs()["runs"]
    assert card["id"] == token and card["status"] == "succeeded"
    assert reopened.get_run(token)["name"] == "Esperimento è"
    assert reopened.session_run_id(run) == token
    assert reopened.remove_run(token)["outputs_preserved"]
    assert reopened.list_runs()["total"] == 0
    assert reopened.register_run(run)["imported"] == [token]
    assert ResultsStore(archive).list_runs()["total"] == 1
    assert (run / "run.json").read_bytes() == original


def test_local_restore_named_after_registry_token_does_not_shadow_import(tmp_path):
    archive = tmp_path / "archive"
    store = ResultsStore(archive)
    remote = make_run(tmp_path / "external")
    token, = store.register_run(remote)["imported"]
    copy = make_run(archive, name=token)
    local, = store.register_run(copy)["imported"]
    reopened = ResultsStore(archive)
    assert local != token
    assert {row["id"] for row in reopened.list_runs()["runs"]} == {token, local}
    assert reopened._run(token) == remote
    assert reopened._run(local) == copy


def test_restored_nested_experiment_registered_only_on_explicit_selection(tmp_path):
    root = tmp_path / "archive"
    parent = make_run(root)
    child = make_run(parent / "restored")
    store = ResultsStore(root)
    assert store.list_runs()["total"] == 1
    child_id, = store.register_run(child)["imported"]
    reopened = ResultsStore(root)
    assert {r["id"] for r in reopened.list_runs()["runs"]} == {parent.name, child_id}
    assert reopened._run(child_id) == child


@pytest.mark.parametrize("hidden", [False, True])
def test_external_parent_loop_is_isolated_even_in_filters_and_pages(tmp_path, hidden):
    root = tmp_path / "runs"
    local = make_run(root, name="local")
    external = make_run(tmp_path / "volume", name="external")
    store = ResultsStore(root)
    key, = store.register_run(external)["imported"]
    if hidden:
        store.remove_run(key)
    parent = external.parent
    backup = parent.rename(tmp_path / "saved")
    try:
        parent.symlink_to(parent.name, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks are unavailable")
    try:
        reopened = ResultsStore(root)
        page = reopened.list_runs(limit=1)
        assert page["total"] == (1 if hidden else 2)
        assert page["runs"][0]["id"] == local.name
        assert reopened.list_runs(query="local", status="succeeded")["total"] == 1
        tail = reopened.list_runs(offset=1, limit=1)["runs"]
        if hidden:
            assert not tail
        else:
            assert tail[0]["id"] == key and tail[0]["status"] == "unreadable"
            assert not tail[0]["can_remove"]
    finally:
        parent.unlink()
        backup.rename(parent)
    assert store.register_run(external)["imported"] == [key]
    assert ResultsStore(root).list_runs(status="succeeded")["total"] == 2


@pytest.mark.parametrize("imported", [True, False])
@pytest.mark.parametrize("fault", ["list", "skip", "truncate"])
def test_incomplete_zip_never_replaces_previous_export(tmp_path, monkeypatch, imported, fault):
    import os
    from pathlib import Path

    store = ResultsStore(tmp_path / "archive", language="en")
    run = make_run(tmp_path / "elsewhere" if imported else store.root)
    folder = run / "output" / "tables"
    folder.mkdir()
    table = folder / "sites.tsv"
    table.write_bytes(b"scientific results")
    token, = store.register_run(run)["imported"]
    app = DesktopApplication.__new__(DesktopApplication)
    app.service = SimpleNamespace(_results=lambda: store, ui_get=lambda: {"language": "en"})
    dest = tmp_path / "results.zip"
    app.host = SimpleNamespace(save_file=lambda *_: dest)
    app.export_run({"run_id": token})
    original = dest.read_bytes()
    with zipfile.ZipFile(dest) as saved:
        assert saved.read("output/tables/sites.tsv") == table.read_bytes()
    scan = os.scandir
    write = zipfile.ZipFile.write

    def denied(path):
        if path == folder or path == str(folder):
            raise PermissionError("offline")
        return scan(path)

    def interrupted(archive, path, relative):
        if Path(path) != table:
            return write(archive, path, relative)
        if fault == "truncate":
            archive.writestr(relative, b"partial")

    with monkeypatch.context() as patch:
        if fault == "list":
            patch.setattr(os, "scandir", denied)
            assert [item["relative_path"] for item in store.files(token)] == ["run.json"]
        else:
            patch.setattr(zipfile.ZipFile, "write", interrupted)
        with pytest.raises(ValidationError, match="ZIP"):
            app.export_run({"run_id": token})
    assert dest.read_bytes() == original and table.read_bytes() == b"scientific results"
    assert app.export_run({"run_id": token})["files"] == 2


@pytest.mark.parametrize("change", ["missing", "linked", "missing-inventory"])
def test_export_detects_loss_of_recorded_subtree_and_keeps_recovery_available(tmp_path, change):
    from newpat.desktop.diagnostics import write_bundle
    from test_gui_snapshot_restore import SnapshotRestoreTests

    fixture = SnapshotRestoreTests()
    fixture.setUp()
    try:
        run = fixture._run_trio("Recovered", 4.1)
        app = DesktopApplication.__new__(DesktopApplication)
        app.service = fixture.service()
        dest = tmp_path / "results.zip"
        app.host = SimpleNamespace(save_file=lambda *_: dest)
        params = {"run_id": run.name}
        app.export_run(params)
        original = dest.read_bytes()
        folder = run / "output/workflow"
        if change != "missing-inventory":
            folder /= "steps/snp_cpin/output"
        backup = folder.rename(fixture.root / "backup")
        if change == "linked":
            try:
                folder.symlink_to(backup, target_is_directory=True)
            except OSError:
                pytest.skip("Directory symlinks are unavailable")
        with pytest.raises(ValidationError, match="ZIP"):
            app.export_run(params)
        assert dest.read_bytes() == original
        # Recovery intentionally uses a separate allowlist and no result tables.
        support = tmp_path / "diagnostics.zip"
        write_bundle(support, fixture.layout, resources={}, run_dir=run)
        with zipfile.ZipFile(support) as archive:
            assert "experiment/run.json" in archive.namelist()
            assert not any(name.endswith("trio_sites.txt") for name in archive.namelist())
        record = next(f for f in app.service._results().files(run.name) if f["name"] == "run.json")
        dest = tmp_path / "saved.json"
        app.export_file({**params, "file_id": record["id"]})
        assert dest.read_bytes() == (run / "run.json").read_bytes()
    finally:
        fixture.doCleanups()
