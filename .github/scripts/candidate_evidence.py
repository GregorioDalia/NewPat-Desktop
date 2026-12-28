"""Observations of one installed candidate from 1.0.0 onward and independent domain reviews.

Reports stay with the reviewer. Only the reviewed summary, its HTTPS reference
and digest enter the public acceptance record. No observation is inferred from CI.
"""

from datetime import datetime, timezone
import hashlib
import json
import re
from urllib.parse import urlsplit

from release_layout import INSTALLED_SCHEMA, is_modern_release


WINDOWS = ("windows_clean_wsl", "windows_stable_coexistence", "windows_reinstall_removal")
UBUNTU = ("ubuntu_clean_dependencies", "ubuntu_existing_docker", "ubuntu_reinstall_removal")
MODULES = ("dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex")
# Each first launch is specific to one supported OS and distribution route.
DESKTOP = {
    **{f"windows_{os}_{route}_first_launch": (f"windows-{os}", package)
       for os in ("10", "11") for route, package in (("zip", "windows_zip"), ("bootstrap", "windows"))},
    **{name: ("windows-11", "windows") for name in WINDOWS},
    **{name: ("ubuntu-24.04", "linux") for name in ("ubuntu_first_launch", *UBUNTU)},
    **{f"macos_{arch}_{action}": ("macos", f"macos_{arch}") for arch in ("arm64", "x86_64")
       for action in ("first_launch", "reinstall_removal")},
}
UPGRADES = {name.removesuffix("_first_launch") + "_upgrade": route
            for name, route in DESKTOP.items() if name.endswith("_first_launch")}
DESKTOP.update(UPGRADES)
UPGRADE_STEPS = ("started_in_gui", "previous_version_reopened", "update_resumed",
                 "new_version_reopened", "preferences_retained", "archive_reopened",
                 "unverified_results_still_blocked")
GROUPS = {"desktop_validation": (DESKTOP, "not-performed"),
          "domain_validation": (MODULES, "pending-domain-researchers")}
BUILD_FIELDS = ("version", "source_commit", "build_run_id", "installer_manifest_sha256")
# The stable bootstrap can be reused. Only the downloaded payload identifies its release.
UPDATE_DIGESTS = {"windows": "windows_payload_sha256", "windows_zip": "windows_zip_sha256",
                  **{name: name + "_installer_sha256" for name in ("linux", "macos_arm64", "macos_x86_64")}}
ARM_FIELDS = {"macos_arm64_scientific_archive_sha256", "macos_arm64_runtime_image"}
DESKTOP_DETAILS = ("tester", "os_build", "cpu_model", "account_type", "initial_runtime",
                   "runtime_version", "steps")
DOMAIN_DETAILS = ("reviewer", "protocol", "data_scope", "criteria")
COMMON_DETAILS = ("expected", "observed", "report_url")
RESULTS = ("passed", "failed", "not-assessable")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def parse_record(raw):
    """Reject ambiguous JSON, including repeated nested scenario or result keys."""
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "Duplicate JSON field in acceptance evidence")
        return result

    record = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(record, dict), "Expected an acceptance object")
    return record


def review_timestamp(value, label):
    require(isinstance(value, str)
            and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value),
            f"{label} must be a UTC date and time")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as error:
        raise ValueError(f"Invalid {label}") from error
    require(parsed <= datetime.now(timezone.utc), f"{label} is in the future")


def review_evidence(value, label):
    require(isinstance(value, list) and value and all(isinstance(link, str) for link in value),
            f"Missing {label}")
    for link in value:
        parsed = urlsplit(link)
        require(parsed.scheme == "https" and parsed.hostname and parsed.path not in ("", "/")
                and not parsed.username and not parsed.password and not any(c.isspace() for c in link),
                f"{label} must identify an HTTPS resource")


def empty():
    return {group: {check: [{"status": pending}] for check in checks}
            for group, (checks, pending) in GROUPS.items()}


def upgrade_identity(record):
    """Keep the other build and its versioned packages independent of the observed files."""
    return {key: record[key] for key in (*BUILD_FIELDS, *UPDATE_DIGESTS.values())}


