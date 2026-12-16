"""Private loopback transport for the embedded desktop window.

No browser is launched. Every asset, RPC and genomic byte range requires the
per-session capability, and mutating requests additionally require same-origin
JSON. Genomic resources are registered after a native selection, never exposed
as arbitrary filesystem paths in URLs.
"""
from __future__ import annotations

from dataclasses import dataclass
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import threading
from urllib.parse import unquote, urlsplit

from newpat.errors import DesktopMessageError, InputValidationError, NewPatError
from newpat.experiments.tracking import input_stat_snapshot
from newpat_scientific.errors import LocalizedValidationError

MAX_RPC_BYTES = 2 * 1024 * 1024
MAX_PDF_BYTES = 512 * 1024 * 1024
CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data: blob:; "
    "font-src 'self' data:; frame-src 'self' blob:; object-src 'none'; "
    "worker-src 'self' blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)


@dataclass(frozen=True)
class LocalResource:
    path: Path
    mime: str
    name: str
    attachment: bool = False
    expected_identity: dict | None = None
    handle_identity: dict | None = None


def _reject_nonfinite_json(value):
    raise ValueError("Non-finite JSON number: " + value)


def _error_payload(exc):
    payload = {"code": getattr(exc, "code", type(exc).__name__), "message": str(exc)}
    if isinstance(exc, LocalizedValidationError):
        payload["translations"] = exc.translations
    if isinstance(exc, InputValidationError):
        payload["filename"] = exc.filename
    return payload


def _validate_json_depth(value, maximum=64):
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        if depth > maximum:
            raise ValueError("JSON nesting exceeds the supported request structure")
        if isinstance(item, dict):
            pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)


def byte_range(value: str | None, size: int) -> tuple[int, int] | None:
    """Return an inclusive single byte range; reject malformed/unsatisfiable input."""
    if value is None:
        return None
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", value.strip())
    if not match or size <= 0 or not any(match.groups()):
        raise ValueError("Invalid byte range")
    first, last = match.groups()
    if not first:
        suffix = int(last)
        if suffix <= 0:
            raise ValueError("Invalid suffix range")
        return max(0, size - suffix), size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size or end < start:
        raise ValueError("Unsatisfiable byte range")
    return start, end


