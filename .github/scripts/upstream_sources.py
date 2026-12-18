"""Public release metadata for the read-only NewPat dependency report.

Each adapter returns the observed version or digest plus the identifiers needed
to review it. Never follow a download link learned from a registry.
"""
from __future__ import annotations

import gzip
import hashlib
import http.client
import io
import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from urllib.parse import unquote

CRAN = "https://cran.r-project.org/src/contrib/PACKAGES.gz"
DOCKER = "https://download.docker.com/linux/debian/dists/bookworm/stable/binary-amd64/Packages.gz"
HUB = "https://hub.docker.com/v2/repositories/"
NOBLE = "https://cloud-images.ubuntu.com/releases/noble/"
WINDOWS = "https://www.python.org/downloads/windows/"
WEBVIEW = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/index.json"
MAX_BYTES = 8 * 1024**2
MAX_INDEX = 32 * 1024**2
STABLE = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,8}){1,5}")
SHA = re.compile(r"sha256:[0-9a-f]{64}")
DEB = re.compile(r"[0-9][0-9A-Za-z.+:~\-]{0,125}")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def number(version):
    require(isinstance(version, str) and STABLE.fullmatch(version), "Expected a stable numeric version")
    return tuple(map(int, version.split(".")))


def deb_less(left, right):
    """Use the package manager's own epoch, upstream and revision ordering."""
    require(DEB.fullmatch(left) and DEB.fullmatch(right), "Invalid Debian version")
    result = subprocess.run(["dpkg", "--compare-versions", left, "lt", right],
                            capture_output=True, timeout=5, check=False)
    require(result.returncode in (0, 1) and not result.stderr, "dpkg could not order package versions")
    return result.returncode == 0


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Unexpected registry redirect")


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "NewPat-dependency-review"})
    for attempt in range(3):
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=25) as response:
                require(response.status == 200, "Unexpected metadata response")
                data = response.read(MAX_BYTES + 1)
                require(0 < len(data) <= MAX_BYTES, "Empty or oversized metadata")
                return data
        except urllib.error.HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (OSError, http.client.HTTPException):
            if attempt == 2:
                raise
        time.sleep(2**attempt)


class Metadata:
    """One snapshot per URL, including failures shared by several checks."""

    def __init__(self, read=fetch):
        self.read = read
        # Leave time in the job to persist partial evidence even on widespread outages.
        self.deadline = time.monotonic() + 10 * 60
        self.cache = {}
        self.sources = {}
        self.used = []
        self.indexes = {}

    def get(self, url):
        self.used.append(url)
        if url not in self.cache:
            if time.monotonic() >= self.deadline:
                self.sources[url] = {"error": "Time budget exhausted"}
                raise ValueError("Time budget exhausted")
            try:
                data = self.read(url)
            except (OSError, http.client.HTTPException, ValueError) as error:
                reason = f"HTTP {error.code}" if isinstance(error, urllib.error.HTTPError) else type(error).__name__
                self.sources[url] = {"error": reason}
                self.cache[url] = None
            else:
                self.sources[url] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
                self.cache[url] = data
        if self.cache[url] is None:
            raise ValueError("Metadata unavailable (" + self.sources[url]["error"] + ")")
        return self.cache[url]

    def json(self, url):
        value = json.loads(self.get(url))
        require(isinstance(value, dict), "Invalid metadata document")
        return value

    def packages(self, url, name):
        data = self.get(url)
        if url not in self.indexes:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                raw = stream.read(MAX_INDEX + 1)
            require(len(raw) <= MAX_INDEX, "Package index exceeds size limit")
            packages = {}
            for paragraph in raw.decode("utf-8").replace("\r\n", "\n").split("\n\n"):
                if not paragraph.strip():
                    continue
                pairs = re.findall(r"^(Package|Version|Architecture|SHA256): (.+)$", paragraph, re.M)
                fields = dict(pairs)
                require(len(fields) == len(pairs) and "Package" in fields and "Version" in fields,
                        "Malformed package index")
                packages.setdefault(fields["Package"], []).append(fields)
            self.indexes[url] = packages
        rows = self.indexes[url].get(name)
        require(rows, "Package missing from index")
        return rows


def cran(meta, name):
    rows = meta.packages(CRAN, name)
    require(len(rows) == 1, "Ambiguous CRAN package")
    return rows[0]["Version"], {}


def docker_package(meta, name):
    rows = [r for r in meta.packages(DOCKER, name) if r["Architecture"] == "amd64"]
    require(rows, "No Bookworm amd64 package")
    best = rows[0]
    for row in rows[1:]:
        if deb_less(best["Version"], row["Version"]):
            best = row
    require(re.fullmatch("[0-9a-f]{64}", best["SHA256"]), "Missing package digest")
    return best["Version"], {"sha256": best["SHA256"], "architecture": "amd64"}