def validate_companion(record):
    other = record["upgrade_companion"]
    if other is None:
        return  # Empty drafts and early failures need not claim a second installation.
    require(isinstance(other, dict) and other.keys() == upgrade_identity(record).keys(),
            "Invalid upgrade companion fields")
    require(is_modern_release(other["version"]), "Invalid upgrade companion version")
    before, after = (record, other) if record["version"] == "1.0.0" else (other, record)
    require(tuple(map(int, before["version"].split("."))) < tuple(map(int, after["version"].split("."))),
            "Upgrade requires a newer target version")
    run = other["build_run_id"]
    require(type(run) is int and run > 0 and run != record["build_run_id"],
            "Upgrade requires two different build run IDs")
    for key in ("source_commit", "installer_manifest_sha256", *UPDATE_DIGESTS.values()):
        value = other[key]
        require(isinstance(value, str) and len(value) == (40 if key == "source_commit" else 64)
                and re.fullmatch(r"[a-f0-9]+", value) and value != record[key],
                f"Invalid or reused upgrade companion {key}")


def binding(record, check):
    require(isinstance(check, str) and (check in DESKTOP or check in MODULES), "Unknown evidence check")
    fields = {"check": check, **{key: record[key] for key in BUILD_FIELDS}}
    if check in MODULES:
        return fields
    platform, package = DESKTOP[check]
    arm = package == "macos_arm64"
    runtime = "Lima" if platform == "macos" else "WSL2" if platform.startswith("windows") else "Docker"
    package_digest = "windows_zip_sha256" if package == "windows_zip" else package + "_installer_sha256"
    fields.update(platform=platform, architecture="arm64" if arm else "x86_64", runtime=runtime,
                  package=package, package_sha256=record[package_digest],
                  scientific_archive_sha256=record["macos_arm64_scientific_archive_sha256" if arm
                                                   else "scientific_archive_sha256"])
    if package == "windows":
        # The bootstrap can be reused across releases. Its hash alone cannot
        # identify the application it actually fetched.
        fields["payload_sha256"] = record["windows_payload_sha256"]
    return fields


def form(record, check):
    row = binding(record, check)
    desktop = check in DESKTOP
    fields = DESKTOP_DETAILS if desktop else DOMAIN_DETAILS
    row.update(status="pending", **{key: "" for key in (*fields, *COMMON_DETAILS)})
    if desktop:
        # Never populate an observation from the expected package. The EXE may
        # have selected a different stable payload even on the right machine.
        row.update(tested_at="", logical_cpus=None, ram_mib=None, installed_commit="",
                   observed_package_sha256="")
        if row["package"] == "windows":
            row["observed_payload_sha256"] = ""
        if check in UPGRADES:
            other = record["upgrade_companion"]
            row["upgrade"] = {
                phase: dict.fromkeys(("version", "source_commit", "update_sha256", "state_sha256"), "")
                for phase in ("before", "recovered", "after")
            }
            companion = None if other is None else {
                **{key: other[key] for key in BUILD_FIELDS},
                "update_sha256": other[UPDATE_DIGESTS[row["package"]]],
            }
            row["upgrade"].update(companion=companion, transport="", checks=dict.fromkeys(UPGRADE_STEPS))
    else:
        row["reviewed_at"] = ""
    return row


def require_distinct_files(paths, message):
    """Two names for the same file cannot provide independent measurements."""
    seen = []
    for path in paths:
        require(not any(path.samefile(previous) for previous in seen), message)
        seen.append(path)


