"""Resource evidence is captured before cleanup and never guesses the cause of 137."""

import io
import json
from contextlib import contextmanager, nullcontext, redirect_stdout
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from newpat.errors import RuntimeExecutionError
from newpat.experiments.diagnostics import diagnose, inspect_container, settle_oom_observation
from newpat.experiments.options import ExecutionOptions
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.transport import DockerTransport, LimaDockerTransport
from newpat.paths import ProjectLayout
from test_bundled_runner import write_success_inventory


IMAGE = "sha256:" + "b" * 64
CONTAINER = "a" * 64


def payload(name, labels, *, oom=False, code=0, status="exited"):
    return {"id": CONTAINER, "name": "/" + name, "image": IMAGE, "labels": labels,
            "state": {"status": status, "oom_killed": oom, "exit_code": code,
                      "started_at": "2026-11-03T10:00:00Z", "finished_at": "2026-11-03T10:01:00Z"},
            "limits": {"memory_bytes": 512 * 1024 * 1024, "memory_swap_bytes": 512 * 1024 * 1024,
                       "nano_cpus": 1500000000, "cpu_period": 0, "cpu_quota": 0, "pids_limit": None}}


class ExecutionDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        project = self.directory / "project"
        project.mkdir()
        self.layout = ProjectLayout(project, self.directory, self.directory / "data",
                                    self.directory / "runs", project / "compose.yaml")
        self.runner = DockerComposeRunner(self.layout, transport=DockerTransport())
        self.runner._image_id = IMAGE
        self.enterContext(patch("newpat.experiments.tracking.platform.platform", return_value="test host"))
        self.enterContext(patch("newpat.experiments.diagnostics.time.sleep"))
        self.enterContext(patch.object(self.runner, "_analysis_session", side_effect=lambda: nullcontext()))
        self.enterContext(patch.object(self.runner, "_prepare_runtime", side_effect=self.prepare))
        self.enterContext(patch.object(self.runner, "_describe_bundled_engine"))
        self.enterContext(patch.object(self.runner, "_record_resource_snapshot", side_effect=self.snapshot))
        self.log = io.StringIO()

    def prepare(self):
        self.runner._image_id = IMAGE
        self.runner._record.data["runtime"] = {"image_id": IMAGE}

    def snapshot(self):
        self.runner._record.data["resource_snapshot"] = {
            "backend": "native", "runtime": {"effective": {"memory_mib": 4096, "cpus": 4}},
        }

    def process(self, code=0, *, interrupt=False):
        process = MagicMock()
        process.stdout = io.StringIO("scientific output\n")
        if interrupt:
            process.stdout = MagicMock()
            process.stdout.__iter__.side_effect = KeyboardInterrupt
        process.wait.return_value = process.poll.return_value = code
        return process

    def run_case(self, code, *, oom=False, missing=False, inspect_failure=False, mismatched=False, interrupt=False,
                 cleanup_failure=False, run_name="case", cgroup_line=None, sample_counts=None, preexisting=False):
        run = self.layout.new_run_dir("test", run_name)
        process = self.process(code, interrupt=interrupt)
        operations = []
        launched = []
        engine_dir = run / "performance" / "engine"
        if preexisting:
            engine_dir.mkdir(parents=True)

        def start(argv, **kwargs):
            launched.extend(argv)
            self.assertNotIn("--rm", argv)
            if cgroup_line is not None:
                token = next(arg.split("=")[1] for arg in argv if arg.startswith("NEWPAT_OOM_TOKEN="))
                process.stdout = io.StringIO(cgroup_line.format(token=token) + "\n")
            if sample_counts is not None:
                engine_dir.mkdir(parents=True, exist_ok=True)
                with (engine_dir / "samples.jsonl").open("wb") as samples:
                    for count in sample_counts:
                        row = {"cgroup": {"version": 2, "memory_events": {"oom_kill": count}}}
                        samples.write(json.dumps(row).encode() + b"\n")
                    samples.write(b'{"partial"')
            return process

        def execute(argv, **kwargs):
            operations.append(list(argv))
            if argv[:3] == ["docker", "container", "inspect"]:
                self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
                self.assertLessEqual(kwargs["timeout"], 20)
                if missing:
                    return subprocess.CompletedProcess(argv, 1, "", "Error: No such container")
                if inspect_failure:
                    return subprocess.CompletedProcess(argv, 1, "", "runtime unavailable")
                labels = dict(item.split("=", 1) for index, item in enumerate(launched)
                              if index and launched[index - 1] == "--label")
                if mismatched:
                    labels["org.newpat.execution-token"] = "unrelated"
                value = payload(argv[3], labels, oom=oom, code=code,
                                status="running" if interrupt else "exited")
                return subprocess.CompletedProcess(argv, 0, json.dumps(value), "")
            self.assertEqual(argv, ["docker", "rm", "--force", "--volumes", CONTAINER])
            if cleanup_failure:
                return subprocess.CompletedProcess(argv, 1, "", "runtime unavailable during cleanup")
            return subprocess.CompletedProcess(argv, 0, CONTAINER, "")

        error = None
        with redirect_stdout(self.log), patch("newpat.experiments.runner.subprocess.Popen", side_effect=start), patch(
            "newpat.experiments.diagnostics.subprocess.run", side_effect=execute,
        ):
            try:
                with self.runner.record_run(run, workflow="snp-call", inputs=[], parameters={},
                                             bundled_workflow="snp-call"):
                    self.runner.run(["python3", "engine"])
                    if not self.runner.dry_run:
                        write_success_inventory(run, "snp-call")
            except (RuntimeExecutionError, KeyboardInterrupt) as exc:
                error = exc
        record = json.loads((run / "run.json").read_text(encoding="utf-8"))
        return run, record, error, operations

    def test_success_preserves_measured_limits_and_removes_only_verified_container(self):
        run, record, error, operations = self.run_case(0)
        self.assertIsNone(error)
        self.assertEqual(record["status"], "succeeded")
        stage = record["commands"][0]
        self.assertEqual(stage["container_diagnostics"]["state"]["oom_killed"], False)
        self.assertEqual(stage["container_diagnostics"]["limits"]["memory_bytes"], 512 * 1024 * 1024)
        self.assertEqual(stage["container_diagnostics"]["diagnosis"]["kind"], "completed")
        self.assertEqual(stage["container_cleanup"]["status"], "removed")
        self.assertEqual(operations[0][:3], ["docker", "container", "inspect"])
        self.assertEqual(operations[-1], ["docker", "rm", "--force", "--volumes", CONTAINER])
        self.assertTrue((run / "run-report.html").is_file())
        self.assertEqual(record["resource_snapshot"]["runtime"]["effective"]["memory_mib"], 4096)

    def test_oom_has_explicit_docker_evidence_and_preserves_failure_code(self):
        _, record, error, _ = self.run_case(137, oom=True)
        self.assertIsInstance(error, RuntimeExecutionError)
        self.assertIn("memoria insufficiente", str(error))
        self.assertEqual(record["error"]["code"], "oom_confirmed")
        self.assertEqual(record["error"]["message"], str(error))
        stage = record["commands"][0]
        self.assertEqual(stage["returncode"], 137)
        self.assertEqual(stage["container_diagnostics"]["diagnosis"]["kind"], "oom_confirmed")
        self.assertEqual(stage["container_cleanup"]["status"], "removed")

    def test_137_without_oom_flag_is_not_reported_as_confirmed_memory_failure(self):
        with patch("newpat.experiments.diagnostics.time.monotonic", return_value=10.0):
            _, record, error, operations = self.run_case(137)
        self.assertIn("non e confermata", str(error))
        self.assertEqual(record["error"]["code"], "sigkill_unconfirmed")
        self.assertEqual(record["commands"][0]["container_diagnostics"]["diagnosis"]["kind"],
                         "sigkill_unconfirmed")
        self.assertEqual(sum(argv[:3] == ["docker", "container", "inspect"] for argv in operations), 6)

    def test_child_oom_evidence_is_preserved_in_run_error_and_report(self):
        run, record, error, _ = self.run_case(137, cgroup_line="NewPat cgroup oom_kill {token} 5 6")
        evidence = record["commands"][0]["container_diagnostics"]
        self.assertFalse(evidence["state"]["oom_killed"])
        self.assertEqual(evidence["cgroup_oom_kill"], {"before": 5, "after": 6, "source": "engine"})
        self.assertEqual(evidence["diagnosis"]["kind"], "cgroup_oom_kill")
        self.assertEqual(record["error"]["code"], "cgroup_oom_kill")
        self.assertIn("oom_kill da 5 a 6", str(error))
        self.assertIn("oom_kill da 5 a 6", (run / "run-report.html").read_text(encoding="utf-8"))

    def test_only_an_increase_in_this_command_can_corroborate_137(self):
        for index, line in enumerate(("NewPat cgroup oom_kill {token} 4 4", "NewPat cgroup oom_kill {token} 4 2",
                                      "NewPat cgroup oom_kill stale 4 5", "NewPat cgroup oom_kill {token} 4 bad")):
            with self.subTest(line=line):
                _, record, _, _ = self.run_case(137, cgroup_line=line, run_name=f"unconfirmed-{index}")
                evidence = record["commands"][0]["container_diagnostics"]
                self.assertNotIn("cgroup_oom_kill", evidence)
                self.assertEqual(evidence["diagnosis"]["kind"], "sigkill_unconfirmed")

    def test_cgroup_event_does_not_overwrite_docker_oom_or_another_exit_status(self):
        for code, docker_oom, kind in ((137, True, "oom_confirmed"), (23, False, "failed"), (0, False, "completed")):
            with self.subTest(code=code):
                _, record, _, _ = self.run_case(code, oom=docker_oom, run_name=f"code-{code}",
                                                 cgroup_line="NewPat cgroup oom_kill {token} 5 7")
                evidence = record["commands"][0]["container_diagnostics"]
                self.assertEqual(evidence["cgroup_oom_kill"], {"before": 5, "after": 7, "source": "engine"})
                self.assertEqual(evidence["diagnosis"]["kind"], kind)
                self.assertEqual(diagnose(evidence, code, interrupted=True)["kind"], "interrupted")

    def test_partial_command_samples_corroborate_137_only_for_a_fresh_observed_increase(self):
        self.runner.options = ExecutionOptions(performance_diagnostics=True)
        observer = self.enterContext(patch("newpat.experiments.runner.ContainerPerformanceObserver"))
        observer.return_value.stop.return_value = {"status": "partial", "summary": None}
        for index, (counts, preexisting, confirmed) in enumerate((
            ([5, None, 6], False, True), ([6, 6], False, False), ([6, 3, 7], False, False),
            ([6], False, False), ([False, 2], False, False), ([5, 6], True, False),
        )):
            with self.subTest(counts=counts, preexisting=preexisting):
                _, record, _, _ = self.run_case(137, run_name=f"samples-{index}", sample_counts=counts,
                                                preexisting=preexisting)
                evidence = record["commands"][0]["container_diagnostics"]
                if confirmed:
                    self.assertEqual(evidence["cgroup_oom_kill"], {"before": 5, "after": 6, "source": "engine_samples"})
                    self.assertEqual(evidence["diagnosis"]["kind"], "cgroup_oom_kill")
                else:
                    self.assertEqual(evidence["diagnosis"]["kind"], "sigkill_unconfirmed")

    def test_delayed_oom_flag_is_retained_before_cleanup_and_error_reporting(self):
        def delayed(runner, name, labels, *, timeout):
            self.assertGreater(timeout, 0)
            self.assertLessEqual(timeout, 2)
            return {"availability": "available", "owned": True, "container_id": CONTAINER,
                    "state": {"status": "exited", "oom_killed": True, "exit_code": 137}}
        with patch("newpat.experiments.diagnostics.inspect_container", side_effect=delayed) as refreshed:
            _, record, error, operations = self.run_case(137)
        self.assertEqual(refreshed.call_count, 1)
        self.assertIn("memoria insufficiente", str(error))
        stage = record["commands"][0]
        self.assertEqual(stage["returncode"], 137)
        self.assertEqual(stage["container_diagnostics"]["diagnosis"]["kind"], "oom_confirmed")
        self.assertEqual(stage["container_cleanup"]["status"], "removed")
        self.assertEqual(operations[-1], ["docker", "rm", "--force", "--volumes", CONTAINER])

    def test_failed_or_replaced_reinspection_preserves_original_identity_for_cleanup(self):
        for number, updated in enumerate((
            {"availability": "unavailable", "owned": False},
            {"availability": "identity_mismatch", "owned": False},
            {"availability": "available", "owned": True, "container_id": "c" * 64,
             "state": {"status": "exited", "oom_killed": True}},
        )):
            with self.subTest(updated=updated), patch(
                "newpat.experiments.diagnostics.inspect_container", return_value=updated,
            ) as refreshed:
                _, record, error, operations = self.run_case(137, run_name=f"reinspection-{number}")
            self.assertEqual(refreshed.call_count, 1)
            self.assertIn("non e confermata", str(error))
            stage = record["commands"][0]
            self.assertEqual(stage["container_diagnostics"]["container_id"], CONTAINER)
            self.assertEqual(stage["container_diagnostics"]["diagnosis"]["kind"], "sigkill_unconfirmed")
            self.assertEqual(stage["container_cleanup"]["status"], "removed")
            self.assertEqual(operations[-1], ["docker", "rm", "--force", "--volumes", CONTAINER])

    def test_oom_settle_budget_includes_inspection_and_skips_unrelated_outcomes(self):
        original = {"availability": "available", "owned": True, "container_id": CONTAINER,
                    "state": {"status": "exited", "oom_killed": False}}
        for observation, code in ((original, 0), (original, 17),
                                   ({**original, "state": {"status": "running", "oom_killed": False}}, 137),
                                   ({**original, "state": {"status": "exited", "oom_killed": True}}, 137)):
            with self.subTest(observation=observation, code=code), patch(
                "newpat.experiments.diagnostics.inspect_container",
            ) as refreshed:
                self.assertIs(settle_oom_observation(self.runner, "name", {}, observation, code), observation)
                refreshed.assert_not_called()
        with patch("newpat.experiments.diagnostics.time.monotonic", side_effect=[10.0, 10.0, 10.2, 12.1]), patch(
            "newpat.experiments.diagnostics.inspect_container", return_value=original,
        ) as refreshed:
            self.assertIs(settle_oom_observation(self.runner, "name", {}, original, -9), original)
            self.assertEqual(refreshed.call_count, 1)
            self.assertAlmostEqual(refreshed.call_args.kwargs["timeout"], 1.8)

    def test_cleanup_failure_preserves_confirmed_oom_evidence_and_original_error(self):
        _, record, error, operations = self.run_case(137, oom=True, cleanup_failure=True)
        self.assertIn("memoria insufficiente", str(error))
        self.assertEqual(record["status"], "failed")
        stage = record["commands"][0]
        self.assertEqual(stage["returncode"], 137)
        self.assertEqual(stage["container_diagnostics"]["diagnosis"]["kind"], "oom_confirmed")
        self.assertEqual(stage["container_cleanup"]["status"], "not_confirmed")
        self.assertEqual(operations[-1], ["docker", "rm", "--force", "--volumes", CONTAINER])

    def test_missing_container_records_unknown_cause_without_reusing_its_name(self):
        _, record, error, operations = self.run_case(137, missing=True)
        self.assertIn("non e confermata", str(error))
        stage = record["commands"][0]
        self.assertEqual(stage["container_diagnostics"]["availability"], "absent")
        self.assertEqual(stage["container_cleanup"]["status"], "absent")
        self.assertEqual(len(operations), 1)

    def test_lima_exit_255_reports_only_observed_vm_state_without_stopping_anything(self):
        self.enterContext(patch("newpat.experiments.runner.platform.machine", return_value="arm64"))
        native = self.runner._transport
        lima = MagicMock(spec=LimaDockerTransport)
        lima.metadata = {"backend": "lima"}
        lima.backend = "lima"
        lima.command.side_effect = native.command
        lima.host_path.side_effect = native.host_path
        lima.ensure_command.return_value = None
        lima.runtime = MagicMock()
        lifecycle = {"schema_version": 1, "events": []}
        lima.runtime.hostagent_lifecycle.return_value = lifecycle
        self.runner._transport = lima
        instance_info = lima.runtime._instance_info
        for status, kind in (("Stopped", "lima_vm_stopped"), ("Running", "lima_execution_unverified"),
                             ("unknown", "lima_execution_unverified")):
            with self.subTest(status=status):
                instance_info.return_value = {"status": status}
                instance_info.side_effect = RuntimeExecutionError("list failed") if status == "unknown" else None
                _, record, error, operations = self.run_case(255, inspect_failure=True, run_name=status)
                self.assertIsInstance(error, RuntimeExecutionError)
                stage = record["commands"][0]
                observation = stage["container_diagnostics"]
                expected = "interrupted" if status == "Stopped" else "failed"
                self.assertEqual((record["status"], stage["status"]), (expected, expected))
                self.assertEqual(record["error"]["type"], type(error).__name__)
                self.assertEqual(record["error"]["code"], kind)
                self.assertEqual(stage["returncode"], 255)
                self.assertEqual(stage["container_cleanup"]["status"], "not_confirmed")
                self.assertEqual(observation["diagnosis"]["kind"], kind)
                self.assertEqual(observation["lima_instance"]["status"], status)
                if status == "Stopped":
                    self.assertEqual(observation["lima_instance"]["lifecycle"], lifecycle)
                    lima.runtime.hostagent_lifecycle.assert_called_once_with(since=stage["started_at"])
                else:
                    self.assertNotIn("lifecycle", observation["lima_instance"])
                lima.runtime.hostagent_lifecycle.reset_mock()
                self.assertEqual("spenta" in str(error), status == "Stopped")
                self.assertEqual(len(operations), 1)
                instance_info.assert_called_once_with()
                instance_info.reset_mock()
        _, record, _, _ = self.run_case(255, run_name="command-exited")
        self.assertEqual(record["commands"][0]["container_diagnostics"]["diagnosis"]["kind"], "failed")
        instance_info.assert_not_called()

    def test_native_exit_255_without_docker_inspection_keeps_the_original_failure(self):
        _, record, _, _ = self.run_case(255, inspect_failure=True)
        observation = record["commands"][0]["container_diagnostics"]
        self.assertEqual(observation["diagnosis"]["kind"], "failed")
        self.assertNotIn("lima_instance", observation)

    def test_replaced_unowned_container_is_not_stopped_or_removed(self):
        _, record, _, operations = self.run_case(7, mismatched=True)
        stage = record["commands"][0]
        self.assertEqual(stage["container_diagnostics"]["availability"], "identity_mismatch")
        self.assertEqual(stage["container_cleanup"]["status"], "not_confirmed")
        self.assertEqual(len(operations), 1)

    def test_cancellation_keeps_snapshot_without_calling_it_an_oom(self):
        _, record, error, operations = self.run_case(130, interrupt=True)
        self.assertIsInstance(error, KeyboardInterrupt)
        self.assertEqual(record["status"], "interrupted")
        stage = record["commands"][0]
        self.assertEqual(stage["container_diagnostics"]["diagnosis"]["kind"], "interrupted")
        self.assertEqual(stage["container_diagnostics"]["state"]["status"], "running")
        self.assertEqual(operations[-1], ["docker", "rm", "--force", "--volumes", CONTAINER])

    def test_inspection_rejects_untrusted_or_incomplete_data(self):
        name, labels = "newpat-run-" + "c" * 32, {"org.newpat.execution-token": "d" * 32}
        for alteration in ("image", "token", "boolean", "invalid-json"):
            with self.subTest(alteration=alteration):
                value = payload(name, labels.copy())
                if alteration == "image":
                    value["image"] = "sha256:" + "f" * 64
                elif alteration == "token":
                    value["labels"]["org.newpat.execution-token"] = "other"
                elif alteration == "boolean":
                    value["state"]["oom_killed"] = "false"
                raw = "invalid" if alteration == "invalid-json" else json.dumps(value)
                with patch("newpat.experiments.diagnostics.subprocess.run", return_value=
                           subprocess.CompletedProcess([], 0, raw, "")):
                    observation = inspect_container(self.runner, name, labels)
                self.assertFalse(observation["owned"])
                self.assertNotIn("container_id", observation)
                self.assertNotEqual(diagnose(observation, 137, interrupted=False)["kind"], "oom_confirmed")

    def test_extra_docker_fields_and_unrelated_labels_are_not_persisted(self):
        name, labels = "newpat-run-" + "c" * 32, {"org.newpat.execution-token": "d" * 32}
        value = payload(name, {**labels, "secret": "do-not-store"})
        value.update(env=["TOKEN=do-not-store"], mounts=["/private/unrelated"])
        value["state"]["unexpected"] = "do-not-store"
        with patch("newpat.experiments.diagnostics.subprocess.run", return_value=
                   subprocess.CompletedProcess([], 0, json.dumps(value), "")):
            observation = inspect_container(self.runner, name, labels)
        self.assertTrue(observation["owned"])
        self.assertNotIn("do-not-store", json.dumps(observation))
        self.assertNotIn("/private/unrelated", json.dumps(observation))

    def test_report_failure_does_not_replace_scientific_success(self):
        with patch("newpat.run_report.write_run_report", side_effect=OSError("cannot write report")):
            _, record, error, _ = self.run_case(0)
        self.assertIsNone(error)
        self.assertEqual(record["status"], "succeeded")
        self.assertEqual(record["report_error"]["type"], "OSError")
        self.assertIn("Resoconto leggibile non creato", self.log.getvalue())

    def test_report_failure_keeps_the_original_scientific_error(self):
        with patch("newpat.run_report.write_run_report", side_effect=OSError("cannot write report")):
            _, record, error, _ = self.run_case(137, oom=True)
        self.assertIsInstance(error, RuntimeExecutionError)
        self.assertIn("memoria insufficiente", str(error))
        self.assertEqual(record["error"]["type"], "RuntimeExecutionError")
        self.assertEqual(record["report_error"]["type"], "OSError")

    def test_resource_probe_failure_is_unknown_and_does_not_abort_computation(self):
        with patch.object(self.runner, "_record_resource_snapshot", side_effect=lambda:
                          DockerComposeRunner._record_resource_snapshot(self.runner)), patch(
            "newpat.resources.ResourceManager.snapshot", side_effect=OSError("probe unavailable"),
        ):
            _, record, error, _ = self.run_case(0)
        self.assertIsNone(error)
        self.assertEqual(record["status"], "succeeded")
        self.assertEqual(record["resource_snapshot"], {"available": False, "reason": "OSError"})

    def test_resource_session_covers_prepare_cleanup_and_final_report_on_failure(self):
        from newpat.run_report import write_run_report
        active = 0
        observed = []
        original_stop = self.runner._stop_container

        @contextmanager
        def session(layout):
            nonlocal active
            self.assertEqual(layout, self.layout)
            active += 1
            try:
                yield
            finally:
                active -= 1

        def prepare():
            self.assertGreater(active, 0)
            observed.append("prepare")
            self.prepare()

        def stop(identifier):
            self.assertGreater(active, 0)
            observed.append("cleanup")
            return original_stop(identifier)

        def report(run):
            self.assertGreater(active, 0)
            observed.append("report")
            return write_run_report(run)

        with patch.object(self.runner, "_analysis_session", side_effect=lambda:
                          DockerComposeRunner._analysis_session(self.runner)), patch(
            "newpat.resources.analysis_session", side_effect=session,
        ), patch.object(self.runner, "_prepare_runtime", side_effect=prepare), patch.object(
            self.runner, "_stop_container", side_effect=stop,
        ), patch("newpat.run_report.write_run_report", side_effect=report):
            _, record, error, _ = self.run_case(137)
        self.assertIsInstance(error, RuntimeExecutionError)
        self.assertEqual(record["status"], "failed")
        self.assertEqual(observed, ["prepare", "cleanup", "report"])
        self.assertEqual(active, 0)

    def test_dry_run_starts_no_resource_session_observation_or_runtime_process(self):
        self.runner.dry_run = True
        run = self.layout.new_run_dir("test", "dry")
        # Exercise the real dry-run guard rather than the setup's session stub.
        with patch.object(self.runner, "_analysis_session",
                          side_effect=lambda: DockerComposeRunner._analysis_session(self.runner)), patch(
            "newpat.resources.analysis_session",
        ) as session, patch("newpat.experiments.runner.inspect_container") as observation, patch(
            "newpat.experiments.runner.subprocess.Popen",
        ) as process, redirect_stdout(self.log):
            with self.runner.record_run(run, workflow="snp-call", inputs=[], parameters={},
                                         bundled_workflow="snp-call"):
                self.runner.run(["python3", "engine"])
        session.assert_not_called()
        observation.assert_not_called()
        process.assert_not_called()


if __name__ == "__main__":
    unittest.main()
