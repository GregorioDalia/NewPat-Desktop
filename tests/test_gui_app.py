from pathlib import Path
from types import SimpleNamespace
import base64
import json
import struct
from unittest.mock import Mock
import zipfile

import pytest

from newpat.desktop.app import DesktopApplication
from newpat.errors import ValidationError


class FakeHost:
    destination = None
    selected = []
    accepted = False
    notices = []
    closed = False
    def pick_files(self, *args):
        return self.selected
    def pick_directory(self, *args):
        return self.selected[0] if self.selected else None
    def save_file(self, *args):
        return self.destination
    def confirm(self, *args):
        return self.accepted
    def notify(self, *args):
        self.notices.append(args)
    def request_close(self):
        self.closed = True


@pytest.fixture
def app(tmp_path):
    host = FakeHost()
    class Store:
        root = tmp_path / "archive"
        def _run(self, run_id):
            return tmp_path / "run"
        def get_run(self, run_id):
            return {"warnings": [], "integrity_required": True}
        def file_path(self, run_id, file_id):
            if (run_id, file_id) != ("run", "file"):
                raise ValueError("Unknown file")
            return tmp_path / "run" / "original.tsv"
        def export_paths(self, run_id, *, digests=None):
            return [(self.file_path(run_id, "file"), "output/original.tsv")]
    service = SimpleNamespace(_results=lambda: Store(), release_handoff=Mock(), jobs=SimpleNamespace(close_if_idle=Mock(return_value=()), stop_accepting=Mock()),
                              call=lambda *_: {"active": False, "jobs": []})
    (tmp_path / "run").mkdir()
    app = DesktopApplication(host=host, service=service)
    yield app
    app.server.close()


def reference(tmp_path):
    fasta = tmp_path / "reference.fa"
    fasta.write_bytes(b">chr1\nACGT\n")
    fai = tmp_path / "reference.fa.fai"
    fai.write_text("chr1\t4\t6\t4\t5\n")
    return fasta, fai


def test_pdf_export_uses_the_native_save_dialog_and_preserves_source(app, tmp_path):
    pdf = b"%PDF-1.4\nreport\n%%EOF\n"
    request = {"run_id": "run", "case_id": "a" * 64, "kind": "summary", "language": "en",
               "data_base64": base64.b64encode(pdf).decode()}
    assert app.call("reports.save", request) == {"cancelled": True}
    target = tmp_path / "report.pdf"
    app.host.save_file = Mock(return_value=target)
    assert app.call("reports.save", request) == {"path": str(target), "name": "report.pdf"}
    assert target.read_bytes() == pdf
    assert app.host.save_file.call_args.args[1].endswith("_aaaaaaaaaaaa_summary.pdf")
    for invalid in ("wrong!", base64.b64encode(b"%PDF-1.4\ntruncated").decode()):
        with pytest.raises(ValidationError):
            app.call("reports.save", {**request, "data_base64": invalid})
    assert target.read_bytes() == pdf
    assert app.host.save_file.call_count == 1
    app.host.save_file.return_value = tmp_path / "removed" / "report.pdf"
    for language, phrase in (("en", "Choose another destination"), ("it", "altra destinazione")):
        with pytest.raises(ValidationError, match=phrase) as error:
            app.call("reports.save", {**request, "language": language})
        assert error.value.code == "export_folder"
    for protected in (tmp_path / "run/report.pdf", tmp_path / "archive/other/report.pdf", tmp_path / "run.cmd"):
        app.host.save_file.return_value = protected
        with pytest.raises(ValidationError):
            app.call("reports.save", request)
        assert not protected.exists()


@pytest.mark.parametrize("outcome", [True, False, OSError("No browser available")])
def test_igv_guide_opens_only_its_public_page(app, monkeypatch, outcome):
    open_tab = Mock(side_effect=outcome) if isinstance(outcome, OSError) else Mock(return_value=outcome)
    monkeypatch.setattr("newpat.desktop.app.webbrowser.open_new_tab", open_tab)
    assert app.call("igv.about", {}) == {"opened": outcome is True}
    with pytest.raises(ValidationError):
        app.call("igv.about", {"url": app.server.url})
    open_tab.assert_called_once_with("https://igv.org/doc/webapp/")


