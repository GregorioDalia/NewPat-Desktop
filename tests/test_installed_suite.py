"""Fail-closed checks for the external, installed-client acceptance driver."""
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("installed_suite", ROOT / "scripts/acceptance/installed_suite.py")
suite = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(suite)
IMAGE = "sha256:" + "a" * 64


class InstalledSuiteTests(unittest.TestCase):
    def test_download_manifest_and_windows_wrapper_pin_the_exact_test_bundle(self):
        directory = ROOT / "scripts/acceptance"
        manifest = directory / "bundle-manifest.json"
        document = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(document["schema_version"], 1)
        self.assertEqual(set(document["files"]), {"installed_suite.py", "installed_models.py",
                                                "installed_workflows.py", "fixtures.json"})
        for name, expected in document["files"].items():
            self.assertEqual(suite.digest(directory / name), expected, name)
        wrapper = (ROOT / "scripts/windows/test-installed.ps1").read_text(encoding="utf-8")
        expected = re.search(r"\$ExpectedManifestSha256 = '([a-f0-9]{64})'", wrapper)
        self.assertIsNotNone(expected)
        self.assertEqual(expected.group(1), suite.digest(manifest))

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.app = self.root / "app"
        self.app.mkdir()
        self.session = self.root / "acceptance"
        self.session.mkdir()
        self.driver = suite.Suite(self.app, self.session, "a" * 40)
        self.driver.image = IMAGE

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def record(self, path, **overrides):
        document = {"status": "succeeded", "engine_verification": "verified",
                    "runtime": {"image_id": IMAGE}, "commands": [{"status": "succeeded"}]}
        document.update(overrides)
        self.write(path / "run.json", document)
        return document

    def process_result(self, stdout="", stderr="", code=2):
        output, error = self.driver.logs / "out.log", self.driver.logs / "err.log"
        output.write_text(stdout, encoding="utf-8")
        error.write_text(stderr, encoding="utf-8")
        return {"stdout": str(output), "stderr": str(error), "returncode": code, "timed_out": False}

    def test_session_cannot_capture_or_write_the_application(self):
        with self.assertRaisesRegex(ValueError, "fuori"):
            suite.Suite(self.app, self.app / "test", "a" * 40)
        self.assertFalse((self.app / "test").exists())
        with self.assertRaises(ValueError):
            suite.Suite(self.app, self.root, "a" * 40)

    def test_cli_explicit_storage_mode_and_science_precede_command(self):
        command = list(map(str, self.driver.command(["--set", "cpi.min_fetal_reads=1", "cpi", "--pairs", "M:F"], "cap2")))
        self.assertEqual(command[command.index("--data-dir") + 1], str(self.driver.inputs))
        self.assertEqual(command[command.index("--runs-dir") + 1], str(self.driver.runs))
        self.assertEqual(command[command.index("--max-workers") + 1], "2")
        self.assertEqual(command[command.index("--input-hashes") + 1], "full")
        self.assertLess(command.index("--scientific-config"), command.index("cpi"))
        self.assertEqual(Path(command[command.index("-File") + 1]),
                         self.app.resolve() / "scripts/windows/run.ps1")

    def test_integrity_observes_the_selected_zip_installations_preferences(self):
        installation = self.root.resolve() / "local-zip"
        project = installation / "versions" / ("0.9.99-" + "a" * 40)
        (project / "src/newpat").mkdir(parents=True)
        (project / "src/newpat/__init__.py").touch()
        driver = suite.Suite(project, self.root / "zip-session", "a" * 40,
                             installation_version="0.9.99", installation_commit="a" * 40)
        self.write(installation / "installation.json",
                   {"schema_version": 1, "product": "newpat-desktop", "installation_method": "zip"})
        self.write(project / ".runtime" / "zip-install.json",
                   {"schema_version": 1, "installation_method": "zip", "root": str(installation)})
        preferences = installation / "preferences.json"
        self.write(preferences, {"profile": "before"})
        with patch.object(suite.sys, "platform", "win32"), patch.dict(
            os.environ, {"NEWPAT_PROJECT_DIR": str(project), "LOCALAPPDATA": str(installation.parent),
                         "NEWPAT_SETTINGS_FILE": ""}
        ):
            driver.snapshot_installation()
        self.assertIn(str(preferences), driver.identity_before)
        self.write(preferences, {"profile": "after"})
        driver.integrity()
        self.assertEqual(driver.report["checks"][-1]["status"], "FAIL")

    def test_installed_release_identity_is_explicit_and_mismatches_fail_before_science(self):
        version, commit = "0.8.60", "c" * 40
        driver = suite.Suite(self.app, self.root / "new-release", commit,
                             installation_version=version, installation_commit=commit)
        paths = [self.app / name for name in (".distribution/installer-manifest.json",
                 ".runtime/installer/state.json", ".runtime/backend.json")]
        documents = [
            {"version": version, "source_commit": commit, "runtime_image": IMAGE},
            {"version": version, "source_commit": commit, "phase": "ready",
             "installation_channel": "desktop", "runtime_image": IMAGE, "resolved_runtime_image": IMAGE},
            {"source_commit": commit, "backend": "wsl", "runtime_image": IMAGE, "wsl_distro": "fixture"},
        ]
        for path, document in zip(paths, documents, strict=True):
            self.write(path, document)
        with patch.object(suite.sys, "platform", "win32"), patch.dict(os.environ, LOCALAPPDATA=str(self.root)):
            observed = driver.preflight()
            self.assertEqual(observed["source_commit"], commit)
            self.assertEqual(observed["version"], version)
            self.assertEqual(suite.BASE_COMMIT, json.loads((suite.HARNESS / "fixtures.json").read_text())["source_commit"])
            for index, changes in ((0, {"version": "0.8.50"}), (0, {"source_commit": suite.BASE_COMMIT}),
                                   (1, {"version": "0.8.50"}), (1, {"source_commit": suite.BASE_COMMIT}),
                                   (1, {"phase": "failed"}), (1, {"runtime_image": "sha256:" + "d" * 64}),
                                   (2, {"source_commit": suite.BASE_COMMIT}), (2, {"runtime_image": "sha256:" + "d" * 64})):
                with self.subTest(index=index, changes=changes):
                    self.write(paths[index], {**documents[index], **changes})
                    with self.assertRaisesRegex(ValueError, "Attesa installazione"):
                        driver.preflight()
                    self.write(paths[index], documents[index])
        driver.report.update(status="FAIL", summary={})
        driver.write_html()
        markup = (driver.session / "report.html").read_text()
        self.assertIn("<h1>Collaudo NewPat 0.8.60</h1>", markup)
        self.assertNotIn("Collaudo NewPat 0.8.50", markup)

    def test_invalid_expected_installation_identity_creates_no_session(self):
        destination = self.root / "invalid-identity"
        for version, commit in (("0.8.60<script>", "a" * 40), ("0.8.60", "main")):
            with self.assertRaisesRegex(ValueError, "Identita attesa"):
                suite.Suite(self.app, destination, "a" * 40,
                             installation_version=version, installation_commit=commit)
            self.assertFalse(destination.exists())

    def cli_arguments(self, arguments, mode=None):
        command = list(map(str, self.driver.command(arguments, mode)))
        return command[command.index("-File") + 2:]

    def test_every_probe_passes_the_real_cli_option_checks_before_runtime_access(self):
        from newpat import cli

        probes = (["doctor", "--runtime"], ["settings", "--json"],
                  ["resources", "inspect", "--json"],
                  ["runs", "stop", "--run", self.driver.runs / "owned", "--yes", "--json"])
        for arguments in probes:
            with self.subTest(command=arguments[0]):
                argv = self.cli_arguments(arguments)
                parsed = cli.build_parser().parse_args(argv)
                self.assertIsNone(parsed.input_hashes)
                self.assertIsNone(parsed.execution_mode)
                self.assertIsNone(parsed.max_workers)
                # main() performs semantic option validation before loading the
                # scientific configuration. Stop there, before any host/runtime
                # operations; the parser and its validation are real.
                with patch.object(cli, "load_scientific_config",
                                  side_effect=RuntimeError("option-validation-completed")):
                    with self.assertRaisesRegex(RuntimeError, "option-validation-completed"):
                        cli.main(argv)

    def test_settings_probe_runs_the_real_cli_without_analysis_only_flags(self):
        environment = {key: value for key, value in os.environ.items()
                       if not key.upper().startswith("NEWPAT_")
                       and key.upper() not in {"PYTHONHOME", "PYTHONPATH"}}
        environment.update(PYTHONPATH=str(ROOT / "src"), PYTHONIOENCODING="utf-8")
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "newpat", *self.cli_arguments(["settings", "--json"])],
            cwd=ROOT, env=environment, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        document = json.loads(result.stdout)
        expected = {"dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex"}
        self.assertEqual(set(document["modules"]), expected)
        self.assertEqual(set(document["effective"]), expected)

    def test_settings_select_sixth_module_only_on_capable_installations(self):
        original = dict.fromkeys(("dnp-call", "snp-call", "contamination", "cpi", "cpin"), {})
        def probe(modules):
            payload = json.dumps({"modules": modules, "effective": modules})
            with patch.object(self.driver, "probe", return_value=self.process_result(stdout=payload, code=0)):
                self.driver.probe_scientific_modules()
        probe(original)
        self.assertNotIn("fetal-sex", self.driver.report["modules"])
        (self.app / "tests/fixtures/fetal_sex").mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "fetal-sex"):
            probe(original)
        probe({**original, "fetal-sex": {}})
        self.assertIn("fetal-sex", self.driver.report["modules"])

    def test_endpoint_rules_are_paired_on_both_modules_and_required_on_1_0(self):
        modules = {name: {"parameters": {}} for name in ("dnp-call", "snp-call", "contamination", "cpi", "cpin")}

        def probe():
            payload = json.dumps({"modules": modules, "effective": modules})
            with patch.object(self.driver, "probe", return_value=self.process_result(stdout=payload, code=0)):
                self.driver.probe_scientific_modules()
            return self.driver.report["custom_cpi_bounds"]

        self.assertFalse(probe())
        self.driver.installation_version = "1.0.0"
        with self.assertRaisesRegex(ValueError, "estremi CPI"):
            probe()
        modules["cpi"]["parameters"] = {"log_cpi_exclude_at_lower": {}, "log_cpi_include_at_upper": {}}
        with self.assertRaisesRegex(ValueError, "estremi CPI"):
            probe()
        modules["cpin"]["parameters"] = modules["cpi"]["parameters"].copy()
        self.assertTrue(probe())

    def test_published_prenatal_cases_check_both_markers_and_the_entire_curve(self):
        with patch.object(sys, "path", [str(suite.HARNESS), *sys.path]):
            import installed_models as models
        fixture = self.driver.fixtures / "prenatal_cpi"
        hashes = models.copy_prenatal_fixtures(ROOT / "tests/fixtures/prenatal_cpi", fixture)
        self.assertEqual(len(hashes), 14)
        for case, marker in zip(models.prenatal_example_cases(fixture), ("DNP", "SNP"), strict=True):
            with self.subTest(marker=marker):
                run = self.driver.runs / marker
                shutil.copytree(fixture / "outputs" / marker, run / "output")
                self.assertEqual(set(case["validate"](run)["output_sha256"]), set(models.prenatal_outputs(marker)))
                curve = next((run / "output").glob("*_CPI_iterations.csv"))
                curve.write_text(curve.read_text().replace("2,", "1,", 1))
                with self.assertRaisesRegex(ValueError, "Iteration"):
                    case["validate"](run)

    def test_published_fetal_sex_cases_validate_all_tables_and_pin_the_copy(self):
        with patch.object(sys, "path", [str(suite.HARNESS), *sys.path]):
            import installed_models as models
            import installed_workflows as workflows
        source = ROOT / "tests/fixtures/fetal_sex"
        fixture = self.driver.fixtures / "fetal_sex"
        hashes = models.copy_fetal_sex_fixtures(source, fixture)
        self.assertEqual(len(hashes), 14)
        cases = models.fetal_sex_cases(fixture)
        self.assertEqual([case["mode"] for case in cases], ["auto", "auto"])
        for case, sample, call in zip(cases, ("Female_fetus", "Male_fetus"), ("F", "M"), strict=True):
            run = self.driver.runs / sample
            shutil.copytree(fixture / "outputs" / sample, run / "output")
            self.assertEqual(case["args"][2::2], models.fetal_sex_inputs(fixture, sample))
            self.assertEqual(case["validate"](run)["fetal_sex"], call)
            for name in models.FETAL_SEX_OUTPUTS:
                with self.subTest(case=sample, table=name):
                    output = run / "output" / name
                    output.write_bytes(output.read_bytes() + b"altered")
                    with self.assertRaisesRegex(ValueError, re.escape(name)):
                        case["validate"](run)
                    shutil.copyfile(fixture / "outputs" / sample / name, output)
        both_formats = models.fetal_sex_cases(fixture, self.driver.generated / "fetal-sex")
        self.assertEqual(len(both_formats), 4)
        for case, sample, original in zip(both_formats[1::2], models.FETAL_SEX_EXAMPLES, cases, strict=True):
            autosomes, x, y = models.fetal_sex_inputs(fixture, sample)
            merged = case["args"][2]
            self.assertEqual(case["args"], ["fetal-sex", "--dnp", merged, "--y", y])
            self.assertEqual(merged.name, autosomes.name)
            self.assertEqual(merged.read_bytes(), autosomes.read_bytes() + x.read_bytes().partition(b"\n")[2])
            self.assertEqual(case["validate"](self.driver.runs / sample), original["validate"](self.driver.runs / sample))
        metadata = {"combined": self.root, "positive": self.root,
                    "caller_oracles": self.driver.generated / "caller oracles",
                    "bams": [self.root / f"sample{i}.bam" for i in range(3)],
                    "pileups": [self.root / f"sample{i}.pileup" for i in range(3)]}
        combined = workflows.build_cases(self.driver.fixtures, self.driver.generated, metadata, fetal_sex=fixture)
        six = [case for case in combined if case.get("compare_group") == "all-six"]
        self.assertEqual({case["mode"] for case in six}, {"serial", "auto", "cap2"})
        for case in six:
            self.assertEqual(case["args"][-5:], ["--fetal-sex", "maternal_cfDNA",
                             *models.fetal_sex_inputs(fixture, "Female_fetus")])
        shutil.copyfile(fixture / "outputs/Female_fetus/Y_sites.txt", fixture / "outputs/Male_fetus/Y_sites.txt")
        with self.assertRaisesRegex(ValueError, "differ from the published"):
            models.copy_fetal_sex_fixtures(fixture, self.driver.generated)

    def test_probe_failure_surfaces_the_actual_diagnostic_in_the_report_error(self):
        for stdout, stderr, expected in (("", "Specific CLI rejection", "Specific CLI rejection"),
                                         ("PowerShell launcher error", "", "PowerShell launcher error"),
                                         ("", "", "nessun messaggio restituito")):
            with self.subTest(expected=expected):
                result = self.process_result(stdout=stdout, stderr=stderr, code=2)
                with patch.object(self.driver, "process", return_value=result):
                    with self.assertRaises(ValueError) as failure:
                        self.driver.probe("doctor", ["doctor", "--runtime"])
                self.assertIn(expected, str(failure.exception))
                self.assertIn("codice 2", str(failure.exception))
                self.assertIn(result["stderr"], str(failure.exception))
        result = self.process_result(stderr="DISCARDED_PREFIX" + "x" * 2500 + "FINAL_DIAGNOSTIC")
        with patch.object(self.driver, "process", return_value=result):
            with self.assertRaises(ValueError) as failure:
                self.driver.probe("doctor", ["doctor", "--runtime"])
        self.assertNotIn("DISCARDED_PREFIX", str(failure.exception))
        self.assertIn("FINAL_DIAGNOSTIC", str(failure.exception))

    def test_fixtures_verify_bytes_and_refuse_path_escape(self):
        content = "chr\tpos\nchr1\t2\n"
        valid = {"schema_version": 1, "source_commit": suite.BASE_COMMIT,
                 "files": {"snp_engine/fixture.tsv": {"content": content,
                            "sha256": hashlib.sha256(content.encode()).hexdigest()}}}
        source = self.root / "fixtures.json"
        self.write(source, valid)
        suite.extract_fixtures(source, self.root / "good")
        self.assertEqual((self.root / "good/snp_engine/fixture.tsv").read_text(), content)
        for index, name in enumerate(("../escape", "/absolute", "snp_engine/../escape", "snp_engine\\escape", "snp_engine/a:stream")):
            altered = copy.deepcopy(valid)
            altered["files"] = {name: next(iter(valid["files"].values()))}
            self.write(source, altered)
            with self.subTest(name=name), self.assertRaises(ValueError):
                suite.extract_fixtures(source, self.root / f"bad-{index}")
        altered = copy.deepcopy(valid)
        altered["files"]["snp_engine/fixture.tsv"]["content"] += "changed"
        self.write(source, altered)
        with self.assertRaisesRegex(ValueError, "Checksum"):
            suite.extract_fixtures(source, self.root / "tampered")

    def test_success_requires_actual_execution_and_same_local_image(self):
        run = self.driver.runs / "case"
        valid = self.record(run)
        self.assertEqual(suite.verify_run(run, IMAGE)["runtime_image"], IMAGE)
        for changes in ({"status": "planned"}, {"engine_verification": "not_run_dry_run"},
                        {"runtime": {"image_id": "sha256:" + "b" * 64}}, {"commands": []},
                        {"commands": [{"status": "failed"}]}):
            with self.subTest(changes=changes):
                self.write(run / "run.json", {**valid, **changes})
                with self.assertRaises(ValueError):
                    suite.verify_run(run, IMAGE)

    def test_expected_failure_requires_specific_error_not_infrastructure_or_success(self):
        run = self.driver.runs / "negative"
        result = self.process_result(stderr="N_REF deve essere intero non negativo")
        suite.verify_expected_failure(result, r"N_REF.*intero non negativo", run, IMAGE)
        for text in ("corrupt.bam failed", "Traceback: N_REF deve essere intero non negativo",
                     "out of memory; N_REF deve essere intero non negativo"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                suite.verify_expected_failure(self.process_result(stderr=text), r"N_REF.*intero non negativo", run, IMAGE)
        self.record(run)
        with self.assertRaises(ValueError):
            suite.verify_expected_failure(result, r"N_REF.*intero non negativo", run, IMAGE)
        self.record(run, status="failed", commands=[{"status": "failed"}])
        with self.assertRaises(ValueError):
            suite.verify_expected_failure({**result, "timed_out": True}, r"N_REF.*intero non negativo", run, IMAGE)

    def test_expected_bam_failure_reads_actual_engine_command_log(self):
        run = self.driver.runs / "corrupt"
        result = self.process_result(stderr="Esecuzione scientifica fallita; vedere run")
        self.record(run, status="failed", commands=[{"status": "failed"}])
        log = run / "output/workflow/steps/dnp/command.log"
        log.parent.mkdir(parents=True)
        pattern = r"(?i)fail to read the header (?:of|from)\s"
        for diagnostic in (
            "[mpileup] fail to read the header of /inputs/corrupt.bam",
            '[main_samview] fail to read the header from "/inputs/corrupt.bam".',
        ):
            with self.subTest(diagnostic=diagnostic):
                log.write_text(diagnostic, encoding="utf-8")
                suite.verify_expected_failure(result, pattern, run, IMAGE)
                for changes in ({"returncode": 0}, {"timed_out": True}):
                    with self.assertRaises(ValueError):
                        suite.verify_expected_failure({**result, **changes}, pattern, run, IMAGE)
                log.write_text(diagnostic + "\nTraceback: runtime failure", encoding="utf-8")
                with self.assertRaises(ValueError):
                    suite.verify_expected_failure(result, pattern, run, IMAGE)

    def test_input_change_or_new_file_fails_integrity(self):
        original = self.driver.inputs / "input.txt"
        original.write_text("original")
        before = suite.input_snapshot(self.driver.inputs)
        original.write_text("modified")
        with self.assertRaisesRegex(ValueError, "modificati"):
            self.driver.require_snapshot(before, suite.input_snapshot(self.driver.inputs))
        original.write_text("original")
        (self.driver.inputs / "new.txt").write_text("unexpected")
        with self.assertRaises(ValueError):
            self.driver.require_snapshot(before, suite.input_snapshot(self.driver.inputs))

    def test_scientific_comparison_ignores_work_and_detects_numeric_mutation(self):
        for name in ("serial", "auto"):
            run = self.driver.runs / name
            for relative, text in (("output/workflow/steps/snp/output/calls.tsv", "GL1\n-2.0\n"),
                                   ("output/workflow/steps/snp/work/paths.txt", name),
                                   ("output/presentation/labels.tsv", name),
                                   ("output/resources.tsv", name)):
                path = run / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        first = suite.scientific_tables(self.driver.runs / "serial")
        second = suite.scientific_tables(self.driver.runs / "auto")
        self.assertEqual(first, second)
        self.assertEqual(len(first), 1)
        (self.driver.runs / "auto/output/workflow/steps/snp/output/calls.tsv").write_text("GL1\n-1.0\n")
        self.assertNotEqual(first, suite.scientific_tables(self.driver.runs / "auto"))

    def test_missing_parallel_case_blocks_comparison(self):
        self.driver.cases = [{"id": mode, "compare_group": "same"} for mode in ("serial", "auto", "cap2")]
        self.driver.report["cases"] = [{"id": "serial", "status": "PASS", "scientific_tables": {"x": "y"}}]
        self.driver.compare()
        self.assertEqual(self.driver.report["comparisons"][0]["status"], "BLOCKED")

    def test_oracle_failure_is_retained_and_later_case_can_run(self):
        def process(name, *args, **kwargs):
            self.record(self.driver.runs / name)
            return self.process_result(code=0)
        def failed(_):
            raise ValueError("expected CPI20, observed CPI2")
        cases = [{"id": name, "category": "numbers", "args": ["cpi"], "validate": validator}
                 for name, validator in (("wrong", failed), ("right", lambda _: {"CPI": 20}))]
        with patch.object(self.driver, "process", side_effect=process):
            for number, case in enumerate(cases, 1):
                self.driver.execute_case(case, number, len(cases))
        self.assertEqual([case["status"] for case in self.driver.report["cases"]], ["FAIL", "PASS"])
        self.assertIn("expected CPI20", self.driver.report["cases"][0]["error"])

    def test_empty_or_failed_suite_writes_readable_report_and_archive_without_false_pass(self):
        self.driver.report["checks"].append({"id": "runtime", "status": "FAIL", "error": "<script>bad</script>"})
        self.driver.finish()
        report = json.loads((self.session / "report.json").read_text())
        self.assertEqual(report["status"], "FAIL")
        markup = (self.session / "report.html").read_text()
        self.assertNotIn("<script>bad</script>", markup)
        self.assertIn("&lt;script&gt;bad", markup)
        with zipfile.ZipFile(self.session / "report.zip") as archive:
            self.assertIn("report.json", archive.namelist())
            self.assertEqual(json.loads(archive.read("report.json"))["status"], "FAIL")
        self.assertFalse((self.session / "report.zip.tmp").exists())

    def test_archive_does_not_follow_external_file_links(self):
        external = self.root / "private.txt"
        external.write_text("private data")
        link = self.driver.logs / "linked.txt"
        try:
            link.symlink_to(external)
        except OSError:
            self.skipTest("File links unavailable")
        self.driver.finish()
        with zipfile.ZipFile(self.session / "report.zip") as archive:
            self.assertNotIn("logs/linked.txt", archive.namelist())
        self.assertEqual(self.driver.report["archive_omissions"][0]["path"], "logs/linked.txt")


if __name__ == "__main__":
    unittest.main()
