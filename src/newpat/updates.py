"""Discover and download official releases without installing or executing them.

HTTPS and release metadata establish provenance; hashes detect incomplete or changed
downloads. These checks do not claim that an executable has a code-signing certificate.
"""
from __future__ import annotations

from contextlib import contextmanager, suppress
from dataclasses import dataclass
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import platform as host_platform
import re
import stat
import sys
import tempfile
import threading
import time
from typing import Callable, Iterator
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from newpat import __version__
from newpat.errors import NewPatError
from newpat.repository import REPOSITORY, REPOSITORY_ID, REPOSITORY_INFO_URL, release_urls
from newpat.branding import PRODUCT_NAME, TECHNICAL_PRODUCT_ID, windows_complete_filename, windows_feed_filename


API = f"https://api.github.com/repos/{REPOSITORY}"
WEB = f"https://github.com/{REPOSITORY}"
UPDATER_VERSION = 2
PLATFORMS = frozenset({"windows-x86_64", "windows-zip-x86_64", "windows-bootstrap-x86_64",
                       "linux-x86_64", "darwin-arm64", "darwin-x86_64"})
MAX_ASSET_SIZE = 2**31 - 1
JSON_LIMIT = 2 * 1024 * 1024
MANIFEST_LIMIT = 128 * 1024
_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:(a|b|rc)(0|[1-9][0-9]*))?\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
_HOSTS = frozenset({"api.github.com", "github.com", "release-assets.githubusercontent.com",
                    "objects.githubusercontent.com", "github-releases.githubusercontent.com",
                    "github-production-release-asset-2e65be.s3.amazonaws.com"})


class UpdateError(NewPatError):
    def __init__(self, message: str, *, status: str = "invalid_metadata"):
        super().__init__(message)
        self.status = status


class _MetadataTooLarge(UpdateError):
    """Only a release list can be retried in smaller pages."""


def version_key(version: str) -> tuple[int, int, int, int, int]:
    """Compare the supported numeric release/a/b/rc versions, without dependencies."""
    match = _VERSION.fullmatch(version) if isinstance(version, str) and len(version) <= 80 else None
    if not match:
        raise UpdateError(f"Versione {PRODUCT_NAME} non riconosciuta.")
    major, minor, patch, phase, number = match.groups()
    return int(major), int(minor), int(patch), {"a": 0, "b": 1, "rc": 2, None: 3}[phase], int(number or 0)


def detect_platform() -> str:
    machine = host_platform.machine().lower()
    if sys.platform == "darwin" and machine in {"arm64", "x86_64"}:
        return "darwin-" + machine
    if machine in {"amd64", "x86_64"} and sys.platform in {"win32", "linux"}:
        return "windows-x86_64" if sys.platform == "win32" else "linux-x86_64"
    raise UpdateError("Aggiornamenti disponibili per Windows/Linux x86_64 e macOS Intel/Apple Silicon.",
                      status="unsupported_platform")


def manifest_filename(platform: str, version: str = __version__) -> str:
    if platform == "windows-zip-x86_64":
        return windows_feed_filename("zip", version)
    if platform == "windows-bootstrap-x86_64":
        return windows_feed_filename("bootstrap", version)
    return "update-manifest-macos.json" if platform.startswith("darwin-") else "update-manifest.json"


def _installer_name(version: str, platform: str) -> str:
    version_key(version)
    if platform == "windows-x86_64":
        return "NewPat-Setup.exe"
    if platform == "windows-zip-x86_64":
        return windows_complete_filename(version)
    if platform == "windows-bootstrap-x86_64":
        return f"NewPat-{version}-Windows-payload.zip"
    if platform == "linux-x86_64":
        debian_version = re.sub(r"(a|b|rc)([0-9]+)$", r"~\1\2", version)
        return f"newpat-desktop_{debian_version}_amd64.deb"
    if platform in {"darwin-arm64", "darwin-x86_64"}:
        return f"NewPat-{version}-macos-{platform.removeprefix('darwin-')}.pkg"
    raise UpdateError("Piattaforma aggiornamenti non supportata.", status="unsupported_platform")


@dataclass(frozen=True)
class UpdateAsset:
    platform: str
    name: str
    size: int
    sha256: str
    url: str


@dataclass(frozen=True)
class UpdateOffer:
    version: str
    release_tag: str
    channel: str
    source_commit: str
    minimum_updater_version: int
    asset: UpdateAsset
    release_notes_url: str

    @property
    def asset_name(self) -> str:
        return self.asset.name

    @property
    def size(self) -> int:
        return self.asset.size

    @property
    def release_url(self) -> str:
        return self.release_notes_url


