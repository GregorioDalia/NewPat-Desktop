"""In-process delivery for the isolated installed GUI bench, never shipped.

The external pin comes from stage_upgrade on the review machine. Only the
catalogue and tag replies are synthesized. Manifests and packages come from
the reviewed directory and still go through the installed UpdateClient.
"""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from urllib.response import addinfourl

from newpat import __version__, updates
from newpat.repository import REPOSITORY, REPOSITORY_ID, REPOSITORY_INFO_URL
from newpat.updates import UpdateError, _required, _unique_object, _validated_asset


def _file(path):
    _required(not any(updates._is_link(part) for part in (path, *path.parents))
              and path.is_file(), f"Missing or linked trial file: {path.name}")
    return path


def _metadata(path, limit, pin=None):
    with _file(path).open("rb") as stream:
        raw = stream.read(limit + 1)
    _required(0 < len(raw) <= limit, f"Invalid metadata size: {path.name}")
    if pin is not None:
        _required(sha256(raw).hexdigest() == pin, f"Wrong SHA-256: {path.name}")
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError) as exc:
        raise UpdateError(f"Invalid JSON: {path.name}") from exc
    _required(isinstance(data, dict), f"Invalid metadata: {path.name}")
    return data, raw


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value)


def _index(directory, pin, version, commit):
    _required(_digest(pin), "Supply the trial SHA-256 recorded separately during staging")
    data, _ = _metadata(directory / "trial.json", updates.MANIFEST_LIMIT, pin)
    _required(data.keys() == {"scope", "publication_authorized", "channel", "before", "after", "feeds"}
              and data["scope"] == "offline-trial-only" and data["publication_authorized"] is False
              and data["channel"] in ("stable", "testing"), "Expected a staged offline trial")
    start, target = data["before"], data["after"]
    fields = {"version", "source_commit", "build_run_id", "installer_manifest_sha256"}
    for build, expected in ((start, fields | {"macos_scientific_sha256"}), (target, fields)):
        _required(isinstance(build, dict) and build.keys() == expected
                  and updates.version_key(build["version"])[0] >= 1
                  and updates.version_key(build["version"])[3] == 3
                  and type(build["build_run_id"]) is int and build["build_run_id"] > 0
                  and isinstance(build["source_commit"], str)
                  and re.fullmatch("[a-f0-9]{40}", build["source_commit"])
                  and _digest(build["installer_manifest_sha256"]), "Invalid trial build")
    mac = start["macos_scientific_sha256"]
    _required(isinstance(mac, dict) and mac.keys() == {"arm64", "x86_64"}
              and all(map(_digest, mac.values())), "Invalid Mac archive identities")
    _required((start["version"], start["source_commit"]) == (version, commit)
              and updates.version_key(version) < updates.version_key(target["version"])
              and commit != target["source_commit"] and start["build_run_id"] != target["build_run_id"]
              and start["installer_manifest_sha256"] != target["installer_manifest_sha256"],
              "Trial does not match the installed start or a distinct newer build")
    return data


class TrialTransport:
    """A closed GET map. Unknown requests fail locally without a network fallback."""

    def __init__(self, directory: Path, expected_sha256: str, *, current_version: str, source_commit: str):
        directory = Path(directory).absolute()
        trial = _index(directory, expected_sha256, current_version, source_commit)
        self.before = trial["before"]
        target, channel = trial["after"], trial["channel"]
        version, source = target["version"], target["source_commit"]
        tag = "v" + version
        base = f"{updates.WEB}/releases/download/{tag}/"
        groups = {}
        for platform in updates.PLATFORMS:
            groups.setdefault(updates.manifest_filename(platform, version), set()).add(platform)
        feeds = trial["feeds"]
        _required(isinstance(feeds, dict) and feeds.keys() == groups.keys()
                  and all(map(_digest, feeds.values())), "Missing or unexpected trial feed")
        self._data = {}
        self._packages = {}
        assets = []

        def descriptor(name, size, digest):
            return dict(name=name, size=size, digest="sha256:" + digest,
                        browser_download_url=base + name, state="uploaded")

        for name, members in groups.items():
            feed, raw = _metadata(directory / name, updates.MANIFEST_LIMIT, feeds[name])
            _required(feed.get("version") == version and feed.get("source_commit") == source
                      and feed.get("channel") == channel and feed.get("release_tag") == tag
                      and isinstance(feed.get("assets"), list) and len(feed["assets"]) == len(members),
                      "Trial feed disagrees with the target build")
            decoded = [_validated_asset(entry, version, tag) for entry in feed["assets"]]
            _required({item.platform for item in decoded} == members, "Unexpected trial platforms")
            self._data[base + name] = raw
            assets.append(descriptor(name, len(raw), feeds[name]))
            for item in decoded:
                # Names are canonical for this platform/version. Never treat a URL as a path.
                package = _file(directory / item.name)
                _required(package.stat().st_size == item.size, "Wrong staged package size")
                self._packages[item.url] = package
                assets.append(descriptor(item.name, item.size, item.sha256))
        release = dict(id=target["build_run_id"], tag_name=tag, draft=False, prerelease=channel == "testing",
                       published_at="2000-01-01T00:00:00Z", html_url=f"{updates.WEB}/releases/tag/{tag}",
                       assets=assets)
        replies = {
            REPOSITORY_INFO_URL: dict(id=int(REPOSITORY_ID), full_name=REPOSITORY),
            f"{updates.API}/releases?per_page=100&page=1": [release],
            f"{updates.API}/git/ref/tags/{tag}": dict(ref="refs/tags/" + tag, object=dict(type="commit", sha=source)),
        }
        self._data.update({url: json.dumps(value).encode() for url, value in replies.items()})

    def __call__(self, request, *, timeout):
        url = request.full_url
        _required(request.get_method() == "GET" and request.data is None, "Only trial GETs are allowed")
        if url in self._data:
            stream = BytesIO(self._data[url])
            size = len(self._data[url])
        elif url in self._packages:
            package = _file(self._packages[url])
            size = package.stat().st_size
            stream = package.open("rb")
        else:
            raise UpdateError("Request outside the staged trial", status="offline")
        return addinfourl(stream, {"Content-Length": str(size)}, url, code=200)


def installed_transport(project_dir: Path, directory: Path, expected_sha256: str) -> TrialTransport:
    """Bind the lab transport to the starting installation before opening a window."""
    platform = updates.detect_platform()
    if platform == "windows-x86_64":
        from newpat.update_handoff import windows_installation_platform
        platform = windows_installation_platform(project_dir)
    mac = platform.startswith("darwin-")
    filename = "macos-manifest.json" if mac else "installer-manifest.json"
    manifest, raw = _metadata(project_dir / ".distribution" / filename, 8 * 1024**2)
    _required(manifest.get("version") == __version__, "Installed version differs from the running GUI")
    transport = TrialTransport(directory, expected_sha256, current_version=__version__,
                               source_commit=manifest.get("source_commit"))
    if mac:
        arch = platform.removeprefix("darwin-")
        asset = manifest.get("scientific_asset")
        _required(manifest.get("architecture") == arch and manifest.get("provider") == "lima"
                  and isinstance(asset, dict)
                  and asset.get("sha256") == transport.before["macos_scientific_sha256"][arch],
                  "Wrong installed Mac runtime, architecture or archive")
    else:
        _required(sha256(raw).hexdigest() == transport.before["installer_manifest_sha256"],
                  "Installed manifest differs from the reviewed build")
    return transport