def file_digest(path, label):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size,
            f"Missing or empty {label}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_installation(record, row, package, payload, manifest):
    """Measure files supplied by the tester. Never set the outcome from these checks."""
    require(row["check"] in DESKTOP, "Installation files require a desktop observation")
    if payload is not None:
        require(row["package"] == "windows", "Only the Windows bootstrap uses a separate payload")
    for path, key in ((package, "package_sha256"), (payload, "payload_sha256")):
        if path is not None:
            measured = file_digest(path, key)
            require(measured == row[key], f"Selected file differs from candidate {key}")
            row["observed_" + key] = measured
    if manifest is None:
        return
    require(manifest.is_file() and not manifest.is_symlink() and manifest.stat().st_size <= 8 * 1024 * 1024,
            "Invalid installed manifest")
    raw = manifest.read_bytes()
    installed = parse_record(raw)
    require(all(installed.get(k) == row[k] for k in ("version", "source_commit")),
            "Installed manifest differs from candidate version or commit")
    if row["platform"] == "macos":
        arm = row["architecture"] == "arm64"
        require(installed.get("provider") == "lima" and installed.get("architecture") == row["architecture"]
                and installed.get("scientific_platform") == ("linux/arm64" if arm else "linux/amd64")
                and (not arm or installed.get("runtime_image") == record["macos_arm64_runtime_image"]),
                "Installed macOS manifest differs from candidate runtime")
        asset = installed.get("scientific_asset")
    else:
        require(hashlib.sha256(raw).hexdigest() == row["installer_manifest_sha256"],
                "Installed manifest bytes differ from candidate")
        assets = installed.get("assets")
        asset = assets.get("scientific_image") if isinstance(assets, dict) else None
    require(isinstance(asset, dict) and asset.get("sha256") == row["scientific_archive_sha256"],
            "Installed scientific archive differs from candidate")
    row["installed_commit"] = installed["source_commit"]


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def validate_upgrade(row, template, *, measured=False):
    """Require a measured transition even when there is no previous 1.x release."""
    data = row["upgrade"]
    passed = row["status"] == "passed"
    complete = passed or measured
    require(isinstance(data, dict) and data.keys() == template.keys(), "Invalid upgrade fields")
    other = data["companion"]
    require(other == template["companion"] and (other is None or type(other["build_run_id"]) is int),
            "Upgrade differs from companion build or package")
    require(other is not None or not complete, "Missing independent upgrade companion build")
    require(data["transport"] in ("staged", "published") or (not passed and data["transport"] == ""),
            "Identify the upgrade transport")
    steps = data["checks"]
    require(isinstance(steps, dict) and steps.keys() == template["checks"].keys()
            and all(value is True or (not passed and (value is False or value is None))
                    for value in steps.values()), "Missing installed upgrade checks")
    for phase in ("before", "recovered", "after"):
        observed = data[phase]
        require(isinstance(observed, dict) and observed.keys() == template[phase].keys(),
                f"Invalid {phase} upgrade snapshot")
        version = observed["version"]
        require(is_modern_release(version) or (not complete and version == ""), "Invalid upgrade version")
        for field in ("source_commit", "update_sha256", "state_sha256"):
            value = observed[field]
            length = 40 if field == "source_commit" else 64
            require(isinstance(value, str) and ((not complete and not value) or
                    (len(value) == length and re.fullmatch(r"[a-f0-9]+", value))),
                    f"Invalid upgrade {phase} {field}")
    if not complete:
        return
    before, after = data["before"], data["after"]
    keys = ("version", "source_commit", "update_sha256")
    require(all(data["recovered"][key] == before[key] for key in keys),
            "Upgrade interruption did not preserve the prior installation")
    # Keep a measured loss of state recordable as a failure, never as a pass.
    if passed:
        require(before["state_sha256"] == data["recovered"]["state_sha256"] == after["state_sha256"],
                "Upgrade changed retained data")
    # 1.0.0 starts a forward trial. Later candidates are the actual destination.
    # The bootstrap EXE may be reused, so compare its versioned payload.
    candidate, companion = (before, after) if row["version"] == "1.0.0" else (after, before)
    require(candidate["version"] == row["version"] and candidate["source_commit"] == row["source_commit"]
            and candidate["update_sha256"] == row.get("payload_sha256", row["package_sha256"]),
            "Upgrade differs from candidate version, source or bytes")
    require(all(companion[key] == other[key] for key in keys),
            "Upgrade differs from companion version, source or bytes")


