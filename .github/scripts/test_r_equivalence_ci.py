"""Keep scientific equivalence mandatory without authorizing publication."""

import ast
import io
from pathlib import Path
import re
import tomllib
import unittest

import check_native_r


ROOT = Path(__file__).resolve().parents[2]
CHECK_NAME = "Compare scientific cores with immutable versioned references"


def job_text(workflow, identifier):
    match = re.search(
        rf"^  {re.escape(identifier)}:\n(.*?)(?=^  [a-z][a-z-]+:\n|\Z)",
        workflow, re.MULTILINE | re.DOTALL,
    )
    if match is None:
        raise AssertionError(f"Missing workflow job: {identifier}")
    return match[1]


class REquivalenceCI(unittest.TestCase):
    def test_evidence_preflight_is_required_before_runtime_export_and_installers(self):
        workflow = (ROOT / ".github/workflows/windows-installer.yml").read_text(encoding="utf-8")
        runtime = job_text(workflow, "linux-runtime")
        name = "Preflight scientific evidence before building installers"
        self.assertLess(runtime.index(CHECK_NAME), runtime.index(name))
        self.assertLess(runtime.index(name), runtime.index("Build dedicated WSL filesystem"))
        step = re.search(rf"^      - name: {name}\n(.*?)(?=^      - name:|\Z)",
                         runtime, re.MULTILINE | re.DOTALL)[1]
        self.assertNotIn("continue-on-error:", step)
        self.assertNotRegex(step, r"(?m)^        if:")
        self.assertIn("qualification_evidence.py --preflight", step)
        for directory in ("engine", "presentation", "performance", "native-r", "five-modules", "r-equivalence"):
            self.assertIn(f'"$RUNNER_TEMP/newpat-{directory}-check"', step)
        final = job_text(workflow, "installer-required")
        self.assertIn("qualification_evidence.py", final)
        self.assertIn("--installer-set build/verified-installers/installer-set-check.json", final)
        self.assertNotIn("--preflight", final)

    def test_new_analysis_models_are_required_in_the_packaged_image(self):
        for name, identifier in (("ci.yml", "scientific"),
                                 ("windows-installer.yml", "linux-runtime")):
            job = job_text((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"), identifier)
            self.assertIn('scripts/verify_five_modules.py --image "$NEWPAT_RUNTIME_IMAGE"', job)
            self.assertIn('--output "$TMPDIR/artifacts" --full', job)
            self.assertIn('${{ runner.temp }}/newpat-five-modules-check/', job)
            step = next(step for step in job.split("      - name:") if "scripts/verify_five_modules.py" in step)
            self.assertNotIn("continue-on-error:", step)

    def test_native_edge_and_settings_regressions_cannot_skip_in_image(self):
        for name, identifier in (("ci.yml", "scientific"), ("windows-installer.yml", "linux-runtime")):
            job = job_text((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"), identifier)
            self.assertIn("/qualification/.github/scripts/check_native_r.py", job)
            self.assertIn("--env PYTHONPATH=/opt/newpat/lib:/qualification/src", job)
            self.assertIn("--network=none", job)
            self.assertIn("${{ runner.temp }}/newpat-native-r-check/", job)
            self.assertIn("--report /evidence/native-r.json", job)
        gate = (ROOT / ".github/scripts/check_native_r.py").read_text()
        self.assertIn("self.skipped", gate)
        self.assertIn("test_native_r_*.py", gate)
        self.assertIn("test_scientific_settings.py", gate)

    def test_native_evidence_distinguishes_comparisons_failures_skips_and_missing_suites(self):
        class Example(unittest.TestCase):
            def test_values(self):
                for observed in (2, 3):
                    with self.subTest(observed=observed):
                        self.assertEqual(observed, 2)

            @unittest.skip("fixture unavailable")
            def test_missing(self):
                pass

            def test_good(self):
                self.assertEqual(2 * 2, 4)

        def execute(*methods):
            suite = unittest.TestSuite(Example(name) for name in methods)
            return unittest.TextTestRunner(stream=io.StringIO(), resultclass=check_native_r.EvidenceResult).run(suite)

        result = execute("test_values", "test_missing")
        report = result.report({__name__, "missing_suite"})
        self.assertFalse(report["passed"])
        self.assertEqual(report["tests_run"], 2)
        self.assertEqual(report["schema_version"], 2)
        self.assertEqual(report["subcases_run"], 2)
        self.assertEqual(report["missing_oracle_modules"], ["missing_suite"])
        self.assertEqual([item["status"] for item in report["subcases"]], ["passed", "failed"])
        self.assertIn("3 != 2", report["failures"][0]["detail"])
        self.assertEqual(report["skipped"][0]["reason"], "fixture unavailable")
        self.assertFalse(execute("test_missing").report(set())["passed"])
        self.assertFalse(execute().report(set())["passed"])
        self.assertFalse(execute("test_good").report({"missing_suite"})["passed"])
        self.assertTrue(execute("test_good").report({__name__})["passed"])

    def test_native_gate_uses_shared_required_and_installed_r_packages(self):
        helper = ast.parse((ROOT / "tests/native_r_helpers.py").read_text())
        packages = next(ast.literal_eval(node.value) for node in ast.walk(helper)
                        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
                        and target.id == "packages" for target in node.targets))
        installed = {line.split("\t")[0] for line in
                     (ROOT / "docker/scientific-runtime/r-packages.tsv").read_text().splitlines()[1:]}
        self.assertLessEqual(set(packages), installed)
        required = {"jsonlite"}
        for relative in ("CPI_postnatal/Postnatal_CPI.R", "CPI_from_cffDNA/cfDNA_CPI_estimator.R",
                         "contamination/detect_contamination.R", "Fetal_sex/Fetal_sex.R"):
            source = (ROOT / "scientific/vendor/NEWPAT" / relative).read_text(encoding="utf-8")
            required.update(re.findall(r"library\(([A-Za-z][A-Za-z0-9.]*)\)", source))
        required.discard("tools")  # Included with base R, not a CRAN dependency.
        self.assertEqual(set(packages), required)
        gate = (ROOT / ".github/scripts/check_native_r.py").read_text()
        self.assertIn("from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON", gate)
        self.assertIn("if not NATIVE_R_AVAILABLE:", gate)
        self.assertNotIn("data.table", gate)

    def test_python_collection_includes_pytest_functions_and_unittest_classes(self):
        self.assertIn("'pytest', 'tests'", (ROOT / ".github/scripts/check_windows.ps1").read_text())
        self.assertIn('"-m", "pytest", "tests"', (ROOT / ".github/scripts/check_macos.py").read_text())
        self.assertIn('"-r", ".github/quality-requirements.txt"', (ROOT / ".github/scripts/check_macos.py").read_text())
        self.assertIn("pytest==", (ROOT / ".github/quality-requirements.txt").read_text())

    def test_linux_pytest_jobs_install_quality_tools_and_playwright_before_collection(self):
        requirements = (ROOT / ".github/gui-test-requirements.txt").read_text(encoding="utf-8")
        self.assertRegex(requirements, r"(?m)^playwright==\d+\.\d+\.\d+$")
        for name, identifier in (("ci.yml", "linux-checks"), ("windows-installer.yml", "linux-runtime")):
            with self.subTest(workflow=name, job=identifier):
                workflow = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
                job = job_text(workflow, identifier)
                setup, pytest, _ = job.partition("python -m coverage run -m pytest tests")
                self.assertTrue(pytest)
                for tools in ("quality", "gui-test"):
                    path = re.escape(f".github/{tools}-requirements.txt")
                    command = rf"(?m)^ +(?:run: )?python -m pip install (?:-r \S+ )*-r {path}(?: |$)"
                    installs = [step for step in setup.split("      - name: ") if re.search(command, step)]
                    self.assertTrue(installs, f"Missing {tools} requirements before pytest")
                    for step in installs:
                        self.assertNotIn("        if:", step)
                        self.assertNotIn("continue-on-error:", step)

    def test_quality_version_updates_cover_both_python_manifests(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        extras = project["project"]["optional-dependencies"]["dev"]
        pins = (ROOT / ".github/quality-requirements.txt").read_text().splitlines()
        self.assertCountEqual(extras, pins)
        for pin in pins:
            self.assertRegex(pin, r"^[\w.-]+==\d+\.\d+\.\d+$")
        tools = [pin.split("==")[0] for pin in pins]
        self.assertCountEqual(tools, ["pytest", "ruff", "coverage", "setuptools"])
        self.assertEqual(project["build-system"]["requires"],
                         [pin for pin in pins if pin.startswith("setuptools==")])
        config = (ROOT / ".github/dependabot.yml").read_text().split("package-ecosystem: pip", 1)[1]
        self.assertRegex(config, r"(?m)^    directories:\s*\n      - /\s*\n      - /\.github$")
        self.assertRegex(config, r"(?m)^        group-by: dependency-name$")
        patterns = ast.literal_eval(re.search(r"(?m)^        patterns: (\[.*\])$", config)[1])
        self.assertTrue(set(tools) <= set(patterns))

    def test_ci_and_installer_build_require_equivalence_in_the_tested_image(self):
        for name, identifier in (("ci.yml", "scientific"),
                                 ("windows-installer.yml", "linux-runtime")):
            with self.subTest(workflow=name):
                workflow = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
                job = job_text(workflow, identifier)
                self.assertEqual(job.count(CHECK_NAME), 1)
                step = re.search(
                    rf"^      - name: {re.escape(CHECK_NAME)}\n(.*?)(?=^      - name:|\Z)",
                    job, re.MULTILINE | re.DOTALL,
                )[1]
                self.assertNotIn("continue-on-error:", step)
                self.assertEqual(re.findall(r"(?m)^        if: (.+)$", step),
                                 ["steps.scientific_reuse.outputs.reused != 'true'"])
                self.assertIn('set -o pipefail', step)
                self.assertIn('scripts/verify_r_equivalence.py --image "$NEWPAT_RUNTIME_IMAGE"', step)
                self.assertIn('--output-dir "$TMPDIR/artifacts"', step)
                self.assertIn('${{ runner.temp }}/newpat-r-equivalence-check/', job)
                self.assertLess(job.index("Build scientific runtime"), job.index(CHECK_NAME))
                if name == "windows-installer.yml":
                    self.assertLess(job.index(CHECK_NAME), job.index("Export pinned assets"))
                    self.assertIn("needs: [linux-runtime, windows-checks]",
                                  job_text(workflow, "windows-installer"))
                else:
                    self.assertRegex(job_text(workflow, "required"),
                                     r"needs: \[[^\n]*\bscientific\b[^\n]*\]")

    def test_frozen_oracle_and_test_harness_are_not_installed_application_sources(self):
        inventory = {
            line.strip() for line in (ROOT / "distribution-files.txt").read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        self.assertFalse(any(path.startswith(("tests/reference_r/", "tests/r_optimization/"))
                             for path in inventory))
        self.assertNotIn("scripts/verify_r_equivalence.py", inventory)

    def test_equivalence_does_not_enable_automatic_release_or_installer_publication(self):
        for name in ("windows-installer.yml", "publish-windows-release.yml"):
            with self.subTest(workflow=name):
                workflow = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
                triggers = re.search(r"(?ms)^on:\n(.*?)(?=^[^ #\n])", workflow)[1]
                self.assertIn("workflow_dispatch:", triggers)
                self.assertNotRegex(triggers, r"(?m)^  (push|pull_request|workflow_run|release):")
        publisher = (ROOT / ".github/workflows/publish-windows-release.yml").read_text(encoding="utf-8")
        self.assertIn("github.ref == 'refs/heads/main'", publisher)
        self.assertIn("default: testing", publisher)


if __name__ == "__main__":
    unittest.main()