def test_igv_uses_scoped_urls_without_external_bam_indexes(app, tmp_path):
    from test_gui_igv import _bam
    fasta, fai = reference(tmp_path)
    bam = _bam(tmp_path, chromosome="chr1")
    Path(str(bam) + ".bai").unlink()
    args = {"reference": {"fasta": str(fasta), "index": str(fai)}, "tracks": [{"path": str(bam)}]}
    result = app.prepare_igv(args)
    assert result["locus"] == "all"
    assert result["loadDefaultGenomes"] is False
    for url in [result["reference"]["fastaURL"], result["tracks"][0]["url"]]:
        assert url.startswith(app.server.base_url + "resources/")
        assert str(tmp_path) not in url
    assert result["tracks"][0]["indexed"] is False


def test_igv_invalid_reference_and_remote_paths(app, tmp_path):
    with pytest.raises(ValidationError, match="locali"):
        app._local_file("https://example.org/sample.bam", "BAM")
    fasta, fai = reference(tmp_path)
    fai.write_text("chr1\tbad\n")
    with pytest.raises(ValidationError, match="FASTA"):
        app.prepare_igv({"reference": {"fasta": str(fasta), "index": str(fai)}})


def test_download_copy_and_zip_preserve_originals(app, tmp_path):
    source = tmp_path / "run" / "original.tsv"
    original = b"value\tNA\r\nzero\t0\r\n"
    source.write_bytes(original)
    app.host.destination = str(tmp_path / "copy.tsv")
    app.export_file({"run_id": "run", "file_id": "file"})
    assert Path(app.host.destination).read_bytes() == original
    app.host.destination = str(tmp_path / "archive.zip")
    result = app.export_run({"run_id": "run"})
    with zipfile.ZipFile(result["path"]) as archive:
        assert archive.read("output/original.tsv") == original
    app.host.destination = str(source)
    with pytest.raises(ValidationError, match="originale"):
        app.export_file({"run_id": "run", "file_id": "file"})
    assert source.read_bytes() == original


def test_export_preserves_sibling_results_and_existing_copy_on_failure(app, tmp_path, monkeypatch):
    run = tmp_path / "run"
    (run / "original.tsv").write_bytes(b"result")
    sibling = run / "run.json"
    sibling.write_bytes(b'{"status": "succeeded"}')
    app.host.destination = sibling
    with pytest.raises(ValidationError):
        app.export_file({"run_id": "run", "file_id": "file"})
    with pytest.raises(ValidationError):
        app.export_run({"run_id": "run"})
    assert sibling.read_bytes() == b'{"status": "succeeded"}'

    destination = tmp_path / "previous.tsv"
    destination.write_bytes(b"previous")
    app.host.destination = destination
    def incomplete_copy(_source, temporary):
        temporary.write_bytes(b"partial")
        raise OSError("disk full")
    monkeypatch.setattr("newpat.desktop.app.shutil.copyfile", incomplete_copy)
    with pytest.raises(OSError):
        app.export_file({"run_id": "run", "file_id": "file"})
    assert destination.read_bytes() == b"previous"
    assert set(tmp_path.iterdir()) == {run, destination}


def test_cancel_dialogs_and_active_close(app, tmp_path):
    (tmp_path / "run" / "original.tsv").write_text("a\tb\n")
    assert app.export_file({"run_id": "run", "file_id": "file"}) == {"cancelled": True}
    assert app.dialog({}) == {"paths": []}
    assert app.on_close() is True
    app.service.jobs.close_if_idle.return_value = ("one",)
    assert app.on_close() is False
    assert app.call("app.close", {}) == {"closing": True}
    assert app.host.closed


