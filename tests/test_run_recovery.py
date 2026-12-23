from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from contextlib import nullcontext, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, PropertyMock, patch

from newpat.cli import main
from newpat.desktop.lifecycle import RunObserver
from newpat.errors import ValidationError
from newpat.experiments.recovery import cleanup_confirmed, ownership_labels, retry_pending_stop
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.transport import DockerTransport
from newpat.paths import ProjectLayout
from newpat.processes import producer_lease
from newpat.recovery_ui import recovery_lines
from newpat.resources import admission_directory


class RunRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(self.temp)
        project = root / "repo"
        project.mkdir()
        self.layout = ProjectLayout(project, root, root / "data", root / "runs", project / "compose.yaml")
        self.runner = DockerComposeRunner(self.layout, transport=DockerTransport())
        self.run = self.layout.new_run_dir("test", "incomplete")
        self.name = "newpat-run-" + "a" * 32
        self.container_id = "b" * 64
        self.record = {
            "schema_version": 1, "run_id": "c" * 32, "run_name": "incomplete",
            "status": "running", "transport": self.runner._transport.metadata,
            "bundled_workflow": "workflow-plan", "runtime": {"image_id": "sha256:" + "d" * 64},
            "commands": [{"container_name": self.name, "status": "running"}],
        }
        self.save_record()
        self.observed = {
            "id": self.container_id, "name": "/" + self.name,
            "image": self.record["runtime"]["image_id"],
            "labels": ownership_labels(self.run, self.record["run_id"]), "state": "running",
        }

    def save_record(self):
        (self.run / "run.json").write_text(json.dumps(self.record))

    def answer(self):
        return subprocess.CompletedProcess("inspect", 0, stdout=json.dumps(self.observed), stderr="")

    def test_inspect_is_read_only_and_keeps_recorded_and_observed_states_distinct(self):
        before = (self.run / "run.json").read_bytes()
        with patch("newpat.experiments.recovery.subprocess.run", return_value=self.answer()) as inspect:
            report = self.runner.reconcile_run(self.run)
        self.assertEqual(report["recorded_status"], "running")
        self.assertTrue(report["containers"][0]["owned"])
        self.assertEqual(report["containers"][0]["state"], "running")
        self.assertEqual((self.run / "run.json").read_bytes(), before)
        self.assertFalse((self.run / "recovery.json").exists())
        self.assertEqual(inspect.call_args.args[0][:3], ["docker", "container", "inspect"])

    def test_success_without_workflow_state_is_listed_as_unverifiable(self):
        self.record.update(workflow="dnp-contamination", status="succeeded", commands=[])
        self.save_record()
        with patch("newpat.experiments.recovery.subprocess.run") as inspect:
            [report] = self.runner.incomplete_runs()
        self.assertEqual(report["recorded_status"], "unreadable")
        self.assertEqual(report["containers"], [])
        inspect.assert_not_called()

    def test_owned_running_container_stops_by_immutable_id_and_preserves_history(self):
        before = (self.run / "run.json").read_bytes()
        output = self.run / "output" / "partial.txt"
        output.write_text("retain")
        with patch("newpat.experiments.recovery.subprocess.run", return_value=self.answer()), patch.object(
            self.runner, "_stop_container", return_value={"status": "removed"},
        ) as stop:
            report = self.runner.reconcile_run(self.run, stop=True)
        stop.assert_called_once_with(self.container_id, graceful_stop=True)
        self.assertEqual(report["containers"][0]["cleanup"]["status"], "removed")
        self.assertEqual((self.run / "run.json").read_bytes(), before)
        self.assertEqual(output.read_text(), "retain")
        self.assertEqual(len(json.loads((self.run / "recovery.json").read_text())["observations"]), 1)
        self.assertIsNone(self.runner._bundled_workflow)

    def test_simultaneous_recoveries_preserve_both_observations(self):
        simultaneous = Barrier(2)
        def stop(identifier, *, graceful_stop):
            self.assertTrue(graceful_stop)
            simultaneous.wait(timeout=5)
            return {"status": "stopped", "id": identifier}
        runners = [DockerComposeRunner(self.layout, transport=DockerTransport()) for _ in range(2)]
        with patch("newpat.experiments.recovery.subprocess.run", return_value=self.answer()), \
                patch.object(DockerComposeRunner, "_stop_container", side_effect=stop), \
                ThreadPoolExecutor(max_workers=2) as pool:
            reports = list(pool.map(lambda runner: runner.reconcile_run(self.run, stop=True), runners))
        recorded = json.loads((self.run / "recovery.json").read_text())["observations"]
        self.assertCountEqual(recorded, reports)

    def test_cli_reports_partial_cleanup_when_stop_succeeds_but_removal_fails(self):
        output = io.StringIO()
        before = (self.run / "run.json").read_bytes()
        with patch("newpat.cli.ProjectLayout.discover", return_value=self.layout), \
             patch("newpat.cli.activity_session", return_value=nullcontext()), \
             patch("newpat.cli.DockerComposeRunner", return_value=self.runner), \
             patch("newpat.experiments.runner.subprocess.run", side_effect=[
                 self.answer(),
                 subprocess.CompletedProcess("stop", 0, stdout="", stderr=""),
                 subprocess.CompletedProcess("rm", 1, stdout="", stderr="removal failed"),
             ]) as commands, redirect_stdout(output):
            result = main(["runs", "stop", "--run", str(self.run), "--yes", "--json"])
        self.assertEqual(result, 2)
        [report] = json.loads(output.getvalue())
        cleanup = report["containers"][0]["cleanup"]
        self.assertEqual(cleanup["status"], "stopped")
        self.assertEqual(cleanup["message"], "removal failed")
        self.assertEqual(cleanup["graceful_stop"]["returncode"], 0)
        self.assertEqual(commands.call_args_list[-1].args[0],
                         ["docker", "rm", "--force", "--volumes", self.container_id])
        self.assertEqual(json.loads((self.run / "recovery.json").read_text())["observations"], [report])
        self.assertEqual((self.run / "run.json").read_bytes(), before)

    def test_owned_stopped_container_can_release_scratch_after_client_interruption(self):
        for state in ("created", "exited", "dead"):
            with self.subTest(state=state):
                self.observed["state"] = state
                with patch("newpat.experiments.recovery.subprocess.run", return_value=self.answer()), patch.object(
                    self.runner, "_stop_container", return_value={"status": "removed"},
                ) as stop:
                    report = self.runner.reconcile_run(self.run, stop=True)
                stop.assert_called_once_with(self.container_id, graceful_stop=True)
                self.assertEqual(report["containers"][0]["cleanup"]["status"], "removed")

    def test_foreign_labels_or_image_refuse_stop(self):
        for changed in ("labels", "image", "name"):
            with self.subTest(changed=changed):
                original = self.observed[changed]
                self.observed[changed] = {} if changed == "labels" else "foreign"
                with patch("newpat.experiments.recovery.subprocess.run", return_value=self.answer()), patch.object(
                    self.runner, "_stop_container",
                ) as stop:
                    with self.assertRaises(ValidationError):
                        self.runner.reconcile_run(self.run, stop=True)
                stop.assert_not_called()
                self.observed[changed] = original

    def test_legacy_record_is_visible_but_cannot_authorize_stop(self):
        del self.record["run_id"]
        self.save_record()
        with patch("newpat.experiments.recovery.subprocess.run", return_value=self.answer()):
            report = self.runner.reconcile_run(self.run)
            self.assertFalse(report["containers"][0]["owned"])
            with self.assertRaises(ValidationError):
                self.runner.reconcile_run(self.run, stop=True)

    def test_backend_mismatch_does_not_query_or_stop_other_runtime(self):
        self.record["transport"] = {"backend": "wsl", "wsl_distro": "old-installation"}
        self.save_record()
        with patch("newpat.experiments.recovery.subprocess.run") as inspect:
            report = self.runner.reconcile_run(self.run)
        inspect.assert_not_called()
        self.assertFalse(report["backend_matches"])
        self.assertEqual(report["containers"][0]["state"], "identity_mismatch")

    def test_lima_recovery_requires_the_recorded_home_and_instance(self):
        current = {"backend": "lima", "lima_home": "/newpat/lima", "lima_instance": "newpat"}
        with patch.object(DockerTransport, "metadata", new_callable=PropertyMock, return_value=current), \
                patch("newpat.experiments.recovery.subprocess.run", return_value=self.answer()) as inspect:
            for recorded in (current | {"lima_home": "/another/lima"},
                             current | {"lima_instance": "another"}):
                self.record["transport"] = recorded
                self.save_record()
                report = self.runner.reconcile_run(self.run)
                self.assertFalse(report["backend_matches"])
                inspect.assert_not_called()
            self.record["transport"] = current
            self.save_record()
            self.assertTrue(self.runner.reconcile_run(self.run)["backend_matches"])
            inspect.assert_called_once()

    def test_native_target_change_refuses_inspection_and_cleanup(self):
        for variable in ("DOCKER_CONTEXT", "DOCKER_HOST"):
            overrides = {"DOCKER_CONTEXT": "", "DOCKER_HOST": "", variable: "original"}
            with self.subTest(variable=variable), patch.dict(os.environ, overrides):
                self.record["transport"] = self.runner._transport.metadata
                self.assertNotIn("original", json.dumps(self.record["transport"]))
                self.save_record()
                os.environ[variable] = "other"
                with patch("newpat.experiments.recovery.subprocess.run") as query:
                    self.assertFalse(self.runner.reconcile_run(self.run)["backend_matches"])
                    with self.assertRaises(ValidationError):
                        self.runner.reconcile_run(self.run, stop=True)
                    query.assert_not_called()

    def test_same_context_changed_daemon_or_missing_proof_cannot_confirm_absence(self):
        missing = subprocess.CompletedProcess("inspect", 1, stdout="", stderr="No such container: " + self.name)
        for daemon in ("other", "", None):
            with self.subTest(daemon=daemon):
                if daemon is None:
                    self.record["transport"] = {"backend": "native"}
                    del self.record["runtime"]["docker_daemon_id"]
                    response = missing
                else:
                    self.record["runtime"]["docker_daemon_id"] = "original"
                    response = subprocess.CompletedProcess("info", 0, stdout=daemon, stderr="")
                self.save_record()
                with patch("newpat.experiments.recovery.subprocess.run", return_value=response):
                    item, = self.runner.reconcile_run(self.run)["containers"]
                    self.assertIn(item["state"], ("identity_mismatch", "unavailable"))
                    with self.assertRaises(ValidationError):
                        self.runner.reconcile_run(self.run, stop=True)
        self.assertFalse((self.run / "recovery.json").exists())

    def test_native_daemon_change_invalidates_inspection_before_stop(self):
        self.record["runtime"]["docker_daemon_id"] = "original"
        self.save_record()
        info = subprocess.CompletedProcess("info", 0, "original", "")
        other = subprocess.CompletedProcess("info", 0, "different", "")
        missing = subprocess.CompletedProcess("inspect", 1, "", "No such container: " + self.name)
        for observation in (self.answer(), missing):
            with patch("subprocess.run", side_effect=[info, observation, other] * 2), \
                    patch.object(self.runner, "_stop_container") as stop:
                report = self.runner.reconcile_run(self.run)
                self.assertFalse(report["backend_matches"])
                self.assertEqual(report["containers"][0]["state"], "identity_mismatch")
                with self.assertRaises(ValidationError):
                    self.runner.reconcile_run(self.run, stop=True)
                stop.assert_not_called()
        self.assertFalse((self.run / "recovery.json").exists())

    def test_native_stop_requires_original_daemon_and_terminal_confirmation(self):
        self.record["runtime"]["docker_daemon_id"] = "original"
        self.save_record()
        info = subprocess.CompletedProcess("info", 0, "original", "")
        other = subprocess.CompletedProcess("info", 0, "other", "")
        missing = subprocess.CompletedProcess("inspect", 1, "", "No such container: " + self.container_id)
        ok = subprocess.CompletedProcess("action", 0, self.container_id, "")
        for responses, expected in (([other], "not_confirmed"), ([info, ok, other], "not_confirmed"),
                                    ([info, ok, info, ok, missing, other], "not_confirmed"),
                                    ([info, ok, info, ok, self.answer(), info], "not_confirmed"),
                                    ([info, ok, info, ok, missing, info], "removed")):
            with patch("subprocess.run", side_effect=[info, self.answer(), info, *responses]):
                report = self.runner.reconcile_run(self.run, stop=True)
            self.assertEqual(report["containers"][0]["cleanup"]["status"], expected)
            journal = json.loads((self.run / "recovery.json").read_bytes())
            self.assertEqual(journal["observations"][-1], report)

    def test_absent_and_unreachable_are_distinct(self):
        self.record["runtime"]["docker_daemon_id"] = "original"
        self.save_record()
        self.enterContext(patch("newpat.experiments.recovery._native_daemon_matches", return_value=True))
        for error, state in (("Error: No such container: " + self.name, "absent"),
                             ("Error response from daemon: No such object: " + self.name, "absent"),
                             ("Error: No such container: another-run", "unavailable"),
                             ("Cannot connect to daemon\nNo such container: " + self.name, "unavailable"),
                             ("Cannot connect to daemon", "unavailable")):
            with self.subTest(error=error), patch(
                "newpat.experiments.recovery.subprocess.run",
                return_value=subprocess.CompletedProcess("inspect", 1, stdout="", stderr=error),
            ):
                report = self.runner.reconcile_run(self.run)
                self.assertEqual(report["containers"][0]["state"], state)

    def test_removal_requires_absence_of_the_requested_identifier(self):
        for name, status in ((self.container_id, "absent"), (self.name, "not_confirmed")):
            response = subprocess.CompletedProcess("rm", 1, stdout="", stderr="No such container: " + name)
            with self.subTest(name=name), patch("newpat.experiments.runner.subprocess.run", return_value=response):
                result = self.runner._stop_container(self.container_id, graceful_stop=False)
                self.assertEqual(result["status"], status)

    def test_stop_during_creation_is_journaled_and_retried_only_by_verified_id(self):
        self.record["runtime"]["docker_daemon_id"] = "original"
        reservation = "e" * 32
        self.record["concurrent_execution"] = {"reservation_id": reservation}
        self.save_record()
        home = self.layout.workspace_dir
        marker = admission_directory(home, self.runner._transport.metadata) / (reservation + ".launch")
        marker.parent.mkdir(parents=True)
        journal = self.run / "recovery.json"
        absent = {"state": "absent"}
        output = io.StringIO()
        with patch.object(Path, "home", return_value=home), producer_lease(marker), \
                patch("newpat.cli.ProjectLayout.discover", return_value=self.layout), \
                patch("newpat.cli.activity_session", return_value=nullcontext()), \
                patch("newpat.cli.DockerComposeRunner", return_value=self.runner), \
                patch("newpat.experiments.recovery._native_daemon_matches", return_value=True), \
                patch("newpat.experiments.recovery._inspect", return_value=absent) as inspect, \
                patch("newpat.experiments.recovery._defer_stop") as defer, redirect_stdout(output):
            self.assertEqual(self.runner.reconcile_run(self.run)["containers"][0]["state"], "starting")
            observer = RunObserver(lambda: self.layout, jobs=Mock(active=lambda: {"jobs": []}),
                                   guard=nullcontext, runner_factory=lambda layout: self.runner)
            observed = observer.inspect(self.run, self.record)
            self.assertEqual(observed["status_reason"], "checking")
            self.assertFalse(observed["can_remove"])
            self.assertFalse(journal.exists())
            result = main(["runs", "stop", "--run", str(self.run), "--yes", "--json"])
            self.assertEqual(result, 2)
            [report] = json.loads(output.getvalue())
            self.assertFalse(cleanup_confirmed(report))
            self.assertTrue(report["stop_pending"])
            self.assertEqual(json.loads(journal.read_text())["observations"], [report])
            self.assertIn("da confermare", recovery_lines(report)[-1])
            self.assertIn("not yet confirmed", recovery_lines(report, language="en")[-1])
            defer.assert_called_once_with(self.runner, self.run.resolve(), self.record["run_id"], self.name)
            with patch("newpat.experiments.runner.DockerComposeRunner", return_value=self.runner), \
                    patch.object(self.runner, "_stop_container", return_value={"status": "removed"}) as stop:
                inspect.side_effect = [{**self.observed, "image": "sha256:" + "f" * 64}, self.observed, absent]
                retry_pending_stop(str(self.run), "f" * 32, self.name)
                retry_pending_stop(str(self.run), self.record["run_id"], self.name)
                stop.assert_not_called()
                retry_pending_stop(str(self.run), self.record["run_id"], self.name)
                stop.assert_called_once_with(self.container_id, graceful_stop=True, expected_daemon="original")
            pending, done = json.loads(journal.read_text())["observations"]
            self.assertEqual(pending, report)
            self.assertTrue(cleanup_confirmed(done))

    def test_confirmed_absence_makes_repeated_cli_stop_a_read_only_success(self):
        self.record["runtime"]["docker_daemon_id"] = "original"
        self.save_record()
        info = subprocess.CompletedProcess("info", 0, stdout="original\n", stderr="")
        output = io.StringIO()
        before = (self.run / "run.json").read_bytes()
        missing = subprocess.CompletedProcess("inspect", 1, stdout="", stderr="No such container: " + self.name)
        with patch("newpat.cli.ProjectLayout.discover", return_value=self.layout), \
                patch("newpat.cli.activity_session", return_value=nullcontext()), \
                patch("newpat.cli.DockerComposeRunner", return_value=self.runner), \
                patch("newpat.experiments.recovery.subprocess.run", side_effect=[info, missing, info]) as calls, \
                redirect_stdout(output):
            result = main(["runs", "stop", "--run", str(self.run), "--yes", "--json"])
        self.assertEqual(result, 0)
        [report] = json.loads(output.getvalue())
        self.assertEqual(report["containers"][0]["state"], "absent")
        self.assertTrue(report["stop_requested"])
        self.assertEqual(calls.call_count, 3)
        self.assertEqual(calls.call_args_list[0].args[0], ["docker", "info", "--format", "{{.ID}}"])
        self.assertEqual(calls.call_args_list[1].args[0][:3], ["docker", "container", "inspect"])
        self.assertEqual(calls.call_args_list[0].args[0], calls.call_args_list[2].args[0])
        self.assertEqual((self.run / "run.json").read_bytes(), before)
        self.assertFalse((self.run / "recovery.json").exists())

    def test_absence_requires_a_real_observation_for_every_recorded_container(self):
        self.record["commands"].append({"container_name": "newpat-run-" + "e" * 32})
        self.save_record()
        missing = subprocess.CompletedProcess("inspect", 1, stdout="", stderr="No such object: " + self.name)
        self.observed["state"] = "absent"  # Not a real Docker state for a returned container ID.
        for reply in (self.answer(), subprocess.TimeoutExpired("inspect", 20),
                      subprocess.CompletedProcess("inspect", 1, stdout="", stderr="Cannot connect to daemon")):
            with self.subTest(reply=reply), patch("newpat.experiments.recovery.subprocess.run",
                                                side_effect=[missing, reply]), \
                    patch.object(self.runner, "_stop_container") as stop:
                with self.assertRaises(ValidationError):
                    self.runner.reconcile_run(self.run, stop=True)
                stop.assert_not_called()
        self.record["commands"] = []
        self.save_record()
        with self.assertRaises(ValidationError):
            self.runner.reconcile_run(self.run, stop=True)
        self.assertFalse((self.run / "recovery.json").exists())

    def test_malformed_commands_are_isolated_and_never_treated_as_an_empty_run(self):
        other = self.layout.new_run_dir("test", "other")
        (other / "run.json").write_text(json.dumps({**self.record, "commands": []}))
        for command in (None, {}, {"container_name": "invalid"}, {"container_name": []},
                        {"container_name": self.name, "container_cleanup": {"status": []}}):
            with self.subTest(command=command), patch("newpat.experiments.recovery.subprocess.run") as inspect:
                self.record["commands"] = [command]
                self.save_record()
                reports = {Path(r["run_dir"]).name: r for r in self.runner.incomplete_runs()}
                self.assertEqual(reports[self.run.name]["recorded_status"], "unreadable")
                self.assertEqual(reports[other.name]["recorded_status"], "running")
                with self.assertRaises(ValidationError):
                    self.runner.reconcile_run(self.run, stop=True)
                inspect.assert_not_called()

    def test_recovery_never_changes_the_active_runners_stop_policy(self):
        self.runner._bundled_workflow = "snp-call"
        def execute(command, **kwargs):
            self.assertEqual(self.runner._bundled_workflow, "snp-call")
            if command[1] == "container":
                return self.answer()
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        with patch("newpat.experiments.recovery.subprocess.run", side_effect=execute) as commands:
            self.runner.reconcile_run(self.run, stop=True)
        self.assertEqual([call.args[0][1] for call in commands.call_args_list], ["container", "stop", "rm"])
        self.assertEqual(self.runner._bundled_workflow, "snp-call")

    def test_scan_includes_failed_but_not_successful_runs(self):
        with patch("newpat.experiments.recovery.subprocess.run", return_value=self.answer()):
            self.assertEqual(len(self.runner.incomplete_runs()), 1)
            self.record["status"] = "succeeded"
            self.save_record()
            self.assertEqual(self.runner.incomplete_runs(), [])

    def test_scan_finds_grouped_runs_once_without_descending_into_results(self):
        nested = self.layout.runs_dir / "2026" / "Sessione 2" / self.run.name
        nested.parent.mkdir(parents=True)
        self.run.rename(nested)
        for internal in (nested / "subfolder", self.layout.runs_dir / "work"):
            internal.mkdir()
            (internal / "run.json").write_text(json.dumps(self.record))
        with patch("newpat.experiments.recovery.subprocess.run", return_value=self.answer()) as inspect:
            [report] = self.runner.incomplete_runs()
        self.assertEqual(Path(report["run_dir"]), nested.resolve())
        self.assertEqual(report["recorded_status"], "running")
        inspect.assert_called_once()

    def test_successful_run_with_unfinished_cleanup_remains_recoverable(self):
        self.record["status"] = "succeeded"
        self.record["commands"][0]["container_cleanup"] = {"status": "stopped"}
        self.save_record()
        self.observed["state"] = "exited"
        with patch("newpat.experiments.recovery.subprocess.run", return_value=self.answer()):
            reports = self.runner.incomplete_runs()
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["recorded_status"], "succeeded")
        self.assertEqual(reports[0]["containers"][0]["state"], "exited")

    def test_run_outside_current_results_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.runner.reconcile_run(Path(self.temp))

    def test_dry_run_never_queries_or_stops_runtime(self):
        self.runner.dry_run = True
        with patch("newpat.experiments.recovery.subprocess.run") as query:
            with self.assertRaisesRegex(ValidationError, "rimuovere --dry-run"):
                self.runner.reconcile_run(self.run)
            with self.assertRaisesRegex(ValidationError, "rimuovere --dry-run"):
                self.runner.incomplete_runs()
        query.assert_not_called()

    def test_invalid_previous_recovery_prevents_stop(self):
        (self.run / "recovery.json").write_text("invalid")
        with patch("newpat.experiments.recovery.subprocess.run", return_value=self.answer()), patch.object(
            self.runner, "_stop_container",
        ) as stop:
            with self.assertRaisesRegex(ValidationError, "arresto non eseguito"):
                self.runner.reconcile_run(self.run, stop=True)
        stop.assert_not_called()

    def test_incompatible_history_is_never_replaced_or_used_for_cleanup(self):
        journal = self.run / "recovery.json"
        for version in (True, 2):
            previous = json.dumps({"schema_version": version, "observations": []}).encode()
            journal.write_bytes(previous)
            with self.subTest(version=version), patch("newpat.experiments.recovery.subprocess.run",
                                                    return_value=self.answer()), \
                    patch.object(self.runner, "_stop_container") as stop:
                with self.assertRaisesRegex(ValidationError, "arresto non eseguito"):
                    self.runner.reconcile_run(self.run, stop=True)
                stop.assert_not_called()
                self.assertEqual(journal.read_bytes(), previous)

    def test_invalid_run_json_is_reported_without_runtime_query(self):
        for invalid in ("[" * 2000 + "]" * 2000,
                        json.dumps({**self.record, "schema_version": True})):
            with self.subTest(invalid=invalid[:40]):
                (self.run / "run.json").write_text(invalid)
                with patch("newpat.experiments.recovery.subprocess.run") as query:
                    with self.assertRaises(ValidationError):
                        self.runner.reconcile_run(self.run, stop=True)
                    self.assertEqual(self.runner.incomplete_runs()[0]["recorded_status"], "unreadable")
                query.assert_not_called()


if __name__ == "__main__":
    unittest.main()
