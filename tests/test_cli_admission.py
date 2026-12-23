"""CLI and self-test processes share capacity across separate workspaces."""

from contextlib import ExitStack, contextmanager
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from newpat.cli import DockerComposeRunner
from newpat.experiments.tracking import read_run_status
from newpat.experiments.transport import DockerTransport, WslDockerTransport
from newpat.paths import ProjectLayout
from newpat.validation.self_test import self_test_runner


CPU = 8
MEMORY_MIB = 15858
TIMEOUT = 30


def _simulated_engine():
    """The two independent steps must leave the same verifiable outcome as a real run."""
    sample = {"id": "sample_a", "kind": "bam", "path": "/inputs/sample.bam"}
    plan = {"schema_version": 1, "samples": [sample], "steps": [
        {"id": "dnp", "workflow": "dnp-call", "parameters": {"parallel": False},
         "inputs": {"samples": [sample["id"]], "reference": "/inputs/ref.fa", "panel": "/inputs/dnp.tsv"}},
        {"id": "snp_0001", "workflow": "snp-call", "parameters": {"mode": "bam"},
         "inputs": {"sample": sample["id"], "reference": "/inputs/ref.fa", "panel": "/inputs/snp.tsv"}},
    ]}
    expected = [{"id": "dnp", "workflow": "dnp-call"},
                {"id": "snp_0001", "workflow": "snp-call", "sample": sample["id"], "mode": "bam"}]
    parameters = {"plan": plan, "expected_steps": expected, "sample_mapping": [
        {"sample_id": sample["id"], "original_path": "sample.bam", "container_path": sample["path"]},
    ]}
    state = {"schema_version": 1, "interface": "workflow-plan-execution-v2", "status": "succeeded", "exit_code": 0, "steps": [
        {**expected[0], "status": "succeeded"},
        {**expected[1], "status": "succeeded", "artifacts": {"snp-tables": [{"sample": sample["id"]}]},
         "sample_mapping": {"sample": sample["id"], "mode": "bam", "path": sample["path"]}},
    ]}
    return parameters, state


def _run_client(root, name, backend, prepared, admitted, release, repeat):
    os.environ.update(HOME=str(root), USERPROFILE=str(root), NEWPAT_BACKEND=backend)
    workspace = root / name
    layout = ProjectLayout(root / "project", workspace, workspace / "data",
                           workspace / "runs", root / "project" / "compose.yaml")
    parameters, state = _simulated_engine()
    snapshot = {"runtime": {"effective": {"cpus": CPU, "memory_mib": MEMORY_MIB}}}

    @contextmanager
    def enter_run(run_name):
        directory = layout.new_run_dir("analysis", run_name)
        with runner.record_run(directory, workflow="analysis", bundled_workflow="workflow-plan-all",
                               inputs=[], parameters=parameters):
            yield
            output = directory / "output" / "workflow"
            output.mkdir()
            for step in state["steps"]:
                alias = Path(parameters["sample_mapping"][0]["container_path"]).stem
                name = (f"individual_outputs/full_output_{alias}.txt"
                        if step["workflow"] == "dnp-call" else "table.tsv")
                relative = f"steps/{step['id']}/output/{name}"
                table = output / relative
                table.parent.mkdir(parents=True)
                table.write_bytes(b"synthetic\n")
                entry = {"sample": "sample_a", "path": relative, "sha256": hashlib.sha256(table.read_bytes()).hexdigest()}
                if step["workflow"] == "dnp-call":
                    entry["native_name"] = alias
                step.update(exit_code=0, artifacts={step["workflow"][:3] + "-tables": [entry]})
            (output / "workflow-state.json").write_text(json.dumps(state), encoding="utf-8")
        if read_run_status(directory) != "succeeded":
            raise AssertionError("The simulated engine outcome was not verified")

    def prepare():
        runner._image_id = "sha256:" + "a" * 64
        # Both initial runs have reached normal preparation before either requests its budget.
        if runner._record.run_dir.name == "overlap":
            prepared.wait(timeout=TIMEOUT)

    with ExitStack() as stack:
        if backend == "wsl":
            # Use real backend selection and distinct distributions without invoking wslpath.
            os.environ["NEWPAT_WSL_DISTRO"] = f"NewPat-{name}"
            stack.enter_context(patch.object(WslDockerTransport, "host_path", new=DockerTransport.host_path))
        else:
            # Both clients need the same simulated transport. Windows rejects native Docker.
            stack.enter_context(patch.object(DockerTransport, "from_environment", return_value=DockerTransport()))
        if name == "self-test":
            os.environ["NEWPAT_SELF_TEST_OPTIONS"] = json.dumps({"max_workers": 1})
            runner = self_test_runner(layout)
        else:
            runner = DockerComposeRunner(layout)
        stack.enter_context(patch.object(runner, "_prepare_runtime", side_effect=prepare))
        stack.enter_context(patch("newpat.resources.ResourceManager.snapshot", return_value=snapshot))
        stack.enter_context(patch("newpat.experiments.runner.DockerComposeRunner._describe_bundled_engine",
                                  return_value={"desktop_scheduling": "step-budget-v1"}))
        with enter_run("overlap"):
            admitted.set()
            if not release.wait(TIMEOUT):
                raise TimeoutError("Test did not release this experiment")
        if repeat is not None:
            if not repeat.wait(TIMEOUT):
                raise TimeoutError("Test did not release the repeated experiment")
            # A wizard may reuse the CLI runner for the next experiment.
            with enter_run("alone"):
                pass


