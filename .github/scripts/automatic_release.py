"""Publish a committed acceptance after its main-branch CI succeeds."""

import json
import os
from pathlib import Path
import re
import subprocess
import urllib.error

from acceptance_ci import read_record
from ci_changes import acceptance_only, changed_paths
from release_acceptance import explicit_publication_contract
import publish_windows_release as publisher
from scientific_reuse import fetch_json


def accepted_paths(event, revision, *, fetch=fetch_json):
    trigger = event.get("workflow_run") or {}
    run_id = trigger.get("id")
    attempt = trigger.get("run_attempt")
    publisher.require(type(run_id) is int and run_id > 0 and type(attempt) is int and attempt > 0,
                      "Missing completed CI run or attempt")
    endpoint = f"actions/runs/{run_id}/attempts/{attempt}"
    run = fetch(endpoint)
    publisher.require(run.get("id") == run_id and run.get("run_attempt") == attempt and run.get("head_sha") == revision
                      and run.get("head_branch") == "main" and run.get("event") == "push"
                      and run.get("path") == ".github/workflows/ci.yml"
                      and (run.get("status"), run.get("conclusion")) == ("completed", "success")
                      and all(publisher.official_run_repository(run.get(field)) for field in ("repository", "head_repository")),
                      "Automatic publication requires this repository's successful main push CI")
    jobs = fetch(f"{endpoint}/jobs?per_page=100")["jobs"]
    gates = [job for job in jobs if job.get("name") == "required"]
    publisher.require(len(gates) == 1 and gates[0].get("conclusion") == "success",
                      "Automatic publication requires successful required verification")
    checks = [job for job in jobs if job.get("name") == "acceptance"]
    publisher.require(len(checks) <= 1, "Ambiguous acceptance verification")
    if not checks or checks[0].get("conclusion") == "skipped":
        return []
    publisher.require(checks[0].get("conclusion") == "success",
                      "Automatic publication requires successful acceptance verification")
    # A rebase merge can add multiple commits. GitHub binds this step's name to
    # event.before for the entire push that CI classified and verified.
    prefix = "Verified acceptance-only push from "
    markers = [step for step in checks[0].get("steps", []) if step.get("name", "").startswith(prefix)]
    if not markers or (len(markers) == 1 and markers[0].get("conclusion") == "skipped"):
        return []  # Ordinary changes and older CI runs carry no publication proof.
    publisher.require(len(markers) == 1 and markers[0].get("conclusion") == "success",
                      "Incomplete acceptance-only push verification")
    base = markers[0]["name"].removeprefix(prefix)
    publisher.require(re.fullmatch(r"[0-9a-f]{40}", base) and base != "0" * 40,
                      "Invalid acceptance-only push base")
    paths = changed_paths(base, revision)
    publisher.require(acceptance_only(paths), "Verified push range must contain only acceptance records")
    return paths


def release_channel(version, record=None):
    if explicit_publication_contract(version):
        channel = (record or {}).get("publication_channel")
        publisher.require(channel in {"stable", "testing"}, "Missing authorized publication channel")
        return publisher.publication_channel(version, channel)
    return "stable" if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) else "testing"


def validate_publication(record, run_id, source, channel):
    publisher.require(str(record["build_run_id"]) == run_id and record["source_commit"] == source
                      and release_channel(record["version"], record) == channel,
                      "Automatic publication arguments differ from the accepted record")


def existing_release(version, *, fetch=fetch_json):
    try:
        return fetch(f"releases/tags/v{version}")
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        return None


def publication_arguments(record, existing):
    channel = release_channel(record["version"], record)
    operation = "prepare-and-publish"
    identity = []
    if existing is not None:
        publisher.require(type(existing.get("id")) is int and existing["id"] > 0
                          and type(existing.get("draft")) is bool, "Invalid existing release")
        if existing["draft"]:
            identity = ["--draft-release-id", str(existing["id"])]
        else:
            publisher.require(existing.get("tag_name") == "v" + record["version"]
                              and existing.get("target_commitish") == record["source_commit"]
                              and existing.get("prerelease") == (channel == "testing"),
                              "An existing public release conflicts with this acceptance")
            # Verify against the same staged inventory as initial publication.
            operation = "verify-public"
            identity = ["--release-id", str(existing["id"])]
    return ["--operation", operation, "--run-id", str(record["build_run_id"]),
            "--source-commit", record["source_commit"], "--channel", channel, *identity]


def main():
    publisher.require(publisher.official_actions_context() and os.environ.get("GITHUB_REPOSITORY") == publisher.REPO
                      and os.environ.get("GITHUB_EVENT_NAME") == "workflow_run"
                      and os.environ.get("GITHUB_REF") == "refs/heads/main",
                      "Automatic publication must run on the owned main branch")
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    revision = publisher.command("git", "rev-parse", "HEAD")
    paths = accepted_paths(event, revision)
    if not paths:
        print("No acceptance-only main change; no automatic publication requested.")
    if os.environ.get("NEWPAT_ACCEPTANCE_SELECT") == "1":
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(f"publish={str(bool(paths)).lower()}\n")
        return
    if not paths:
        return
    # The shared publication queue can delay this run. Bind it to the record
    # still authorized on main before writing GitHub release assets.
    current = fetch_json("git/ref/heads/main")["object"]["sha"]
    publisher.require(re.fullmatch(r"[0-9a-f]{40}", current), "Missing current main revision")
    if current != revision:
        publisher.command("git", "fetch", "--no-tags", "origin", current)
    for path in sorted(paths):
        record = read_record(path, revision)
        publisher.require(publisher.source_bytes(current, path) == publisher.source_bytes(revision, path),
                          "The accepted publication record changed while queued")
        existing = existing_release(record["version"])
        args = publication_arguments(record, existing)
        try:
            publisher.main(args)
        except (ValueError, subprocess.CalledProcessError) as error:
            if existing is not None and existing["draft"] is False:
                error.add_note("If this release was prepared on a different main revision, dispatch verify-public "
                               "with its public release ID and the original preparation SHA from the trusted "
                               "Actions summary. Verification still requires the complete accepted inventory.")
            raise


if __name__ == "__main__":
    main()
