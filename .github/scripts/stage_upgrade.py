"""Prepare offline delivery inputs for an isolated installed upgrade trial."""

import argparse
import json
from pathlib import Path
import shutil
import tempfile

from candidate_evidence import BUILD_FIELDS, file_digest, parse_record, require, upgrade_identity, validate_companion
import publish_windows_release as publisher
from release_acceptance import template
from release_layout import is_modern_release
from upgrade_snapshot import UPDATES


def reviewed(path, run_id):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 16 * 1024**2,
            "Missing or invalid installer set")
    record = parse_record(path.read_bytes())
    require(record.get("publication_authorized") is False and is_modern_release(record.get("version")),
            "Use the review build installer set from 1.0.0 or later")
    return record, template(record, run_id)


def stage(start_set, start_run, target_set, target_run, packages, channel, output):
    """Reuse the actual publisher on separate copies. No network, tags or installation."""
    origin, initial = reviewed(start_set, start_run)
    target, final = reviewed(target_set, target_run)
    start = {key: initial[key] for key in BUILD_FIELDS}
    end = {key: final[key] for key in BUILD_FIELDS}
    # macOS installs a per-architecture manifest rather than the common one.
    start["macos_scientific_sha256"] = {
        "arm64": origin["macos_arm64"]["scientific_archive_sha256"],
        "x86_64": origin["scientific_archive"]["sha256"],
    }
    version = end["version"]
    require(publisher.version_key(start["version"]) < publisher.version_key(version)
            and start["source_commit"] != end["source_commit"] and start_run != target_run,
            "Use two different review builds in increasing version order")
    # Do not prepare packages that could never pass endpoint verification.
    final["upgrade_companion"] = upgrade_identity(initial)
    validate_companion(final)
    publisher.publication_channel(version, channel)
    require(not output.exists() and not output.is_symlink(), "Choose a new trial directory")
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        work = Path(temp)
        assets = {"windows": "NewPat-Setup.exe", **{
            "windows_payload" if key == "windows" else key: pattern.format(version=version)
            for key, pattern in UPDATES.items()}}
        for key, name in assets.items():
            path = packages / name
            require(target[key]["file"] == name and path.is_file() and not path.is_symlink()
                    and 0 < path.stat().st_size < publisher.MAX_ASSET_BYTES,
                    f"Missing or invalid target file for {key}")
            shutil.copyfile(path, work / name)
        manifest = dict(version=version, release_tag="v" + version, source_commit=end["source_commit"])
        publisher.write_update_manifest(work, manifest, target, channel)
        feeds = {path.name: file_digest(path, "feed") for path in sorted(work.glob("update-manifest*.json"))}
        index = dict(scope="offline-trial-only", publication_authorized=False, channel=channel,
                     before=start, after=end, feeds=feeds)
        (work / "trial.json").write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
        digest = file_digest(work / "trial.json", "trial")
        # Reserve a fresh destination before moving any file, including on POSIX.
        output.mkdir()
        for name in (*assets.values(), *feeds, "trial.json"):
            (work / name).rename(output / name)
        return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("start", "target"):
        parser.add_argument(f"--{arg}-set", type=Path, required=True)
        parser.add_argument(f"--{arg}-run", type=int, required=True)
    parser.add_argument("--packages", type=Path, required=True)
    parser.add_argument("--channel", choices=("testing", "stable"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    try:
        digest = stage(**vars(parser.parse_args()))
    except (OSError, KeyError, ValueError, TypeError) as error:
        parser.error(str(error))
    print("Prepared local trial inputs only. Installed observations are still required.")
    print(f"Record this trial.json SHA-256 separately: {digest}")


if __name__ == "__main__":
    main()
