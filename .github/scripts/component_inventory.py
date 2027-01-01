"""Record exact scientific and WSL package inventories without executing user inputs."""

import argparse
import hashlib
import importlib.util
import json
import re
from pathlib import Path
import subprocess

_SPEC = importlib.util.spec_from_file_location("newpat_runtime_component",
    Path(__file__).resolve().parents[2] / "installer/runtime/component.py")
component = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(component)
DPKG_FORMAT = r"${binary:Package}\t${Version}\t${db:Status-Status}\n"


def run(image, *command):
    return subprocess.check_output([
        "docker", "run", "--rm", "--pull", "never", "--network", "none", "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=256m", "--env", "TMPDIR=/tmp",
        "--entrypoint", command[0], image, *command[1:],
    ], text=True, encoding="utf-8")


def image_id(image):
    return subprocess.check_output(["docker", "image", "inspect", image, "--format", "{{.Id}}"], text=True).strip()


def image_packages(image):
    stored = run(image, "cat", "/usr/share/newpat/apt-versions.tsv")
    actual = run(image, "dpkg-query", "-W", "-f=" + DPKG_FORMAT)
    if component.dpkg_inventory(stored) != component.dpkg_inventory(actual):
        raise ValueError("Stored inventory differs from the image dpkg database")
    return stored


def check_codec(record):
    if (not isinstance(record, dict) or set(record) != {"version", "source_sha256", "linkage"}
            or record["linkage"] != "static"
            or not isinstance(record["version"], str)
            or not re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", record["version"])
            or not isinstance(record["source_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", record["source_sha256"])):
        raise ValueError("Invalid static libdeflate provenance")


def image_codec(image):
    # This dependency is compiled into samtools, outside the dpkg inventory.
    record = json.loads(run(image, "cat", "/opt/newpat-libdeflate/source.json"))
    check_codec(record)
    build = Path(__file__).resolve().parents[2] / "docker/scientific-runtime/Dockerfile"
    lines = build.read_text(encoding="utf-8").splitlines()
    for arg, key in (("LIBDEFLATE_VERSION", "version"), ("LIBDEFLATE_SHA256", "source_sha256")):
        pins = [line for line in lines if line.startswith(f"ARG {arg}=")]
        if pins != [f"ARG {arg}={record[key]}"]:
            raise ValueError(f"Image differs from the reviewed libdeflate pin: {arg}")
    return record


def verify(path, manifest):
    """Validate inventory identities before publishing; image contents are probed during build."""
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size < 4 * 1024 * 1024:
        raise ValueError("Missing or oversized component inventory")
    value = json.loads(path.read_text(encoding="utf-8"))
    expected_keys = {"schema_version", "source_commit", "scientific", "wsl", "scope"}
    if (not isinstance(value, dict) or set(value) != expected_keys
            or type(value["schema_version"]) is not int or value["schema_version"] not in (1, 2, 3)
            or value["source_commit"] != manifest["source_commit"]
            or not isinstance(value["scope"], str) or not value["scope"].strip()):
        raise ValueError("Component inventory source identity mismatch")
    science, wsl = value["scientific"], value["wsl"]
    # The exporter records its original Docker image ID in the manifest, but
    # that export-only field is not inside /etc/newpat-runtime.json. Importing
    # the exact rootfs archive also creates a new image ID; record it separately.
    marker = {key: item for key, item in manifest["rootfs_provenance"].items()
              if key != "rootfs_image_id"}
    fields = {"image_id", "apt_packages_tsv", "r_packages_tsv", "samtools_version"}
    if value["schema_version"] == 3:
        fields.add("libdeflate")
    if (not isinstance(science, dict) or set(science) != fields
            or science["image_id"] != manifest["runtime_image"]
            or not isinstance(wsl, dict) or set(wsl) != {
                "image_id", "apt_packages_tsv", "component_provenance"}
            or not isinstance(wsl["image_id"], str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", wsl["image_id"])
            or wsl["component_provenance"] != marker):
        raise ValueError("Component inventory runtime identity mismatch")
    for group, field in ((science, "apt_packages_tsv"), (science, "r_packages_tsv"),
                         (science, "samtools_version"), (wsl, "apt_packages_tsv")):
        if not isinstance(group[field], str) or not group[field].strip():
            raise ValueError("Component inventory is incomplete")
    if value["schema_version"] == 3:
        check_codec(science["libdeflate"])
        if "libdeflate=yes" not in science["samtools_version"].split():
            raise ValueError("The reported samtools build lacks libdeflate")
    if value["schema_version"] >= 2:
        component.dpkg_inventory(science["apt_packages_tsv"])
        packages, other = component.dpkg_inventory(wsl["apt_packages_tsv"])
        if (type(marker.get("schema_version")) is not int or marker["schema_version"] != 3
                or marker.get("apt_packages") != packages
                or marker.get("dpkg_other_states") != other):
            raise ValueError("WSL package inventory differs from its component provenance")
    else:
        # Published v1 evidence has two columns. Its package states are unknown.
        rows = [line.split("\t") for line in wsl["apt_packages_tsv"].splitlines()]
        if (marker.get("schema_version") == 3 or any(len(row) != 2 for row in rows)
                or len({row[0] for row in rows}) != len(rows) or dict(rows) != marker["apt_packages"]):
            raise ValueError("WSL package inventory differs from its component provenance")
        apt_rows = [line.split("\t") for line in science["apt_packages_tsv"].splitlines()]
        if (any(len(row) != 2 or not all(row) for row in apt_rows)
                or len({row[0] for row in apt_rows}) != len(apt_rows)):
            raise ValueError("Scientific package inventory is not valid TSV")
    r_rows = [line.split("\t") for line in science["r_packages_tsv"].splitlines()]
    if (len(r_rows) < 2 or r_rows[0] != ["Package", "Version", "License"]
            or any(len(row) != 3 or not all(row) for row in r_rows[1:])):
        raise ValueError("Scientific package inventory is not valid TSV")
    return {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scientific-image", required=True)
    parser.add_argument("--rootfs-image", required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    scientific, rootfs = image_id(args.scientific_image), image_id(args.rootfs_image)
    value = {
        "schema_version": 3, "source_commit": args.source_commit,
        "scientific": {"image_id": scientific,
            "apt_packages_tsv": image_packages(scientific),
            "r_packages_tsv": run(scientific, "Rscript", "-e",
                'write.table(installed.packages()[,c("Package","Version","License")], row.names=FALSE, quote=FALSE, sep="\\t")'),
            "samtools_version": run(scientific, "samtools", "--version"),
            "libdeflate": image_codec(scientific),
        },
        "wsl": {"image_id": rootfs,
            "apt_packages_tsv": image_packages(rootfs),
            "component_provenance": json.loads(run(rootfs, "cat", "/etc/newpat-runtime.json")),
        },
        "scope": "Scientific and WSL dpkg records include binary package, version and database state. "
                 "Only records with state installed represent installed packages. R lists installed packages.",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
