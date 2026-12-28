"""Report upstream changes to NewPat's pinned inputs. Never edit or install them."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from datetime import datetime, timezone
from functools import partial
import hashlib
import json
from pathlib import Path
import re
import subprocess
from typing import Callable, NamedTuple
import zlib

import upstream_sources as upstream
from upstream_sources import number, require

ROOT = Path(__file__).resolve().parents[2]
SCIENCE = "docker/scientific-runtime/Dockerfile"
R_PACKAGES = "docker/scientific-runtime/r-packages.tsv"
WSL = "installer/runtime/Dockerfile"
MAC = "installer/macos/dependencies.json"
GUEST = "src/newpat/macos_runtime.py"
WINDOWS = "scripts/distribution_support.py"
WEBVIEW = "src/newpat/desktop/native/windows/dependencies.json"
COMPILER = ".github/scripts/install_inno.ps1"
SCANNERS = ".github/scripts/security_inventory.py"
VENDOR = "src/newpat/desktop/web/vendor/"
DOCKER_ARGS = {"docker-ce": "DOCKER_ENGINE_VERSION", "docker-ce-cli": "DOCKER_ENGINE_VERSION",
               "containerd.io": "CONTAINERD_VERSION", "docker-buildx-plugin": "BUILDX_VERSION",
               "docker-compose-plugin": "COMPOSE_VERSION"}
SCOPE = ("Source pins and public metadata only. Every change needs review before adoption. "
         "Host software, unpinned system packages and transitive dependencies require installed inventories.")


class Pin(NamedTuple):
    name: str
    current: str
    path: str
    lookup: Callable
    policy: str = "version"
    identity: dict | None = None


def one(pattern, text):
    matches = re.findall(pattern, text, re.M)
    require(len(matches) == 1, "Missing or ambiguous source pin: " + pattern)
    return matches[0]


def literal(text, name):
    """Read data literals without importing the client or the release machinery."""
    nodes = [node for node in ast.parse(text).body if isinstance(node, ast.Assign)
             and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)]
    require(len(nodes) == 1, "Missing or ambiguous source constant: " + name)
    return ast.literal_eval(nodes[0].value)


def pins(root):
    def read(path):
        return (root / path).read_text(encoding="utf-8")

    def github(repo, *names):
        return partial(upstream.github, repo=repo, patterns=names)

    science = read(SCIENCE)
    r, digest = one(r"^FROM rocker/r-ver:([0-9.]+)@(sha256:[0-9a-f]{64}) AS base$", science)
    yield Pin("R (rocker/r-ver)", r, SCIENCE, partial(upstream.r_image, current=r), "minor")
    yield Pin("rocker/r-ver:" + r, digest, SCIENCE, partial(
        upstream.image_digest, repo="rocker/r-ver", tag=r, arches=("amd64", "arm64")), "digest")
    sam = one(r"^ARG SAMTOOLS_VERSION=([0-9.]+)$", science)
    sam_hash = one(r"^ARG SAMTOOLS_SHA256=([0-9a-f]{64})$", science)
    yield Pin("samtools + HTSlib", sam, SCIENCE, github("samtools/samtools", "samtools-{}.tar.bz2"),
              identity={"files": {f"samtools-{sam}.tar.bz2": "sha256:" + sam_hash}})
    codec = one(r"^ARG LIBDEFLATE_VERSION=([0-9]+\.[0-9]+(?:\.[0-9]+)?)$", science)
    codec_hash = one(r"^ARG LIBDEFLATE_SHA256=([0-9a-f]{64})$", science)
    yield Pin("libdeflate", codec, SCIENCE, github("ebiggers/libdeflate", "libdeflate-{}.tar.gz"),
              identity={"files": {f"libdeflate-{codec}.tar.gz": "sha256:" + codec_hash}})

    header, *packages = read(R_PACKAGES).splitlines()
    require(header == "Package\tVersion" and packages, "Missing direct R pins")
    for row in packages:
        name, version = row.split("\t")
        require(re.fullmatch(r"[A-Za-z][A-Za-z0-9.]*", name), "Invalid direct R package name")
        yield Pin("CRAN / " + name, version, R_PACKAGES, partial(upstream.cran, name=name), "cran")

    wsl = read(WSL)
    digest = one(r"^ARG DEBIAN_BASE=debian:bookworm-slim@(sha256:[0-9a-f]{64})$", wsl)
    yield Pin("debian:bookworm-slim", digest, WSL, partial(
        upstream.image_digest, repo="library/debian", tag="bookworm-slim", arches=("amd64",)), "digest")
    for name, arg in DOCKER_ARGS.items():
        version = one(r"^ARG " + arg + r"=(\S+)$", wsl)
        require(f'"{name}=${{{arg}}}"' in wsl and version.endswith("~debian.12~bookworm"),
                "Check the WSL package source for " + name)
        yield Pin("WSL / " + name, version, WSL, partial(upstream.docker_package, name=name), "deb")

    mac = json.loads(read(MAC))
    targets = mac["architectures"]
    require(set(targets) == {"arm64", "x86_64"}, "Review the macOS architecture set")

    def mac_files(key):
        return {"files": {item[key]["file"]: "sha256:" + item[key]["sha256"] for item in targets.values()}}

    yield Pin("Lima", mac["lima_version"], MAC, github(
        "lima-vm/lima", "lima-{}-Darwin-arm64.tar.gz", "lima-{}-Darwin-x86_64.tar.gz"),
        identity=mac_files("lima"))
    python = mac["python_version"]
    yield Pin("Python (macOS)", python + "+" + mac["python_build"], MAC,
              partial(upstream.mac_python, current=python), "standalone", mac_files("python"))
    images = literal(read(GUEST), "_BASE_IMAGES")
    require(images.keys() == targets.keys(), "Review guest image architectures")
    dates, files = set(), {}
    for arch, suffix in (("x86_64", "amd64"), ("arm64", "arm64")):
        filename = f"ubuntu-24.04-server-cloudimg-{suffix}.img"
        dates.add(one("^" + re.escape(upstream.NOBLE) + r"release-(\d{8})/" + re.escape(filename) + "$",
                      images[arch]["location"]))
        files[filename] = images[arch]["digest"]
    require(len(dates) == 1, "Guest image dates differ across architectures")
    yield Pin("Ubuntu Noble (Lima)", dates.pop(), GUEST, upstream.guest, "date", {"files": files})

    embedded = literal(read(WINDOWS), "PYTHON_NAME")
    version = one(r"^python-(\d+\.\d+\.\d+)-embed-amd64\.zip$", embedded)
    yield Pin("Python embed (Win x64)", version, WINDOWS, partial(upstream.windows_python, current=version), "minor")
    sdk = json.loads(read(WEBVIEW))["sdk"]
    require(sdk["name"] == "Microsoft.Web.WebView2", "Unexpected WebView2 SDK")
    yield Pin("WebView2 SDK", sdk["version"], WEBVIEW, upstream.webview)
    for name, path in (("igv", VENDOR + "manifest.json"), ("pdfmake", VENDOR + "pdfmake/manifest.json")):
        module = json.loads(read(path))
        require(module["package"] == name, "Unexpected vendored package")
        yield Pin(name, module["version"], path, partial(upstream.npm, name=name),
                  identity={"integrity": module["npm_integrity"]})

    compiler = read(COMPILER)
    filename = one(r"^\$download = Join-Path \$env:RUNNER_TEMP '(innosetup-[^']+\.exe)'$", compiler)
    version = one(r"^innosetup-([0-9.]+)(?:-x86)?\.exe$", filename)
    yield Pin("Inno Setup", version, COMPILER, github("jrsoftware/issrc", "innosetup-{}.exe"),
              identity={"files": {filename: "sha256:" + one(r"'([0-9a-f]{64})'", compiler)}})
    scanners = literal(read(SCANNERS), "TOOLS")
    require(set(scanners) == {"syft", "grype"}, "Review scanner set")
    for name, data in scanners.items():
        pattern = name + "_{}_linux_amd64.tar.gz"
        yield Pin(name, data["version"], SCANNERS, github("anchore/" + name, pattern),
                  identity={"files": {pattern.format(data["version"]): "sha256:" + data["sha256"]}})


def build_date(value):
    require(re.fullmatch(r"[0-9]{8}", value), "Invalid build date")
    return datetime.strptime(value, "%Y%m%d")


def classify(pin, observed, details):
    current = pin.current
    if pin.policy == "digest":
        require(upstream.SHA.fullmatch(observed), "Missing index digest")
        return "same" if current == observed else "digest_changed"
    if pin.policy == "deb":
        if upstream.deb_less(current, observed):
            return "newer"
        return "older" if upstream.deb_less(observed, current) else "same"
    if pin.policy == "standalone":
        current, build = current.split("+")
        observed, new_build = observed.split("+")
        build, new_build = build_date(build), build_date(new_build)
        if current == observed and build != new_build:
            return "rebuild" if new_build > build else "older"
    if pin.policy == "date":
        before, after = build_date(current), build_date(observed)
    elif pin.policy == "cran":
        # R treats dots and hyphens as numeric separators and pads trailing zeroes.
        before = number(current.replace("-", "."))
        after = number(observed.replace("-", "."))
        width = max(len(before), len(after))
        before += (0,) * (width - len(before))
        after += (0,) * (width - len(after))
    else:
        before, after = number(current), number(observed)
    if after < before:
        return "older"
    if after > before:
        if pin.policy == "date":
            return "newer"
        boundary = 2 if pin.policy == "minor" else 1
        return "migration" if after[:boundary] != before[:boundary] else "newer"
    if pin.identity and any(details[key] != value for key, value in pin.identity.items()):
        return "digest_changed"
    return "same"


def collect(root, commit, meta):
    require(re.fullmatch("[0-9a-f]{40}", commit), "Expected a full Git revision")
    entries = list(pins(root))
    require(len({p.name for p in entries}) == len(entries), "Duplicate dependency pin")
    paths = sorted({p.path for p in entries})
    report = {
        "schema_version": 1, "source_commit": commit, "started_utc": datetime.now(timezone.utc).isoformat(),
        "scope": SCOPE, "source_sha256": {p: hashlib.sha256((root / p).read_bytes()).hexdigest() for p in paths},
        "cran_snapshot": one(r"^ENV NEWPAT_CRAN_REPOSITORY=(\S+)$", (root / SCIENCE).read_text(encoding="utf-8")),
        "sources": meta.sources, "checks": [],
    }
    for pin in entries:
        meta.used = []
        row = {"component": pin.name, "current": pin.current, "path": pin.path, "sources": meta.used}
        if pin.identity:
            row["pinned_identity"] = pin.identity
        try:
            candidate, details = pin.lookup(meta)
            status = classify(pin, candidate, details)
            row.update(status=status, observed=candidate, evidence=details)
        except (ValueError, KeyError, TypeError, OSError, EOFError, zlib.error, RecursionError,
                subprocess.SubprocessError) as error:
            reason = str(error) if isinstance(error, ValueError) else type(error).__name__
            row.update(status="unavailable", error=reason[:180])
        report["checks"].append(row)
    report["counts"] = dict(Counter(item["status"] for item in report["checks"]))
    report["status"] = "incomplete" if report["counts"].get("unavailable") else "complete"
    report["finished_utc"] = datetime.now(timezone.utc).isoformat()
    return report


def summary(report):
    if "source_error" in report:
        return (f"## Dependency review\n\nSource `{report['source_commit']}` · **incomplete**\n\n"
                "Could not read the pinned versions. See the job log and versions.json.\n")

    def label(value):
        return value[:19] + "…" if value.startswith("sha256:") else value

    lines = ["## Dependency review", "",
             f"Source `{report['source_commit']}` · **{report['status']}** · {len(report['checks'])} checks", "",
             SCOPE, "", " · ".join(f"{key} **{count}**" for key, count in sorted(report["counts"].items())),
             "", "| Input | Pinned | Observed | Result |", "| --- | --- | --- | --- |"]
    for row in sorted(report["checks"], key=lambda item: (item["status"] == "same", item["component"])):
        name = row["component"]
        observed = label(row.get("observed", "—"))
        if row.get("evidence", {}).get("same_minor"):
            observed += " (same minor " + row["evidence"]["same_minor"] + ")"
        if row["sources"]:
            url = row.get("evidence", {}).get("release", row["sources"][0])
            name = f"[{name}]({url})"
        lines.append(f"| {name} | {label(row['current'])} | {observed} | {row['status']} |")
    lines += ["", "See the JSON artifact for exact digests, source paths and diagnostics.",
              "[Required checks by component](https://github.com/GregorioDalia/NewPat-Desktop/blob/"
              + report["source_commit"] + "/docs/DEPENDENCIES_1.0.md).", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "build/upstream-dependencies")
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    try:
        report = collect(ROOT, commit, upstream.Metadata())
    except (ValueError, KeyError, TypeError, OSError, SyntaxError) as error:
        # If a local manifest changes format, never leave a past successful
        # report in the output directory under the current run's name.
        report = {"schema_version": 1, "source_commit": commit, "status": "incomplete",
                  "source_error": str(error)[:250], "counts": {}, "checks": []}
        print("Source pin error:", report["source_error"])
    (args.output_dir / "versions.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.output_dir / "summary.md").write_text(summary(report), encoding="utf-8")
    print(f"{report['status']} · {report['counts']}")
    return 0 if report["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
