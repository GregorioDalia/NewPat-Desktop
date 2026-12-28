"""Measure an installed update endpoint and a fixed set of synthetic test files."""

import argparse
import hashlib
import json
from pathlib import Path
import re

from candidate_evidence import UPGRADES, file_digest, parse_record, require, require_distinct_files
from release_layout import is_modern_release


FILES = ("local_result", "imported_result", "blocked_result", "reference")
UPDATES = {
    "windows": "NewPat-{version}-Windows-payload.zip",
    "windows_zip": "NewPat-{version}-Windows-complete.zip",
    "linux": "newpat-desktop_{version}_amd64.deb",
    **{f"macos_{arch}": f"NewPat-{{version}}-macos-{arch}.pkg" for arch in ("arm64", "x86_64")},
}


def snapshot(check, manifest, update, retained):
    """Keep local paths and filenames out of the acceptance record."""
    require(check in UPGRADES, "Expected an installed upgrade route")
    package = UPGRADES[check][1]
    require(manifest.is_file() and not manifest.is_symlink() and manifest.stat().st_size <= 8 * 1024**2,
            "Invalid installed manifest")
    installed = parse_record(manifest.read_bytes())
    version, commit = installed.get("version"), installed.get("source_commit")
    require(is_modern_release(version) and isinstance(commit, str) and re.fullmatch("[a-f0-9]{40}", commit),
            "Missing installed version or source")
    mac = package.startswith("macos_")
    require(manifest.name == ("macos-manifest.json" if mac else "installer-manifest.json"),
            "Wrong installed manifest for this route")
    if mac:
        require(installed.get("provider") == "lima" and installed.get("architecture") == package[6:],
                "Unexpected Mac runtime or architecture")
    require(update.name == UPDATES[package].format(version=version), "Wrong update file or version")
    require(set(retained) == set(FILES), "Select four distinct retained files")
    require_distinct_files(retained.values(), "Select four distinct retained files")
    hashes = [file_digest(retained[name], name) for name in FILES]
    return {"version": version, "source_commit": commit, "update_sha256": file_digest(update, "update"),
            "state_sha256": hashlib.sha256("".join(hashes).encode("ascii")).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", choices=UPGRADES, required=True)
    for arg in ("manifest", "update", *FILES, "output"):
        parser.add_argument("--" + arg.replace("_", "-"), type=Path, required=True)
    args = parser.parse_args()
    try:
        result = snapshot(args.check, args.manifest, args.update, {name: vars(args)[name] for name in FILES})
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(result, indent=2) + "\n")
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
