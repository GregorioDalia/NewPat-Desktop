"""Synthetic installed records. Never populate a review from a historical acceptance."""

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import acceptance_ci
import candidate_evidence as evidence
import publish_windows_release as publisher
import qualification_evidence as qualification
import release_acceptance as acceptance
import stage_upgrade
import upgrade_snapshot


ROOT = Path(__file__).resolve().parents[2]
CHECK = "windows_11_bootstrap_first_launch"
MAC = "macos_arm64_first_launch"
OBSERVED = "2026-01-03T03:04:05Z"
REVIEWED = "2026-01-04T03:04:05Z"
URL = "https://example.org/synthetic/"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def installer_set(version="1.0.0", commit="a" * 40):
    result = {"version": version, "source_commit": commit, "publication_authorized": False,
              "installer_manifest_sha256": digest("manifest")}
    for package in ("windows", "linux", "macos_arm64", "macos_x86_64", "windows_zip", "windows_payload",
                    "scientific_archive", "linux_clean_install_check"):
        result[package] = {"sha256": digest(package)}
    result["macos_arm64"].update(scientific_archive_sha256=digest("arm archive"),
                                 runtime_image="sha256:" + digest("arm image"))
    return result


def companion_set(version="1.0.1"):
    packages = installer_set(version, "d" * 40)
    packages["installer_manifest_sha256"] = digest("other manifest")
    for package in ("windows_zip", "windows_payload", "linux", "macos_arm64", "macos_x86_64"):
        packages[package]["sha256"] = digest("other " + package)
    return packages


def paired_template(packages, *, other=None, run_id=123, other_run=456):
    record = acceptance.template(packages, run_id)
    if other is None:
        other = companion_set("1.0.1" if packages["version"] == "1.0.0" else "1.0.0")
    record["upgrade_companion"] = acceptance.companion_identity(other, other_run)
    return record


def observation(record, check):
    row = evidence.form(record, check)
    row.update(status="passed", expected="Synthetic expected result", observed="Synthetic observed result",
               report_sha256=digest(check), report_url=URL + check)
    if check in evidence.DESKTOP:
        row.update(tester="Fixture operator", tested_at=OBSERVED, os_build="Fixture OS", cpu_model="Fixture CPU",
                   account_type="regular", logical_cpus=4, ram_mib=8192, initial_runtime="absent",
                   runtime_version="fixture", steps="Fixture steps", observed_package_sha256=row["package_sha256"],
                   installed_commit=row["source_commit"])
        if row["package"] == "windows":
            row["observed_payload_sha256"] = row["payload_sha256"]
        if check in evidence.UPGRADES:
            forward = record["version"] == "1.0.0"
            actual = dict(version=record["version"], source_commit=record["source_commit"],
                          update_sha256=row.get("payload_sha256", row["package_sha256"]),
                          state_sha256=digest("unchanged"))
            other = row["upgrade"]["companion"]
            companion = {key: other[key] for key in ("version", "source_commit", "update_sha256")}
            companion["state_sha256"] = actual["state_sha256"]
            before, after = (actual, companion) if forward else (companion, actual)
            row["upgrade"].update(before=before, recovered=before.copy(), after=after, transport="staged",
                                  checks=dict.fromkeys(evidence.UPGRADE_STEPS, True))
    else:
        row.update(reviewer="Fixture reviewer", reviewed_at=OBSERVED, protocol="Example protocol",
                   data_scope="Fixture cohort", criteria="Example criteria")
    return row


def reviewed_candidate(packages=None, channel="stable", **pair):
    record = paired_template(packages or installer_set(), **pair)
    record.update(decision="accepted-for-research", publication_channel=channel,
                  qualification_evidence_sha256=digest("qualification"))
    record["review"].update(reviewer="Fixture reviewer", reviewed_at=REVIEWED, evidence=[URL + "review"])
    record["observed_baseline"].update(source_commit="c" * 40, evidence=[URL + "baseline"],
                                       observations=["installation_ready", "scientific_self_tests"])
    for key, name in (("scientific_equivalence", "r-equivalence.json"),
                      ("scientific_analysis_qualification", "five-module-qualification.json")):
        record[key].update(report_path="scientific/" + name, report_sha256=digest(name),
                           runtime_image="sha256:" + digest("amd image"))
    for check in evidence.DESKTOP:
        record["desktop_validation"][check] = [observation(record, check)]
    return record


def validate(record, packages=None):
    acceptance.validate(record, record["version"], record["source_commit"], record["build_run_id"], packages)


