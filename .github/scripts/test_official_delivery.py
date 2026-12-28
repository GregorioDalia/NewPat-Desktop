"""Official four-platform candidates preserve explicit source and byte ownership."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import textwrap
import tomllib
import unittest
from unittest import mock

from test_candidate_evidence import installer_set, reviewed_candidate


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


source = load("verify_release_source")
downloads = load("installer_downloads")
publisher = load("publish_windows_release")


def installer_workflow():
    return (Path(__file__).resolve().parents[1] / "workflows/windows-installer.yml").read_text(encoding="utf-8")


class OfficialDeliveryTests(unittest.TestCase):
    def test_source_preflight_uses_real_distribution_blobs_and_manifest_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            repository = Path(temp)
            def git(*args):
                return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                                *args], cwd=repository, text=True).strip()

            git("init", "--quiet")
            report = "docs/validation/0.9.10-desktop-scheduling.json"
            protected = "docs/validation/unreviewed.json"
            inventory = source.acceptance.REQUIRED_OPERATIVE_PATHS | {"distribution-files.txt"}
            for name in inventory | {report, protected}:
                path = repository / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture", encoding="utf-8")
            def commit(paths):
                (repository / "distribution-files.txt").write_text("\n".join(sorted(paths)), encoding="utf-8")
                git("add", ".")
                git("commit", "-qm", "Fixture")
                return git("rev-parse", "HEAD")

            baseline = commit(inventory)
            candidate = commit(inventory | {report})
            self.assertEqual(source.check_reviewable_delta("0.9.10", baseline, candidate, repository=repository),
                             {report})
            with self.assertRaisesRegex(ValueError, "0.9.10-desktop-scheduling"):
                source.check_reviewable_delta("0.9.9", baseline, candidate, repository=repository)
            rejected = commit(inventory | {report, protected})
            with self.assertRaisesRegex(ValueError, "unreviewed.json"):
                source.check_reviewable_delta("0.9.10", baseline, rejected, repository=repository)
            with self.assertRaisesRegex(ValueError, "unreviewed.json"):
                source.check_reviewable_delta("0.9.10", rejected, candidate, repository=repository)
            missing = commit(inventory | {"src/absent.py"})
            with self.assertRaisesRegex(ValueError, "Missing distribution files"):
                source.check_reviewable_delta("0.9.10", baseline, missing, repository=repository)

    def test_apple_silicon_reference_can_only_be_admitted_with_its_recorded_bytes(self):
        contract = source.acceptance
        path = contract.MAC_TIMING_BASELINE
        sha = hashlib.sha256((Path(__file__).resolve().parents[2] / path).read_bytes()).hexdigest()
        self.assertTrue(contract.reviewable_path(path, version="0.9.99", revised_r=True, after_sha256=sha))
        for version, digest, removed in (("0.9.10", sha, False), ("0.9.99", "a" * 64, False),
                                         ("0.9.99", sha, True)):
            with self.subTest(version=version, digest=digest, removed=removed):
                self.assertFalse(contract.reviewable_path(path, version=version, revised_r=True,
                                                          after_sha256=digest, removed=removed))

    def test_linux_reports_require_the_reviewed_path_version_and_bytes(self):
        project = Path(__file__).resolve().parents[2]
        inventory = (project / "distribution-files.txt").read_text(encoding="utf-8").splitlines()
        reports = [name for name in inventory if name.startswith("docs/validation/1.0-")]
        self.assertEqual(len(reports), 3)
        reviewable = source.acceptance.reviewable_path
        for path in reports:
            sha = hashlib.sha256((project / path).read_bytes()).hexdigest()
            with self.subTest(path=path):
                for version in ("0.9.100", "1.0.0", "1.0.1", "1.1.0", "2.0.0"):
                    self.assertTrue(reviewable(path, version=version, revised_r=True, after_sha256=sha))
                for version in (None, "0.9.99", "1.0.0rc1", "1.1.0rc1"):
                    self.assertFalse(reviewable(path, version=version, revised_r=True, after_sha256=sha))
                self.assertFalse(reviewable(path, version="1.0.0", after_sha256=sha))
                self.assertFalse(reviewable(path, version="1.0.0", revised_r=True))
                self.assertFalse(reviewable(path, version="1.0.0", revised_r=True, after_sha256=sha, removed=True))
                self.assertFalse(reviewable("docs/validation/1.0-other-linux.json", version="1.0.0",
                                            revised_r=True, after_sha256=sha))

    def test_ci_and_acceptance_verify_each_report_from_the_candidate_commit(self):
        project = Path(__file__).resolve().parents[2]
        contract = source.acceptance
        reports = sorted(contract.PINNED_REPORT_SHA256)
        with tempfile.TemporaryDirectory() as temp:
            repository = Path(temp)

            def git(*args):
                return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                                *args], cwd=repository)

            def commit():
                git("add", ".")
                git("commit", "-qm", "Fixture")
                return git("rev-parse", "HEAD").decode().strip()

            def preflight():
                return subprocess.run([sys.executable, source.__file__, "--delta-only"], cwd=repository,
                                      capture_output=True, text=True)

            def read_source(commit_id, path):
                return git("show", f"{commit_id}:{path}")

            git("init", "--quiet")
            inputs = {contract.source_path(p, "1.0.0") for p in contract.REQUIRED_OPERATIVE_PATHS}
            for name in inputs:
                path = repository / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"fixture")
            (repository / "pyproject.toml").write_bytes(b'[project]\nversion = "1.0.0"\n')
            manifest = repository / "distribution-files.txt"
            manifest.write_bytes("\n".join(sorted(inputs | {manifest.name})).encode())
            baseline = commit()
            record_path = Path(".github/release-acceptance/v0.9.100.json")
            record = json.loads((project / record_path).read_bytes())
            record["observed_baseline"]["source_commit"] = baseline
            (repository / record_path).parent.mkdir(parents=True)
            (repository / record_path).write_bytes(json.dumps(record).encode())
            for name in reports:
                (repository / name).parent.mkdir(parents=True, exist_ok=True)
                (repository / name).write_bytes((project / name).read_bytes())
            manifest.write_bytes(manifest.read_bytes() + b"\n" + "\n".join(reports).encode())
            candidate = commit()
            result = preflight()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"checked {len(reports)} distribution changes from {baseline} to {candidate}", result.stdout)
            self.assertNotIn("authorized", result.stdout)
            changes = [{"path": p, "before_sha256": None, "after_sha256": contract.PINNED_REPORT_SHA256[p]}
                       for p in reports]
            record = reviewed_candidate(installer_set(commit=candidate))
            record["observed_baseline"]["source_commit"] = baseline
            record["reviewed_source_changes"] = changes
            self.assertEqual(contract.verify_baseline(record, read_source)["reviewed_source_changes"], changes)

            # A different valid report at this path must fail even with a clean copy restored locally.
            target = reports[-1]
            (repository / target).write_bytes((project / reports[-2]).read_bytes())
            record = reviewed_candidate(installer_set(commit=commit()))
            record["observed_baseline"]["source_commit"] = baseline
            record["reviewed_source_changes"] = changes
            (repository / target).write_bytes((project / target).read_bytes())
            rejected = preflight()
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn(target, rejected.stderr)
            with self.assertRaisesRegex(ValueError, "Protected scientific or runtime source differs"):
                contract.verify_baseline(record, read_source)

    def test_source_ci_checks_the_delta_without_changing_the_installer_gate(self):
        workflows = Path(__file__).resolve().parents[2] / ".github/workflows"
        ci = (workflows / "ci.yml").read_text(encoding="utf-8")
        changes = ci.split("\n  changes:\n", 1)[1].split("\n  acceptance:\n", 1)[0]
        self.assertIn("fetch-depth: 0", changes)
        self.assertIn("verify_release_source.py --delta-only", changes)
        self.assertNotIn("continue-on-error", changes)
        installer = installer_workflow()
        self.assertIn("NEWPAT_CHECK_ACCEPTANCE_DELTA: '1'", installer)
        self.assertIn("run: python .github/scripts/verify_release_source.py\n", installer)
        self.assertNotIn("--delta-only", installer)

    def test_archived_benchmarks_can_only_be_removed_from_the_new_installer(self):
        path = "docs/validation/0.8.14-microbenchmarks.json"
        contract = source.acceptance
        self.assertTrue(contract.reviewable_path(path, version="0.9.99", revised_r=True, removed=True))
        self.assertFalse(contract.reviewable_path(path, version="0.9.99", revised_r=True))
        self.assertFalse(contract.reviewable_path(path, version="0.9.10", revised_r=True, removed=True))

    def test_refactor_keeps_both_historical_and_current_inventory_strict(self):
        acceptance = source.acceptance
        old = set(acceptance.REQUIRED_OPERATIVE_PATHS) | {"distribution-files.txt"}
        new = {acceptance.source_path(path, "0.9.99") for path in old}
        def inventory(paths):
            return "\n".join(sorted(paths)).encode()
        for paths, version in ((old, "0.9.10"), (new, "0.9.99")):
            self.assertTrue(acceptance.operative_inventory(inventory(paths), version=version))
            self.assertTrue(acceptance.operative_inventory(inventory(paths)))  # Historical baseline.
        for paths, version in ((old, "0.9.99"), (new, "0.9.10"),
                               (new - {"installer/windows/NewPat.iss"}, "0.9.99")):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "required operative inputs"):
                acceptance.operative_inventory(inventory(paths), version=version)
        for old_path in ("assets/branding/nipat-icon.ico", "assets/branding/nipat-logo.svg"):
            canonical = acceptance.source_path(old_path, "0.9.99")
            self.assertNotEqual(old_path, canonical)
            self.assertFalse(acceptance.reviewable_path(canonical, revised_r=True, version="0.9.10"))
            self.assertTrue(acceptance.reviewable_path(canonical, revised_r=True, version="0.9.99"))

    def test_source_preflight_uses_observation_from_last_accepted_version(self):
        with tempfile.TemporaryDirectory() as temp:
            records = Path(temp)
            for version in ("0.9.8", "0.9.11", "0.9.100"):
                (records / f"v{version}.json").write_text(json.dumps({
                    "observed_baseline": {"source_commit": version}}), encoding="utf-8")
            self.assertEqual(source.historical_baseline("0.9.19", records), "0.9.11")
            self.assertEqual(source.historical_baseline("1.0.0", records), "0.9.100")
            with self.assertRaisesRegex(ValueError, "No previous acceptance"):
                source.historical_baseline("0.9.7", records)

    def test_only_explicit_main_or_matching_release_branch_can_build(self):
        for ref in ("refs/heads/main", "refs/heads/release/0.9.99", "refs/heads/release/0.9.99-usability"):
            source.validate_dispatch("workflow_dispatch", ref, "0.9.99", source.PROFILE)
        for event, ref, version in (("push", "refs/heads/main", "0.9.99"),
                                    ("pull_request", "refs/pull/12/merge", "0.9.99"),
                                    ("workflow_dispatch", "refs/heads/experiment/0.8-portability", "0.9.99"),
                                    ("workflow_dispatch", "refs/heads/release/0.9.101", "0.9.99"),
                                    ("workflow_dispatch", "refs/heads/main", "0.8.0a1"),
                                    ("workflow_dispatch", "refs/heads/main", "0.9.10")):
            with self.subTest(event=event, ref=ref, version=version), self.assertRaises(ValueError):
                source.validate_dispatch(event, ref, version, source.PROFILE)
        with self.assertRaises(ValueError):
            source.validate_dispatch("workflow_dispatch", "refs/heads/main", "0.9.99",
                                     dict(source.PROFILE, channel="experimental08"))

    def test_diagnostic_candidate_uses_same_version_source_gate(self):
        for ref in ("refs/heads/main", "refs/heads/release/0.9.100", "refs/heads/release/0.9.100-diagnostics"):
            source.validate_dispatch("workflow_dispatch", ref, "0.9.100", source.PROFILE)
        for ref in ("refs/heads/release/0.9.99", "refs/heads/release/0.9.1000",
                    "refs/heads/release/0.9.100evil", "refs/heads/feature/0.9.100-performance-diagnostics"):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                source.validate_dispatch("workflow_dispatch", ref, "0.9.100", source.PROFILE)

    def test_numeric_candidate_uses_the_same_preflight_and_acceptance_on_both_channels(self):
        for version, channel in (("1.0.0", "testing"), ("1.0.0", "stable"), ("1.0.1", "stable"),
                                 ("1.1.0", "testing"), ("1.12.3", "stable"), ("2.0.0", "stable")):
            with self.subTest(version=version, channel=channel):
                source.validate_dispatch("workflow_dispatch", "refs/heads/main", version, source.PROFILE)
                source.validate_dispatch("workflow_dispatch", f"refs/heads/release/{version}-candidate",
                                         version, source.PROFILE)
                with self.assertRaisesRegex(ValueError, "matching the package version"):
                    source.validate_dispatch("workflow_dispatch", "refs/heads/release/0.9.100",
                                             version, source.PROFILE)
                record = reviewed_candidate(installer_set(version), channel)
                args = (record["source_commit"], record["build_run_id"])
                publisher.require_publication_supported(version, record, *args)
                self.assertEqual(publisher.publication_channel(version, channel), channel)
                self.assertEqual(publisher.required_build_jobs(version), publisher.required_build_jobs("0.9.100"))
                self.assertEqual(source.acceptance.acceptance_path(version), f".github/release-acceptance/v{version}.json")
                for field in ("macos_arm64_installer_sha256", "macos_x86_64_installer_sha256",
                              "windows_zip_sha256", "windows_payload_sha256", "desktop_validation", "domain_validation",
                              "macos_arm64_runtime_image", "macos_arm64_scientific_archive_sha256"):
                    incomplete = record.copy()
                    del incomplete[field]
                    with self.subTest(missing=field), self.assertRaises(ValueError):
                        publisher.require_publication_supported(version, incomplete, *args)
                observations = record["desktop_validation"].copy()
                del observations["macos_x86_64_first_launch"]
                with self.assertRaisesRegex(ValueError, "desktop_validation"):
                    publisher.require_publication_supported(version, dict(record, desktop_validation=observations), *args)
        for version in ("1.0.0rc1", "1.0.0a1", "1.0.01", "1.1.0rc1", "1.01.0", "01.2.3",
                        "2.0.0+local", "2.0.0\n", "2.0", "3.0." + "2" * 77):
            with self.subTest(unsupported=version), self.assertRaisesRegex(ValueError, "numeric version from 1.0.0"):
                source.validate_dispatch("workflow_dispatch", "refs/heads/main", version, source.PROFILE)
            with self.subTest(channel=version), self.assertRaisesRegex(ValueError, "numeric version"):
                publisher.publication_channel(version, "testing")
            with self.subTest(acceptance=version), self.assertRaisesRegex(ValueError, "Joint publication supports"):
                source.acceptance.acceptance_path(version)
        for channel in ("stable", "testing"):
            with self.subTest(channel=channel), self.assertRaisesRegex(ValueError, "numeric version"):
                publisher.publication_channel("1.0.0rc1", channel)

    def test_source_preflight_enforces_the_clean_installation_identity(self):
        for key, value in source.PROFILE.items():
            with self.subTest(field=key), self.assertRaises(ValueError):
                source.validate_dispatch("workflow_dispatch", "refs/heads/main", "0.9.99",
                                         dict(source.PROFILE, **{key: f"different-{value}"}))

    def test_dedicated_runners_require_explicit_true_on_the_owned_manual_branch(self):
        workflow = installer_workflow()
        self.assertRegex(workflow, r"qualify_macos_runtime:\n(?: +[^\n]*\n)*?"
                                  r"        required: false\n        default: false\n        type: boolean")
        match = re.search(r"^  macos-runtime:\n(?:    #[^\n]*\n)*    if: >-\n"
                          r"(?P<condition>(?:      [^\n]*\n)+)", workflow, re.MULTILINE)
        self.assertIsNotNone(match)
        self.assertIn("needs: [release-source, installer-required]", workflow.split("  macos-runtime:", 1)[1].split("    strategy:", 1)[0])
        clauses = " ".join(match["condition"].split()).split(" && ")
        self.assertCountEqual(clauses, [
            "github.event_name == 'workflow_dispatch'", "inputs.qualify_macos_runtime == true",
            "github.repository_id == '1307623649'",
            "(github.ref == 'refs/heads/main' || github.ref == format('refs/heads/release/{0}', needs.release-source.outputs.version) || startsWith(github.ref, format('refs/heads/release/{0}-', needs.release-source.outputs.version)))",
        ])

    def test_actual_checkout_profile_passes_official_candidate_preflight(self):
        project = Path(__file__).resolve().parents[2]
        version = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        profile = json.loads((project / "installer/windows/install-profile.json").read_text(encoding="utf-8"))
        for ref in ("refs/heads/main", f"refs/heads/release/{version}"):
            with self.subTest(ref=ref):
                source.validate_dispatch("workflow_dispatch", ref, version, profile)

    def test_review_build_checks_only_the_selected_versions_packaged_notes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            policy = root / "installer/windows/install-profile.json"
            policy.parent.mkdir(parents=True)
            policy.write_text(json.dumps(source.PROFILE), encoding="utf-8")
            notes = root / "docs/RELEASE_1.0.1.md"
            notes.parent.mkdir()
            (root / "pyproject.toml").write_text('[project]\nversion = "1.0.1"\n', encoding="utf-8")
            previous = "docs/RELEASE_1.0.0.md"
            (root / previous).write_text("# NewPat 1.0.0\n", encoding="utf-8")
            env = dict(os.environ, GITHUB_EVENT_NAME="workflow_dispatch", NEWPAT_CHECK_ACCEPTANCE_DELTA="0",
                       GITHUB_REF="refs/heads/release/1.0.1-check")
            for title, included, valid in (("1.0.1", True, True), ("1.0.1", False, False),
                                            ("1.0.0", True, False), ("1.0.10", True, False)):
                with self.subTest(title=title, included=included):
                    notes.write_text(f"# NewPat {title}\n", encoding="utf-8")
                    inventory = f"distribution-files.txt\n{previous}\n"
                    if included:
                        inventory += "docs/RELEASE_1.0.1.md\n"
                    (root / "distribution-files.txt").write_text(inventory, encoding="utf-8")
                    result = subprocess.run([sys.executable, source.__file__], env=env, cwd=root,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode == 0, valid, result.stderr)
                    if not valid:
                        self.assertIn(notes.name, result.stderr)

    def test_candidate_summary_reuses_original_package_artifacts(self):
        record = {"publication_authorized": False}
        for key, value in (("windows", "a"), ("linux", "b"), ("macos_arm64", "c"), ("macos_x86_64", "d")):
            record[key] = {"file": key, "sha256": value * 64}
        rows = downloads.download_rows(record)
        self.assertEqual({row[2] for row in rows}, {
            "newpat-windows-setup", "newpat-linux-setup", "newpat-macos-setup-arm64", "newpat-macos-setup-x86_64",
        })
        for key in ("windows", "linux", "macos_arm64", "macos_x86_64"):
            original = record[key]["sha256"]
            record[key]["sha256"] = "invalid"
            with self.subTest(platform=key), self.assertRaises(ValueError):
                downloads.download_rows(record)
            record[key]["sha256"] = original
        workflow = installer_workflow()
        self.assertNotIn("archive: false", workflow)
        self.assertNotIn("Provide Windows as one downloadable installer", workflow)

    def test_review_build_requires_clean_ubuntu_install_and_requires_all_platforms(self):
        workflow = installer_workflow()
        self.assertIn("needs: [windows-installer, linux-installer, macos-installer]", workflow)
        for verifier in ("verify_linux_dependencies.py", "verify_linux_installer.py",
                         "verify_installer_set.py", "verify_presentation.py", "verify_performance.py"):
            self.assertIn(verifier, workflow)
        self.assertNotIn("--previous-package", workflow)
        self.assertNotIn("--reuse-rootfs-directory", workflow)
        self.assertNotIn("--kind rootfs", workflow)
        self.assertIn("--macos-arm64-dir build/macos-arm64 --macos-x86-64-dir build/macos-x86_64", workflow)
        self.assertNotIn("contents: write", workflow)
        self.assertIn("${{ runner.temp }}/newpat-performance-check/", workflow)

    def test_full_build_provides_an_attempt_specific_pending_template_outside_the_evidence(self):
        import acceptance_ci
        import release_acceptance

        workflow = installer_workflow()
        full = workflow.split("\n  installer-required:\n")[1].split("\n  macos-runtime:")[0]
        self.assertLess(full.index("name: newpat-installer-set-evidence"), full.index("scripts/release_acceptance.py"))
        self.assertIn('--run-id "$GITHUB_RUN_ID" --output build/acceptance-for-review.json', full)
        self.assertIn("name: newpat-acceptance-template-${{ github.run_attempt }}\n"
                      "          path: build/acceptance-for-review.json", full)
        self.assertIn("ACCEPTANCE_TEMPLATE_URL: ${{ steps.acceptance_template.outputs.artifact-url }}", full)
        self.assertNotIn("acceptance-for-review.json", acceptance_ci.EVIDENCE_FILES)
        record = {"version": "0.9.10", "publication_authorized": False, "source_commit": "a" * 40,
                  "installer_manifest_sha256": "b" * 64}
        for key in ("windows", "linux", "macos_arm64", "macos_x86_64", "windows_zip",
                    "windows_payload", "scientific_archive", "linux_upgrade_check"):
            record[key] = {"sha256": "c" * 64, "file": key}
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "installer-set-check.json"
            evidence.write_text(json.dumps(record), encoding="utf-8")
            pending = Path(tmp) / "acceptance-for-review.json"
            with mock.patch("sys.argv", ["release_acceptance.py", "--installer-set", str(evidence),
                                         "--run-id", "123", "--output", str(pending)]), mock.patch("builtins.print"):
                release_acceptance.main()
            template = json.loads(pending.read_text(encoding="utf-8"))
            self.assertEqual((template["decision"], template["publication_channel"], template["build_run_id"]),
                             ("pending", None, 123))
            self.assertEqual(template["source_commit"], record["source_commit"])
            with self.assertRaises(ValueError):
                release_acceptance.validate(template, record["version"], record["source_commit"], 123, record)
            summary = Path(tmp) / "summary.md"
            template_url = "https://github.com/example/repo/actions/runs/123/artifacts/456"
            with mock.patch.dict(os.environ, {"ACCEPTANCE_TEMPLATE_URL": template_url, "GITHUB_RUN_ID": "123",
                                              "GITHUB_RUN_ATTEMPT": "2", "GITHUB_STEP_SUMMARY": str(summary)}), \
                    mock.patch("sys.argv", ["installer_downloads.py", "--evidence", str(evidence)]):
                downloads.main()
            for item in (template_url, record["source_commit"], "build `123`, attempt `2`", "v0.9.10.json"):
                self.assertIn(item, summary.read_text(encoding="utf-8"))

    def test_parallel_runtime_keeps_windows_success_required_for_final_evidence(self):
        workflow = installer_workflow()
        jobs = dict(re.findall(r"^  ([a-z][a-z-]+):\n(.*?)(?=^  [a-z][a-z-]+:\n|\Z)",
                               workflow, flags=re.MULTILINE | re.DOTALL))
        for name in ("windows-checks", "linux-runtime"):
            with self.subTest(job=name):
                header = jobs[name].split("    steps:", 1)[0]
                self.assertRegex(header, r"(?m)^    needs: release-source$")
                self.assertNotRegex(header, r"(?m)^    if:")
        self.assertNotIn("download-artifact", jobs["linux-runtime"])
        self.assertNotIn("needs.", jobs["linux-runtime"])
        windows_header = jobs["windows-installer"].split("    steps:", 1)[0]
        self.assertIn("needs: [linux-runtime, windows-checks]", windows_header)
        self.assertNotRegex(windows_header, r"(?m)^    if:")
        required = jobs["installer-required"]
        self.assertIn("needs: [windows-installer, linux-installer, macos-installer]", required)
        self.assertRegex(required, r"(?m)^    if: always\(\) && !inputs\.windows_zip_only$")
        script = re.search(r"python - <<'PY'\n(.*?)^          PY$", required,
                           flags=re.MULTILINE | re.DOTALL)[1]
        code = compile(textwrap.dedent(script), "installer-required gate", "exec")
        results = {name: {"result": "success"}
                   for name in ("windows-installer", "linux-installer", "macos-installer")}
        with mock.patch.dict(os.environ, {"CHECK_RESULTS": json.dumps(results)}):
            exec(code, {})
        for result in ("skipped", "failure", "cancelled"):
            with self.subTest(windows_result=result):
                results["windows-installer"]["result"] = result
                with mock.patch.dict(os.environ, {"CHECK_RESULTS": json.dumps(results)}), \
                        self.assertRaises(SystemExit):
                    exec(code, {})

    def test_windows_zip_review_reuses_the_offline_package_and_executes_it_before_upload(self):
        workflow = installer_workflow()
        self.assertRegex(workflow, r"windows_zip_only:\n(?: +[^\n]*\n)*?        default: false\n        type: boolean")
        self.assertIn("  release-source:\n    if: ${{ !inputs.windows_zip_only }}", workflow)
        self.assertIn("  installer-required:\n    if: always() && !inputs.windows_zip_only", workflow)
        runtime, native = workflow.split("\n  windows-zip-runtime:\n", 1)[1].split("\n  windows-zip-review:\n")
        self.assertIn("    if: inputs.windows_zip_only\n", runtime)
        self.assertIn("if: inputs.qualify_macos_runtime", runtime)
        for step in ("*review-source", "*scientific-build", "*rootfs-build", "*export-and-stage"):
            self.assertIn(step, runtime)
        self.assertIn("include-hidden-files: true", runtime)
        self.assertIn("needs: windows-zip-runtime", native)
        self.assertIn("runs-on: windows-", native)
        self.assertLess(native.index("*review-inventory"), native.index("*review-zip"))
        self.assertLess(native.index("*review-zip"), native.index("name: newpat-windows-review-zip"))
        self.assertLess(native.index("*review-zip"), native.index("*build-field-kit"))
        self.assertLess(native.index("*build-field-kit"), native.index("*upload-field-kit"))
        self.assertIn('scripts/field_kit/build.py --source-commit "$GITHUB_SHA"', workflow)
        self.assertIn("installer/windows/zip_package.py build", workflow)
        self.assertIn("installer/windows/test-zip-package.ps1", workflow)
        for forbidden in ("newpat-installer-set-evidence", "newpat-acceptance-template", "newpat-windows-setup",
                          "continue-on-error:", "if: always()"):
            self.assertNotIn(forbidden, runtime + native)

    def test_successful_windows_zip_review_cannot_satisfy_release_acceptance(self):
        import acceptance_ci

        version = "0.9.10"
        repo = {"full_name": publisher.REPO, "id": int(publisher.REPOSITORY_ID)}
        record = {"build_run_id": 12, "source_commit": "a" * 40, "version": version}
        run = {"id": 12, "head_sha": record["source_commit"], "status": "completed",
               "conclusion": "success", "event": "workflow_dispatch",
               "path": ".github/workflows/windows-installer.yml", "repository": repo, "head_repository": repo}
        jobs = [{"name": name, "conclusion": "skipped"} for name in publisher.required_build_jobs(version)]
        jobs.extend({"name": name, "conclusion": "success"} for name in ("windows-zip-runtime", "windows-zip-review"))
        with self.assertRaisesRegex(ValueError, "Missing successful build job"):
            acceptance_ci.validate_build(record, run, jobs)
        with self.assertRaisesRegex(ValueError, "Missing or ambiguous build evidence artifact"):
            acceptance_ci.evidence_artifact({"artifacts": [{"name": "newpat-windows-review-zip"}]}, record)

    def test_publisher_required_jobs_match_actual_workflow_display_names(self):
        workflow = installer_workflow()
        blocks = re.findall(r"^  ([a-z][a-z-]+):\n(.*?)(?=^  [a-z][a-z-]+:\n|\Z)",
                            workflow, flags=re.MULTILINE | re.DOTALL)
        names = set()
        for identifier, body in blocks:
            display = re.search(r"^    name: (.+)$", body, re.MULTILINE)
            name = display[1] if display else identifier
            if "${{ matrix.architecture }}" in name:
                architectures = re.findall(r"^            architecture: (\S+)$", body, re.MULTILINE)
                names.update(name.replace("${{ matrix.architecture }}", value) for value in architectures)
            else:
                names.add(name)
        self.assertTrue(set(publisher.required_build_jobs("0.8.2")).issubset(names), names)


if __name__ == "__main__":
    unittest.main()
