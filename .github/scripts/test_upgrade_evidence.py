"""Synthetic installer evidence for the independent endpoint of an installed upgrade."""

import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import acceptance_ci
import publish_windows_release as publisher
import qualification_evidence as qualification
import release_acceptance as acceptance
from test_candidate_evidence import companion_set, digest, installer_set, reviewed_candidate, validate


REVISION = "b" * 40


def build_artifact(root, packages, run_id):
    """Produce the same bounded files that the build hands to the acceptance job."""
    folder = root / str(run_id)
    common, arm, bundle = folder / "components", folder / "macos-arm64-package", folder / "evidence"
    common.mkdir(parents=True)
    arm.mkdir()
    mac = packages["macos_arm64"]
    manifest = {"version": packages["version"], "source_commit": packages["source_commit"],
                "assets": {"scientific_image": packages["scientific_archive"]}}
    native = dict(manifest, runtime_image=mac["runtime_image"], scientific_platform="linux/arm64",
                  assets={"scientific_image": {"sha256": mac["scientific_archive_sha256"]}})
    (common / publisher.MANIFEST).write_bytes(json.dumps(manifest).encode())
    (arm / "arm64-scientific.json").write_bytes(json.dumps(native).encode())
    packages["installer_manifest_sha256"] = publisher.sha256(common / publisher.MANIFEST)
    mac["scientific_identity_sha256"] = publisher.sha256(arm / "arm64-scientific.json")
    qualification.build(bundle, packages, {p.name: p for p in (common, arm)})
    (bundle / "installer-set-check.json").write_bytes(json.dumps(packages).encode())
    return bundle


class UpgradeBuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.current, self.other = installer_set(), companion_set()
        self.artifacts, self.api = {}, {}
        self.downloaded = []
        repo = {"full_name": publisher.REPO, "id": int(publisher.REPOSITORY_ID)}
        for run, packages in ((123, self.current), (456, self.other)):
            self.artifacts[run] = build_artifact(Path(temp.name), packages, run)
            route = f"actions/runs/{run}"
            identity = {"id": run, "head_sha": packages["source_commit"]}
            self.api[route] = dict(identity, status="completed", conclusion="success",
                                   event="workflow_dispatch", path=".github/workflows/windows-installer.yml",
                                   repository=repo, head_repository=repo, created_at="2026-01-02T00:00:00Z")
            jobs = [{"name": name, "conclusion": "success"}
                    for name in publisher.required_build_jobs(packages["version"])]
            self.api[route + "/jobs?per_page=100"] = {"jobs": jobs}
            artifact = {"name": "newpat-installer-set-evidence", "workflow_run": identity, "expired": False}
            self.api[route + "/artifacts?per_page=100"] = {"artifacts": [artifact]}

    def download(self, artifact, path):
        run = artifact["workflow_run"]["id"]
        self.downloaded.append(run)
        with zipfile.ZipFile(path, "x") as archive:
            for entry in self.artifacts[run].iterdir():
                archive.write(entry, entry.name)

    def verify(self, record):
        acceptance_ci.verify_companion(record, REVISION, fetch=self.api.__getitem__, download=self.download)

    def test_1_0_0_requires_both_successful_builds_without_accepting_the_target(self):
        for channel in ("stable", "testing"):
            record = reviewed_candidate(self.current, channel, other=self.other)
            record["qualification_evidence_sha256"] = publisher.sha256(self.artifacts[123] / qualification.ARCHIVE)
            self.downloaded.clear()
            with patch.object(acceptance_ci, "read_record", return_value=record) as read, \
                    patch.object(publisher, "verify_research_baseline"), \
                    patch.object(acceptance, "verify_scientific_equivalence") as scientific:
                path = acceptance.acceptance_path("1.0.0")
                acceptance_ci.verify_record(path, REVISION, fetch=self.api.__getitem__, download=self.download)
                self.assertEqual(self.downloaded, [123, 456])
                read.assert_called_once_with(path, REVISION)
                scientific.assert_called_once()

    def test_1_0_0_rechecks_the_target_even_if_every_submitted_field_agrees(self):
        for package in ("windows_payload", "windows_zip", "linux", "macos_arm64", "macos_x86_64"):
            forged = copy.deepcopy(self.other)
            forged[package]["sha256"] = digest("incorrect " + package)
            record = reviewed_candidate(self.current, other=forged)
            validate(record, self.current)
            with self.subTest(package=package), self.assertRaisesRegex(ValueError, "independent build"):
                self.verify(record)

    def test_publisher_stops_before_staging_on_a_substituted_companion(self):
        context = {"GITHUB_REPOSITORY": publisher.REPO, "GITHUB_REF": "refs/heads/main",
                   "GITHUB_EVENT_NAME": "workflow_dispatch"}
        forged = copy.deepcopy(self.other)
        forged["windows_payload"]["sha256"] = digest("unexpected download")
        verify = acceptance_ci.verify_companion
        for channel in ("stable", "testing"):
            record = reviewed_candidate(self.current, channel, other=forged)
            with patch.dict(os.environ, context), patch.object(publisher, "official_actions_context", return_value=True), \
                    patch.object(publisher.subprocess, "run"), patch.object(publisher, "command", return_value=REVISION), \
                    patch.object(publisher, "committed_version", return_value="1.0.0"), \
                    patch.object(publisher, "source_bytes", return_value=json.dumps(record).encode()), \
                    patch.object(publisher, "verify_research_baseline"), \
                    patch.object(publisher, "api", side_effect=self.api.__getitem__), \
                    patch.object(acceptance_ci, "verify_companion", side_effect=lambda r, rev:
                                 verify(r, rev, fetch=self.api.__getitem__, download=self.download)) as gate, \
                    patch.object(publisher, "download_build_artifacts") as stage, \
                    patch.object(publisher, "process_release") as publish:
                with self.assertRaisesRegex(ValueError, "independent build"):
                    publisher.main(["--operation", "prepare-and-publish", "--channel", channel,
                                    "--run-id", "123", "--source-commit", self.current["source_commit"]])
                gate.assert_called_once_with(record, REVISION)
                stage.assert_not_called()
                publish.assert_not_called()

    def test_companion_run_must_match_source_date_jobs_and_artifact(self):
        record = reviewed_candidate(self.current, other=self.other)
        route = "actions/runs/456"
        # A first launch can precede the secondary build. An upgrade cannot.
        record["desktop_validation"]["ubuntu_first_launch"][0]["tested_at"] = "2026-01-01T23:59:59Z"
        self.verify(record)
        for changes in ({"event": "push"}, {"created_at": "2026-01-03T03:04:06Z"},
                        {"head_sha": "f" * 40}, {"id": 123}, {"conclusion": "failure"}):
            with self.subTest(changes=changes), patch.dict(self.api[route], changes), self.assertRaises(ValueError):
                self.verify(record)
        with patch.dict(self.api[route + "/jobs?per_page=100"], jobs=[]), self.assertRaisesRegex(ValueError, "job"):
            self.verify(record)
        artifact = self.api[route + "/artifacts?per_page=100"]["artifacts"][0]
        with patch.dict(artifact, expired=True), self.assertRaisesRegex(ValueError, "expired"):
            self.verify(record)

    def test_later_release_uses_an_accepted_predecessor_after_artifacts_expire(self):
        previous = reviewed_candidate(self.current)
        unavailable = Mock(side_effect=AssertionError("Unexpected historical artifact request"))
        for channel in ("testing", "stable"):
            record = reviewed_candidate(self.other, channel, other=self.current, run_id=456, other_run=123)
            validate(record, self.other)
            with patch.object(acceptance_ci, "read_record", return_value=previous) as read:
                acceptance_ci.verify_companion(record, REVISION, fetch=unavailable, download=unavailable)
                read.assert_called_once_with(acceptance.acceptance_path("1.0.0"), REVISION)
                for field, value in (("build_run_id", 777), ("windows_payload_sha256", digest("forged")),
                                     ("installer_manifest_sha256", digest("other manifest"))):
                    read.return_value = dict(previous, **{field: value})
                    with self.subTest(channel=channel, field=field), self.assertRaisesRegex(ValueError, "independent"):
                        acceptance_ci.verify_companion(record, REVISION, fetch=unavailable, download=unavailable)


if __name__ == "__main__":
    unittest.main()
