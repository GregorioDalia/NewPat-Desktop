"""Execution boundaries for image-owned scientific workflows."""

import io
import hashlib
import copy
import json
import subprocess
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path, PureWindowsPath
from unittest.mock import MagicMock, patch

from newpat import __version__
from newpat.errors import RuntimeExecutionError, ValidationError
from newpat.experiments.mounts import InputMounts
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.transport import DockerTransport, WslDockerTransport, _windows_path
from newpat.paths import ProjectLayout


IMAGE_ID = "sha256:" + "a" * 64


def write_success_inventory(run, workflow):
    """Produce the validated outputs a successful mock engine must return."""
    path = ("output/individual_outputs/full_output_sample_0001.txt" if workflow == "dnp-call"
            else "output/result.txt")
    (run / path).parent.mkdir(exist_ok=True)
    (run / path).write_bytes(b"fixture")
    item = {"path": path, "sha256": hashlib.sha256(b"fixture").hexdigest()}
    if workflow == "dnp-call":
        item.update(sample="sample_0001", native_name="sample_0001")
    key = {"snp-call": "snp-tables", "dnp-call": "dnp-tables"}.get(workflow, "tables")
    (run / "work/scientific-validation.json").write_text(json.dumps({
        "schema_version": 1, "workflow": workflow, "status": "validated", "artifacts": {key: [item]},
    }), encoding="utf-8")


def engine_metadata():
    return {
        "schema_version": 1, "interface": "native-r-v1",
        "parallel_execution": {
            "interface": "newpat-parallel-v1", "schema_version": 1,
            "default_mode": "auto", "modes": ["auto", "serial"], "max_workers": True,
            "workflows": ["dnp-call", "snp-call", "contamination", "cpi", "cpin"],
        },
        "scientific_validation": {
            "interface": "scientific-validation-v1",
            "input_workflows": ["dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex"],
            "output_workflows": ["dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex"],
            "snp_alleles": "uppercase-working-copy",
        },
        "scientific_settings": {"interface": "scientific-settings-v1",
                                "workflows": ["dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex"]},
        "manifest": {"path": "scientific/SHA256SUMS", "sha256": "b" * 64},
        "workflows": {
            name: {"script": f"scientific/vendor/{name}/main.R", "sha256": "c" * 64}
            for name in ("dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex")
        },
        "workflow_interfaces": {"contamination": "contamination-v2", "snp-call": "snp-call-v3",
                                "dnp-call": "dnp-call-v2", "cpi": "cpi-v5", "cpin": "cpin-v3", "fetal-sex": "fetal-sex-v4"},
        "preparation": {
            "interface": "workflow-preparation-v1",
            "file_sha256": {name: "d" * 64 for name in (
                "engine/main.py", "lib/newpat_scientific/__init__.py",
                "lib/newpat_scientific/errors.py", "lib/newpat_scientific/chromosomes.py", "lib/newpat_scientific/panels.py",
                "lib/newpat_scientific/files.py", "lib/newpat_scientific/contamination.py",
                "lib/newpat_scientific/fetal_sex.py",
                "lib/newpat_scientific/snp.py", "lib/newpat_scientific/dnp.py",
                "lib/newpat_scientific/cpi.py", "lib/newpat_scientific/cpin.py",
                "lib/newpat_scientific/cpi_frequencies.py", "lib/newpat_scientific/cpin_precision.py",
                "lib/newpat_scientific/dnp_frequency_usage.py",
                "lib/newpat_scientific/cpi_staging.py", "lib/newpat_scientific/reference_index.py", "lib/newpat_scientific/overlap.py",
                "lib/newpat_scientific/settings.py", "lib/newpat_scientific/settings.R",
                "lib/newpat_scientific/read_identity.R",
                "lib/newpat_scientific/settings_data.json", "lib/newpat_scientific/outputs.py",
                "lib/newpat_scientific/presentation.py", "lib/newpat_scientific/presentation.R",
                "lib/newpat_scientific/parallel.py", "lib/newpat_scientific/parallel.R",
                "lib/newpat_scientific/plots.R", "lib/newpat_scientific/snp_summary.py",
                "lib/newpat_scientific/snp_parallel.py",
            )},
        },
    }


