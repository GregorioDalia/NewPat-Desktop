"""Report-only SBOM and vulnerability monitoring of the exact published runtime archives."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

_SPEC = importlib.util.spec_from_file_location("newpat_security_release", Path(__file__).with_name("release_inputs.py"))
release = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(release)
TOOLS = {
    "syft": {"version": "1.55.0",
             "url": "https://github.com/anchore/syft/releases/download/v1.55.0/syft_1.55.0_linux_amd64.tar.gz",
             "sha256": "bb65249542db5fedeeb4d3f9b018b75e7264dbfbbb10486f044581a92f90490d"},
    "grype": {"version": "0.121.0",
              "url": "https://github.com/anchore/grype/releases/download/v0.121.0/grype_0.121.0_linux_amd64.tar.gz",
              "sha256": "64e07133d3486115de647a66581461dccf5c732748a0a3119077395565f15519"},
}
MAX_SCAN_TAR_BYTES = 8 * 1024**3
MIN_FREE_BYTES = 512 * 1024**2
R_PINS = "docker/scientific-runtime/r-packages.tsv"


def install_tool(name, directory):
    record = TOOLS[name]
    # The committed digest remains the trust anchor even if upstream metadata changes.
    api = release.fetch_json(f"https://api.github.com/repos/anchore/{name}/releases/tags/v{record['version']}")
    matching = [asset for asset in api["assets"] if asset["browser_download_url"] == record["url"]]
    release.require(len(matching) == 1 and matching[0].get("digest") == "sha256:" + record["sha256"],
                    "Pinned scanner metadata mismatch")
    archive = directory / (name + ".tar.gz")
    release.checked_download(record["url"], archive, record["sha256"], matching[0]["size"], maximum=256 * 1024 * 1024)
    with tarfile.open(archive, "r:gz") as handle:
        members = [member for member in handle.getmembers() if member.name == name]
        release.require(len(members) == 1 and members[0].isfile() and members[0].size < 256 * 1024 * 1024,
                        "Pinned scanner archive has an invalid binary")
        with handle.extractfile(members[0]) as source:
            binary = directory / name
            binary.write_bytes(source.read())
            binary.chmod(0o700)
    return binary


def run_to_file(command, output):
    with output.open("wb") as handle:
        subprocess.run(command, stdout=handle, check=True, timeout=1800)


@contextmanager
def wsl_scan_layout(archive, directory, expected, *, maximum=MAX_SCAN_TAR_BYTES):
    """Expose the exact compressed WSL export to Syft as one OCI layer without a Docker import."""
    with tempfile.TemporaryDirectory(prefix="scan-wsl-", dir=directory) as temporary:
        layout = Path(temporary)
        blobs = layout / "blobs/sha256"
        blobs.mkdir(parents=True)

        def descriptor(kind, length, digest):
            return {"mediaType": "application/vnd.oci.image." + kind, "size": length, "digest": "sha256:" + digest}

        def document(kind, value):
            content = json.dumps(value, sort_keys=True).encode()
            digest = hashlib.sha256(content).hexdigest()
            (blobs / digest).write_bytes(content)
            return descriptor(kind, len(content), digest)

        with archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        release.require(digest == expected, "WSL layer differs from the release digest")
        # The layer descriptor hashes the gzip. Its OCI diff ID hashes the original tar.
        uncompressed = hashlib.sha256()
        total = 0
        with gzip.open(archive, "rb") as stream:
            while block := stream.read(1024 * 1024):
                total += len(block)
                release.require(total <= maximum, "WSL scan tar exceeds its expanded-size bound")
                uncompressed.update(block)
        release.require(total, "Empty WSL archive")
        (blobs / digest).hardlink_to(archive)
        layer = descriptor("layer.v1.tar+gzip", archive.stat().st_size, digest)
        config = document("config.v1+json", {
            "architecture": "amd64", "os": "linux",
            "rootfs": {"type": "layers", "diff_ids": ["sha256:" + uncompressed.hexdigest()]},
        })
        manifest = document("manifest.v1+json", {
            "schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": config, "layers": [layer],
        })
        (layout / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}', encoding="utf-8")
        (layout / "index.json").write_text(json.dumps({"schemaVersion": 2, "manifests": [manifest]}), encoding="utf-8")
        yield layout


@contextmanager
def scientific_scan_tar(archive, directory, *, maximum=MAX_SCAN_TAR_BYTES,
                        minimum_free=MIN_FREE_BYTES):
    """Unwrap verified gzip bytes for Syft's plain Docker-tar reader, never extract members."""
    release.require(type(maximum) is int and maximum > 0
                    and type(minimum_free) is int and minimum_free >= 0,
                    "Invalid scientific scan resource bounds")
    with tempfile.TemporaryDirectory(prefix="scan-input-", dir=directory) as temporary:
        target = Path(temporary) / "scientific-image.tar"
        total = 0
        with gzip.open(archive, "rb") as source, target.open("xb") as destination:
            while block := source.read(1024 * 1024):
                total += len(block)
                release.require(total <= maximum, "Scientific scan tar exceeds its expanded-size bound")
                release.require(shutil.disk_usage(temporary).free >= len(block) + minimum_free,
                                "Insufficient free space for the temporary scientific scan tar")
                destination.write(block)
        # Reading to EOF also verifies gzip CRC and truncation. The caller keeps
        # the published compressed digest as its identity; no archive is changed.
        release.require(total > 0, "Scientific scan tar is empty")
        yield target