def npm(meta, name):
    record = meta.json(f"https://registry.npmjs.org/{name}/latest")
    require(record["name"] == name, "npm package identity mismatch")
    integrity = record["dist"]["integrity"]
    require(re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", integrity), "Missing npm integrity")
    return record["version"], {"integrity": integrity}


def webview(meta):
    versions = meta.json(WEBVIEW)["versions"]
    require(isinstance(versions, list), "Invalid NuGet version index")
    stable = [v for v in versions if STABLE.fullmatch(v)]
    require(stable, "No stable SDK version")
    return max(stable, key=number), {}


def windows_python(meta, current):
    # Source-only maintenance releases must never be offered as Windows embeds.
    versions = re.findall(
        r'href="https://www\.python\.org/ftp/python/(\d+\.\d+\.\d+)/python-\1-embed-amd64\.zip"',
        meta.get(WINDOWS).decode("utf-8"))
    require(versions, "No stable Windows x64 embed")
    same = [v for v in versions if number(v)[:2] == number(current)[:2]]
    latest = max(versions, key=number)
    return latest, {"same_minor": max(same, key=number, default=None),
                    "file": f"python-{latest}-embed-amd64.zip"}


def release(meta, repo):
    value = meta.json(f"https://api.github.com/repos/{repo}/releases/latest")
    require(value["prerelease"] is False and value["draft"] is False, "No stable public release")
    require(value["html_url"] == f"https://github.com/{repo}/releases/tag/" + value["tag_name"],
            "Unexpected GitHub release identity")
    return value


def assets(value, names):
    files = {}
    prefix = value["html_url"].replace("/releases/tag/", "/releases/download/") + "/"
    for name in names:
        matches = [a for a in value["assets"] if a["name"] == name]
        require(len(matches) == 1, "Required release asset missing or ambiguous: " + name)
        row = matches[0]
        require(unquote(row["browser_download_url"]) == prefix + name and row["size"] > 0,
                "Invalid release asset identity")
        require(SHA.fullmatch(row.get("digest") or ""), "No SHA-256 for required release asset")
        files[name] = row["digest"]
    return {"release": value["html_url"], "files": files}


def github(meta, repo, patterns):
    value = release(meta, repo)
    tag = value["tag_name"]
    version = (tag.removeprefix("is-").replace("_", ".") if repo == "jrsoftware/issrc"
               else tag.removeprefix("v"))
    numeric = number(version)
    if repo == "jrsoftware/issrc" and numeric[0] >= 7:
        patterns = ["innosetup-{}-x86.exe"]
    return version, assets(value, [pattern.format(version) for pattern in patterns])


def mac_python(meta, current):
    value = release(meta, "astral-sh/python-build-standalone")
    build = value["tag_name"]
    require(re.fullmatch(r"\d{8}", build), "Invalid standalone build date")
    target = number(current)[:2]
    versions = {}
    for asset in value["assets"]:
        match = re.fullmatch(r"cpython-(\d+\.\d+\.\d+)\+" + build +
                             r"-(aarch64|x86_64)-apple-darwin-install_only\.tar\.gz", asset["name"])
        if match and number(match[1])[:2] == target:
            versions.setdefault(match[1], set()).add(match[2])
    require(versions, "No stable standalone build for the selected Python minor")
    version = max(versions, key=number)
    names = [f"cpython-{version}+{build}-{arch}-apple-darwin-install_only.tar.gz"
             for arch in ("aarch64", "x86_64")]
    return version + "+" + build, assets(value, names)


def guest(meta):
    dates = re.findall(r'href="release-(\d{8})/"', meta.get(NOBLE).decode("utf-8"))
    require(dates, "Missing dated Ubuntu cloud releases")
    date = max(dates)
    sums = meta.get(NOBLE + f"release-{date}/SHA256SUMS").decode("utf-8")
    files = {}
    for arch in ("amd64", "arm64"):
        name = f"ubuntu-24.04-server-cloudimg-{arch}.img"
        matches = re.findall(r"^([0-9a-f]{64}) [ *]" + re.escape(name) + "$", sums, re.M)
        require(len(matches) == 1, "Missing or ambiguous Ubuntu image for " + arch)
        files[name] = "sha256:" + matches[0]
    return date, {"files": files}


def image(record, arches):
    require(SHA.fullmatch(record["digest"]), "Missing image index digest")
    platforms = {}
    for arch in arches:
        entries = [r for r in record["images"] if r["os"] == "linux" and r["architecture"] == arch]
        require(len(entries) == 1 and SHA.fullmatch(entries[0]["digest"]), "Missing Linux image for " + arch)
        platforms[arch] = entries[0]["digest"]
    return record["digest"], {"platforms": platforms}


def image_digest(meta, repo, tag, arches):
    record = meta.json(HUB + repo + "/tags/" + tag)
    require(record["name"] == tag, "Image tag mismatch")
    return image(record, arches)


def r_image(meta, current):
    # Do not rely on order by last push, a movable 'latest' tag or a truncated page.
    tags = {}
    for page in range(1, 11):
        query = "" if page == 1 else f"page={page}&"
        data = meta.json(HUB + "rocker/r-ver/tags?" + query + "page_size=100")
        for record in data["results"]:
            if re.fullmatch(r"\d+\.\d+\.\d+", record["name"]):
                tags[record["name"]] = record
        if data["next"] is None:
            break
    else:
        raise ValueError("Incomplete Docker Hub pagination")
    require(tags, "No stable R image")
    latest = max(tags, key=number)
    same = [v for v in tags if number(v)[:2] == number(current)[:2]]
    minor = max(same, key=number, default=None)
    arches = ("amd64", "arm64")
    digest, details = image(tags[latest], arches)
    if minor:
        details["same_minor_digest"], _ = image(tags[minor], arches)
    return latest, {"digest": digest, "same_minor": minor, **details}