class OfflineTrialTests(unittest.TestCase):
    def test_trial_prepares_verified_copies_and_separate_feeds_without_authorizing_release(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            start, end, output = root / "start.json", root / "target.json", root / "trial"
            target = installer_set("1.1.0", "b" * 40)
            start.write_text(json.dumps(companion_set("1.0.0")), encoding="utf-8")
            for key, name in (("windows", "NewPat-Setup.exe"), ("windows_payload", "NewPat-1.1.0-Windows-payload.zip"),
                              ("linux", "newpat-desktop_1.1.0_amd64.deb"),
                              ("windows_zip", "NewPat-1.1.0-Windows-complete.zip"),
                              ("macos_arm64", "NewPat-1.1.0-macos-arm64.pkg"),
                              ("macos_x86_64", "NewPat-1.1.0-macos-x86_64.pkg")):
                target[key]["file"] = name
                (root / name).write_bytes(key.encode())
            end.write_text(json.dumps(target), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "increasing"):
                stage_upgrade.stage(end, 2, start, 1, root, "testing", output)
            changed = root / target["macos_x86_64"]["file"]
            changed.write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "differs"):
                stage_upgrade.stage(start, 1, end, 2, root, "testing", output)
            self.assertFalse(output.exists())
            changed.write_bytes(b"macos_x86_64")
            stage_upgrade.stage(start, 1, end, 2, root, "testing", output)
            index = json.loads((output / "trial.json").read_bytes())
            self.assertFalse(index["publication_authorized"])
            self.assertEqual((index["before"]["build_run_id"], index["after"]["build_run_id"]), (1, 2))
            self.assertEqual(len(index["feeds"]), 4)
            for feed, expected in index["feeds"].items():
                self.assertEqual(publisher.sha256(output / feed), expected)
                data = json.loads((output / feed).read_bytes())
                self.assertEqual((data["channel"], data["source_commit"]), ("testing", "b" * 40))
                for asset in data["assets"]:
                    self.assertEqual(publisher.sha256(output / asset["name"]), asset["sha256"])
            with self.assertRaisesRegex(ValueError, "new trial"):
                stage_upgrade.stage(start, 1, end, 2, root, "testing", output)


class CandidateEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.packages = installer_set()
        self.pending = acceptance.template(self.packages, 123)
        self.review = reviewed_candidate(self.packages)

    def test_all_historical_committed_acceptances_remain_readable(self):
        records = list((ROOT / ".github/release-acceptance").glob("v0.*.json"))
        self.assertIn("v0.9.100.json", {p.name for p in records})
        for path in records:
            with self.subTest(path=path):
                data = path.read_bytes()
                record = json.loads(data)
                result = acceptance.load(record["version"], record["source_commit"], record["build_run_id"],
                                         "d" * 40, lambda revision, name: data)
                self.assertEqual(result, (record, data))

    def test_pending_template_covers_first_launch_routes_and_preserves_no_claims(self):
        pending = self.pending
        self.assertEqual((pending["schema_version"], pending["decision"], pending["publication_channel"]),
                         (9, "pending", None))
        self.assertNotIn("macos_validation", pending)
        self.assertNotIn("deferred_desktop_scenarios", pending)
        cases = set(pending["desktop_validation"])
        self.assertTrue(acceptance.SCENARIOS <= cases)
        self.assertEqual({name for name in cases if name.endswith("_first_launch")}, {
            "windows_10_zip_first_launch", "windows_11_zip_first_launch",
            "windows_10_bootstrap_first_launch", CHECK, "ubuntu_first_launch", MAC, "macos_x86_64_first_launch"})
        self.assertEqual(set(pending["domain_validation"]),
                         {"dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex"})
        for group, (_, status) in evidence.GROUPS.items():
            self.assertTrue(all(rows == [{"status": status}] for rows in pending[group].values()))
        self.assertEqual(acceptance.check_observations(pending, pending)["desktop_validation"][MAC], ["not-performed"])
        with self.assertRaises(ValueError):
            validate(pending)
        self.review["desktop_validation"] = pending["desktop_validation"]
        with self.assertRaisesRegex(ValueError, "Undecided"):
            validate(self.review)

    def test_no_downgrade_and_no_relabelled_historical_review(self):
        path = ROOT / ".github/release-acceptance/v0.9.100.json"
        old = json.loads(path.read_bytes())
        old.update(version="1.0.0", scope="research-use")
        for schema in (1, 5, 6, 7, 8, True, 9.0, 10):
            with self.subTest(schema=schema), self.assertRaisesRegex(ValueError, "schema 9"):
                validate(dict(old, schema_version=schema))
        with self.assertRaisesRegex(ValueError, "schema 9"):
            acceptance.verify_baseline(old, lambda *args: self.fail("unexpected baseline read"))
        with self.assertRaises(ValueError):
            validate(dict(old, schema_version=8))
        with self.assertRaises(ValueError):
            validate(dict(self.review, version="0.9.100", scope="pre-1.0-research"))

    def test_upgrades_are_mandatory_across_all_routes_and_publication_channels(self):
        routes = set(evidence.UPGRADES)
        self.assertEqual(routes, {"windows_10_zip_upgrade", "windows_11_zip_upgrade",
                                  "windows_10_bootstrap_upgrade", "windows_11_bootstrap_upgrade",
                                  "ubuntu_upgrade", "macos_arm64_upgrade", "macos_x86_64_upgrade"})
        self.assertEqual(len(evidence.DESKTOP) - len(routes), 15)
        for version, channel in (("1.0.0", "stable"), ("1.0.1", "testing"),
                                 ("1.1.0", "stable"), ("2.0.0", "testing")):
            valid = reviewed_candidate(installer_set(version), channel)
            args = (valid["source_commit"], valid["build_run_id"])
            publisher.require_publication_supported(version, valid, *args)
            for name in routes:
                for rows in ([{"status": "deferred", "reason": "No machine"}],
                             [{"status": "not-performed"}], [], [{"status": "passed"}]):
                    draft = copy.deepcopy(valid)
                    draft["desktop_validation"][name] = rows
                    with self.subTest(version=version, route=name, case=rows), self.assertRaises(ValueError):
                        publisher.require_publication_supported(version, draft, *args)

    def test_rejects_replayed_or_incomplete_transition_and_wrong_candidate_endpoint(self):
        check = "windows_11_bootstrap_upgrade"
        for version in ("1.0.0", "1.0.10"):
            record = reviewed_candidate(installer_set(version))
            actual = record["desktop_validation"][check][0]
            self.assertEqual(actual["upgrade"]["before" if version == "1.0.0" else "after"]["update_sha256"],
                             record["windows_payload_sha256"])
            for phase, key, bad in [
                ("before", "version", "0.9.100"), ("after", "version", "1.0.0"),
                ("after", "version", "1.1.0rc1"), ("after", "source_commit", "z" * 40),
                ("before", "source_commit", actual["upgrade"]["after"]["source_commit"]),
                ("after", "update_sha256", actual["upgrade"]["before"]["update_sha256"]),
                ("after", "state_sha256", digest("lost")), ("recovered", "state_sha256", digest("lost")),
                ("before" if version == "1.0.0" else "after", "update_sha256", record["windows_installer_sha256"]),
                *[("checks", key, bad) for key in evidence.UPGRADE_STEPS for bad in (False, None, 1)],
            ]:
                trial = copy.deepcopy(record)
                data = trial["desktop_validation"][check][0]["upgrade"]
                data[phase][key] = bad
                if phase == "before":
                    data["recovered"] = data["before"].copy()
                with self.subTest(version=version, phase=phase, field=key, bad=bad), self.assertRaises(ValueError):
                    validate(trial)

    def test_early_upgrade_failure_is_recordable_but_never_a_pass(self):
        name = "ubuntu_upgrade"
        row = self.review["desktop_validation"][name][0]
        row.update(status="failed", upgrade=evidence.form(self.review, name)["upgrade"])
        summary = acceptance.check_observations(self.review, paired_template(self.packages))
        self.assertEqual(summary["desktop_validation"][name], ["failed"])
        with self.assertRaisesRegex(ValueError, "Unresolved"):
            validate(self.review)
        row["status"] = "passed"
        with self.assertRaises(ValueError):
            validate(self.review)

    def test_both_endpoints_match_their_own_build_on_all_routes(self):
        for version in ("1.0.0", "1.1.0"):
            packages = installer_set(version)
            other = companion_set("1.0.1" if version == "1.0.0" else "1.0.0")
            record = reviewed_candidate(packages, other=other)
            validate(record, packages)
            for check, (_, package) in evidence.UPGRADES.items():
                key = "windows_payload" if package == "windows" else package
                phase = "after" if version == "1.0.0" else "before"
                row = record["desktop_validation"][check][0]
                self.assertEqual(row["upgrade"][phase]["update_sha256"], other[key]["sha256"])
                self.assertEqual(row["upgrade"]["companion"]["build_run_id"], 456)
                for field, value in (("update_sha256", other["windows"]["sha256"]),
                                     ("source_commit", "e" * 40), ("version", "1.0.8")):
                    trial = copy.deepcopy(record)
                    data = trial["desktop_validation"][check][0]["upgrade"]
                    data[phase][field] = value
                    if phase == "before":
                        data["recovered"] = data["before"].copy()
                    with self.subTest(version=version, route=check, field=field), \
                            self.assertRaisesRegex(ValueError, "companion"):
                        validate(trial, packages)

    def test_companion_identity_must_be_distinct_and_consistent_across_forms(self):
        for field, value in (("build_run_id", 123), ("build_run_id", 456.0), ("build_run_id", True),
                             ("build_run_id", -1), ("version", "1.0.0"), ("version", "0.9.100"),
                             ("source_commit", self.review["source_commit"]),
                             ("installer_manifest_sha256", self.review["installer_manifest_sha256"]),
                             ("windows_payload_sha256", self.review["windows_payload_sha256"])):
            trial = copy.deepcopy(self.review)
            trial["upgrade_companion"][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                validate(trial)
        row = self.review["desktop_validation"]["ubuntu_upgrade"][0]
        for field, value in (("build_run_id", 457), ("build_run_id", 456.0),
                             ("installer_manifest_sha256", digest("unrelated"))):
            trial = copy.deepcopy(row)
            trial["upgrade"]["companion"][field] = value
            with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, "companion"):
                evidence.validate_observation(self.review, "ubuntu_upgrade", trial, REVIEWED)

    def test_import_of_lost_state_preserves_the_failure_without_claiming_a_pass(self):
        check = "ubuntu_upgrade"
        row = self.review["desktop_validation"][check][0]
        row["upgrade"]["after"]["state_sha256"] = digest("lost")
        row["status"] = "pending"
        evidence.validate_upgrade(row, evidence.form(self.review, check)["upgrade"], measured=True)
        row["status"] = "failed"
        evidence.validate(self.review, final=False)
        row["status"] = "passed"
        with self.assertRaisesRegex(ValueError, "changed retained data"):
            validate(self.review)

    def test_no_implicit_deferral_or_invented_results(self):
        cases = self.review["desktop_validation"]
        cases[CHECK] = [{"status": "deferred", "reason": "Online installer still selects the prior version"}]
        validate(self.review, self.packages)
        for entries in ([], [{"status": "deferred"}], [{"status": "deferred", "reason": "  "}],
                        [dict(cases[CHECK][0], report_url=URL)], [{"status": "passed"}],
                        [{"status": "not-performed", "report_url": URL}],
                        [cases[CHECK][0], observation(self.review, CHECK)]):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                validate(dict(self.review, desktop_validation={**cases, CHECK: entries}))
        for group, check in (("desktop_validation", MAC), ("domain_validation", "cpi")):
            for key in ("missing", "extra"):
                altered = dict(self.review[group])
                if key == "missing":
                    del altered[check]
                else:
                    altered["extra"] = altered[check]
                with self.subTest(group=group, key=key), self.assertRaisesRegex(ValueError, group):
                    validate(dict(self.review, **{group: altered}))

    def test_desktop_claim_binds_exact_installer_source_machine_and_runtime(self):
        cases = self.review["desktop_validation"]
        for check in cases:
            row = cases[check][0]
            for field in row:
                with self.subTest(check=check, missing=field), self.assertRaises(ValueError):
                    validate(dict(self.review, desktop_validation={**cases, check: [
                        {k: v for k, v in row.items() if k != field}]}))
        row = cases[CHECK][0]
        self.assertEqual(row["package_sha256"], digest("windows"))
        self.assertEqual(row["payload_sha256"], digest("windows_payload"))
        self.assertEqual(cases["windows_11_zip_first_launch"][0]["package_sha256"], digest("windows_zip"))
        self.assertEqual(cases[MAC][0]["scientific_archive_sha256"], digest("arm archive"))
        self.assertEqual(cases["macos_x86_64_first_launch"][0]["scientific_archive_sha256"], digest("scientific_archive"))
        for key, invalid in {"check": MAC, "version": "1.0.1", "source_commit": "b" * 40, "build_run_id": 123.0,
                             "installer_manifest_sha256": digest("rebuild"), "package": "windows_zip",
                             "payload_sha256": digest("other"), "package_sha256": digest("windows_zip"),
                             "observed_payload_sha256": digest("old"), "observed_package_sha256": "",
                             "installed_commit": "c" * 40, "runtime": "Lima", "platform": "windows-10",
                             "architecture": "arm64", "scientific_archive_sha256": digest("arm archive"),
                             "tester": " ", "cpu_model": [], "logical_cpus": True, "ram_mib": -1,
                             "account_type": "", "initial_runtime": None, "steps": "", "expected": "",
                             "observed": " ", "os_build": "", "runtime_version": "", "report_sha256": "z" * 64,
                             "tested_at": "2026-01-05T00:00:00Z", "status": "complete"}.items():
            with self.subTest(field=key), self.assertRaises(ValueError):
                validate(dict(self.review, desktop_validation={**cases, CHECK: [dict(row, **{key: invalid})]}))

    def test_apple_silicon_cannot_reuse_common_scientific_bytes(self):
        for key, value in (("runtime_image", "invalid"), ("scientific_archive_sha256", None),
                           ("scientific_archive_sha256", digest("scientific_archive"))):
            broken = copy.deepcopy(self.packages)
            broken["macos_arm64"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "ARM64"):
                acceptance.template(broken, 123)
        with self.assertRaisesRegex(ValueError, "ARM64"):
            validate(dict(self.review, macos_arm64_runtime_image="sha256:" + digest("amd image")))
        self.packages["macos_arm64"]["runtime_image"] = "sha256:" + digest("changed arm")
        with self.assertRaisesRegex(ValueError, "verified installers"):
            validate(self.review, self.packages)

    def test_independent_domain_review_per_module_has_no_synthetic_fallback(self):
        reviews = self.review["domain_validation"]
        validate(self.review)
        for check in reviews:
            reviews[check] = [observation(self.review, check)]
            validate(self.review)
        for field in ("protocol", "criteria", "data_scope", "reviewer", "reviewed_at", "expected", "observed",
                      "report_url", "report_sha256", "source_commit", "installer_manifest_sha256"):
            row = dict(reviews["cpi"][0], **{field: ""})
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate(dict(self.review, domain_validation={**reviews, "cpi": [row]}))
        for replacement in ("passed", [{"status": "passed"}], [self.review["scientific_equivalence"]],
                            reviews["cpin"], [observation(self.review, MAC)]):
            with self.assertRaises(ValueError):
                validate(dict(self.review, domain_validation={**reviews, "cpi": replacement}))

    def test_failed_or_unassessable_observations_survive_draft_but_block_acceptance(self):
        for group, check in (("desktop_validation", CHECK), ("domain_validation", "fetal-sex")):
            for status in ("failed", "not-assessable"):
                draft = copy.deepcopy(self.review)
                first = dict(observation(draft, check), status=status, report_sha256=digest("failed"))
                if check == CHECK:
                    first.update(installed_commit="", observed_payload_sha256="")
                draft[group][check] = [first, observation(draft, check)]
                paired = paired_template(self.packages)
                self.assertEqual(acceptance.check_observations(draft, paired)[group][check], [status, "passed"])
                with self.assertRaisesRegex(ValueError, "Unresolved"):
                    validate(draft)

    def test_several_machines_and_no_duplicated_or_ambiguous_evidence(self):
        rows = self.review["desktop_validation"][MAC]
        rows.append(dict(rows[0], cpu_model="Second Mac", report_sha256=digest("second"),
                         report_url=URL + "second", ram_mib=16384))
        validate(self.review)
        rows.append(rows[0].copy())
        with self.assertRaisesRegex(ValueError, "Repeated"):
            validate(self.review)
        for raw in ('{"status":"failed","status":"passed"}', '{"a":{"x":1,"x":2}}'):
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                evidence.parse_record(raw)

    def test_rejects_unsuitable_links_and_observation_dates(self):
        row = self.review["desktop_validation"][MAC][0]
        for link in ("http://example.org/a", "file:///tmp/test", "https://example.org/",
                     "https://user:secret@example.org/log", "https://example.org/log?token=secret",
                     "https://example.org:invalid/log", "https://example.org:0/log"):
            with self.subTest(link=link), self.assertRaises(ValueError):
                validate(dict(self.review, desktop_validation={**self.review["desktop_validation"],
                                                               MAC: [dict(row, report_url=link)]}))
        for date in ("2026-02-31T12:00:00Z", "2026-01-02", "2999-01-01T00:00:00Z"):
            row["tested_at"] = date
            with self.subTest(date=date), self.assertRaises(ValueError):
                validate(self.review)

    def test_build_date_cannot_follow_an_observation_or_review(self):
        repo = {"full_name": publisher.REPO, "id": int(publisher.REPOSITORY_ID)}
        run = {"id": 123, "head_sha": self.review["source_commit"], "status": "completed", "conclusion": "success",
               "event": "workflow_dispatch", "path": ".github/workflows/windows-installer.yml", "repository": repo,
               "head_repository": repo, "created_at": "2026-01-02T00:00:00Z"}
        jobs = [{"name": name, "conclusion": "success"} for name in publisher.required_build_jobs("1.0.0")]
        acceptance_ci.validate_build(self.review, run, jobs)
        for date in ("2026-01-03T05:00:00Z", "2026-01-05T00:00:00Z", None):
            with self.subTest(date=date), self.assertRaises(ValueError):
                acceptance_ci.validate_build(self.review, dict(run, created_at=date), jobs)


class LocalWorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.packages = installer_set()
        self.set_file = self.root / "installer-set-check.json"
        self.set_file.write_text(json.dumps(self.packages), encoding="utf-8")

    def invoke(self, *args, success=True):
        result = subprocess.run([sys.executable, acceptance.__file__, "--installer-set", str(self.set_file),
                                 "--run-id", "123", *args], cwd=self.root, capture_output=True, text=True)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    def test_measures_the_actual_windows_download_and_installed_manifest_without_passing(self):
        manifest = self.root / "installer-manifest.json"
        manifest.write_bytes(json.dumps({"source_commit": self.packages["source_commit"], "version": "1.0.0",
                                         "assets": {"scientific_image": self.packages["scientific_archive"]}}).encode())
        self.packages["installer_manifest_sha256"] = hashlib.sha256(manifest.read_bytes()).hexdigest()
        self.set_file.write_text(json.dumps(self.packages), encoding="utf-8")
        setup, payload = self.root / "setup.exe", self.root / "payload.zip"
        setup.write_bytes(b"windows")
        payload.write_bytes(b"windows_payload")
        files = ["--installed-manifest", manifest, "--package-file", setup, "--payload-file", payload]
        self.invoke("--form", CHECK, *files, "--output", "measured.json")
        row = json.loads((self.root / "measured.json").read_bytes())
        self.assertEqual(row["observed_package_sha256"], digest("windows"))
        self.assertEqual(row["observed_payload_sha256"], digest("windows_payload"))
        self.assertEqual(row["installed_commit"], self.packages["source_commit"])
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["observed"], "")
        for check in ("cpi", "windows_11_zip_first_launch", "ubuntu_first_launch"):
            self.invoke("--form", check, *files, "--output", "bad.json", success=False)
        self.invoke(*files, "--output", "bad.json", success=False)
        manifest.write_bytes(manifest.read_bytes() + b"\n")
        self.invoke("--form", CHECK, *files, "--output", "bad.json", success=False)
        payload.write_bytes(b"previous stable version")
        self.invoke("--form", CHECK, "--payload-file", payload, "--output", "bad.json", success=False)
        self.invoke("--form", CHECK, "--package-file", payload, "--output", "bad.json", success=False)
        self.assertFalse((self.root / "bad.json").exists())

    def test_installed_mac_manifest_must_match_the_actual_architecture_and_archive(self):
        manifest = self.root / "macos-manifest.json"
        record = acceptance.template(self.packages, 123)
        row = evidence.form(record, MAC)
        data = {"version": "1.0.0", "source_commit": record["source_commit"], "provider": "lima",
                "architecture": "arm64", "scientific_platform": "linux/arm64",
                "runtime_image": record["macos_arm64_runtime_image"],
                "scientific_asset": {"sha256": row["scientific_archive_sha256"]}}
        manifest.write_bytes(json.dumps(data).encode())
        self.invoke("--form", MAC, "--installed-manifest", manifest, "--output", "measured.json")
        measured = json.loads((self.root / "measured.json").read_bytes())
        self.assertEqual(measured["installed_commit"], record["source_commit"])
        self.assertEqual(measured["observed_package_sha256"], "")
        for key, value in (("architecture", "x86_64"), ("scientific_platform", "linux/amd64"),
                           ("runtime_image", "sha256:" + digest("other")), ("version", "0.9.100"),
                           ("source_commit", "f" * 40), ("scientific_asset", self.packages["scientific_archive"])):
            manifest.write_bytes(json.dumps(dict(data, **{key: value})).encode())
            with self.subTest(field=key), self.assertRaises(ValueError):
                evidence.read_installation(record, row, None, None, manifest)
            self.assertEqual(row["installed_commit"], "")

    def test_completed_forms_are_bound_hashed_and_assembled_without_uploading_reports(self):
        record = acceptance.template(self.packages, 123)
        args = []
        for check in (CHECK, MAC, "cpi"):
            form_path = self.root / (check + ".json")
            self.invoke("--form", check, "--output", form_path)
            row = json.loads(form_path.read_bytes())
            self.assertEqual(row["status"], "pending")
            self.assertEqual(row["source_commit"], self.packages["source_commit"])
            if check in evidence.DESKTOP:
                self.assertEqual(row["observed_package_sha256"], "")
                self.assertEqual(row["installed_commit"], "")
            report = self.root / ("private-label-" + check + ".txt")
            report.write_bytes(("Private local report " + check).encode())
            completed = observation(record, check)
            del completed["report_sha256"]
            self.assertEqual(set(row), set(completed))
            form_path.write_text(json.dumps(completed), encoding="utf-8")
            args.extend(["--attach", form_path, report])
        target = self.root / "combined.json"
        self.invoke(*args, "--output", target)
        raw = target.read_bytes()
        combined = json.loads(raw)
        self.assertNotIn(b"private-label-", raw)
        self.assertNotIn(b"Private local report", raw)
        self.assertIsNone(combined["publication_channel"])
        self.assertEqual(combined["decision"], "pending")
        self.assertEqual(combined["desktop_validation"][MAC][0]["report_sha256"],
                         digest("Private local report " + MAC))
        checked = json.loads(self.invoke("--check-observations", target).stdout)
        self.assertIs(checked["publication_authorized"], False)
        self.assertEqual(checked["desktop_validation"][CHECK], ["passed"])
        self.assertEqual(checked["domain_validation"]["cpi"], ["passed"])
        self.assertEqual(checked["domain_validation"]["cpin"], ["pending-domain-researchers"])
        self.assertNotIn("report_url", json.dumps(checked))
        self.invoke(*args, "--output", target, success=False)
        self.assertEqual(raw, target.read_bytes())
        updated = dict(combined, windows_zip_sha256=digest("replacement"))
        target.write_text(json.dumps(updated), encoding="utf-8")
        self.invoke("--check-observations", target, success=False)

    def test_invalid_or_reused_forms_do_not_create_output(self):
        form = self.root / "observation.json"
        report = self.root / "report.txt"
        output = self.root / "output.json"
        row = observation(acceptance.template(self.packages, 123), MAC)
        del row["report_sha256"]
        args = ["--attach", form, report]
        for edit in ({"build_run_id": 321}, {"installed_commit": "c" * 40}, {"version": "0.9.100"},
                     {"check": "unknown"}, {"report_sha256": digest("different")}, {"status": "pending"}, {}):
            form.write_text(json.dumps(dict(row, **edit)), encoding="utf-8")
            report.write_bytes(b"fixture" if edit else b"")
            with self.subTest(edit=edit):
                self.invoke(*args, "--output", output, success=False)
                self.assertFalse(output.exists())
        report.write_bytes(b"same report")
        self.invoke(*args, *args, "--output", output, success=False)
        self.assertFalse(output.exists())

    def test_command_does_not_change_legacy_templates_or_mix_modes(self):
        self.set_file.write_text(json.dumps(installer_set("0.9.100")), encoding="utf-8")
        target = self.root / "pending.json"
        self.invoke("--output", target)
        original = target.read_bytes()
        self.assertEqual(json.loads(original)["schema_version"], 7)
        self.invoke("--check-observations", target, success=False)
        self.invoke("--form", MAC, "--output", self.root / "mac.json", success=False)
        self.invoke("--check-observations", target, "--output", target, success=False)
        self.assertEqual(target.read_bytes(), original)

    def test_upgrade_requires_independent_files_even_for_identical_contents(self):
        check = "windows_11_zip_upgrade"
        manifest = self.root / "installer-manifest.json"
        manifest.write_bytes(json.dumps(self.packages).encode())
        update = self.root / "NewPat-1.0.0-Windows-complete.zip"
        update.write_bytes(b"windows_zip")
        samples = {name: self.root / name for name in upgrade_snapshot.FILES}
        for path in samples.values():
            path.write_bytes(b"identical fixture")
        before = upgrade_snapshot.snapshot(check, manifest, update, samples)
        alias = self.root / "alias"
        try:
            alias.hardlink_to(samples["local_result"])
        except OSError as exc:
            self.skipTest(f"Hard links unavailable: {exc}")
        with self.subTest("retained files"), self.assertRaisesRegex(ValueError, "distinct retained files"):
            upgrade_snapshot.snapshot(check, manifest, update, dict(samples, imported_result=alias))

        other = self.root / "other.json"
        other.write_text(json.dumps(companion_set()), encoding="utf-8")
        original, recovered, target = (self.root / f"{name}.json" for name in ("before", "recovered", "after"))
        original.write_bytes(json.dumps(before).encode())
        recovered.hardlink_to(original)
        target.write_bytes(json.dumps(dict(before, version="1.0.1", source_commit="d" * 40,
                                           update_sha256=digest("other windows_zip"))).encode())
        args = ("--form", check, "--companion-set", other, "--companion-run-id", "456",
                "--upgrade-snapshots", original, recovered, target)
        result = self.invoke(*args, "--output", self.root / "invalid.json", success=False)
        self.assertIn("Measure each phase separately", result.stderr)
        recovered.unlink()
        recovered.write_bytes(original.read_bytes())
        self.invoke(*args, "--output", self.root / "independent.json")

    def test_measure_upgrade_snapshots_and_attach_without_claiming_an_automatic_pass(self):
        samples = {name: self.root / (name + "-private") for name in upgrade_snapshot.FILES}
        for name, file in samples.items():
            file.write_text(name)
        paths = []
        check = "windows_11_zip_upgrade"
        manifest = self.root / "installer-manifest.json"
        for phase in ("before", "recovered", "after"):
            version, commit = ("1.0.1", "d" * 40) if phase == "after" else ("1.0.0", "a" * 40)
            manifest.write_bytes(json.dumps(dict(version=version, source_commit=commit)).encode())
            update = self.root / f"NewPat-{version}-Windows-complete.zip"
            update.write_bytes(b"other windows_zip" if phase == "after" else b"windows_zip")
            output = self.root / f"{phase}.json"
            args = [sys.executable, upgrade_snapshot.__file__, "--check", check, "--manifest", manifest,
                    "--update", update, "--output", output]
            for name, file in samples.items():
                args.extend(["--" + name.replace("_", "-"), file])
            subprocess.run(args, cwd=self.root, check=True, capture_output=True)
            paths.append(output)
            self.assertNotIn("private", output.read_text())
        self.assertEqual(paths[0].read_bytes(), paths[1].read_bytes())
        self.assertNotEqual(paths[0].read_bytes(), paths[2].read_bytes())
        form, report = self.root / "form.json", self.root / "report.txt"
        other = self.root / "other.json"
        other.write_text(json.dumps(companion_set()), encoding="utf-8")
        pair = ("--companion-set", other, "--companion-run-id", "456")
        for invalid in ((), pair[:2], pair[2:], (*pair[:3], "123"), (*pair[:3], "0"),
                        ("--companion-set", self.set_file, "--companion-run-id", "456")):
            self.invoke("--form", check, *invalid, "--output", form, success=False)
            self.assertFalse(form.exists())
        self.invoke("--form", CHECK, "--upgrade-snapshots", *paths, "--output", form, success=False)
        self.invoke("--form", check, *pair, "--upgrade-snapshots", paths[0], paths[0], paths[2],
                    "--output", form, success=False)
        swapped = dict(json.loads(paths[2].read_bytes()), update_sha256=digest("wrong build"))
        wrong = self.root / "wrong.json"
        wrong.write_text(json.dumps(swapped), encoding="utf-8")
        self.invoke("--form", check, *pair, "--upgrade-snapshots", *paths[:2], wrong,
                    "--output", form, success=False)
        self.assertFalse(form.exists())
        self.invoke("--form", check, *pair, "--upgrade-snapshots", *paths, "--output", form)
        data = json.loads(form.read_bytes())
        self.assertEqual(data["status"], "pending")
        self.assertTrue(all(v is None for v in data["upgrade"]["checks"].values()))
        filled = observation(paired_template(self.packages), check)
        del filled["report_sha256"]
        for phase in ("before", "recovered", "after"):
            filled["upgrade"][phase] = data["upgrade"][phase]
        form.write_text(json.dumps(filled), encoding="utf-8")
        report.write_text("synthetic report")
        draft = self.root / "draft.json"
        for invalid in ((), (*pair[:3], "457")):
            self.invoke("--attach", form, report, *invalid, "--output", draft, success=False)
            self.assertFalse(draft.exists())
        self.invoke("--attach", form, report, *pair, "--output", draft)
        statuses = json.loads(self.invoke("--check-observations", draft, *pair).stdout)
        self.assertEqual(statuses["desktop_validation"][check], ["passed"])
        self.assertFalse(statuses["publication_authorized"])
        self.invoke("--check-observations", draft, success=False)
        self.invoke("--check-observations", draft, *pair[:3], "457", success=False)
        forged = json.loads(draft.read_bytes())
        forged["upgrade_companion"]["windows_zip_sha256"] = swapped["update_sha256"]
        upgrade = forged["desktop_validation"][check][0]["upgrade"]
        upgrade["companion"]["update_sha256"] = swapped["update_sha256"]
        upgrade["after"] = swapped
        draft.write_text(json.dumps(forged), encoding="utf-8")
        self.invoke("--check-observations", draft, *pair, success=False)
        samples["reference"].write_text("changed")
        changed = upgrade_snapshot.snapshot(check, manifest, update, samples)
        self.assertNotEqual(changed["state_sha256"], data["upgrade"]["after"]["state_sha256"])
        for route in ("windows_11_bootstrap_upgrade", "macos_arm64_upgrade"):
            with self.assertRaises(ValueError):
                upgrade_snapshot.snapshot(route, manifest, update, samples)


class CandidateHandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.packages = installer_set()
        self.manifest = {"version": "1.0.0", "source_commit": self.packages["source_commit"],
                         "runtime_image": "sha256:" + digest("amd image"),
                         "assets": {"scientific_image": self.packages["scientific_archive"]}}
        arm = self.packages["macos_arm64"]
        self.arm = dict(self.manifest, runtime_image=arm["runtime_image"], scientific_platform="linux/arm64",
                        assets={"scientific_image": {"sha256": arm["scientific_archive_sha256"]}})
        self.components = self.root / "components"
        self.components.mkdir()
        (self.components / publisher.MANIFEST).write_bytes(json.dumps(self.manifest).encode())
        self.packages["installer_manifest_sha256"] = publisher.sha256(self.components / publisher.MANIFEST)
        self.arm_dir = self.root / "macos-arm64-package"
        self.arm_dir.mkdir()
        self.identity = self.arm_dir / "arm64-scientific.json"
        self.identity.write_bytes(json.dumps(self.arm).encode())
        arm["scientific_identity_sha256"] = publisher.sha256(self.identity)
        self.artifacts = self.root / "artifacts"

    def review(self):
        sources = {p.name: p for p in (self.components, self.arm_dir)}
        qualification.build(self.artifacts, self.packages, sources)
        (self.artifacts / "installer-set-check.json").write_bytes(json.dumps(self.packages).encode())
        record = reviewed_candidate(self.packages)
        record["qualification_evidence_sha256"] = publisher.sha256(self.artifacts / qualification.ARCHIVE)
        return record

    def test_missing_changed_or_relabelled_arm_manifest_blocks_qualification(self):
        self.identity.unlink()
        with self.assertRaisesRegex(ValueError, "Missing ARM64"):
            self.review()
        self.identity.write_bytes(json.dumps(self.manifest).encode())
        with self.assertRaisesRegex(ValueError, "manifest bytes"):
            self.review()
        for field, value in (("runtime_image", self.manifest["runtime_image"]), ("version", "1.0.1"),
                             ("scientific_platform", "linux/amd64"), ("source_commit", "f" * 40),
                             ("assets", self.manifest["assets"])):
            self.identity.write_bytes(json.dumps(dict(self.arm, **{field: value})).encode())
            self.packages["macos_arm64"]["scientific_identity_sha256"] = publisher.sha256(self.identity)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "ARM64 scientific identity"):
                self.review()

    def test_ci_reaches_both_existing_gates_and_rejects_replaced_archive(self):
        record = self.review()
        with patch.object(publisher, "verify_research_baseline") as baseline, \
                patch.object(acceptance, "verify_scientific_equivalence") as scientific:
            self.assertEqual(acceptance_ci.verify_evidence(record, self.artifacts), self.packages)
            baseline.assert_called_once_with(record, acceptance)
            scientific.assert_called_once_with(record, self.artifacts, self.manifest, publisher.source_bytes)
            with self.assertRaisesRegex(ValueError, "differs from acceptance"):
                acceptance_ci.verify_evidence(dict(record, qualification_evidence_sha256=digest("swapped")), self.artifacts)
            scientific.assert_called_once()
        with self.assertRaisesRegex(ValueError, "Missing, duplicate or oversized"):
            acceptance.verify_scientific_equivalence(record, self.artifacts, self.manifest, publisher.source_bytes)

    def test_publisher_verifies_qualification_and_science_before_staging_any_assets(self):
        import macos_release
        import verify_installer_set

        record = self.review()
        check = {"report_sha256": digest("caller"),
                 "scientific_analysis_qualification": {"report_sha256": digest("downstream")}}
        output = self.root / "staging"
        macs = {"arm64": self.arm_dir, "x86_64": self.root / "macos-x86_64-package"}
        macs["x86_64"].mkdir()
        for name in ("linux", "macos_arm64", "macos_x86_64"):
            self.packages[name]["file"] = name + ".fixture"
        (self.artifacts / "installer-set-check.json").write_bytes(json.dumps(self.packages).encode())
        for name in ("linux.fixture", "installer-build.json", "linux-installer-build.json",
                     "linux-installation-check.json", "linux-dependency-check.json", "windows-client-check.json",
                     "application-files.json", "windows-installer-fixture-check.json", "windows-trust-check.json",
                     "windows-zip-check.json", "windows-payload-check.json", "component-inventory.json"):
            (self.components / name).write_bytes(b"synthetic fixture")
        for arch, folder in macs.items():
            for name in (f"macos_{arch}.fixture", "macos-package-verification.json", "macos-installer-build.json"):
                (folder / name).write_bytes(b"package fixture")

        def stage():
            output.mkdir()
            return self.manifest

        modules = {"release_acceptance": acceptance, "verify_installer_set": verify_installer_set,
                   "macos_release": macos_release, "qualification_evidence": qualification}

        def prepare():
            return publisher.prepare_installer_set(
                self.components, self.components, self.components, self.artifacts, output,
                record["source_commit"], record, json.dumps(record).encode(), 123, "d" * 40, self.root,
                channel="stable", macos=macs)

        # The platform verifiers have their own binary fixtures. Exercise the real
        # handoff and bounded archive checks without invoking the publication API.
        with patch.object(publisher, "load_module", side_effect=lambda name, path: modules[path.stem]), \
                patch.object(verify_installer_set, "verify_set", return_value={"version": "1.0.0"}), \
                patch.object(macos_release, "extend_installer_set", return_value=self.packages), \
                patch.object(acceptance, "verify_baseline", return_value={}) as baseline, \
                patch.object(acceptance, "verify_scientific_equivalence", return_value=check) as science, \
                patch.object(publisher, "prepare_assets", side_effect=lambda *a: stage()):
            original = record["qualification_evidence_sha256"]
            record["qualification_evidence_sha256"] = digest("tampered")
            with self.assertRaisesRegex(ValueError, "Qualification evidence differs"):
                prepare()
            self.assertFalse(output.exists())
            science.assert_not_called()
            record["qualification_evidence_sha256"] = original
            prepare()
            self.assertEqual(baseline.call_count, 2)
            science.assert_called_once()
        provenance = json.loads((output / "release-provenance.json").read_bytes())
        self.assertEqual(provenance["acceptance_schema"], 9)
        self.assertEqual(provenance["observations"], evidence.validate(record, final=True))
        self.assertEqual(provenance["scientific_analysis_report_sha256"], digest("downstream"))
        self.assertEqual(provenance["acceptance_sha256"], publisher.sha256(output / "desktop-acceptance.json"))
        self.assertEqual(json.loads((output / "desktop-acceptance.json").read_bytes()), record)
        self.assertNotIn("report_url", json.dumps(provenance))


if __name__ == "__main__":
    unittest.main()