def validate_observation(record, check, row, reviewed_at):
    expected = form(record, check)
    require(set(row) == set(expected) | {"report_sha256"}, f"Invalid observation fields for {check}")
    for key, value in binding(record, check).items():
        require(type(row[key]) is type(value) and row[key] == value, f"{check} differs from candidate {key}")
    require(row["status"] in RESULTS, f"Missing or invalid result for {check}")
    desktop = check in DESKTOP
    for key in (*COMMON_DETAILS, *(DESKTOP_DETAILS if desktop else DOMAIN_DETAILS)):
        require(nonempty(row[key]), f"Missing {check} {key}")
    if desktop:
        comparisons = {"installed_commit": "source_commit", "observed_package_sha256": "package_sha256"}
        if row["package"] == "windows":
            comparisons["observed_payload_sha256"] = "payload_sha256"
        for field, key in comparisons.items():
            value = row[field]
            if row["status"] == "passed":
                require(value == row[key], f"{check} differs from candidate {field}")
            else:
                # A failed setup may not have installed anything, or installed different bytes.
                require(isinstance(value, str) and (not value or re.fullmatch(r"[a-f0-9]+", value)
                        and len(value) == len(row[key])), f"Invalid {check} {field}")
        for key in ("logical_cpus", "ram_mib"):
            require(type(row[key]) is int and row[key] > 0, f"Invalid {check} {key}")
        if check in UPGRADES:
            validate_upgrade(row, expected["upgrade"])
    date = row["tested_at" if desktop else "reviewed_at"]
    review_timestamp(date, f"{check} observation time")
    require(reviewed_at is None or date <= reviewed_at, f"{check} postdates acceptance review")
    url = row["report_url"]
    review_evidence([url], f"{check} report")
    parsed = urlsplit(url)
    require(parsed.username is None and not parsed.query and "\\" not in url and parsed.port != 0
            and not any(ord(c) < 32 for c in url), f"Invalid or private report URL for {check}")
    digest = row["report_sha256"]
    require(isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest), f"Invalid {check} report digest")


def attach(record, row, report):
    """Attach the digest of the local report, never the report or its path."""
    check = row.get("check")
    binding(record, check)
    group = "desktop_validation" if check in DESKTOP else "domain_validation"
    require("report_sha256" not in row, "Use a completed form without a precomputed report digest")
    row = dict(row, report_sha256=file_digest(report, f"report for {check}"))
    validate_observation(record, check, row, None)
    rows = record[group][check]
    if rows == [{"status": GROUPS[group][1]}]:
        rows.clear()
    rows.append(row)


def validate(record, *, final):
    """Check all rows, including failed attempts in drafts. Return a status-only summary."""
    validate_companion(record)
    review = record["review"]["reviewed_at"] if final else None
    summary = {}
    for group, (checks, pending) in GROUPS.items():
        entries = record.get(group)
        require(isinstance(entries, dict) and set(entries) == set(checks), f"Incomplete or unknown {group} checks")
        summary[group] = {}
        for check in checks:
            rows = entries[check]
            require(isinstance(rows, list) and rows and all(isinstance(r, dict) for r in rows),
                    f"Missing observations for {check}")
            summary[group][check] = [row.get("status") for row in rows]
            if rows == [{"status": pending}]:
                require(not final or group == "domain_validation", f"Undecided desktop check: {check}")
                continue
            if group == "desktop_validation" and len(rows) == 1 and rows[0].get("status") == "deferred":
                require(check not in UPGRADES, f"Installed upgrade cannot be deferred: {check}")
                require(set(rows[0]) == {"status", "reason"} and nonempty(rows[0]["reason"]),
                        f"A deferred check needs a reason and cannot claim evidence: {check}")
                continue
            seen = set()
            for row in rows:
                validate_observation(record, check, row, review)
                require(row["report_sha256"] not in seen, f"Repeated observation for {check}")
                seen.add(row["report_sha256"])
                require(not final or row["status"] == "passed", f"Unresolved {check} result")
    return summary


def validate_build_time(record, run, *, companion=False):
    """A later review cannot re-label observations from before this build."""
    if record.get("schema_version") != INSTALLED_SCHEMA:
        return
    created = run.get("created_at")
    review_timestamp(created, "Installer build creation time")
    require(record["review"]["reviewed_at"] >= created, "Acceptance review predates the installer build")
    for group in GROUPS:
        for check, rows in record[group].items():
            if companion and check not in UPGRADES:
                continue
            for row in rows:
                if row["status"] in RESULTS:
                    stamp = row["tested_at" if check in DESKTOP else "reviewed_at"]
                    require(stamp >= created, f"{check} predates the installer build")
