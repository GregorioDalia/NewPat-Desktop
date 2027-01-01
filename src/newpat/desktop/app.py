"""Desktop GUI entrypoint and narrowly scoped native file operations."""
from __future__ import annotations

from contextlib import contextmanager
import base64
import binascii
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
import webbrowser
import zipfile

from newpat import __version__
from newpat.branding import PRODUCT_NAME
from newpat.errors import DesktopMessageError, ValidationError
from newpat.paths import inside_experiment
from newpat.update_handoff import HANDOFF_EXIT_CODE
from .host import native_host
from .reference_downloads import ReferenceDownloads
from .report_bundle import PreparedReports
from .server import DesktopServer, MAX_RPC_BYTES
from .service import GuiService


@contextmanager
def _export_destination(destination: Path, *, english=False):
    """Expose only a complete export, including when replacing an existing file."""
    # Also protect other experiments, including imports outside the archive.
    if inside_experiment(destination.parent.resolve()):
        raise ValidationError("Save the file outside existing experiments." if english else
                              "Salva il file fuori dalle cartelle degli esperimenti esistenti.")
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as out:
            temporary = Path(out.name)
    except (FileNotFoundError, NotADirectoryError, PermissionError) as exc:
        message = ("Cannot write to the selected folder. Choose another destination and try again." if english else
                   "Impossibile scrivere nella cartella scelta. Seleziona un’altra destinazione e riprova.")
        raise DesktopMessageError("export_folder", message) from exc
    try:
        yield temporary
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def _selected_store(service, params):
    # Older hosts and direct, single-operation callers pass a plain run ID.
    if "run_token" in params:
        return service._results(params.get("run_id"), params["run_token"])
    return service._results()


@contextmanager
def _selected_export(service, params, destination, english):
    with _export_destination(destination, english=english) as temporary:
        yield temporary
        # A native Save dialog or a long ZIP write may span an archive switch.
        # Fail before the temporary export replaces the user's destination.
        if "run_token" in params:
            _selected_store(service, params)