class DesktopServer:
    def __init__(self, dispatcher, *, assets: Path | None = None, pdf_export=None):
        self.dispatcher = dispatcher
        self.assets = (assets or Path(__file__).with_name("web")).resolve()
        self.token = secrets.token_urlsafe(32)
        from .bam_tracks import BamTrackIndexes
        self.bam_indexes = BamTrackIndexes()
        self.resources: dict[str, LocalResource] = {}
        self._resource_lock = threading.Lock()
        self._logged_resource_change = False
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                # Request paths contain the session capability and must not be logged.
                pass

            def setup(self):
                super().setup()
                self.connection.settimeout(30)

            def _headers(self, code, mime, size, **extra):
                self.send_response(code)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy", CSP)
                if self.close_connection:
                    self.send_header("Connection", "close")
                for k, v in extra.items():
                    self.send_header(k.replace("_", "-"), str(v))
                self.end_headers()

            def _json(self, code, value):
                data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
                try:
                    self._headers(code, "application/json; charset=utf-8", len(data))
                    if self.command != "HEAD":
                        self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    self.close_connection = True

            def _path(self):
                if self.headers.get("Host") != owner.host:
                    return None
                parsed = urlsplit(self.path)
                if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
                    return None
                prefix = "/" + owner.token + "/"
                if not parsed.path.startswith(prefix):
                    return None
                tail = unquote(parsed.path[len(prefix):])
                if "\\" in tail or "\x00" in tail or any(p in ("..", ".") for p in tail.split("/")):
                    return None
                return tail

            def do_HEAD(self):
                self.do_GET()

            def do_GET(self):
                route = self._path()
                if route is None:
                    self._json(404, {"error": "Not found"})
                    return
                if route == "health":
                    self._json(200, {"status": "ready", "application": "NewPat"})
                    return
                if route.startswith("web/"):
                    relative = route[4:] or "index.html"
                    path = (owner.assets / relative).resolve()
                    if not path.is_relative_to(owner.assets) or not path.is_file():
                        self._json(404, {"error": "Not found"})
                        return
                    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                    if path.suffix == ".js":
                        mime = "text/javascript; charset=utf-8"
                    if path.suffix in {".html", ".css", ".json"}:
                        mime += "; charset=utf-8"
                    resource = LocalResource(path, mime, path.name)
                elif route.startswith("resources/"):
                    with owner._resource_lock:
                        resource = owner.resources.get(route[len("resources/"):])
                    if resource is None:
                        self._json(404, {"error": "Not found"})
                        return
                else:
                    self._json(404, {"error": "Not found"})
                    return
                try:
                    with resource.path.open("rb") as stream:
                        info = os.fstat(stream.fileno())
                        if resource.expected_identity is not None and (
                                input_stat_snapshot(info) != resource.handle_identity
                                or input_stat_snapshot(resource.path.stat()) != resource.expected_identity):
                            with owner._resource_lock:
                                if not owner._logged_resource_change:
                                    logging.getLogger(__name__).warning("IGV file identity changed; denied request (HTTP 409).")
                                    owner._logged_resource_change = True
                            self._json(409, {"error": "The selected file changed. Reopen the reference."})
                            return
                        size = info.st_size
                        try:
                            selected = byte_range(self.headers.get("Range"), size)
                        except ValueError:
                            self._headers(416, resource.mime, 0, Content_Range=f"bytes */{size}")
                            return
                        first, last = selected if selected else (0, size - 1)
                        length = max(0, last - first + 1)
                        extra = {"Accept_Ranges": "bytes"}
                        if selected:
                            extra["Content_Range"] = f"bytes {first}-{last}/{size}"
                        if resource.attachment:
                            from urllib.parse import quote
                            extra["Content_Disposition"] = "attachment; filename*=UTF-8''" + quote(resource.name)
                        self._headers(206 if selected else 200, resource.mime, length, **extra)
                        if self.command == "HEAD":
                            return
                        stream.seek(first)
                        while length:
                            chunk = stream.read(min(length, 256 * 1024))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            length -= len(chunk)
                except (FileNotFoundError, PermissionError, IsADirectoryError):
                    self._json(404, {"error": "File unavailable"})
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    pass

            def _receive_pdf(self):
                self.close_connection = True
                if self.headers.get_content_type() != "application/pdf":
                    self._json(415, {"error": {"code": "pdf_required", "message": "PDF required."}})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_PDF_BYTES:
                        self._json(413, {"error": {"code": "pdf_size", "message": "PDF exceeds 512 MiB."}})
                        return
                    header = self.headers.get("X-NewPat-Report", "")
                    if len(header) > 8192:
                        raise DesktopMessageError("pdf_metadata", "Invalid report metadata.")
                    try:
                        params = json.loads(base64.b64decode(header, validate=True))
                    except (ValueError, UnicodeError) as exc:
                        raise DesktopMessageError("pdf_metadata", "Invalid report metadata.") from exc
                    if (not isinstance(params, dict) or set(params) - {"verification", "run_token"} != {"language", "run_id", "kind", "selection"}
                            or not all(isinstance(v, str) for v in params.values())):
                        raise DesktopMessageError("pdf_metadata", "Invalid report metadata.")
                    with tempfile.TemporaryFile() as stream:
                        while length:
                            chunk = self.rfile.read(min(length, 256 * 1024))
                            if not chunk:
                                raise DesktopMessageError("pdf_incomplete", "Incomplete PDF.")
                            stream.write(chunk)
                            length -= len(chunk)
                        result = pdf_export(params, stream)
                    self._json(200, {"result": result})
                except (NewPatError, ValueError, KeyError, OSError) as exc:
                    self._json(400, {"error": _error_payload(exc)})

            def do_POST(self):
                route = self._path()
                if route != "api" and (route != "report-pdf" or pdf_export is None):
                    self.close_connection = True
                    self._json(404, {"error": "Not found"})
                    return
                if self.headers.get("Origin") != owner.origin:
                    self.close_connection = True
                    self._json(403, {"error": "Origin rejected"})
                    return
                if route == "report-pdf":
                    self._receive_pdf()
                    return
                if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                    self.close_connection = True
                    self._json(415, {"error": "JSON required"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_RPC_BYTES:
                        self.close_connection = True
                        self._json(413, {"error": "Request too large"})
                        return
                    payload = json.loads(self.rfile.read(length), parse_constant=_reject_nonfinite_json)
                    _validate_json_depth(payload)
                    if not isinstance(payload, dict) or not isinstance(payload.get("method"), str):
                        raise ValueError("Invalid request")
                    params = payload.get("params", {})
                    if not isinstance(params, dict):
                        raise ValueError("Invalid parameters")
                    identifier = payload.get("id")
                    if identifier is not None and not isinstance(identifier, (str, int)):
                        raise ValueError("Invalid identifier")
                except (ValueError, UnicodeError, RecursionError):
                    self.close_connection = True
                    self._json(400, {"error": {"code": "invalid_request", "message": "Richiesta non valida."}})
                    return
                try:
                    result = owner.dispatcher(payload["method"], params)
                    self._json(200, {"id": identifier, "result": result})
                except (NewPatError, ValueError, KeyError, OSError, RuntimeError) as exc:
                    self._json(200, {"id": identifier, "error": _error_payload(exc)})
                except Exception:
                    logging.getLogger(__name__).exception("Desktop operation failed: %s", payload["method"])
                    self._json(200, {"id": identifier, "error": {"code": "internal_error", "message": "Operazione non riuscita. Consulta il registro dell’applicazione."}})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.host = f"127.0.0.1:{self.httpd.server_port}"
        self.origin = "http://" + self.host
        self.base_url = self.origin + "/" + self.token + "/"
        self.url = self.base_url + "web/index.html"
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="NewPat-local-ui", daemon=True)

    def register(self, path: Path | str, *, mime: str | None = None, attachment=False, expected_identity=None) -> dict:
        path = Path(path).expanduser().resolve(strict=True)
        if not path.is_file():
            raise ValueError("Seleziona un file, non una cartella.")
        handle_identity = None
        if expected_identity is not None:
            # Python 3.12 on Windows reports creation time in stat(path).st_ctime
            # and change time in fstat(fd).st_ctime. Pin both to the same file.
            with path.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                named = path.stat()
                # On other platforms (and once the two Windows calls agree)
                # different change times can indicate a concurrent modification.
                same_timestamp = (named.st_ctime_ns == opened.st_ctime_ns
                                  or (sys.platform == "win32"
                                      and named.st_ctime_ns == getattr(opened, "st_birthtime_ns", None)))
                if (input_stat_snapshot(named) != expected_identity or not os.path.samestat(named, opened)
                        or named.st_size != opened.st_size or named.st_mtime_ns != opened.st_mtime_ns
                        or not same_timestamp):
                    raise ValueError("Il file selezionato è cambiato durante la preparazione di IGV.")
                handle_identity = input_stat_snapshot(opened)
        file_id = secrets.token_urlsafe(24)
        guessed = mime or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        with self._resource_lock:
            self.resources[file_id] = LocalResource(path, guessed, path.name, attachment,
                                                    expected_identity, handle_identity)
        return {"url": self.base_url + "resources/" + file_id, "name": path.name,
                "mime": guessed, "size": path.stat().st_size}

    def start(self):
        self.thread.start()
        return self

    def close(self):
        if self.thread.is_alive():
            self.httpd.shutdown()
            self.thread.join(timeout=5)
        self.httpd.server_close()
        with self._resource_lock:
            self.resources.clear()
        self.bam_indexes.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.close()