class CliAdmissionTests(unittest.TestCase):
    def run_state(self, directory):
        record = json.loads((directory / "run.json").read_text(encoding="utf-8"))
        compose = json.loads((directory / record["engine_compose"]).read_text(encoding="utf-8"))
        service = compose["services"]["scientific"]
        environment = service["environment"]
        budget = json.loads(environment["NEWPAT_FIXED_RESOURCE_BUDGET"])
        self.assertEqual(budget, record["resource_budget"])
        return record, service, budget

    def test_concurrent_cli_budgets_bound_the_containers_and_release_for_reuse(self):
        self.check_concurrent("second")

    def test_self_test_shares_a_queue_with_cli_across_processes(self):
        self.check_concurrent("self-test")

    def test_self_test_shares_capacity_with_cli_in_another_wsl_distribution(self):
        self.check_concurrent("self-test", backend="wsl")

    def check_concurrent(self, peer, *, backend="native"):
        ctx = multiprocessing.get_context("spawn")
        prepared = ctx.Barrier(2)
        release, repeat = ctx.Event(), ctx.Event()
        admitted = [ctx.Event(), ctx.Event()]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            clients = [
                ctx.Process(target=_run_client, args=(root, name, backend, prepared, ready, release, again))
                for name, ready, again in zip(("first", peer), admitted, (repeat, None))
            ]
            try:
                for process in clients:
                    process.start()
                for ready in admitted:
                    self.assertTrue(ready.wait(TIMEOUT), "Both CLI processes must enter before either finishes")
                for name in ("first", peer):
                    record, service, budget = self.run_state(root / name / "runs" / "overlap")
                    self.assertEqual(record["status"], "running")
                    self.assertEqual(record["transport"]["backend"], backend)
                    if backend == "wsl":
                        self.assertEqual(record["transport"]["wsl_distro"], f"NewPat-{name}")
                    self.assertEqual(record["concurrent_execution"]["participants_at_admission"], 2)
                    self.assertEqual(budget["memory_capacity_mib"], MEMORY_MIB // 2)
                    self.assertEqual(budget["cpu_limit"], CPU / 2)
                    if name == "self-test":
                        self.assertEqual(budget["worker_ceiling"], 1)
                    self.assertEqual(service["mem_limit"], (MEMORY_MIB // 2) * 2**20)
                    self.assertEqual(float(service["cpus"]), CPU / 2)

                release.set()
                clients[1].join(TIMEOUT)
                self.assertEqual(clients[1].exitcode, 0)
                repeat.set()
                clients[0].join(TIMEOUT)
                self.assertEqual(clients[0].exitcode, 0)
                record, service, budget = self.run_state(root / "first" / "runs" / "alone")
                self.assertEqual(record["status"], "succeeded")
                self.assertEqual(record["concurrent_execution"]["participants_at_admission"], 1)
                self.assertEqual((budget["cpu_limit"], budget["memory_capacity_mib"]), (CPU, MEMORY_MIB))
                self.assertNotIn("mem_limit", service)
                self.assertNotIn("cpus", service)
            finally:
                release.set()
                repeat.set()
                for process in clients:
                    if process.is_alive():
                        process.terminate()
                    if process.pid is not None:
                        process.join(TIMEOUT)
