"""Check distribution inputs in CI and authorize deliberate installer builds separately."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib

import release_acceptance as acceptance
from release_layout import is_modern_release


PROFILE = {
    "schema_version": 1, "channel": "desktop", "display_name": "NewPat",
    "app_dir_name": "NewPat-Desktop", "data_dir_name": "NewPat-Desktop",
    "distro_prefix": "NewPat-Desktop-", "resume_key": "NewPat-Desktop-ResumeSetup",
    "mutex_prefix": "Local\\NewPat-Desktop-Setup-",
    "app_id": "B870A3DA-56E8-4F27-A571-86FCEDD83F25",
}


def validate_dispatch(event, ref, version, profile):
    if event != "workflow_dispatch":
        raise ValueError("Installer candidates require a deliberate manual dispatch.")
    current_alpha = isinstance(version, str) and re.fullmatch(r"0\.9\.([0-9]+)", version)
    if not (current_alpha and int(current_alpha[1]) >= 99 or is_modern_release(version)):
        raise ValueError("Use 0.9.99+ in the 0.9 line or a numeric version from 1.0.0. "
                         "Use the testing channel for previews.")
    if ref != "refs/heads/main" and not re.fullmatch(
            r"refs/heads/release/" + re.escape(version) + r"(?:-[a-z0-9-]+)?", ref):
        raise ValueError("Build main or a release branch matching the package version.")
    if profile != PROFILE:
        raise ValueError("The official build requires the Desktop installation identity.")


def validate_release_notes(version):
    """Check the selected build's notes before any platform jobs start."""
    notes = Path(f"docs/RELEASE_{version}.md")
    inventory = Path("distribution-files.txt").read_text(encoding="utf-8-sig").splitlines()
    if notes.as_posix() not in {line.strip() for line in inventory} or not notes.is_file() or notes.is_symlink():
        raise ValueError(f"Missing packaged release notes: {notes}")
    title = notes.read_text(encoding="utf-8-sig").lstrip().partition("\n")[0]
    if title.split()[:3] != ["#", "NewPat", version]:
        raise ValueError(f"Expected the heading '# NewPat {version}' in {notes}")


def historical_baseline(version, directory):
    target = tuple(map(int, version.split(".")))
    records = {}
    for path in directory.glob("v*.json"):
        match = re.fullmatch(r"v([0-9]+)\.([0-9]+)\.([0-9]+)", path.stem)
        if match:
            key = tuple(map(int, match.groups()))
            if key <= target:
                records[key] = path
    if not records:
        raise ValueError("No previous acceptance record. Supply the observed baseline commit.")
    record = json.loads(records[max(records)].read_bytes())
    return record["observed_baseline"]["source_commit"]


def check_reviewable_delta(version, baseline, candidate, *, repository=Path(".")):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repository)

    for commit in (baseline, candidate):
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("The observed baseline and candidate require full Git commit IDs.")
    present = subprocess.run(["git", "cat-file", "-e", f"{baseline}^{{commit}}"], cwd=repository,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if present.returncode:
        git("fetch", "--no-tags", "--depth=1", "origin", baseline)
    def inventory_blobs(commit, *, layout_version=None):
        inventory = acceptance.operative_inventory(git("show", f"{commit}:distribution-files.txt"), version=layout_version)
        blobs = {}
        for entry in git("ls-tree", "-r", "-z", commit).split(b"\0"):
            if entry:
                info, raw_path = entry.split(b"\t", 1)
                _, kind, blob = info.split()
                path = os.fsdecode(raw_path)
                if path in inventory and kind == b"blob":
                    blobs[path] = blob
        missing = inventory - blobs.keys()
        if missing:
            raise ValueError(f"Missing distribution files in {commit}: " + ", ".join(sorted(missing)))
        return blobs

    before, after = inventory_blobs(baseline), inventory_blobs(candidate, layout_version=version)
    changes = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    # Hash each pinned report from the candidate commit, independent of the working tree.
    digests = {path: hashlib.sha256(git("cat-file", "blob", after[path])).hexdigest()
               for path in changes & after.keys() & acceptance.PINNED_REPORT_SHA256.keys()}
    rejected = sorted(path for path in changes if not acceptance.reviewable_path(
        path, version=version, removed=path not in after, after_sha256=digests.get(path),
        reliability=acceptance.reliability_contract(version),
        multiplatform=acceptance.multiplatform_contract(version), revised_r=acceptance.revised_r_contract(version)))
    if rejected:
        raise ValueError("Protected distribution inputs differ from the observed baseline: " + ", ".join(rejected))
    print(f"Source preflight checked {len(changes)} distribution changes from {baseline} to {candidate}.")
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--delta-only", action="store_true",
                        help="Check HEAD against the recorded baseline without requesting an installer build.")
    args = parser.parse_args()
    version = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    records = Path(".github/release-acceptance")
    if args.delta_only:
        candidate = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        check_reviewable_delta(version, historical_baseline(version, records), candidate)
        return
    profile = json.loads(Path("installer/windows/install-profile.json").read_text(encoding="utf-8"))
    validate_dispatch(os.environ["GITHUB_EVENT_NAME"], os.environ["GITHUB_REF"], version, profile)
    validate_release_notes(version)
    if os.environ.get("NEWPAT_CHECK_ACCEPTANCE_DELTA") == "1":
        baseline = os.environ.get("NEWPAT_OBSERVED_BASELINE") or historical_baseline(version, records)
        check_reviewable_delta(version, baseline, os.environ["GITHUB_SHA"])
    print(f"Candidate build authorized for this checkout: {version}; publication is a separate operation.")


if __name__ == "__main__":
    main()