def _association_key(match):
    """Keep distinct package URLs and advisory namespaces separate within a report."""
    if not isinstance(match, dict):
        return None
    artifact, advisory = match.get("artifact"), match.get("vulnerability")
    if not isinstance(artifact, dict) or not isinstance(advisory, dict):
        return None
    fields = (artifact.get("type"), artifact.get("name"), artifact.get("version"),
              advisory.get("namespace"), advisory.get("id"))
    if not all(isinstance(field, str) and field.strip() for field in fields):
        return None
    purl = artifact.get("purl")
    if purl is not None and not isinstance(purl, str):
        return None
    return (*fields, (purl or "").strip())


def _reported_versions(fix):
    """An empty set is an explicit negative. None means incomplete evidence."""
    if not isinstance(fix, dict) or not isinstance(fix.get("versions"), list):
        return None
    versions = fix["versions"]
    if fix.get("state") in ("not-fixed", "wont-fix") and not versions:
        return frozenset()
    if (fix.get("state") == "fixed" and versions
            and all(isinstance(v, str) and v.strip() for v in versions)):
        return frozenset(versions)
    return None


def association_summary(matches):
    """Group occurrences for review without dropping raw matches or crossing reports."""
    groups = {}
    ungrouped = 0
    for match in matches:
        key = _association_key(match)
        if key is None:
            ungrouped += 1
            continue
        versions = _reported_versions(match["vulnerability"].get("fix"))
        if key in groups and groups[key] != versions:
            versions = None  # Disagreement requires review, regardless of record order.
        groups[key] = versions
    return {
        "groups": len(groups),
        "additional_occurrences": len(matches) - ungrouped - len(groups),
        "ungrouped_occurrences": ungrouped,
        "groups_without_purl": sum(not key[-1] for key in groups),
        "groups_with_fix_version": sum(bool(versions) for versions in groups.values()),
        "groups_without_reported_fix": sum(versions == frozenset() for versions in groups.values()),
        "groups_unknown_fix": sum(versions is None for versions in groups.values()),
    }


def _r_inventory(document, architecture, expected_id):
    """Compare only built packages. Syft also catalogs source-only DESCRIPTION files."""
    release.require(isinstance(document, dict) and isinstance(document.get("artifacts"), list),
                    f"Missing {architecture} artifacts")
    source = document.get("source")
    meta = source.get("metadata") if isinstance(source, dict) else None
    release.require(isinstance(meta, dict) and meta.get("os") == "linux"
                    and meta.get("architecture") == architecture
                    and isinstance(expected_id, str) and re.fullmatch(r"sha256:[a-f0-9]{64}", expected_id)
                    and meta.get("imageID") == expected_id, f"Unverified {architecture} image identity")
    versions, builds, unbuilt = {}, {}, []
    for row in document["artifacts"]:
        release.require(isinstance(row, dict), f"Invalid {architecture} artifact")
        if row.get("type") != "R-package":
            continue
        name, version, metadata = row.get("name"), row.get("version"), row.get("metadata")
        release.require(all(isinstance(field, str) and field.strip() for field in (name, version))
                        and isinstance(metadata, dict), f"Incomplete {architecture} R package identity")
        built = metadata.get("built")
        if built is None:
            unbuilt.append(name)
            continue
        match = re.match(r"R (\d+\.\d+\.\d+)(?:;|$)", built) if isinstance(built, str) else None
        release.require(match and name not in versions, f"Invalid or duplicate {architecture} R build record")
        versions[name], builds[name] = version, match[1]
    release.require("base" in versions, f"Missing {architecture} R base package")
    return versions, builds, sorted(unbuilt)