class DesktopApplication:
    def __init__(self, layout=None, *, host=None, service=None, assets=None):
        self.host = host or native_host()
        self.service = service or GuiService(layout)
        self._handoff_lock = threading.Lock()
        self._windows_handoff = None
        self._prepared_reports = PreparedReports()
        self.server = DesktopServer(self.call, assets=assets, pdf_export=self.save_report_stream)
        self.reference_downloads = ReferenceDownloads(lambda language: self.service.reference_catalog(language))

    def _english(self):
        # Closing and diagnostic export must still work with damaged preferences.
        try:
            return hasattr(self.service, "ui_get") and self.service.ui_get().get("language") == "en"
        except (OSError, ValueError, ValidationError):
            return False

    def dialog(self, params):
        title = str(params.get("title") or ("Select file" if self._english() else "Seleziona file"))[:200]
        if params.get("directory"):
            result = self.host.pick_directory(title)
            return {"paths": [str(result)] if result else []}
        if params.get("save"):
            result = self.host.save_file(title, str(params.get("suggested_name") or ""), params.get("filters"))
            return {"paths": [str(result)] if result else []}
        result = self.host.pick_files(title, params.get("filters"), bool(params.get("multiple", False)))
        if isinstance(result, (str, Path)):
            result = [result]
        return {"paths": [str(p) for p in result or []]}

    def _result_file(self, params):
        return _selected_store(self.service, params).file_path(params["run_id"], params["file_id"])

    def file_url(self, params):
        path = self._result_file(params)
        # Only non-executable media can be embedded. Original HTML/SVG is an
        # attachment, preventing another document from acquiring desktop RPC.
        safe = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg", ".txt": "text/plain; charset=utf-8",
                ".csv": "text/plain; charset=utf-8", ".tsv": "text/plain; charset=utf-8",
                ".json": "application/json; charset=utf-8", ".log": "text/plain; charset=utf-8"}
        return self.server.register(path, mime=safe.get(path.suffix.lower(), "application/octet-stream"),
                                    attachment=path.suffix.lower() not in safe)

    def export_file(self, params):
        store = _selected_store(self.service, params)
        run = store._run(params["run_id"])
        path = store.file_path(params["run_id"], params["file_id"])
        english = self._english()
        destination = self.host.save_file("Save original file" if english else "Salva il file originale", path.name, None)
        if not destination:
            return {"cancelled": True}
        destination = Path(destination).expanduser().resolve()
        if destination.is_relative_to(run):
            raise ValidationError("Save the copy outside the original experiment folder." if english else
                                  "Salva la copia fuori dalla cartella dell’esperimento originale.")
        # The native Save dialog requests overwrite confirmation.
        with _selected_export(self.service, params, destination, english) as temporary:
            shutil.copyfile(path, temporary)
        return {"path": str(destination), "name": destination.name}

    def export_curve(self, params):
        from .curve_export import curve_html, exportable_curve

        store = _selected_store(self.service, params)
        english = store.language == "en"
        if set(params) - {"run_token"} != {"run_id", "file_id"}:
            raise ValidationError("Invalid chart selection." if english else "Selezione del grafico non valida.")
        run_id, file_id = params["run_id"], params["file_id"]
        run = store._run(run_id)
        exportable_curve(store, run_id, file_id)
        title = "Save interactive prenatal CPI chart" if english else "Salva il grafico interattivo del CPI prenatale"
        choice = self.host.save_file(title, f"{PRODUCT_NAME}_CPI_{file_id[:12]}.html",
                                     [{"name": "HTML", "extensions": ["html"]}])
        if not choice:
            return {"cancelled": True}
        destination = Path(choice).expanduser()
        if destination.suffix.lower() != ".html" or destination.is_symlink():
            raise ValidationError("Use an .html filename." if english else "Usa un nome con estensione .html.")
        destination = destination.resolve()
        if destination.is_relative_to(run) or destination.is_relative_to(store.root):
            raise ValidationError("Save the chart outside the experiment archive." if english else
                                  "Salva il grafico fuori dall’archivio degli esperimenti.")
        # Re-read the recorded results after the dialog. Never save HTML supplied by the frontend.
        html = curve_html(store, run_id, file_id)
        with _selected_export(self.service, params, destination, english) as temporary:
            temporary.write_bytes(html.encode("utf-8"))
        return {"path": str(destination), "name": destination.name}

    def export_run(self, params):
        store = _selected_store(self.service, params)
        run_id = params["run_id"]
        name = PRODUCT_NAME + "_" + re.sub(r"[^\w.-]+", "_", run_id) + "_results.zip"
        english = self._english()
        title = "Save experiment results" if english else "Salva i risultati dell’esperimento"
        destination = self.host.save_file(title, name,
                                          [{"name": "ZIP archive" if english else "Archivio ZIP", "extensions": ["zip"]}])
        if not destination:
            return {"cancelled": True}
        destination = Path(destination).expanduser().resolve()
        if destination.is_relative_to(store._run(run_id)):
            raise ValidationError("Save the archive outside the original experiment folder." if english else
                                  "Salva l’archivio fuori dalla cartella dell’esperimento originale.")
        digests = {}
        paths = store.export_paths(run_id, digests=digests)
        expected = [(relative, path.stat().st_size) for path, relative in paths]
        # Supplement the recorded scientific digests with snapshots of logs,
        # metadata and historical files that have no independent receipt.
        for path, relative in paths:
            if relative not in digests:
                with path.open("rb") as source:
                    digests[relative] = hashlib.file_digest(source, "sha256").hexdigest()
        with _selected_export(self.service, params, destination, english) as temporary:
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
                for path, relative in paths:
                    archive.write(path, relative)
            # Read back the actual bytes. Names, sizes and even a valid CRC
            # can all agree when a different file was written to the archive.
            invalid = ("Incomplete or altered results ZIP. Check the original files and try again." if english else
                       "ZIP dei risultati incompleto o alterato. Controlla i file originali e riprova.")
            try:
                with zipfile.ZipFile(temporary) as saved:
                    if [(entry.filename, entry.file_size) for entry in saved.infolist()] != expected:
                        raise ValidationError(invalid)
                    for entry in saved.infolist():
                        with saved.open(entry) as stream:
                            if hashlib.file_digest(stream, "sha256").hexdigest() != digests[entry.filename]:
                                raise ValidationError(invalid)
            except zipfile.BadZipFile as exc:
                raise ValidationError(invalid) from exc
        return {"path": str(destination), "files": len(paths)}

    def report_cases(self, params):
        from .analysis_report import report_case_options

        return report_case_options(_selected_store(self.service, params), params["run_id"])

    def prepare_report(self, params):
        from .report_bundle import build_bundle, selected_ids

        kind = params.get("kind")
        if kind not in ("summary", "detailed", "combined"):
            raise DesktopMessageError("pdf_metadata", "Unknown report format.")
        store = _selected_store(self.service, params)
        ids = selected_ids(params, store.language == "en")
        bundle = build_bundle(store, params["run_id"], ids, kind, prepared=self._prepared_reports)
        return bundle if "case_ids" in params or kind == "combined" else bundle["results"][0]

    def report_igv(self, params):
        from .report_bundle import selected_ids
        from .report_igv import report_igv_views

        store = _selected_store(self.service, params)
        case_ids = selected_ids(params, store.language == "en")
        views = report_igv_views(store, params["run_id"], case_ids, self.server.register,
                                 bam_indexes=getattr(self.server, "bam_indexes", None))
        return {"views": views} if "case_ids" in params else views[case_ids[0]]

    def save_report(self, params):
        from .report_bundle import selected_ids

        english = params.get("language") == "en"
        ids = selected_ids(params, english)
        encoded = params.get("data_base64")
        invalid = "The PDF is incomplete." if english else "Il PDF è incompleto."
        if not isinstance(encoded, str) or len(encoded) > MAX_RPC_BYTES - 4096:
            raise DesktopMessageError("pdf_incomplete", invalid)
        try:
            content = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as error:
            raise DesktopMessageError("pdf_incomplete", invalid) from error
        selection = ids[0] if len(ids) == 1 else "combined"
        return self.save_report_stream({**params, "selection": selection}, io.BytesIO(content))

    def save_report_stream(self, params, stream):
        """Save one complete PDF. Large requests arrive spooled to disk by the transport."""
        english = params.get("language") == "en"
        run_id, selection, kind = params["run_id"], params["selection"], params["kind"]
        if (kind not in ("summary", "detailed", "combined") or not isinstance(selection, str)
                or (selection != "combined" and not re.fullmatch(r"[0-9a-f]{64}", selection))):
            raise ValidationError("Invalid report selection." if english else "Selezione del referto non valida.")
        store = _selected_store(self.service, params)
        run = store._run(run_id)
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - 1024))
        has_end = stream.read().rstrip().endswith(b"%%EOF")
        stream.seek(0)
        if not has_end or stream.read(5) != b"%PDF-":
            raise DesktopMessageError("pdf_incomplete", "The PDF is incomplete." if english else "Il PDF è incompleto.")
        stream.seek(0)
        run_label = re.sub(r"[^\w.-]+", "_", run_id)[:64]
        scope = selection[:12] if selection != "combined" else "selected"
        filename = f"NewPat_{run_label}_{scope}_{kind}.pdf"
        title = "Save the analysis report" if english else "Salva il referto di analisi"
        choice = self.host.save_file(title, filename, [{"name": "PDF", "extensions": ["pdf"]}])
        if not choice:
            return {"cancelled": True}
        destination = Path(choice).expanduser()
        if destination.suffix.lower() != ".pdf" or destination.is_symlink():
            raise ValidationError("Use a .pdf filename." if english else "Usa un nome con estensione .pdf.")
        destination = destination.resolve()
        if destination.is_relative_to(run) or destination.is_relative_to(store.root):
            raise ValidationError("Save the report outside the experiment archive." if english else
                                  "Salva il referto fuori dall’archivio degli esperimenti.")
        with _selected_export(self.service, params, destination, english) as temporary:
            with temporary.open("wb") as output:
                shutil.copyfileobj(stream, output, length=256 * 1024)
            self._prepared_reports.verify(store, params)
        return {"path": str(destination), "name": destination.name}

    def save_examples(self, params):
        from .examples import save_example_data

        if set(params) - {"language"}:
            raise ValidationError("Unexpected parameters for the example dataset.")
        language = params.get("language", "it")
        title = ("Choose a folder for the synthetic trio" if language == "en" else
                 "Scegli una cartella per il trio sintetico")
        parent = self.host.pick_directory(title)
        if not parent:
            return {"cancelled": True}
        target = save_example_data(self.service.base_layout.project_dir, Path(parent), language)
        return {"path": str(target)}

    def open_demo(self, params):
        from .examples import demo_draft

        if set(params) - {"language"}:
            raise ValidationError("Unexpected parameters for the example dataset.")
        return {"draft": demo_draft(self.service.base_layout, params.get("language", "it"))}

    def references_list(self, params):
        return self.service.reference_catalog(params.get("language", "it")).list()

    def references_register(self, params):
        language = params.get("language", "it")
        title = "Choose a local reference FASTA" if language == "en" else "Scegli un FASTA di riferimento locale"
        files = self.host.pick_files(title, [{"name": "FASTA", "extensions": ["fa", "fasta", "fna", "fas", "gz", "bgz", "bgzf", "zip"]}], False)
        if not files:
            return {"cancelled": True}
        path = files if isinstance(files, (str, Path)) else files[0]
        if params.get("direct"):
            from .reference_imports import reference_format
            selected = Path(path)
            kind = reference_format(selected)
            if kind == "plain":
                # Plain files can use a specific index selected separately in IGV.
                # BGZF needs the validated pair for the experiment and the viewer.
                return {"paths": [str(selected)]}
        entry = self.service.reference_catalog(language).register(params.get("build"), path)
        return {"entry": entry}

    def references_resolve(self, params):
        entry = self.service.reference_catalog(params.get("language", "it")).resolve(params.get("id"))
        return {"entry": entry}

    def open_run_directory(self, params):
        from .diagnostics import open_directory

        if set(params) - {"run_token"} != {"run_id"}:
            raise DesktopMessageError("folder_select", "Seleziona un esperimento per aprirne la cartella.")
        directory = _selected_store(self.service, params)._run(params["run_id"])
        open_directory(directory)
        return {"opened": True}

    def export_diagnostics(self, params):
        from datetime import datetime
        from .diagnostics import write_bundle

        english = self._english()
        if params and set(params) - {"run_token"} != {"run_id"}:
            raise ValidationError("Invalid diagnostics request." if english else
                                  "Richiesta diagnostica non valida.")
        run_dir = store = None
        if "run_id" in params:
            store = _selected_store(self.service, params)
            run_dir = store._run(params["run_id"])
        destination = self.host.save_file(
            "Save diagnostics · logs and environment information" if english else
            "Salva la diagnostica · log e informazioni sull’ambiente",
            f"{PRODUCT_NAME}-diagnostics-{datetime.now():%Y%m%d-%H%M%S}.zip",
            [{"name": "ZIP archive" if english else "Archivio ZIP", "extensions": ["zip"]}],
        )
        if not destination:
            return {"cancelled": True}
        # Also work when invalid preferences or an unavailable runtime prevented
        # the experiment from reaching its first step.
        try:
            layout = self.service.layout
        except Exception:
            layout = self.service.base_layout
        try:
            resources = self.service.resources_get()
        except Exception as exc:
            resources = {"status": "unavailable", "error": str(exc)}
        if run_dir is not None and "run_token" in params:
            store = _selected_store(self.service, params)
        if store is not None:
            roots = store.registered_roots()
        else:
            roots = self.service.diagnostic_roots() if hasattr(self.service, "diagnostic_roots") else frozenset()
        return write_bundle(Path(destination), layout, resources=resources, run_dir=run_dir,
                            registered_roots=roots)

    @staticmethod
    def _local_file(value, label):
        if not isinstance(value, str) or not value.strip():
            raise ValidationError(f"Seleziona {label}.")
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", value):
            raise ValidationError("IGV utilizza file locali; seleziona il file sul computer.")
        path = Path(value).expanduser().resolve(strict=True)
        if not path.is_file():
            raise ValidationError(f"Il percorso di {label} non è un file.")
        return path

    @staticmethod
    def open_igv_guide(params):
        if params:
            raise ValidationError("Unexpected parameters for the IGV guide.")
        # The native browser receives only the public guide, never a viewer session or file.
        try:
            opened = webbrowser.open_new_tab("https://igv.org/doc/webapp/")
        except (OSError, webbrowser.Error):
            opened = False
        return {"opened": opened}

    def prepare_igv(self, params):
        from .igv import LocalIGV
        ui = self.service.ui_get() if hasattr(self.service, "ui_get") else {}
        return LocalIGV(self.server.register, language=ui.get("language", "it"),
                        register_reference=self.server.register, bam_indexes=self.server.bam_indexes).prepare(params)

    def save_igv_session(self, params):
        english = self._english()
        session = params.get("session")
        if not isinstance(session, dict):
            raise ValidationError("Invalid IGV session." if english else
                                  "Sessione IGV non valida.")
        # Export durable local selections, not expired per-process capabilities.
        encoded = json.dumps(session, ensure_ascii=False, allow_nan=False, indent=2)
        if self.server.token in encoded or re.search(r'https?://', encoded, flags=re.I):
            raise ValidationError("Use local file paths instead of temporary URLs in the session." if english else
                                  "La sessione deve contenere percorsi locali, non URL temporanei.")
        title = "Save IGV session" if english else "Salva la sessione IGV"
        destination = self.host.save_file(title, f"{PRODUCT_NAME}_IGV_session.json",
                                          [{"name": "JSON session" if english else "Sessione JSON", "extensions": ["json"]}])
        if not destination:
            return {"cancelled": True}
        with _export_destination(Path(destination), english=english) as temporary:
            temporary.write_text(encoded + "\n", encoding="utf-8")
        return {"path": str(destination)}

    def call(self, method, params):
        callbacks = {"dialog.open": self.dialog, "dialog.directory": lambda p: self.dialog({**p, "directory": True}),
                     "references.list": self.references_list, "references.register": self.references_register,
                     "references.resolve": self.references_resolve,
                     "references.download": lambda p: self.reference_downloads.call("start", p),
                     "references.download_status": lambda p: self.reference_downloads.call("status", p),
                     "references.download_cancel": lambda p: self.reference_downloads.call("cancel", p),
                     "files.url": self.file_url, "files.open": self.file_url, "files.export": self.export_file,
                     "runs.export": self.export_run, "curves.export": self.export_curve, "igv.prepare": self.prepare_igv,
                     "reports.cases": self.report_cases, "reports.prepare": self.prepare_report,
                     "reports.save": self.save_report, "reports.igv": self.report_igv,
                     "runs.open_directory": self.open_run_directory,
                     "diagnostics.export": self.export_diagnostics, "examples.save": self.save_examples,
                     "examples.demo": self.open_demo,
                     "igv.about": self.open_igv_guide, "igv.session.save": self.save_igv_session,
                     "app.close": self._request_close}
        if method in callbacks:
            return callbacks[method](params)
        if sys.platform == "win32" and method in ("updates.install", "installation.maintain", "updates.handoff_status"):
            # Both Windows workers wait for the same PID and exit code. Never
            # let one close authorize two workers, even after a declined close.
            with self._handoff_lock:
                if method == "updates.handoff_status":
                    # Preserve a failed attempt's error after a lost reply. Only
                    # a ready Windows worker can still request application exit.
                    outcome = self.service.call(method, params)
                    if outcome.get("close_required") and self._windows_handoff != "ready":
                        return {"status": "not_started", "close_required": False}
                    return outcome
                if self._windows_handoff is not None:
                    raise DesktopMessageError("handoff_pending", "Chiudi e riapri NewPat prima di riprovare.")
                result = self.service.call(method, params)
                if result.get("status") == "handoff_started" and result.get("close_required") is True:
                    self._windows_handoff = "ready"
                return result
        return self.service.call(method, params)

    def _request_close(self, _params):
        if self._windows_handoff == "ready":
            self._windows_handoff = "closing"
        try:
            if self.host.request_close() is False:
                raise DesktopMessageError("close_failed", "Chiusura non riuscita. Chiudi e riapri NewPat.")
        except Exception:
            if self._windows_handoff == "closing":
                self._windows_handoff = "cancelled"
            raise
        return {"closing": True}

    def on_close(self):
        accepted = self._can_close()
        if accepted:
            self.reference_downloads.close()
        if self._windows_handoff == "closing":
            self._windows_handoff = "approved" if accepted else "cancelled"
        return accepted

    def _can_close(self):
        if not self.service.jobs.close_if_idle():
            return True
        english = self._english()
        question = (f"Stop the analyses before closing {PRODUCT_NAME}?" if english else
                    f"Vuoi interrompere le analisi prima di chiudere {PRODUCT_NAME}?")
        if not self.host.confirm("Analysis in progress" if english else "Analisi in corso", question):
            return False
        try:
            ready = self.service.jobs.cancel_for_close()
        except ValidationError:
            # An exception escaping this native callback can force the window
            # to close even when a stop worker failed to start.
            self.host.notify(
                "Stop request failed" if english else "Interruzione non riuscita",
                "Some analyses may still be running. Check Activity and try stopping them again." if english else
                "Alcune analisi potrebbero essere ancora in corso. Controlla Attività e riprova a interromperle.")
            return False
        if not ready:
            message = (f"Wait for the analyses to stop in Activity, then close {PRODUCT_NAME}." if english else
                       f"Attendi la conclusione dell’interruzione nella schermata Attività, poi chiudi {PRODUCT_NAME}.")
            self.host.notify("Stop requested" if english else "Interruzione richiesta", message)
            return False
        return True

    def run(self, *, smoke_test=False, smoke_report=None, timeout=60, smoke_screenshot=None):
        layout = self.service.layout
        log_dir = layout.workspace_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(log_dir / "gui.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        logger = logging.getLogger("newpat.desktop")
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            with self.server:
                try:
                    code = self.host.run_window(self.server.url, title=f"{PRODUCT_NAME} {__version__}",
                                                 on_close=self.on_close,
                                                 user_data_dir=layout.workspace_dir / ".gui" / "webview",
                                                 smoke_test=smoke_test, smoke_report=smoke_report, timeout=timeout,
                                                 screenshot_path=smoke_screenshot)
                finally:
                    # An exceptional native exit can skip on_close while an
                    # HTTP request is still verifying files in another thread.
                    self.reference_downloads.close()
                    self.service.jobs.stop_accepting()
            if code == 0 and self._windows_handoff == "approved":
                return HANDOFF_EXIT_CODE
            return code
        finally:
            self.service.release_handoff()
            logger.removeHandler(handler)
            handler.close()


def main(layout=None, *, smoke_test=False, smoke_report=None, timeout=60, smoke_screenshot=None):
    try:
        return DesktopApplication(layout).run(smoke_test=smoke_test, smoke_report=smoke_report,
                                              timeout=timeout, smoke_screenshot=smoke_screenshot)
    except Exception as exc:
        logging.getLogger(__name__).exception("Desktop startup failed")
        if smoke_test:
            if smoke_report:
                output = Path(smoke_report)
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(json.dumps({"status": "failed", "appReady": False, "error": str(exc)},
                                             ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"{PRODUCT_NAME} native GUI smoke failed: {exc}", file=sys.stderr)
            return 1
        try:
            native_host().notify(f"{PRODUCT_NAME} · avvio non riuscito", str(exc))
        except Exception:
            print(f"{PRODUCT_NAME}: {exc}", file=sys.stderr)
        return 1