class BundledRunnerTests(unittest.TestCase):
    def test_module_and_plan_checks_require_only_the_selected_interfaces(self):
        validate = DockerComposeRunner._validate_engine_description
        description = self.plan_metadata()
        description["plan_execution"]["workflows"] = list(description["workflows"])
        plans = {
            "workflow-plan": {"dnp-call", "contamination"},
            "workflow-plan-snp": {"snp-call"},
            "workflow-plan-cpi": {"dnp-call", "contamination", "cpi"},
            "workflow-plan-with-snp": {"dnp-call", "contamination", "cpi", "snp-call"},
            "workflow-plan-all": set(description["workflows"]),
        }
        cases = {name: {name} for name in description["workflows"]}
        cases.update(plans)
        cases[None] = set(description["workflows"])  # doctor and the Mac manifest
        for selected, required in cases.items():
            for missing in description["workflows"]:
                with self.subTest(selected=selected, missing=missing):
                    partial = copy.deepcopy(description)
                    del partial["workflow_interfaces"][missing]
                    if missing in required:
                        with self.assertRaises(RuntimeExecutionError):
                            validate(partial, selected)
                    else:
                        self.assertIs(validate(partial, selected), partial)

    def test_optional_modules_are_checked_per_description_without_state_leaks(self):
        validate = DockerComposeRunner._validate_engine_description
        previous = engine_metadata()
        del previous["preparation"]["file_sha256"]["lib/newpat_scientific/chromosomes.py"]
        current = copy.deepcopy(previous)
        current["scientific_validation"]["snp_panel_formats"] = ["headerless-chr-pos-ref-alt"]
        with self.assertRaises(RuntimeExecutionError):
            validate(current, "contamination")
        current["preparation"]["file_sha256"]["lib/newpat_scientific/chromosomes.py"] = "e" * 64
        current["manual_locus_review"] = "table-step-v1"
        with self.assertRaises(RuntimeExecutionError):
            validate(current, "contamination")
        current["preparation"]["file_sha256"]["lib/newpat_scientific/locus_review.py"] = "a" * 64
        original = copy.deepcopy(current)
        self.assertIs(validate(current, "contamination"), current)
        self.assertEqual(current, original)
        self.assertIs(validate(previous, "contamination"), previous)

    def test_missing_or_partial_scientific_settings_are_rejected(self):
        for mutation in ("missing", "version", "workflow", "registry"):
            description = engine_metadata()
            if mutation == "missing":
                del description["scientific_settings"]
            elif mutation == "version":
                description["scientific_settings"]["interface"] = "scientific-settings-v0"
            elif mutation == "workflow":
                description["scientific_settings"]["workflows"].remove("cpin")
            else:
                del description["preparation"]["file_sha256"]["lib/newpat_scientific/settings_data.json"]
            with self.subTest(mutation=mutation), self.assertRaises(RuntimeExecutionError):
                DockerComposeRunner._validate_engine_description(description)

    def test_legacy_index_reuse_claim_still_requires_its_verified_module(self):
        description = engine_metadata()
        validate = DockerComposeRunner._validate_engine_description
        validate(description)
        description["experimental_index_reuse"] = "session-bai-v1"
        with self.assertRaises(RuntimeExecutionError):
            validate(description)
        hashes = description["preparation"]["file_sha256"]
        hashes["lib/newpat_scientific/index_reuse.py"] = "invalid"
        with self.assertRaises(RuntimeExecutionError):
            validate(description)
        hashes["lib/newpat_scientific/index_reuse.py"] = "f" * 64
        self.assertIs(validate(description), description)

    def test_experimental_caller_capability_requires_its_budget_module(self):
        description = engine_metadata()
        validate = DockerComposeRunner._validate_engine_description
        validate(description)
        description["experimental_caller_overlap"] = "fixed-grant-caller-overlap-v1"
        with self.assertRaises(RuntimeExecutionError):
            validate(description)
        description["preparation"]["file_sha256"]["lib/newpat_scientific/caller_budget.py"] = "f" * 64
        validate(description)

    def test_caller_payload_requires_the_shared_identity_policy(self):
        description = engine_metadata()
        del description["preparation"]["file_sha256"]["lib/newpat_scientific/read_identity.R"]
        for caller in ("snp-call", "dnp-call"):
            with self.subTest(caller=caller), self.assertRaises(RuntimeExecutionError):
                DockerComposeRunner._validate_engine_description(description, caller)

    def test_chromosome_dependent_interfaces_require_hashed_classifier(self):
        description = engine_metadata()
        del description["preparation"]["file_sha256"]["lib/newpat_scientific/chromosomes.py"]
        validate = DockerComposeRunner._validate_engine_description
        for workflow in ("dnp-call", "snp-call", "cpi", "cpin", "fetal-sex"):
            with self.subTest(workflow=workflow), self.assertRaises(RuntimeExecutionError):
                validate(description, workflow)
        self.assertEqual(validate(description, "contamination"), description)

    def test_caller_coordination_capability_requires_its_verified_module(self):
        validate = DockerComposeRunner._validate_engine_description
        for workflow in ("dnp-call", "snp-call", "workflow-plan-all"):
            with self.subTest(workflow=workflow):
                description = self.plan_metadata()
                description["plan_execution"]["workflows"] = list(description["workflows"])
                self.assertEqual(validate(description, workflow), description)
                description["caller_coordination"] = "caller-coordination-v1"
                with self.assertRaises(RuntimeExecutionError):
                    validate(description, workflow)
                description["preparation"]["file_sha256"]["lib/newpat_scientific/coordination.py"] = "a" * 64
                self.assertEqual(validate(description, workflow), description)

    def test_optional_desktop_step_budget_requires_its_hashed_module(self):
        description = engine_metadata()
        validate = DockerComposeRunner._validate_engine_description
        self.assertEqual(validate(description), description)
        description["desktop_scheduling"] = "step-budget-v1"
        with self.assertRaises(RuntimeExecutionError):
            validate(description)
        description["preparation"]["file_sha256"]["lib/newpat_scientific/desktop_scheduling.py"] = "f" * 64
        self.assertEqual(validate(description), description)

    def test_image_missing_original_name_presentation_is_rejected(self):
        for source in ("presentation.py", "presentation.R"):
            with self.subTest(source=source):
                description = engine_metadata()
                del description["preparation"]["file_sha256"]["lib/newpat_scientific/" + source]
                with self.assertRaisesRegex(RuntimeExecutionError, "nomi originali"):
                    DockerComposeRunner._validate_engine_description(description)

    def test_old_or_partial_validation_capability_is_rejected(self):
        for changed in ("missing", "inputs", "outputs", "normalization"):
            with self.subTest(changed=changed):
                description = engine_metadata()
                if changed == "missing":
                    del description["scientific_validation"]
                elif changed in {"inputs", "outputs"}:
                    key = "input_workflows" if changed == "inputs" else "output_workflows"
                    description["scientific_validation"][key].remove("cpi")
                else:
                    description["scientific_validation"]["snp_alleles"] = "unchanged"
                with self.assertRaisesRegex(RuntimeExecutionError, "scientific-validation-v1"):
                    DockerComposeRunner._validate_engine_description(description)

    def setUp(self):
        # platform.platform() may spawn a process on Linux; keep that host probe
        # separate from the Docker subprocesses controlled by these tests.
        self.enterContext(patch("newpat.experiments.tracking.platform.platform", return_value="test-host"))
        self.temp = tempfile.TemporaryDirectory(prefix="newpat bundled ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "client"
        self.project.mkdir()
        # A bundled workflow does not need any scientific file on the client.
        (self.project / "compose.yaml").write_text(
            "services:\n  scientific:\n    image: configured:custom\n", encoding="utf-8",
        )
        self.layout = ProjectLayout(self.project, self.root, self.root / "data",
                                    self.root / "runs", self.project / "compose.yaml")
        self.source = self.root / "source $VALUE, è.TSV"
        self.source.write_text("original input\n", encoding="utf-8")
        self.mounts = InputMounts(self.layout)
        self.mounts.bind_file(self.source, target="/workspace/inputs/sample_001.tsv")
        self.runner = DockerComposeRunner(self.layout, transport=DockerTransport())
        self.enterContext(patch.object(self.runner, "_record_resource_snapshot"))
        self.inspection = self.enterContext(patch(
            "newpat.experiments.runner.inspect_container",
            side_effect=lambda *_: {"availability": "absent", "owned": False},
        ))
        self.stdout = io.StringIO()

    def captured(self, description=None):
        return [
            "linux native-daemon", '{"services":{"scientific":{"image":"configured:custom"}}}',
            json.dumps({"id": IMAGE_ID, "os": "linux", "architecture": "amd64"}),
            "R version fixture\nsamtools fixture",
            json.dumps(engine_metadata() if description is None else description),
        ]

    def process(self, code=0):
        process = MagicMock()
        process.stdout = io.StringIO("scientific output\n")
        process.wait.return_value = code
        process.poll.return_value = code
        return process

    def begin(self, name="bundled", workflow="contamination", parameters=None):
        run = self.layout.new_run_dir(workflow, name)
        @contextmanager
        def simulated_engine():
            with self.runner.record_run(
                run, workflow=workflow, inputs=[self.source], parameters=parameters or {},
                mounts=self.mounts, bundled_workflow=workflow,
            ) as record:
                yield record
                if not self.runner.dry_run:
                    write_success_inventory(run, workflow)
        return run, simulated_engine()

    def test_doctor_verifies_the_image_without_host_scientific_sources_or_run(self):
        self.assertFalse((self.project / "scientific").exists())
        with redirect_stdout(self.stdout), patch(
            "newpat.experiments.runner.shutil.which", return_value="docker",
        ), patch.object(self.runner, "_capture", side_effect=["Compose v2", *self.captured()]) as capture:
            self.runner.doctor(check_runtime=True)
        self.assertIsNone(self.runner._record)
        self.assertIsNone(self.runner._image_id)
        self.assertEqual(list(self.layout.runs_dir.iterdir()), [])
        self.assertIn("DNPcall, SNPcall, Contamination, CPI", self.stdout.getvalue())
        self.assertIn("Sesso fetale", self.stdout.getvalue())
        probes = [call.args[0] for call in capture.call_args_list if call.args[0][:2] == ["docker", "run"]]
        self.assertEqual(len(probes), 2)
        for command in probes:
            self.assertIn(IMAGE_ID, command)
            self.assertIn("--pull=never", command)
            self.assertIn("--read-only", command)
            self.assertEqual(command[command.index("--network") + 1], "none")
            self.assertNotIn("--mount", command)
            self.assertNotIn("--volume", command)
            self.assertNotIn("-v", command)
        self.assertEqual(probes[-1][-4:], ["python3", "/opt/newpat/engine/main.py", "describe", "--json"])

    def plan_metadata(self):
        description = engine_metadata()
        description["plan_execution"] = {
            "interface": "workflow-plan-execution-v2", "schema_version": 1,
            "workflows": ["dnp-call", "contamination"], "scheduling": "dependency-order-with-bounded-independent-snp", "resume": False,
        }
        for name in ("plan", "executor"):
            description["preparation"]["file_sha256"][f"lib/newpat_scientific/{name}.py"] = "e" * 64
        return description

    def test_dnp_phase_caps_require_engine_support_only_for_plans_with_dnp_steps(self):
        from newpat.experiments.options import ExecutionOptions

        description = self.plan_metadata()
        description["plan_execution"]["workflows"] = list(description["workflows"])
        steps = [{"workflow": "dnp-call"}]
        self.runner._image_id = IMAGE_ID
        self.runner._bundled_workflow = "workflow-plan-all"
        self.runner.options = ExecutionOptions(dnp_r_workers=2)
        self.runner._record = MagicMock(data={"parameters": {"plan": {"steps": steps}}, "runtime": {}})
        with patch.object(self.runner, "_capture", side_effect=lambda *a, **kw: json.dumps(description)):
            with self.assertRaisesRegex(RuntimeExecutionError, "limiti separati"):
                self.runner._describe_bundled_engine()
            steps[0]["workflow"] = "snp-call"
            self.assertEqual(self.runner._describe_bundled_engine(), description)
            steps[0]["workflow"] = "dnp-call"
            description["parallel_execution"]["dnp_phase_worker_limits"] = True
            self.assertEqual(self.runner._describe_bundled_engine(), description)

    def test_plan_negotiates_its_own_contract_before_analysis(self):
        description = self.plan_metadata()
        run, context = self.begin("plan", "workflow-plan")
        with redirect_stdout(self.stdout), patch.object(
            self.runner, "_capture", side_effect=self.captured(description),
        ), patch("newpat.experiments.runner.subprocess.Popen", return_value=self.process()) as popen:
            with context:
                self.runner.run(["python3", "/opt/newpat/engine/main.py", "execute-plan"])
        self.assertEqual(popen.call_count, 1)
        record = json.loads((run / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(record["runtime"]["engine"]["plan_execution"], description["plan_execution"])
        self.assertEqual(record["status"], "succeeded")

    def test_desktop_passes_caller_trial_only_to_compatible_mixed_plans_on_request(self):
        flag = "NEWPAT_EXPERIMENTAL_CALLER_OVERLAP"
        for enabled, supported, mixed, expected in (
            ("1", True, True, True), ("0", True, True, False),
            ("1", False, True, False), ("1", True, False, False),
        ):
            with self.subTest(enabled=enabled, supported=supported, mixed=mixed), patch.dict(
                    "os.environ", {flag: enabled, "NEWPAT_CALLER_BENCHMARK": "1"}):
                description = self.plan_metadata()
                description["plan_execution"]["workflows"] = list(description["workflows"])
                if supported:
                    description["experimental_caller_overlap"] = "fixed-grant-caller-overlap-v1"
                    description["preparation"]["file_sha256"]["lib/newpat_scientific/caller_budget.py"] = "f" * 64
                steps = [{"workflow": "dnp-call"}]
                if mixed:
                    steps.append({"workflow": "snp-call"})
                run, context = self.begin(f"trial-{enabled}-{supported}-{mixed}", "workflow-plan-all",
                                          {"plan": {"steps": steps}})
                with redirect_stdout(self.stdout), patch.object(self.runner, "_capture", side_effect=self.captured(description)), context:
                    environment = json.loads((run / "work/engine-compose.json").read_text())["services"]["scientific"]["environment"]
                self.assertEqual(environment.get(flag), "1" if expected else None)
                self.assertEqual(environment.get("NEWPAT_CALLER_BENCHMARK"), "1" if mixed and supported else None)
                self.assertEqual("pianificazione ordinaria" in (run / "execution.log").read_text(),
                                 enabled == "1" and mixed and not supported)

    def test_cpi_plan_requires_composition_support_beyond_native_cpi(self):
        # The preceding image can run CPI alone, but cannot execute it as a
        # plan step. Reject it before starting even the upstream DNP analysis.
        legacy = self.plan_metadata()
        self.assertEqual(legacy["workflow_interfaces"]["cpi"], "cpi-v5")
        variants = [legacy]
        for key in ("workflow_interfaces", "preparation"):
            description = self.plan_metadata()
            description["plan_execution"]["workflows"].append("cpi")
            if key == "workflow_interfaces":
                description[key]["cpi"] = "cpi-v4"
            else:
                del description[key]["file_sha256"]["lib/newpat_scientific/cpi.py"]
            variants.append(description)
        for module in ("cpi_staging.py", "reference_index.py"):
            description = self.plan_metadata()
            description["plan_execution"]["workflows"].append("cpi")
            del description["preparation"]["file_sha256"]["lib/newpat_scientific/" + module]
            variants.append(description)
        for index, description in enumerate(variants):
            with self.subTest(index=index):
                run, context = self.begin(f"cpi-plan-invalid-{index}", "workflow-plan-cpi")
                with redirect_stdout(self.stdout), patch.object(
                    self.runner, "_capture", side_effect=self.captured(description),
                ), patch("newpat.experiments.runner.subprocess.Popen") as popen:
                    with self.assertRaisesRegex(RuntimeExecutionError, "workflow-plan-execution-v2"):
                        with context:
                            self.fail("An image without the complete CPI plan contract must not execute.")
                popen.assert_not_called()
                self.assertEqual(json.loads((run / "run.json").read_text(encoding="utf-8"))["status"], "failed")

    def test_cpi_plan_records_verified_contract_and_uses_one_container(self):
        description = self.plan_metadata()
        description["plan_execution"]["workflows"].append("cpi")
        run, context = self.begin("cpi-plan", "workflow-plan-cpi")
        with redirect_stdout(self.stdout), patch.object(
            self.runner, "_capture", side_effect=self.captured(description),
        ), patch("newpat.experiments.runner.subprocess.Popen", return_value=self.process()) as popen:
            with context:
                self.runner.run(["python3", "/opt/newpat/engine/main.py", "execute-plan"])
        self.assertEqual(popen.call_count, 1)
        record = json.loads((run / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "succeeded")
        self.assertEqual(record["bundled_workflow"], "workflow-plan-cpi")
        self.assertEqual(record["runtime"]["engine"]["plan_execution"], description["plan_execution"])

    def test_cpi_plan_uses_graceful_cancellation_before_forced_cleanup(self):
        self.runner._bundled_workflow = "workflow-plan-cpi"
        result = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with patch("newpat.experiments.runner.subprocess.run", return_value=result) as execute:
            self.runner._stop_container("newpat-run-cpi")
        self.assertEqual(execute.call_args_list[0].args[0],
                         ["docker", "stop", "--time", "10", "newpat-run-cpi"])

    def test_snp_plan_rejects_image_with_only_standalone_snp_support(self):
        for marker in ("workflow-plan-snp", "workflow-plan-with-snp"):
            with self.subTest(marker=marker):
                description = self.plan_metadata()
                description["plan_execution"]["workflows"].append("cpi")
                run, context = self.begin(marker + "-old", marker)
                with redirect_stdout(self.stdout), patch.object(
                    self.runner, "_capture", side_effect=self.captured(description),
                ), patch("newpat.experiments.runner.subprocess.Popen") as popen:
                    with self.assertRaisesRegex(RuntimeExecutionError, "workflow-plan-execution-v2"):
                        with context:
                            self.fail("The preceding runtime cannot execute SNP plan steps.")
                popen.assert_not_called()
                self.assertEqual(json.loads((run / "run.json").read_text(encoding="utf-8"))["status"], "failed")

    def test_snp_plans_record_verified_contract_and_one_container(self):
        for marker in ("workflow-plan-snp", "workflow-plan-with-snp"):
            with self.subTest(marker=marker):
                description = self.plan_metadata()
                description["plan_execution"]["workflows"] = (
                    ["snp-call"] if marker == "workflow-plan-snp" else
                    ["dnp-call", "contamination", "cpi", "snp-call"]
                )
                run, context = self.begin(marker, marker)
                with redirect_stdout(self.stdout), patch.object(
                    self.runner, "_capture", side_effect=self.captured(description),
                ), patch("newpat.experiments.runner.subprocess.Popen", return_value=self.process()) as popen:
                    with context:
                        self.runner.run(["python3", "/opt/newpat/engine/main.py", "execute-plan"])
                self.assertEqual(popen.call_count, 1)
                record = json.loads((run / "run.json").read_text(encoding="utf-8"))
                self.assertEqual(record["status"], "succeeded")
                self.assertEqual(record["bundled_workflow"], marker)
                self.assertEqual(record["runtime"]["engine"]["plan_execution"], description["plan_execution"])

    def test_snp_plan_checks_adapter_interface_and_preparation_identity(self):
        for invalid in ("snp-interface", "snp-source", "executor-source"):
            with self.subTest(invalid=invalid):
                description = self.plan_metadata()
                description["plan_execution"]["workflows"].append("snp-call")
                if invalid == "snp-interface":
                    description["workflow_interfaces"]["snp-call"] = "snp-call-v1"
                else:
                    module = "snp" if invalid == "snp-source" else "executor"
                    del description["preparation"]["file_sha256"][f"lib/newpat_scientific/{module}.py"]
                with self.assertRaises(RuntimeExecutionError):
                    self.runner._validate_engine_description(description, "workflow-plan-snp")

    def test_snp_plans_allow_graceful_cancellation_during_preparation(self):
        for marker in ("workflow-plan-snp", "workflow-plan-with-snp"):
            with self.subTest(marker=marker):
                self.runner._bundled_workflow = marker
                result = subprocess.CompletedProcess([], 0, stdout="", stderr="")
                with patch("newpat.experiments.runner.subprocess.run", return_value=result) as execute:
                    self.runner._stop_container("newpat-run-snp")
                self.assertEqual(execute.call_args_list[0].args[0],
                                 ["docker", "stop", "--time", "10", "newpat-run-snp"])

    def test_plan_rejects_legacy_or_partial_runtime_before_analysis(self):
        variants = [engine_metadata()]
        for key, value in (
            ("interface", "workflow-plan-execution-v999"), ("schema_version", True),
            ("workflows", ["dnp-call"]), ("scheduling", "parallel"), ("resume", True),
        ):
            item = self.plan_metadata()
            item["plan_execution"][key] = value
            variants.append(item)
        for name in ("plan", "executor"):
            item = self.plan_metadata()
            del item["preparation"]["file_sha256"][f"lib/newpat_scientific/{name}.py"]
            variants.append(item)
        for workflow in ("dnp-call", "contamination"):
            item = self.plan_metadata()
            del item["workflow_interfaces"][workflow]
            variants.append(item)
        for index, item in enumerate(variants):
            with self.subTest(index=index):
                original = copy.deepcopy(item)
                run, context = self.begin(f"plan-invalid-{index}", "workflow-plan")
                with redirect_stdout(self.stdout), patch.object(
                    self.runner, "_capture", side_effect=self.captured(item),
                ), patch("newpat.experiments.runner.subprocess.Popen") as popen:
                    with self.assertRaisesRegex(RuntimeExecutionError, "workflow-plan-execution-v2"):
                        with context:
                            self.fail("The incompatible plan engine must not start.")
                popen.assert_not_called()
                self.assertEqual(item, original)
                self.assertEqual(json.loads((run / "run.json").read_text(encoding="utf-8"))["status"], "failed")

    def test_plan_cancellation_allows_state_flush_before_removal(self):
        self.runner._bundled_workflow = "workflow-plan"
        result = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with patch("newpat.experiments.runner.subprocess.run", return_value=result) as execute:
            cleanup = self.runner._stop_container("newpat-run-plan")
        self.assertEqual(execute.call_args_list[0].args[0],
                         ["docker", "stop", "--time", "10", "newpat-run-plan"])
        self.assertEqual(execute.call_args_list[1].args[0],
                         ["docker", "rm", "--force", "--volumes", "newpat-run-plan"])
        self.assertEqual(cleanup["graceful_stop"]["returncode"], 0)

    def test_plan_stop_timeout_still_removes_container(self):
        self.runner._bundled_workflow = "workflow-plan"
        with patch("newpat.experiments.runner.subprocess.run", side_effect=[
            subprocess.TimeoutExpired("docker stop", 20),
            subprocess.CompletedProcess([], 0, stdout="", stderr=""),
        ]) as execute:
            cleanup = self.runner._stop_container("newpat-run-plan")
        self.assertEqual(execute.call_count, 2)
        self.assertEqual(cleanup["status"], "removed")
        self.assertIsNone(cleanup["graceful_stop"]["returncode"])

    def test_plan_auto_removal_after_stop_is_not_reported_as_failed_stop(self):
        self.runner._bundled_workflow = "workflow-plan"
        with redirect_stdout(self.stdout), patch("newpat.experiments.runner.subprocess.run", side_effect=[
            subprocess.CompletedProcess([], 0, stdout="newpat-run-plan", stderr=""),
            subprocess.CompletedProcess([], 1, stdout="", stderr="No such container: newpat-run-plan"),
        ]):
            cleanup = self.runner._stop_container("newpat-run-plan")
        self.assertEqual(cleanup["status"], "stopped")
        self.assertNotIn("non confermato", self.stdout.getvalue())

    def test_doctor_rejects_each_missing_or_wrong_workflow_contract(self):
        previous = {"dnp-call": "dnp-call-v1", "snp-call": "snp-call-v2", "contamination": "contamination-v1",
                    "cpi": "cpi-v4", "cpin": "cpin-v2", "fetal-sex": "fetal-sex-v3"}
        for workflow, previous_version in previous.items():
            for value in (None, previous_version):
                description = engine_metadata()
                if value is None:
                    del description["workflow_interfaces"][workflow]
                else:
                    description["workflow_interfaces"][workflow] = value
                with self.subTest(workflow=workflow, value=value), redirect_stdout(self.stdout), patch(
                    "newpat.experiments.runner.shutil.which", return_value="docker",
                ), patch.object(self.runner, "_capture", side_effect=["Compose v2", *self.captured(description)]):
                    with self.assertRaisesRegex(RuntimeExecutionError, "moduli scientifici"):
                        self.runner.doctor(check_runtime=True)
                self.assertIsNone(self.runner._image_id)

    def test_doctor_rejects_incomplete_scientific_identity(self):
        description = engine_metadata()
        del description["preparation"]["file_sha256"]["lib/newpat_scientific/cpi.py"]
        with redirect_stdout(self.stdout), patch(
            "newpat.experiments.runner.shutil.which", return_value="docker",
        ), patch.object(self.runner, "_capture", side_effect=["Compose v2", *self.captured(description)]):
            with self.assertRaisesRegex(RuntimeExecutionError, "metadati scientifici completi"):
                self.runner.doctor(check_runtime=True)
        self.assertIsNone(self.runner._image_id)

    def test_dry_run_doctor_rejects_diagnostics_without_starting_processes(self):
        self.runner.dry_run = True
        with patch("newpat.experiments.runner.subprocess.run") as execute:
            with self.assertRaisesRegex(ValidationError, "rimuovere --dry-run"):
                self.runner.doctor(check_runtime=True)
        execute.assert_not_called()
        self.assertFalse(self.layout.runs_dir.exists())

    def test_isolated_service_has_only_selected_files_and_this_run(self):
        original = self.source.read_bytes()
        run, context = self.begin()
        with redirect_stdout(self.stdout), patch.object(
            self.runner, "_capture", side_effect=self.captured(),
        ) as capture, patch(
            "newpat.experiments.runner.subprocess.Popen", return_value=self.process(),
        ) as popen:
            with context:
                self.runner.run(["python3", "/opt/newpat/engine/main.py", "execute",
                                 "contamination", "--request", "/workspace/request.json"])
        document = json.loads((run / "work/engine-compose.json").read_text(encoding="utf-8"))
        service = document["services"]["scientific"]
        self.assertEqual(service["image"], IMAGE_ID)
        self.assertTrue(service["read_only"])
        self.assertEqual(service["network_mode"], "none")
        self.assertIn("/tmp:rw,nosuid,nodev,size=128m", service["tmpfs"])
        self.assertEqual(service["environment"]["TMPDIR"], "/tmp")
        volumes = service["volumes"]
        self.assertEqual(len(volumes), 3)
        self.assertEqual(service["environment"]["NEWPAT_SCRATCH_ROOT"], "/scratch")
        scratch = [v for v in volumes if v["type"] == "volume"]
        self.assertEqual(scratch, [{"type": "volume", "target": "/scratch", "read_only": False}])
        volumes = [v for v in volumes if v["type"] == "bind"]
        self.assertEqual({v["target"] for v in volumes}, {
            "/workspace/inputs/sample_001.tsv", str(self.layout.container_path(run)),
        })
        self.assertEqual([v["read_only"] for v in volumes], [True, False])
        self.assertTrue(all(v["bind"]["create_host_path"] is False for v in volumes))
        self.assertNotIn(str(self.project), {v["source"] for v in volumes})
        argv = popen.call_args.args[0]
        self.assertEqual([argv[i + 1] for i, arg in enumerate(argv) if arg == "-f"],
                         [str(run / "work/engine-compose.json")])
        self.assertIn("NEWPAT_RUNTIME_IMAGE", popen.call_args.kwargs["env"])
        self.assertEqual(popen.call_args.kwargs["env"]["NEWPAT_RUNTIME_IMAGE"], IMAGE_ID)
        self.assertEqual(capture.call_args_list[1].args[0][:4],
                         ["docker", "compose", "-f", str(self.layout.compose_file)])
        self.assertIn("configured:custom", capture.call_args_list[2].args[0])
        for check in capture.call_args_list[-2:]:
            probe = check.args[0]
            self.assertIn(IMAGE_ID, probe)
            self.assertIn("--read-only", probe)
            self.assertEqual(probe[probe.index("--network") + 1], "none")
            self.assertNotIn("--mount", probe)
        record = json.loads((run / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "succeeded")
        self.assertEqual(record["runtime"]["engine"], engine_metadata())
        self.assertEqual(record["source"]["role"], "client")
        self.assertEqual(record["engine_verification"], "verified")
        self.assertEqual(self.source.read_bytes(), original)
        self.assertIsNone(self.runner._engine_compose_file)
        self.assertIsNone(self.runner._bundled_workflow)
        self.assertIsNone(self.runner._image_id)

    def test_missing_or_invalid_contract_fails_before_analysis_and_is_recorded(self):
        variants = []
        for key in ("workflow_interfaces", "preparation", "manifest", "workflows"):
            value = engine_metadata()
            del value[key]
            variants.append(value)
        value = engine_metadata()
        value["workflow_interfaces"]["contamination"] = "contamination-v999"
        variants.append(value)
        value = engine_metadata()
        value["preparation"]["file_sha256"]["engine/main.py"] = "invalid"
        variants.append(value)
        value = engine_metadata()
        value["preparation"]["file_sha256"]["lib/newpat_scientific/../escape.py"] = "e" * 64
        variants.append(value)
        value = engine_metadata()
        del value["workflows"]["cpi"]
        variants.append(value)
        variants.extend([None, [], "not an object"])
        for index, description in enumerate(variants):
            with self.subTest(index=index):
                answers = self.captured()
                answers[-1] = json.dumps(description)
                run, context = self.begin(f"invalid-{index}")
                with redirect_stdout(self.stdout), patch.object(
                    self.runner, "_capture", side_effect=answers,
                ), patch("newpat.experiments.runner.subprocess.Popen") as popen:
                    with self.assertRaisesRegex(RuntimeExecutionError, "contratto Contamination"):
                        with context:
                            self.fail("An incompatible image must not enter the workflow.")
                popen.assert_not_called()
                record = json.loads((run / "run.json").read_text(encoding="utf-8"))
                self.assertEqual(record["status"], "failed")
                self.assertEqual(record["commands"], [])
                self.assertIsNone(self.runner._bundled_workflow)

    def test_callers_run_with_pinned_engine_without_client_scientific_sources(self):
        for workflow in ("snp-call", "dnp-call", "cpi", "cpin"):
            with self.subTest(workflow=workflow):
                params = {}
                if workflow == "dnp-call":
                    params["sample_mapping"] = [{"sample_id": "sample_0001", "container_path": "/inputs/sample_0001.bam"}]
                run, context = self.begin(f"{workflow}-bundled", workflow=workflow, parameters=params)
                with redirect_stdout(self.stdout), patch.object(
                    self.runner, "_capture", side_effect=self.captured(),
                ), patch("newpat.experiments.runner.subprocess.Popen", return_value=self.process()) as popen:
                    with context:
                        self.runner.run(["python3", "/opt/newpat/engine/main.py", "execute",
                                         workflow, "--request", "/workspace/request.json"])
                self.assertFalse((self.project / "scientific").exists())
                record = json.loads((run / "run.json").read_text(encoding="utf-8"))
                self.assertEqual(record["status"], "succeeded")
                self.assertEqual(record["bundled_workflow"], workflow)
                self.assertEqual(record["runtime"]["image_id"], IMAGE_ID)
                self.assertEqual(record["runtime"]["docker_daemon_id"], "native-daemon")
                self.assertEqual(record["runtime"]["docker_target_sha256"], record["transport"]["docker_target_sha256"])
                self.assertEqual(record["runtime"]["engine"]["workflow_interfaces"][workflow],
                                 engine_metadata()["workflow_interfaces"][workflow])
                self.assertEqual(record["source"]["role"], "client")
                service = json.loads((run / "work/engine-compose.json").read_text(encoding="utf-8"))[
                    "services"]["scientific"]
                self.assertEqual(service["image"], IMAGE_ID)
                self.assertEqual(service["network_mode"], "none")
                self.assertTrue(service["read_only"])
                self.assertEqual({volume["target"] for volume in service["volumes"]}, {
                    "/workspace/inputs/sample_001.tsv", str(self.layout.container_path(run)), "/scratch",
                })
                self.assertEqual([volume["read_only"] for volume in service["volumes"]], [True, False, False])
                popen.assert_called_once()
                command = popen.call_args.args[0]
                self.assertEqual([command[i + 1] for i, arg in enumerate(command) if arg == "-f"],
                                 [str(run / "work/engine-compose.json")])

    def test_callers_require_their_own_contract_and_preparation_source(self):
        for workflow, module, label in (("snp-call", "snp", "SNPcall"),
                                        ("dnp-call", "dnp", "DNPcall"), ("cpi", "cpi", "CPI"), ("cpin", "cpin", "CPI postnatale")):
            missing_interface = engine_metadata()
            del missing_interface["workflow_interfaces"][workflow]
            wrong_interface = engine_metadata()
            wrong_interface["workflow_interfaces"][workflow] = "contamination-v2"
            missing_source = engine_metadata()
            del missing_source["preparation"]["file_sha256"][f"lib/newpat_scientific/{module}.py"]
            for index, description in enumerate((missing_interface, wrong_interface, missing_source)):
                with self.subTest(workflow=workflow, index=index):
                    run, context = self.begin(f"{workflow}-incompatible-{index}", workflow=workflow)
                    with redirect_stdout(self.stdout), patch.object(
                        self.runner, "_capture", side_effect=self.captured(description),
                    ), patch("newpat.experiments.runner.subprocess.Popen") as popen:
                        with self.assertRaisesRegex(RuntimeExecutionError,
                                                    f"contratto {label}.*{engine_metadata()['workflow_interfaces'][workflow]}"):
                            with context:
                                self.fail(f"An incompatible image must not execute {label}.")
                    popen.assert_not_called()
                    record = json.loads((run / "run.json").read_text(encoding="utf-8"))
                    self.assertEqual(record["status"], "failed")
                    self.assertEqual(record["commands"], [])
                    self.assertFalse((run / "work/engine-compose.json").exists())

    def test_failed_engine_probe_is_actionable_and_tracked(self):
        answers = self.captured()
        answers[-1] = RuntimeExecutionError("python3: missing bundled entry point")
        run, context = self.begin("old-image")
        with redirect_stdout(self.stdout), patch.object(self.runner, "_capture", side_effect=answers):
            with self.assertRaisesRegex(RuntimeExecutionError, "motore scientifico incorporato"):
                with context:
                    self.fail("Old image must not reach the workflow.")
        record = json.loads((run / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["runtime"]["image_id"], IMAGE_ID)

    def test_incomplete_runtime_replies_fail_before_work_and_retain_the_error_code(self):
        examples = [
            (1, '{"services":{}}'), (1, "null"), (1, "invalid"),
            (1, '{"services":{"scientific":{"image":[]}}}'),
            (1, '{"services":{"scientific":{"image":" "}}}'),
            (2, "[]"), (2, "{}"), (2, "truncated"),
            (2, json.dumps({"id": IMAGE_ID, "os": "linux", "architecture": None})),
            (4, "[" * 2000 + "]" * 2000), (4, "{"), (4, "{}"),
        ]
        examples.extend((4, RuntimeExecutionError("probe failed", code=code))
                        for code in ("runtime_timeout", "runtime_unavailable", "runtime_check_failed"))
        outcomes = []
        self.runner._run_finished_callback = outcomes.append
        for index, (position, reply) in enumerate(examples):
            with self.subTest(case=index):
                answers = self.captured()
                answers[position] = reply
                run, context = self.begin(f"probe-{index}")
                with redirect_stdout(self.stdout), patch.object(
                    self.runner, "_capture", side_effect=answers,
                ) as capture, self.assertRaises(RuntimeExecutionError) as failure, context:
                    self.fail("An incomplete runtime reply must not start a calculation")
                self.assertEqual(capture.call_count, position + 1)
                expected = getattr(reply, "code", "runtime_check_failed")
                self.assertEqual(failure.exception.code, expected)
                record = json.loads((run / "run.json").read_bytes())
                self.assertEqual(record["status"], "failed")
                self.assertEqual(record["error"]["code"], expected)
                self.assertEqual(outcomes[-1].error, record["error"])
                self.assertEqual(outcomes[-1].run_dir, run)
                self.assertFalse(record["commands"])
                self.assertFalse((run / "work/engine-compose.json").exists())
                self.assertIsNone(self.runner._image_id)

    def test_failed_workflow_exit_code_is_propagated(self):
        self.inspection.side_effect = lambda *_: {"availability": "available", "owned": True,
                                                 "container_id": "a" * 64}
        run, context = self.begin("failure")
        with redirect_stdout(self.stdout), patch.object(
            self.runner, "_capture", side_effect=self.captured(),
        ), patch("newpat.experiments.runner.subprocess.Popen", return_value=self.process(7)), patch.object(
            self.runner, "_stop_container", return_value={"status": "absent"},
        ) as stop:
            with self.assertRaisesRegex(RuntimeExecutionError, "codice 7"):
                with context:
                    self.runner.run(["python3", "/opt/newpat/engine/main.py", "execute"])
        record = json.loads((run / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["commands"][0]["returncode"], 7)
        stop.assert_called_once_with("a" * 64)

    def test_interrupt_keeps_existing_named_container_cleanup(self):
        self.inspection.side_effect = lambda *_: {"availability": "available", "owned": True,
                                                 "container_id": "a" * 64}
        process = MagicMock()
        process.stdout.__iter__.side_effect = KeyboardInterrupt()
        process.poll.return_value = 130
        run, context = self.begin("cancelled")
        with redirect_stdout(self.stdout), patch.object(
            self.runner, "_capture", side_effect=self.captured(),
        ), patch("newpat.experiments.runner.subprocess.Popen", return_value=process), patch.object(
            self.runner, "_stop_container", return_value={"status": "removed"},
        ) as stop:
            with self.assertRaises(KeyboardInterrupt):
                with context:
                    self.runner.run(["python3", "/opt/newpat/engine/main.py", "execute"])
        stop.assert_called_once()
        record = json.loads((run / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "interrupted")
        self.assertEqual(record["commands"][0]["container_cleanup"]["status"], "removed")

    def test_wsl_dry_run_translates_and_escapes_mounts_without_launching_processes(self):
        self.runner.dry_run = True
        self.runner._transport = WslDockerTransport("NewPat-Test", dry_run=True)

        def windows_path(path):
            value = Path(path)
            if value.is_relative_to(self.root):
                return PureWindowsPath(r"D:\NewPat test $ENV, è").joinpath(*value.relative_to(self.root).parts)
            return _windows_path(path)

        run, context = self.begin("planned")
        with redirect_stdout(self.stdout), patch(
            "newpat.experiments.transport._windows_path", side_effect=windows_path,
        ), patch("newpat.experiments.transport._drive_type", return_value=3), patch(
            "newpat.experiments.runner.subprocess.run",
        ) as execute, patch("newpat.experiments.runner.subprocess.Popen") as popen:
            with context:
                self.runner.run(["python3", "/opt/newpat/engine/main.py", "execute"])
        execute.assert_not_called()
        popen.assert_not_called()
        document = json.loads((run / "work/engine-compose.json").read_text(encoding="utf-8"))
        service = document["services"]["scientific"]
        self.assertEqual(service["image"], "${NEWPAT_RUNTIME_IMAGE:-newpat-scientific-runtime:"
                         + __version__ + "}")
        for volume in service["volumes"]:
            if volume["type"] == "volume":
                self.assertNotIn("source", volume)
                continue
            self.assertTrue(volume["source"].startswith("/mnt/d/NewPat test $$ENV, è/"))
        self.assertIn("$$VALUE", service["volumes"][0]["source"])
        record = json.loads((run / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "planned")
        self.assertEqual(record["engine_verification"], "not_run_dry_run")
        self.assertNotIn("engine", record["runtime"])
        argv = record["commands"][0]["argv"]
        self.assertEqual(argv[0], "wsl.exe")
        self.assertEqual([argv[i + 1] for i, arg in enumerate(argv) if arg == "-f"],
                         ["/mnt/d/NewPat test $ENV, è/runs/planned/work/engine-compose.json"])


if __name__ == "__main__":
    unittest.main()