def _compare_r_pins(path, expected_digest, versions):
    """The workflow checkout can be newer than the monitored release."""
    if not path.is_file():
        return {"status": "unavailable", "reason": "Missing pin file"}
    try:
        content = path.read_bytes()
    except OSError:
        return {"status": "unavailable", "reason": "Unreadable pin file"}
    if hashlib.sha256(content).hexdigest() != expected_digest:
        return {"status": "unavailable", "reason": "Pin file not bound to release manifest"}
    try:
        rows = [line.split("\t") for line in content.decode("utf-8").splitlines()]
    except UnicodeDecodeError:
        return {"status": "unavailable", "reason": "Invalid pin encoding"}
    if (len(rows) < 2 or rows[0] != ["Package", "Version"]
            or any(len(row) != 2 or not all(item.strip() for item in row) for row in rows[1:])
            or len(dict(rows[1:])) != len(rows) - 1):
        return {"status": "unavailable", "reason": "Invalid pin table"}
    differences = {}
    for name, expected in rows[1:]:
        actual = {arch: packages.get(name) for arch, packages in versions.items()}
        if any(version != expected for version in actual.values()):
            differences[name] = {"expected": expected, **actual}
    return {"status": "compared", "sha256": expected_digest, "count": len(rows) - 1,
            "differences": differences}


def compare_r_inventories(output, archives, manifest, arm64_build, *,
                          pins=Path(__file__).resolve().parents[2] / R_PINS):
    """Compare reported versions separately from the version of R used to build them."""
    versions, builds, summaries = {}, {}, {}
    try:
        for arch, name, release_record in (("amd64", "scientific", manifest),
                                           ("arm64", "scientific_arm64", arm64_build)):
            raw = (output / (name + ".syft.json")).read_bytes()
            release.require(hashlib.sha256(raw).hexdigest() == archives[name]["sbom_sha256"],
                            f"Unverified {arch} SBOM")
            versions[arch], builds[arch], unbuilt = _r_inventory(
                json.loads(raw), arch, release_record.get("runtime_image"))
            summaries[arch] = {"built_packages": len(versions[arch]), "without_build_metadata": unbuilt}
    except (OSError, ValueError, KeyError) as error:
        return {"status": "unavailable", "reason": str(error)}
    differences, build_differences = {}, {}
    for name in sorted(versions["amd64"].keys() | versions["arm64"].keys()):
        if versions["amd64"].get(name) != versions["arm64"].get(name):
            differences[name] = {arch: packages.get(name) for arch, packages in versions.items()}
        elif builds["amd64"][name] != builds["arm64"][name]:
            build_differences[name] = {arch: packages[name] for arch, packages in builds.items()}
    hashes = manifest.get("source_sha256")
    digest = hashes.get(R_PINS) if isinstance(hashes, dict) else None
    return {"status": "compared", "inventories": summaries, "package_differences": differences,
            "build_r_differences": build_differences,
            "direct_pins": _compare_r_pins(pins, digest, versions)}


