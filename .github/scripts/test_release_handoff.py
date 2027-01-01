"""Acceptance-only CI and automatic publication keep exact build ownership."""

import copy
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import acceptance_ci as checker
import automatic_release as automatic
from ci_changes import changed_paths
import publish_windows_release as publisher
import qualification_evidence as qualification


ROOT = Path(__file__).resolve().parents[2]
RECORD_PATH = ".github/release-acceptance/v0.8.60.json"


def record_fixture():
    return json.loads((ROOT / RECORD_PATH).read_text(encoding="utf-8"))


class AcceptanceBuildTests(unittest.TestCase):
    def setUp(self):
        self.record = record_fixture()
        self.run = {
            "id": self.record["build_run_id"], "head_sha": self.record["source_commit"],
            "status": "completed", "conclusion": "success", "event": "workflow_dispatch",
            "path": ".github/workflows/windows-installer.yml",
            "repository": {"full_name": publisher.REPO, "id": int(publisher.REPOSITORY_ID)}, "head_repository": {"full_name": publisher.REPO, "id": int(publisher.REPOSITORY_ID)},
        }
        self.jobs = [{"name": name, "conclusion": "success"}
                     for name in publisher.required_build_jobs(self.record["version"])]

    def test_successful_exact_build_and_every_platform_are_required(self):
        checker.validate_build(self.record, self.run, self.jobs)
        for field, value in (("id", 12), ("head_sha", "f" * 40), ("conclusion", "failure"),
                             ("event", "pull_request"), ("path", ".github/workflows/ci.yml"),
                             ("head_repository", {"full_name": "fork/newpat"})):
            with self.subTest(field=field), self.assertRaises(ValueError):
                checker.validate_build(self.record, dict(self.run, **{field: value}), self.jobs)
        for index in range(len(self.jobs)):
            jobs = copy.deepcopy(self.jobs)
            jobs[index]["conclusion"] = "skipped"
            with self.subTest(job=jobs[index]["name"]), self.assertRaises(ValueError):
                checker.validate_build(self.record, self.run, jobs)

    def test_evidence_must_belong_to_exact_nonexpired_build(self):
        artifact = {"name": "newpat-installer-set-evidence", "expired": False,
                    "workflow_run": {"id": self.run["id"], "head_sha": self.run["head_sha"]}}
        self.assertEqual(checker.evidence_artifact({"artifacts": [artifact]}, self.record), artifact)
        for candidate in (dict(artifact, expired=True), dict(artifact, workflow_run={"id": 12}),
                          dict(artifact, workflow_run={"id": self.run["id"], "head_sha": "f" * 40})):
            with self.assertRaises(ValueError):
                checker.evidence_artifact({"artifacts": [candidate]}, self.record)
        with self.assertRaises(ValueError):
            checker.evidence_artifact({"artifacts": [artifact, artifact]}, self.record)

    def test_gui_build_requires_testing_and_every_native_platform_job(self):
        for version in ("0.9.0", "0.9.1", "0.9.5"):
            with self.subTest(version=version):
                self.check_gui_build(version)

    def test_first_stable_newpat_keeps_all_preview_platform_checks(self):
        record = dict(self.record, version="0.9.7", publication_channel="stable")
        required = publisher.required_build_jobs("0.9.5")
        self.assertEqual(publisher.required_build_jobs("0.9.7"), required)
        jobs = [{"name": name, "conclusion": "success"} for name in required]
        checker.validate_build(record, self.run, jobs)
        for index, job in enumerate(jobs):
            with self.subTest(job=job["name"]), self.assertRaisesRegex(ValueError, "build job"):
                checker.validate_build(record, self.run, jobs[:index] + jobs[index + 1:])

    def check_gui_build(self, version):
        record = dict(self.record, version=version, publication_channel="testing")
        jobs = [{"name": name, "conclusion": "success"}
                for name in publisher.required_build_jobs(record["version"])]
        self.assertTrue({"macos-installer (arm64)", "macos-installer (x86_64)"}
                        <= {job["name"] for job in jobs})
        checker.validate_build(record, self.run, jobs)
        for channel in (None, "stable"):
            with self.subTest(channel=channel), self.assertRaisesRegex(ValueError, "explicit testing"):
                checker.validate_build(dict(record, publication_channel=channel), self.run, jobs)
        for index in range(len(jobs)):
            with self.subTest(job=jobs[index]["name"]), self.assertRaisesRegex(ValueError, "build job"):
                checker.validate_build(record, self.run, jobs[:index] + jobs[index + 1:])

    def test_symlink_missing_and_wrong_version_records_are_rejected(self):
        for mode in ("", "120000 blob abc\t" + RECORD_PATH):
            with patch.object(publisher, "command", return_value=mode), self.assertRaises(ValueError):
                checker.read_record(RECORD_PATH, "b" * 40)
        with patch.object(publisher, "command", return_value="100644 blob abc\t" + RECORD_PATH), \
                patch.object(publisher, "source_bytes", return_value=json.dumps(self.record).encode()), \
                patch.object(publisher, "committed_version", return_value="0.8.61"), self.assertRaises(ValueError):
            checker.read_record(RECORD_PATH, "b" * 40)


class AcceptanceEvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.record = record_fixture()
        self.manifest = {"version": self.record["version"], "source_commit": self.record["source_commit"],
                         "assets": {"scientific_image": {"sha256": self.record["scientific_archive_sha256"]}}}
        self.components = self.root / "components"
        self.components.mkdir()
        manifest_bytes = json.dumps(self.manifest).encode()
        (self.components / "installer-manifest.json").write_bytes(manifest_bytes)
        self.record["installer_manifest_sha256"] = qualification.digest(manifest_bytes)
        self.installer_set = {
            "version": self.record["version"], "source_commit": self.record["source_commit"],
            "installer_manifest_sha256": self.record["installer_manifest_sha256"],
            "scientific_archive": {"sha256": self.record["scientific_archive_sha256"]},
            "linux_upgrade_check": {"sha256": self.record["linux_upgrade_check_sha256"]},
            "publication_authorized": False,
        }
        for key in ("windows", "linux", "macos_arm64", "macos_x86_64"):
            self.installer_set[key] = {"sha256": self.record[key + "_installer_sha256"]}
        self.evidence = self.root / "evidence"
        qualification.build(self.evidence, self.installer_set, {"components": self.components})
        (self.evidence / "installer-set-check.json").write_text(json.dumps(self.installer_set))
        self.record["qualification_evidence_sha256"] = publisher.sha256(self.evidence / qualification.ARCHIVE)

    def verify(self):
        # Numerical comparison and baseline validation have their own extensive
        # fixtures. Here they must be reached only after the real byte checks.
        with patch.object(publisher, "verify_research_baseline") as baseline, \
                patch.object(checker.acceptance, "verify_scientific_equivalence") as scientific:
            result = checker.verify_evidence(self.record, self.evidence)
            baseline.assert_called_once()
            scientific.assert_called_once()
            return result

    def test_real_archive_and_manifest_hashes_reach_scientific_validators(self):
        self.assertEqual(self.verify(), self.installer_set)

    def test_replaced_installer_cannot_pass_acceptance(self):
        self.installer_set["windows"]["sha256"] = "f" * 64
        (self.evidence / "installer-set-check.json").write_text(json.dumps(self.installer_set))
        with self.assertRaisesRegex(ValueError, "hashes do not identify"):
            self.verify()

    def test_tampered_archive_cannot_reach_numerical_verification(self):
        with (self.evidence / qualification.ARCHIVE).open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(ValueError, "archive bytes mismatch"):
            self.verify()

    def test_different_accepted_qualification_hash_is_rejected(self):
        self.record["qualification_evidence_sha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "differs from acceptance"):
            self.verify()


class AutomaticPublicationTests(unittest.TestCase):
    def setUp(self):
        self.revision = "b" * 40
        self.base = "a" * 40
        self.run = {"id": 123, "run_attempt": 2, "head_sha": self.revision, "head_branch": "main", "event": "push",
                    "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "success",
                    "repository": {"full_name": publisher.REPO, "id": int(publisher.REPOSITORY_ID)}, "head_repository": {"full_name": publisher.REPO, "id": int(publisher.REPOSITORY_ID)}}
        self.marker = {"name": f"Verified acceptance-only push from {self.base}", "conclusion": "success"}
        self.jobs = [{"name": "acceptance", "conclusion": "success", "steps": [self.marker]},
                     {"name": "required", "conclusion": "success"}]

    def paths(self, run=None, jobs=None, paths=None):
        responses = {"actions/runs/123/attempts/2": run or self.run,
                     "actions/runs/123/attempts/2/jobs?per_page=100": {"jobs": self.jobs if jobs is None else jobs}}
        event = {"workflow_run": {"id": 123, "run_attempt": 2}}
        if paths is None:
            return automatic.accepted_paths(event, self.revision, fetch=responses.__getitem__)
        with patch.object(automatic, "changed_paths", return_value=paths) as diff:
            result = automatic.accepted_paths(event, self.revision, fetch=responses.__getitem__)
            diff.assert_called_once_with(self.base, self.revision)
            return result

    def test_completed_main_ci_selects_acceptance_only(self):
        self.assertEqual(self.paths(paths=[RECORD_PATH]), [RECORD_PATH])
        for paths in ([RECORD_PATH, "src/newpat/cli.py"], []):
            with self.subTest(paths=paths), self.assertRaisesRegex(ValueError, "push range"):
                self.paths(paths=paths)

    def test_rebase_push_compares_all_commits_with_the_ci_base(self):
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary)
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=repository, text=True).strip()
            git("init", "-q")
            git("config", "user.email", "ci@example.invalid")
            git("config", "user.name", "CI test")
            git("commit", "-qm", "base", "--allow-empty")
            original = git("rev-parse", "HEAD")
            (repository / "application.py").write_text("changed\n")
            git("add", ".")
            git("commit", "-qm", "application changes")
            records_base = git("rev-parse", "HEAD")
            second_path = ".github/release-acceptance/v0.8.61.json"
            for path in (RECORD_PATH, second_path):
                target = repository / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("{}")
                git("add", path)
                git("commit", "-qm", path)
            self.revision = self.run["head_sha"] = git("rev-parse", "HEAD")
            with patch.object(automatic, "changed_paths",
                              side_effect=lambda base, head: changed_paths(base, head, repository=repository)):
                self.marker["name"] = f"Verified acceptance-only push from {original}"
                with self.assertRaisesRegex(ValueError, "push range"):
                    self.paths()
                self.marker["name"] = f"Verified acceptance-only push from {records_base}"
                self.assertEqual(self.paths(), [RECORD_PATH, second_path])

    def test_fork_pr_failed_wrong_workflow_or_different_commit_cannot_publish(self):
        for field, value in (("id", 124), ("run_attempt", 1), ("head_sha", "c" * 40), ("head_branch", "feature"),
                             ("event", "pull_request"), ("path", ".github/workflows/other.yml"),
                             ("conclusion", "failure"), ("status", "in_progress"),
                             ("head_repository", {"full_name": "fork/newpat"})):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.paths(run=dict(self.run, **{field: value}))

    def test_mixed_ordinary_and_legacy_runs_have_no_publication_proof(self):
        for jobs in (self.jobs[1:], [{"name": "acceptance", "conclusion": "skipped"}, self.jobs[1]],
                     [dict(self.jobs[0], steps=[]), self.jobs[1]],
                     [dict(self.jobs[0], steps=[dict(self.marker, conclusion="skipped")]), self.jobs[1]]):
            with self.subTest(jobs=jobs):
                self.assertEqual(self.paths(jobs=jobs), [])

    def test_required_job_and_unique_proof_are_mandatory(self):
        for jobs in (self.jobs[:1], [self.jobs[0], dict(self.jobs[1], conclusion="skipped")],
                     self.jobs + self.jobs[:1], [dict(self.jobs[0], steps=[self.marker] * 2), self.jobs[1]],
                     [dict(self.jobs[0], steps=[dict(self.marker, conclusion="cancelled")]), self.jobs[1]],
                     [dict(self.jobs[0], steps=[dict(self.marker, name="Verified acceptance-only push from invalid")]),
                      self.jobs[1]]):
            with self.subTest(jobs=jobs), self.assertRaises(ValueError):
                self.paths(jobs=jobs)

    def test_automatic_arguments_are_bound_to_the_reviewed_record(self):
        record = record_fixture()
        automatic.validate_publication(record, str(record["build_run_id"]), record["source_commit"], "stable")
        for run, sha, channel in (("12", record["source_commit"], "stable"),
                                  (str(record["build_run_id"]), "f" * 40, "stable"),
                                  (str(record["build_run_id"]), record["source_commit"], "testing")):
            with self.assertRaises(ValueError):
                automatic.validate_publication(record, run, sha, channel)

    def test_retry_verifies_public_release_and_resumes_exact_draft(self):
        record = record_fixture()
        version = record["version"]
        existing = {"tag_name": "v" + version, "target_commitish": record["source_commit"],
                    "draft": False, "prerelease": False, "id": 42}
        expected = ["--operation", "verify-public", "--run-id", str(record["build_run_id"]),
                    "--source-commit", record["source_commit"], "--channel", "stable", "--release-id", "42"]
        self.assertEqual(automatic.publication_arguments(record, existing), expected)
        draft = automatic.publication_arguments(record, dict(existing, draft=True))
        self.assertEqual(draft, ["--operation", "prepare-and-publish", *expected[2:-2], "--draft-release-id", "42"])
        self.assertEqual(automatic.publication_arguments(record, None), draft[:-2])
        for change in ({"target_commitish": "f" * 40}, {"tag_name": "vother"}, {"prerelease": True},
                       {"draft": None}, {"id": 0}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                automatic.publication_arguments(record, dict(existing, **change))
        self.assertEqual(automatic.release_channel("0.9.0a1", {"publication_channel": "testing"}), "testing")

    def test_numeric_candidate_obeys_explicit_channel(self):
        record = dict(record_fixture(), version="0.8.70", publication_channel="testing")
        self.assertEqual(automatic.publication_arguments(record, None)[-1], "testing")
        record["publication_channel"] = "stable"
        self.assertEqual(automatic.publication_arguments(record, None)[-1], "stable")
        record.pop("publication_channel")
        with self.assertRaisesRegex(ValueError, "authorized publication channel"):
            automatic.publication_arguments(record, None)

    def test_gui_candidate_cannot_implicitly_or_explicitly_be_promoted_to_stable(self):
        for version in ("0.9.0", "0.9.0a1", "0.9.1", "0.9.1rc1", "0.9.5", "0.9.5rc1"):
            record = dict(record_fixture(), version=version, publication_channel="testing")
            self.assertEqual(automatic.publication_arguments(record, None)[-1], "testing")
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "testing publication"):
                automatic.publication_arguments(dict(record, publication_channel="stable"), None)
            record.pop("publication_channel")
            with self.assertRaisesRegex(ValueError, "authorized publication channel"):
                automatic.publication_arguments(record, None)
        self.assertEqual(automatic.release_channel("0.9.2", {"publication_channel": "stable"}), "stable")

    def test_public_retry_checks_every_staged_asset_without_writing(self):
        version = "0.9.100"
        tag = "v" + version
        names = ["wsl-rootfs.tar.gz", "SHA256SUMS", "release-provenance.json", "update-manifest.json",
                 "update-manifest-macos.json", "NewPat-Setup.exe", "qualification-evidence.zip",
                 f"NewPat-{version}-Windows-complete.zip", f"NewPat-{version}-Windows-payload.zip",
                 publisher.windows_feed_filename("zip", version), publisher.windows_feed_filename("bootstrap", version)]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            files = {name: root / name for name in names}
            for name, path in files.items():
                path.write_bytes(name.encode())
            assets = [{"name": name, "size": path.stat().st_size, "digest": "sha256:" + publisher.sha256(path),
                       "state": "uploaded"} for name, path in files.items()]
            public = {"id": 42, "draft": False, "tag_name": tag, "prerelease": False,
                      "target_commitish": self.revision, "body": "notes", "assets": assets}

            def verify(response):
                with patch.object(publisher, "api", return_value=response) as api, \
                        patch.object(publisher, "check_tag") as check, \
                        patch.object(publisher, "command", side_effect=AssertionError("unexpected write")), \
                        patch.object(publisher, "create_draft", side_effect=AssertionError("unexpected draft")):
                    try:
                        return publisher.process_release("verify-public", files, self.revision, tag, version,
                                                         "notes", root, channel="stable", draft_id="42")
                    finally:
                        api.assert_called_once_with("releases/42")
                        if response["id"] == 42:
                            check.assert_called_once_with(tag, self.revision, required=True)

            self.assertEqual(verify(public), public)
            for position, asset in enumerate(assets):
                for replacement in ([], [dict(asset, digest="sha256:" + "f" * 64)], [dict(asset, size=1)],
                                    [dict(asset, state="new")], [asset, asset]):
                    altered = assets[:position] + replacement + assets[position + 1:]
                    with self.subTest(name=asset["name"], replacement=replacement), self.assertRaises(ValueError):
                        verify(dict(public, assets=altered))
            for change in ({"assets": assets + [dict(assets[0], name="unexpected.txt")]}, {"draft": True},
                           {"prerelease": True}, {"target_commitish": self.base}, {"body": "changed"},
                           {"tag_name": "vother"}, {"id": 43}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    verify(dict(public, **change))

    def test_unavailable_build_artifact_cannot_verify_a_public_retry(self):
        failure = subprocess.CalledProcessError(1, ["gh", "run", "download"])
        with tempfile.TemporaryDirectory() as folder, patch.object(publisher, "command", side_effect=failure) as run:
            with self.assertRaisesRegex(ValueError, "original artifacts from build 123.*expired"):
                publisher.download_build_artifacts("123", Path(folder), ("newpat-linux-setup",), verifying_public=True)
            run.assert_called_once_with("gh", "run", "download", "123", "--repo", publisher.REPO,
                                        "--name", "newpat-linux-setup", "--dir", folder)

    def test_public_retry_rejects_partially_available_build_artifacts(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(publisher, "command", return_value=""):
            destination = Path(folder)
            (destination / "newpat-linux-setup").mkdir()
            with self.assertRaisesRegex(ValueError, "missing original artifacts.*newpat-installer-set-evidence"):
                publisher.download_build_artifacts("123", destination, ("newpat-linux-setup", "newpat-installer-set-evidence"),
                                                   verifying_public=True)

    def test_publication_actions_use_the_same_full_commit_as_source_ci(self):
        workflows = ROOT / ".github/workflows"
        for action in ("checkout", "setup-python"):
            pattern = re.compile(rf"""(?m)^\s*(?:-\s+)?uses:\s*["']?actions/{action}@([^"'\s#]+)""")
            ci = set(pattern.findall((workflows / "ci.yml").read_text(encoding="utf-8")))
            self.assertEqual(len(ci), 1, action)
            self.assertRegex(next(iter(ci)), r"^[a-f0-9]{40}$")
            for name in ("publish-accepted-release.yml", "publish-windows-release.yml"):
                with self.subTest(workflow=name, action=action):
                    revisions = pattern.findall((workflows / name).read_text(encoding="utf-8"))
                    self.assertEqual(set(revisions), ci)

    def test_workflows_only_push_main_and_retain_protected_gate(self):
        ci = (ROOT / ".github/workflows/ci.yml").read_text()
        self.assertIn("  push:\n    branches: [main]", ci)
        self.assertIn("  pull_request:", ci)
        self.assertIn("  workflow_dispatch:", ci)
        self.assertRegex(ci.split("\n  required:\n", 1)[1], r"needs: \[[^\n]*\bacceptance\b")
        marker = ci.split("run: python .github/scripts/acceptance_ci.py\n", 1)[1].split("\n  documentation:", 1)[0]
        self.assertIn("Verified acceptance-only push from ${{ github.event.before }}", marker)
        self.assertIn("github.event_name == 'push' && github.ref == 'refs/heads/main'", marker)
        self.assertIn("needs.changes.outputs.acceptance_only == 'true'", marker)
        automatic_workflow = (ROOT / ".github/workflows/publish-accepted-release.yml").read_text()
        self.assertIn("    branches: [main]", automatic_workflow)
        self.assertIn("github.event.workflow_run.event == 'push'", automatic_workflow)
        self.assertIn("ref: ${{ github.event.workflow_run.head_sha }}", automatic_workflow)
        self.assertIn("group: publish-newpat-release", automatic_workflow)
        self.assertNotIn("pull_request_target", automatic_workflow)


if __name__ == "__main__":
    unittest.main()