@pytest.mark.parametrize("operation", ["updates.install", "installation.maintain"])
@pytest.mark.parametrize("scenario,expected", [
    ("accepted", 85), ("not_started", 0), ("ordinary_close", 0), ("no_callback", 0),
    ("declined", 0), ("post_failed", 0), ("window_failed", 1), ("linux", 0),
])
def test_handoff_requires_acknowledgement_and_completed_windows_close(
        app, tmp_path, monkeypatch, operation, scenario, expected):
    from newpat.desktop import app as desktop

    monkeypatch.setattr(desktop, "sys", SimpleNamespace(platform="linux" if scenario == "linux" else "win32"))
    app.service.layout = SimpleNamespace(workspace_dir=tmp_path)
    active = scenario == "declined"

    app.service.jobs.close_if_idle.side_effect = lambda: ("one",) if active else ()

    def service_call(method, params=None):
        if method == "updates.handoff_status":
            return {"close_required": operation == "updates.install"}
        assert method == operation and params == {"confirmed": True}
        if scenario == "not_started":
            return {"status": "not_started", "close_required": False}
        return {"status": "handoff_started", "close_required": True}

    def window(url, on_close, **kwargs):
        nonlocal active
        result = app.call(operation, {"confirmed": True})
        if scenario != "linux":
            recovered = app.call("updates.handoff_status", {"offer_id": "test"})
            assert recovered["close_required"] == (operation == "updates.install" and scenario != "not_started")
        if scenario == "post_failed":
            app.host.request_close = lambda: False
            with pytest.raises(ValidationError):
                app.call("app.close", {})
        elif result["close_required"] and scenario != "ordinary_close":
            app.call("app.close", {})
        if scenario == "declined":
            assert not on_close()
            active = False
            with pytest.raises(ValidationError, match="riapri"):
                app.call(operation, {"confirmed": True})
        if scenario != "no_callback":
            assert on_close()
        if scenario not in ("linux", "ordinary_close"):
            assert not app.call("updates.handoff_status", {"offer_id": "test"})["close_required"]
        return 1 if scenario == "window_failed" else 0

    app.host.run_window = window
    app.service.call = service_call
    assert app.run() == expected
    app.service.jobs.stop_accepting.assert_called_once_with()
    app.service.release_handoff.assert_called_once_with()


def test_sessions_export_durable_paths_not_capabilities(app, tmp_path, monkeypatch):
    app.host.destination = str(tmp_path / "session.json")
    with pytest.raises(ValidationError, match="temporanei"):
        app.save_igv_session({"session": {"url": app.server.url}})
    session = {"reference": {"fasta": str(tmp_path / "reference.fa")}, "tracks": [], "locus": "chr1"}
    dialog = Mock(return_value=app.host.destination)
    monkeypatch.setattr(app.host, "save_file", dialog)
    app.save_igv_session({"session": session})
    assert dialog.call_args.args[1] == "NewPat_IGV_session.json"
    assert json.loads(Path(app.host.destination).read_text(encoding="utf-8")) == session


@pytest.mark.parametrize("language, titles, close, pending", [
    ("it", ["Salva il file originale", "Salva i risultati", "Salva la diagnostica", "Salva la sessione IGV"],
     "Analisi in corso", "Attività"),
    ("en", ["Save original file", "Save experiment results", "Save diagnostics", "Save IGV session"],
     "Analysis in progress", "Activity"),
])
def test_native_dialogs_follow_the_saved_language_without_changing_user_files(app, language, titles, close, pending):
    app.service.ui_get = lambda: {"language": language}
    app.host.save_file = Mock(return_value=None)
    for method, params in (("files.export", {"run_id": "run", "file_id": "file"}),
                           ("runs.export", {"run_id": "run"}), ("diagnostics.export", {}),
                           ("igv.session.save", {"session": {"name": "cpi"}})):
        assert app.call(method, params) == {"cancelled": True}
    for actual, expected in zip(app.host.save_file.call_args_list, titles, strict=True):
        assert actual.args[0].startswith(expected)
    assert app.host.save_file.call_args_list[0].args[1] == "original.tsv"
    assert app.host.save_file.call_args_list[1].args[2][0]["name"] == ("ZIP archive" if language == "en" else "Archivio ZIP")
    app.service.jobs.close_if_idle.return_value = ("one",)
    app.service.jobs.cancel_for_close = Mock(return_value=False)
    app.host.confirm = Mock(return_value=False)
    assert not app.on_close()
    assert app.host.confirm.call_args.args[0] == close
    app.service.jobs.cancel_for_close.assert_not_called()
    app.host.confirm.return_value = True
    app.host.notify = Mock()
    assert not app.on_close()
    assert pending in app.host.notify.call_args.args[1]
    app.service.jobs.cancel_for_close.assert_called_once_with()


def test_native_close_stays_available_if_preferences_are_damaged(app):
    app.service.ui_get = Mock(side_effect=ValidationError("damaged preferences"))
    app.service.jobs.close_if_idle.return_value = ("one",)
    app.host.confirm = Mock(return_value=False)
    assert not app.on_close()
    assert app.host.confirm.call_args.args[0] == "Analisi in corso"