@dataclass(frozen=True)
class UpdateCheck:
    status: str
    message: str
    offer: UpdateOffer | None = None


def _transport_url(url: str) -> None:
    try:
        parts = urlsplit(url)
        valid = (parts.scheme == "https" and parts.hostname in _HOSTS
                 and parts.port in {None, 443} and not parts.username and not parts.password
                 and not parts.fragment and not any(char.isspace() or ord(char) == 127 for char in url))
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise UpdateError("Download interrotto: indirizzo HTTPS non autorizzato.")


class _SafeRedirectHandler(HTTPRedirectHandler):
    max_redirections = 5
    max_repeats = 2

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        destination = urljoin(req.full_url, newurl)
        _transport_url(destination)
        return super().redirect_request(req, fp, code, msg, headers, destination)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise UpdateError("Metadati aggiornamento non validi: chiavi duplicate.")
        result[key] = value
    return result


def _required(condition: bool, message: str) -> None:
    if not condition:
        raise UpdateError(message)


def _validated_asset(data: object, version: str, tag: str) -> UpdateAsset:
    _required(isinstance(data, dict) and data.keys() == {"platform", "name", "size", "sha256", "url"},
              "Descrizione del pacchetto di aggiornamento non valida.")
    platform = data["platform"]
    _required(isinstance(platform, str) and platform in PLATFORMS, "Piattaforma del pacchetto non valida.")
    name = data["name"]
    _required(name == _installer_name(version, platform), "Nome del pacchetto diverso dalla versione dichiarata.")
    _required(type(data["size"]) is int and 0 < data["size"] <= MAX_ASSET_SIZE,
              "Dimensione del pacchetto non valida.")
    _required(isinstance(data["sha256"], str) and bool(_HASH.fullmatch(data["sha256"])),
              "Checksum del pacchetto non valido.")
    _required(data["url"] in release_urls(f"/releases/download/{tag}/{name}"), f"Il pacchetto non appartiene alla release {PRODUCT_NAME} dichiarata.")
    return UpdateAsset(platform, name, data["size"], data["sha256"], data["url"])


def _validate_offer(offer: UpdateOffer) -> None:
    _required(isinstance(offer, UpdateOffer), "Offerta di aggiornamento non valida.")
    version_key(offer.version)
    _required(offer.release_tag == "v" + offer.version, "Tag aggiornamento non valido.")
    _required(isinstance(offer.channel, str) and offer.channel in {"stable", "testing"}, "Canale aggiornamento non valido.")
    _required(isinstance(offer.source_commit, str) and bool(_COMMIT.fullmatch(offer.source_commit)),
              "Commit aggiornamento non valido.")
    _required(type(offer.minimum_updater_version) is int and 0 < offer.minimum_updater_version <= UPDATER_VERSION,
              "Questa release richiede un programma di aggiornamento piu' recente.")
    _required(offer.release_notes_url in release_urls(f"/releases/tag/{offer.release_tag}"),
              "Indirizzo delle note di release non valido.")
    _required(isinstance(offer.asset, UpdateAsset), "Pacchetto aggiornamento non valido.")
    _validated_asset(vars(offer.asset), offer.version, offer.release_tag)


class DownloadTransfer:
    """Own the temporary file independently of a possibly blocked HTTP reader."""

    def __init__(self):
        self._lock = threading.Lock()
        self._closed = False
        self._partial = None

    def close(self):
        # A daemon HTTP handler may not return before the native process exits.
        # Release the file synchronously without waiting for another network read.
        with self._lock:
            self._closed = True
            self._discard()

    def _discard(self):
        stream, self._partial = self._partial, None
        if stream is not None:
            with suppress(OSError):
                stream.close()
            with suppress(OSError):
                Path(stream.name).unlink(missing_ok=True)

    def _check_open(self):
        if self._closed:
            raise UpdateError("Download interrotto alla chiusura dell’applicazione.", status="offline")

    def _write(self, chunk):
        with self._lock:
            self._check_open()
            self._partial.write(chunk)

    @contextmanager
    def stage(self, destination: Path):
        with self._lock:
            self._check_open()
            _required(self._partial is None, "Download già in corso.")
            stream = tempfile.NamedTemporaryFile(
                mode="wb", prefix=destination.name + ".newpat-", suffix=".part",
                dir=destination.parent, delete=False)
            self._partial = stream
        try:
            yield self._write
            with self._lock:
                self._check_open()
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                _safe_directory(destination.parent)
                _regular_or_missing(destination)
                os.replace(stream.name, destination)
                self._partial = None
        finally:
            with self._lock:
                if self._partial is stream:
                    self._discard()