class ReleaseScan:
    def __init__(self, output, summary, syft, grype):
        self.output, self.summary = output, summary
        self.syft, self.grype = syft, grype

    def check(self, name, sbom, count, inputs, embedded=None):
        vulnerabilities = self.output / (name + ".grype.json")
        run_to_file([str(self.grype), "sbom:" + str(sbom), "-o", "json"], vulnerabilities)
        report = json.loads(vulnerabilities.read_bytes())
        release.require(isinstance(report.get("matches"), list), "Grype returned no match inventory")
        database = report.get("descriptor", {}).get("db", {})
        release.require(database.get("status", {}).get("valid") is True, "Missing or invalid Grype database status")
        entry = {
            "release_inputs": inputs, "components": count, "sbom": sbom.name,
            "sbom_sha256": hashlib.sha256(sbom.read_bytes()).hexdigest(),
            "vulnerability_report_sha256": hashlib.sha256(vulnerabilities.read_bytes()).hexdigest(),
            "candidate_associations": len(report["matches"]),
            "association_summary": association_summary(report["matches"]),
            "database": database,
        }
        if embedded is not None:
            entry["embedded_image"] = embedded
        self.summary["archives"][name] = entry

    def scan(self, name, source, inputs, embedded=None):
        sbom = self.output / (name + ".syft.json")
        run_to_file([str(self.syft), source, "--source-name", "newpat-" + name,
                     "--source-version", self.summary["release"]["tag"].removeprefix("v"), "-o", "syft-json"], sbom)
        artifacts = json.loads(sbom.read_bytes()).get("artifacts")
        release.require(isinstance(artifacts, list), "Syft returned no component inventory")
        if name.startswith(("scientific", "lima_", "wsl")):
            release.require(bool(artifacts), "Empty runtime inventory for " + name)
        self.check(name, sbom, len(artifacts), inputs, embedded)

    def image(self, name, archive, inputs, embedded=None):
        with scientific_scan_tar(archive, self.output) as scientific_tar:
            self.scan(name, "docker-archive:" + str(scientific_tar), inputs, embedded)

    def declared(self, name, components):
        # Preserve these explicit identities separately from automatic discovery.
        # Multiple reports may reference the same component or association.
        source = self.summary["release"]["files"][name]
        document = {
            "bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
            "metadata": {"component": {"type": "application", "name": source["file"],
                         "version": self.summary["release"]["tag"].removeprefix("v"),
                         "hashes": [{"alg": "SHA-256", "content": source["sha256"]}]}},
            "components": components,
        }
        sbom = self.output / (name + ".cdx.json")
        sbom.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        self.check(name + "_declared", sbom, len(components), [name])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", default="latest")
    parser.add_argument("--include-desktop", action="store_true",
                        help="Also verify desktop, Lima and the embedded ARM64 image of a complete release.")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=False)
    tools_dir = output / "tools"
    tools_dir.mkdir()
    summary = {"schema_version": 2, "checked_utc": datetime.now(timezone.utc).isoformat(),
               "requested_tag": args.tag, "include_desktop": args.include_desktop,
               "status": "failed", "report_only": True, "tools": TOOLS, "archives": {},
               "scope": "Candidate associations may overlap across reports. Host frameworks, provisioned guests "
                        "and unrecognized components can be absent. Review each finding independently."}
    try:
        kinds = ["rootfs", "scientific_image"]
        if args.include_desktop:
            kinds.extend(["deb", *release.DESKTOP_FILES])
        downloads = release.release_inputs(args.tag, kinds, output / "inputs")
        summary["release"] = json.loads((output / "inputs/release-inputs.json").read_text())
        syft = install_tool("syft", tools_dir)
        grype = install_tool("grype", tools_dir)
        scanner = ReleaseScan(output, summary, syft, grype)
        scanner.image("scientific", downloads["scientific_image"], ["scientific_image"])
        with wsl_scan_layout(downloads["rootfs"], output, summary["release"]["files"]["rootfs"]["sha256"]) as layout:
            scanner.scan("wsl", "oci-dir:" + str(layout), ["rootfs"])
        if args.include_desktop:
            from desktop_inventory import desktop_scans
            manifest = json.loads((output / "inputs/installer-manifest.json").read_bytes())
            desktop_scans(output, downloads, manifest, scanner.scan, scanner.image, scanner.declared)
            summary["scientific_r"] = compare_r_inventories(
                output, summary["archives"], manifest, json.loads(downloads["macos_arm64_build"].read_bytes()))
        summary["status"] = "completed"
    except Exception as exc:
        summary["error"] = {"type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        (output / "security-summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