def download_in_session(client, offer: UpdateOffer, directory: Path, **options) -> Path:
    """Only call under the exclusive update_session shared by GUI and CLI."""
    # The lock rules out another NewPat transfer. Recover only our package's
    # marked temporary files after a hard process exit, never arbitrary .part files.
    if directory.is_dir() and offer.asset.name == _installer_name(offer.version, offer.asset.platform):
        folder = _safe_directory(directory)
        pattern = re.compile(re.escape(offer.asset.name) + r"\.newpat-[a-z0-9_]{8}\.part")
        for candidate in folder.iterdir():
            if pattern.fullmatch(candidate.name):
                with suppress(OSError):
                    info = candidate.lstat()
                    if (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                            and (not hasattr(os, "getuid") or info.st_uid == os.getuid())):
                        candidate.unlink()
    return client.download(offer, directory, **options)


class UpdateClient:
    """Public GitHub reads only; no account, telemetry or scientific inputs are sent."""

    def __init__(self, *, opener=None, timeout: float = 5.0, check_budget: float = 15.0,
                 max_pages: int | None = None, max_manifests: int = 10, clock: Callable[[], float] = time.monotonic,
                 transfer: DownloadTransfer | None = None):
        self._transfer = transfer or DownloadTransfer()
        self._open = opener or build_opener(_SafeRedirectHandler()).open
        self.timeout, self.check_budget = timeout, check_budget
        self.max_pages, self.max_manifests, self.clock = max_pages, max_manifests, clock

    def _request(self, url: str, *, deadline: float | None = None):
        _transport_url(url)
        timeout = self.timeout
        if deadline is not None:
            timeout = min(timeout, deadline - self.clock())
            if timeout <= 0:
                raise UpdateError("Controllo aggiornamenti incompleto: tempo disponibile esaurito.", status="incomplete")
        request = Request(url, headers={"User-Agent": f"NewPat-Updater/{UPDATER_VERSION}", "Accept": "application/vnd.github+json"
                                       if urlsplit(url).hostname == "api.github.com" else "application/octet-stream",
                                       "Accept-Encoding": "identity", "X-GitHub-Api-Version": "2022-11-28"})
        try:
            response = self._open(request, timeout=timeout)
            try:
                _transport_url(response.geturl())
            except BaseException:
                response.close()
                raise
            return response
        except HTTPError as exc:
            headers = exc.headers or {}
            limited = exc.code == 429 or (exc.code == 403 and
                      (headers.get("X-RateLimit-Remaining") == "0" or headers.get("Retry-After")))
            if limited:
                raise UpdateError("GitHub ha limitato temporaneamente le richieste. Riprovare piu' tardi.",
                                  status="rate_limited") from exc
            raise UpdateError(f"GitHub non ha reso disponibile il file richiesto (HTTP {exc.code}). Riprovare piu' tardi.",
                              status="offline") from exc
        except (URLError, OSError, TimeoutError, HTTPException) as exc:
            raise UpdateError("Impossibile contattare GitHub. Verificare la connessione e riprovare.", status="offline") from exc

    def _json(self, url: str, *, deadline: float, limit: int = JSON_LIMIT):
        try:
            with self._request(url, deadline=deadline) as response:
                chunks = []
                size = 0
                read = getattr(response, "read1", response.read)
                while True:
                    if self.clock() > deadline:
                        raise UpdateError("Controllo aggiornamenti incompleto: tempo disponibile esaurito.", status="incomplete")
                    chunk = read(min(65536, limit + 1 - size))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > limit:
                        raise _MetadataTooLarge("Metadati di aggiornamento troppo grandi.")
                content = b"".join(chunks)
            if self.clock() > deadline:
                raise UpdateError("Controllo aggiornamenti incompleto: tempo disponibile esaurito.", status="incomplete")
            return json.loads(content.decode("utf-8"), object_pairs_hook=_unique_object)
        except UpdateError:
            raise
        except (UnicodeError, ValueError, RecursionError) as exc:
            raise UpdateError("Metadati di aggiornamento non leggibili.") from exc
        except (OSError, URLError, TimeoutError, HTTPException) as exc:
            raise UpdateError("La connessione a GitHub e' stata interrotta. Riprovare.", status="offline") from exc

    def _repository(self, deadline: float) -> str:
        # Resolve the immutable ID before constructing repository, tag and asset URLs.
        info = self._json(REPOSITORY_INFO_URL, deadline=deadline)
        _required(isinstance(info, dict) and info.get("id") == int(REPOSITORY_ID)
                  and info.get("full_name") == REPOSITORY,
                  "Identità della repository GitHub ufficiale non verificata.")
        return info["full_name"]

    def _releases(self, api: str, deadline: float) -> Iterator[dict]:
        # GitHub orders by publication history, not by numeric version. Exhaust
        # the catalogue under the original time budget before offering anything.
        requests = 0

        def read_page(size: int, number: int) -> list[dict]:
            nonlocal requests
            if self.max_pages is not None and requests >= self.max_pages:
                raise UpdateError("Controllo aggiornamenti incompleto: elenco delle release troppo esteso.",
                                  status="incomplete")
            requests += 1
            items = self._json(f"{api}/releases?per_page={size}&page={number}", deadline=deadline)
            _required(isinstance(items, list) and len(items) <= size and all(isinstance(item, dict) for item in items),
                      "Elenco delle release non valido.")
            return items

        changed = "Controllo aggiornamenti incompleto: elenco delle release cambiato."
        offset = 0
        per_page = 100
        previous_id = None
        seen_ids: set[int] = set()
        while True:
            try:
                batch = read_page(per_page, offset // per_page + 1)
            except _MetadataTooLarge:
                # Asset-heavy releases can exceed the JSON bound. Use divisors
                # so the first unread item is still at the same absolute offset.
                if per_page == 1:
                    raise
                per_page = {100: 50, 50: 25, 25: 5, 5: 1}[per_page]
                continue
            # Reordering can repeat an ID several pages later and silently skip
            # a newer release. Never offer a candidate from a partial catalogue.
            for item in batch:
                release_id = item.get("id")
                if type(release_id) is int:
                    if release_id in seen_ids:
                        raise UpdateError(changed, status="incomplete")
                    seen_ids.add(release_id)
            if offset:
                # Deletion can move an unread release onto the preceding page
                # without a duplicate. Recheck its last position after reading
                # the next page, even if empty or resized after a large response.
                boundary = read_page(1, offset)
                current_id = boundary[0].get("id") if boundary else None
                if type(previous_id) is not int or type(current_id) is not int or current_id != previous_id:
                    raise UpdateError(changed, status="incomplete")
            yield from batch
            if len(batch) < per_page:
                return
            previous_id = batch[-1].get("id")
            offset += per_page

    def _verify_source(self, api: str, tag: str, source: str, deadline: float) -> None:
        record = self._json(f"{api}/git/ref/tags/{tag}", deadline=deadline)
        _required(isinstance(record, dict) and record.get("ref") == f"refs/tags/{tag}",
                  "Il tag della release non e' verificabile.")
        for _ in range(4):
            obj = record.get("object") if isinstance(record, dict) else None
            _required(isinstance(obj, dict) and isinstance(obj.get("sha"), str)
                      and bool(_COMMIT.fullmatch(obj["sha"])), "Riferimento sorgente della release non valido.")
            if obj.get("type") == "commit":
                _required(obj["sha"] == source, "Il tag della release non corrisponde ai sorgenti dichiarati.")
                return
            _required(obj.get("type") == "tag", "Il tag della release non identifica un commit.")
            record = self._json(f"{api}/git/tags/{obj['sha']}", deadline=deadline)
        raise UpdateError("Il tag della release contiene troppi riferimenti indiretti.")

    def _manifest(self, release: dict, version: str, platform: str, repository: str, deadline: float) -> UpdateOffer | None:
        tag = "v" + version
        web = f"https://github.com/{repository}"
        assets = release.get("assets")
        _required(isinstance(assets, list) and all(isinstance(asset, dict) for asset in assets),
                  "Elenco dei pacchetti della release non valido.")
        descriptors = [asset for asset in assets if asset.get("name") == manifest_filename(platform, version)]
        if not descriptors:
            return None
        _required(len(descriptors) == 1, "Manifest di aggiornamento duplicato.")
        descriptor = descriptors[0]
        url = f"{web}/releases/download/{tag}/{manifest_filename(platform, version)}"
        _required(descriptor.get("browser_download_url") == url and descriptor.get("state") == "uploaded"
                  and type(descriptor.get("size")) is int and 0 < descriptor["size"] <= MANIFEST_LIMIT,
                  "Manifest di aggiornamento non disponibile o estraneo alla release.")
        data = self._json(url, deadline=deadline, limit=MANIFEST_LIMIT)
        required = {"schema_version", "product", "version", "release_tag", "channel", "source_commit",
                    "minimum_updater_version", "assets", "release_notes_url"}
        _required(isinstance(data, dict) and data.keys() == required and type(data["schema_version"]) is int
                  and data["schema_version"] == 1 and data["product"] == TECHNICAL_PRODUCT_ID,
                  "Formato del manifest di aggiornamento non supportato.")
        _required(data["version"] == version and data["release_tag"] == tag, "Versione del manifest diversa dalla release.")
        expected_channel = "testing" if release["prerelease"] else "stable"
        _required(data["channel"] == expected_channel, "Canale del manifest diverso dalla release GitHub.")
        _required(expected_channel == "testing" or version_key(version)[3] == 3,
                  "Una versione preliminare non puo' appartenere al canale stabile.")
        source = data["source_commit"]
        _required(isinstance(source, str) and bool(_COMMIT.fullmatch(source)), "Commit sorgente non valido.")
        minimum = data["minimum_updater_version"]
        _required(type(minimum) is int and minimum > 0, "Versione minima dell'updater non valida.")
        _required(data["release_notes_url"] in release_urls(f"/releases/tag/{tag}"), "Note di release non appartenenti al progetto.")
        _required(isinstance(data["assets"], list) and 0 < len(data["assets"]) <= len(PLATFORMS),
                  "Pacchetti nel manifest non validi.")
        decoded = [_validated_asset(asset, version, tag) for asset in data["assets"]]
        _required(len({asset.platform for asset in decoded}) == len(decoded), "Piattaforma duplicata nel manifest.")
        for asset in decoded:
            published = [item for item in assets if item.get("name") == asset.name]
            _required(len(published) == 1 and published[0].get("state") == "uploaded"
                      and published[0].get("browser_download_url") == f"{web}/releases/download/{tag}/{asset.name}"
                      and type(published[0].get("size")) is int and published[0]["size"] == asset.size,
                      "Il pacchetto pubblicato non corrisponde al manifest.")
            if published[0].get("digest") is not None:
                _required(published[0]["digest"] == "sha256:" + asset.sha256,
                          "Il checksum pubblicato da GitHub non corrisponde al manifest.")
        selected = next((asset for asset in decoded if asset.platform == platform), None)
        if selected is None:
            return None
        if minimum > UPDATER_VERSION:
            raise UpdateError(f"Una nuova release richiede un updater piu' recente. Consultare le release ufficiali {PRODUCT_NAME}.",
                              status="unsupported_updater")
        self._verify_source(f"https://api.github.com/repos/{repository}", tag, source, deadline)
        return UpdateOffer(version, tag, expected_channel, source, minimum, selected, release["html_url"])

    def check(self, current_version: str, channel: str, platform: str) -> UpdateCheck:
        try:
            current = version_key(current_version)
            _required(isinstance(channel, str) and channel in {"stable", "testing"}, "Canale aggiornamenti non valido.")
            _required(isinstance(platform, str) and platform in PLATFORMS, "Piattaforma aggiornamenti non supportata.")
            feed = manifest_filename(platform, current_version)
            deadline = self.clock() + self.check_budget
            candidates = []
            had_managed_release = False
            newer_published = False
            repository = self._repository(deadline)
            for release in self._releases(f"https://api.github.com/repos/{repository}", deadline):
                if release.get("draft") is True or not release.get("published_at"):
                    continue
                _required(release.get("draft") is False and type(release.get("prerelease")) is bool,
                          "Stato della release GitHub non valido.")
                tag = release.get("tag_name")
                if (not isinstance(tag, str) or len(tag) > 81 or not tag.startswith("v")
                        or not _VERSION.fullmatch(tag[1:])):
                    continue
                if channel == "stable" and release["prerelease"]:
                    continue
                _required(release.get("html_url") == f"https://github.com/{repository}/releases/tag/{tag}", "Release appartenente a un altro progetto.")
                # A published version may lack the feed for this installation.
                # Its existence still rules out reporting this client as current.
                key = version_key(tag[1:])
                if key > current:
                    newer_published = True
                has_manifest = isinstance(release.get("assets"), list) and any(
                    isinstance(asset, dict) and asset.get("name") == feed for asset in release["assets"])
                if not has_manifest:
                    continue
                had_managed_release = True
                if key > current:
                    candidates.append((key, tag[1:], release))
                    # Keep one extra entry to distinguish an exhausted search
                    # from a manifest budget exceeded, even in a long catalogue.
                    candidates.sort(key=lambda item: item[0], reverse=True)
                    del candidates[self.max_manifests + 1:]
            if self.clock() > deadline:
                raise UpdateError("Controllo aggiornamenti incompleto: tempo disponibile esaurito.", status="incomplete")
            for index, (_, version, release) in enumerate(candidates):
                if index >= self.max_manifests:
                    raise UpdateError("Controllo aggiornamenti incompleto: troppe release da verificare.", status="incomplete")
                offer = self._manifest(release, version, platform, repository, deadline)
                if offer:
                    return UpdateCheck("available", f"{PRODUCT_NAME} {offer.version} disponibile nel canale {offer.channel}.", offer)
            if had_managed_release and not newer_published:
                return UpdateCheck("up_to_date", "Non risultano versioni piu' recenti nel canale selezionato.")
            return UpdateCheck("no_eligible_release", "Nessuna release con aggiornamento compatibile per questo sistema nel canale selezionato.")
        except UpdateError as exc:
            return UpdateCheck(exc.status, str(exc))

    def download(self, offer: UpdateOffer, directory: Path,
                 progress: Callable[[int, int], None] | None = None) -> Path:
        """Return only a complete verified package; a failed download preserves old cache."""
        _validate_offer(offer)
        destination_dir = _safe_directory(directory)
        destination = destination_dir / offer.asset.name
        _regular_or_missing(destination)
        if destination.is_file() and _file_matches(destination, offer.asset):
            if progress:
                progress(offer.asset.size, offer.asset.size)
            return destination
        try:
            with self._transfer.stage(destination) as write, self._request(offer.asset.url) as response:
                content_length = response.headers.get("Content-Length")
                if content_length is not None:
                    _required(isinstance(content_length, str) and len(content_length) <= 20
                              and bool(re.fullmatch(r"[0-9]+", content_length)) and int(content_length) == offer.asset.size,
                              "Dimensione del download diversa dal manifest.")
                digest = hashlib.sha256()
                count = 0
                if progress:
                    progress(0, offer.asset.size)
                while chunk := response.read(1024 * 1024):
                    count += len(chunk)
                    _required(count <= offer.asset.size, "Il download supera la dimensione dichiarata.")
                    write(chunk)
                    digest.update(chunk)
                    if progress:
                        progress(count, offer.asset.size)
                _required(count == offer.asset.size, "Download incompleto: dimensione non corrispondente.")
                _required(digest.hexdigest() == offer.asset.sha256,
                          "Checksum del download non corrispondente. Il file non verra' utilizzato.")
            return destination
        except UpdateError:
            raise
        except (OSError, URLError, TimeoutError, HTTPException) as exc:
            raise UpdateError("Download interrotto o file non scrivibile. Nessun aggiornamento e' stato avviato.", status="offline") from exc


def _is_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _safe_directory(directory: Path) -> Path:
    path = Path(directory).expanduser().absolute()
    _required(".." not in path.parts, "La cartella aggiornamenti non puo' contenere attraversamenti '..'.")
    try:
        for parent in [*reversed(path.parents), path]:
            _required(not _is_link(parent), "La cartella aggiornamenti non puo' attraversare collegamenti o junction.")
            _required(not parent.exists() or parent.is_dir(), "La destinazione aggiornamenti non e' una cartella.")
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        for parent in [*reversed(path.parents), path]:
            _required(not _is_link(parent), "La cartella aggiornamenti e' stata sostituita con un collegamento.")
        return path
    except OSError as exc:
        raise UpdateError("Cartella degli aggiornamenti non disponibile o non scrivibile.") from exc


def _regular_or_missing(path: Path) -> None:
    _required(not _is_link(path), "Il file dell'aggiornamento non puo' essere un collegamento.")
    _required(not path.exists() or path.is_file(), "La destinazione del pacchetto non e' un file regolare.")


def _file_matches(path: Path, asset: UpdateAsset) -> bool:
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            _required(stat.S_ISREG(info.st_mode), "Il pacchetto salvato non e' un file regolare.")
            # The Linux installer requires a single link, even when the bytes match.
            if info.st_size != asset.size or (asset.platform == "linux-x86_64" and info.st_nlink != 1):
                return False
            return hashlib.file_digest(stream, "sha256").hexdigest() == asset.sha256
    except OSError as exc:
        raise UpdateError("Impossibile verificare il pacchetto gia' scaricato.") from exc
