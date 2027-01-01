import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from newpat.errors import RuntimeExecutionError, ValidationError
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.transport import DockerTransport
from newpat.experiments.tracking import HASH_LIMIT_BYTES, file_evidence
from newpat.experiments.workflows import Workflows
from newpat.paths import ProjectLayout


class RunTrackingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("newpat.experiments.tracking.platform.platform", return_value="test-host"))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        project = root / "repo"
        scientific = project / "scientific"
        scientific.mkdir(parents=True)
        script = scientific / "test.R"
        script.write_text("# fixture\n", encoding="utf-8")
        digest = hashlib.sha256(script.read_bytes()).hexdigest()
        (scientific / "SHA256SUMS").write_text(f"{digest}  test.R\n", encoding="utf-8")
        data = root / "data"
        data.mkdir()
        self.layout = ProjectLayout(project, root, data, root / "runs", project / "compose.yaml")
        self.runner = DockerComposeRunner(self.layout, transport=DockerTransport())
        self.enterContext(patch.object(self.runner, "_record_resource_snapshot"))
        self.inspection = self.enterContext(patch(
            "newpat.experiments.runner.inspect_container",
            side_effect=lambda *_: {"availability": "absent", "owned": False},
        ))
        self.input = data / "input.txt"
        self.input.write_text("original data\n", encoding="utf-8")
        self.output = io.StringIO()
        self.addCleanup(patch.stopall)
        patch("newpat.experiments.runner.DockerComposeRunner._prepare_runtime", self.prepare).start()

    @staticmethod
    def prepare(runner):
        runner._image_id = "sha256:" + "1" * 64
        runner._record.data["runtime"] = {"image_id": runner._image_id}

    def popen_factory(self, scripts):
        real_popen = subprocess.Popen
        pending = iter(scripts)

        def fake(command, **kwargs):
            self.assertNotIn("--build", command)
            self.assertEqual(command[command.index("--pull") + 1], "never")
            self.assertEqual(kwargs["env"]["NEWPAT_RUNTIME_IMAGE"], "sha256:" + "1" * 64)
            return real_popen([sys.executable, "-c", next(pending)], **kwargs)
        return fake

    def record(self, name):
        return json.loads((self.layout.runs_dir / name / "run.json").read_text())

    def test_success_streams_stdout_stderr_and_keeps_input_evidence(self):
        run = self.layout.new_run_dir("test", "success")
        original = self.input.read_bytes()
        with redirect_stdout(self.output), patch(
            "newpat.experiments.runner.subprocess.Popen",
            side_effect=self.popen_factory(["import sys; print('out'); print('err', file=sys.stderr)"]),
        ):
            with self.runner.record_run(run, workflow="test", inputs=[self.input], parameters={"x": 2}):
                self.runner.run(["Rscript", "example.R"])
                self.assertEqual(self.record("success")["status"], "running")
        record = self.record("success")
        self.assertEqual(record["status"], "succeeded")
        self.assertEqual(record["commands"][0]["returncode"], 0)
        self.assertEqual(record["parameters"], {"x": 2})
        self.assertEqual(record["inputs"][0]["sha256"], hashlib.sha256(original).hexdigest())
        self.assertEqual(self.input.read_bytes(), original)
        log = (run / "execution.log").read_text()
        for message in ("out\n", "err\n"):
            self.assertIn(message, log)
            self.assertIn(message, self.output.getvalue())
        self.assertIsNotNone(record["finished_at"])
        self.assertFalse((run / "run.json.tmp").exists())

    def test_final_storage_error_preserves_execution_failure_and_informs_callback(self):
        from newpat.experiments.tracking import RunRecord
        original_save = RunRecord.save
        def disk_full(record):
            if record.data.get("finished_at"):
                raise OSError(28, "No space left on device")
            original_save(record)
        callbacks = []
        self.runner._run_finished_callback = callbacks.append
        run = self.layout.new_run_dir("test", "storage-failure")
        with patch.object(RunRecord, "save", disk_full), redirect_stdout(None):
            with self.assertRaisesRegex(RuntimeExecutionError, "caller failed.*run.json") as error:
                with self.runner.record_run(run, workflow="test", inputs=[], parameters={}):
                    raise ValidationError("caller failed")
        self.assertIsInstance(error.exception.__cause__, ValidationError)
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(callbacks[0].status, "failed")
        self.assertIn("No space", callbacks[0].persistence_error)
        self.assertNotEqual(self.record(run.name)["status"], "succeeded")

    def test_final_callback_reports_input_change_after_successful_command(self):
        run = self.layout.new_run_dir("test", "changed-after-command")
        callbacks = []

        def finished(outcome):
            callbacks.append((outcome, self.record(run.name), self.runner._record))

        self.runner._run_finished_callback = finished
        with redirect_stdout(None), patch(
            "newpat.experiments.runner.subprocess.Popen", side_effect=self.popen_factory(["print('out')"]),
        ), self.assertRaisesRegex(ValidationError, "Input modificato"):
            with self.runner.record_run(run, workflow="test", inputs=[self.input], parameters={}):
                self.runner.run(["Rscript", "example.R"])
                self.assertEqual(self.record(run.name)["commands"][0]["status"], "succeeded")
                self.assertEqual(callbacks, [])
                self.input.write_text("changed after the command", encoding="utf-8")
        [(outcome, persisted, active_record)] = callbacks
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.run_dir, run)
        self.assertEqual(outcome.run_id, persisted["run_id"])
        self.assertEqual(persisted["status"], "failed")
        self.assertIsNotNone(persisted["finished_at"])
        self.assertIsNone(active_record)
        self.assertIn("out\n", (run / "execution.log").read_text(encoding="utf-8"))

    def bam_inputs(self):
        bam = self.layout.data_dir / "sample.bam"
        reference = self.layout.data_dir / "reference.fa"
        for path in (bam, Path(str(bam) + ".bai")):
            path.write_text("fixture\n", encoding="utf-8")
        reference.write_bytes(b">chr1\n" + b"A" * 200 + b"\n")
        Path(str(reference) + ".fai").write_bytes(b"chr1\t200\t6\t200\t201\n")
        panel = self.layout.data_dir / "snp.tsv"
        panel.write_text("pos\tref\talt\nchr1:100\tA\tC\n", encoding="utf-8")
        return bam, reference, panel

    def test_snp_engine_failure_marks_whole_workflow_failed(self):
        self.inspection.side_effect = lambda *_: {"availability": "available", "owned": True,
                                                 "container_id": "a" * 64}
        bam, reference, panel = self.bam_inputs()
        with redirect_stdout(self.output), patch(
            "newpat.experiments.runner.subprocess.Popen",
            side_effect=self.popen_factory(["import sys; print('pileup ready'); print('R failed'); sys.exit(7)"]),
        ), patch.object(self.runner, "_describe_bundled_engine"), patch.object(
            self.runner, "_stop_container", return_value={"status": "absent"},
        ) as stop:
            with self.assertRaisesRegex(RuntimeExecutionError, "codice 7"):
                Workflows(self.layout, self.runner).snp_call(
                    bam=bam, reference=reference, panel=panel, run_name="failed-snp"
                )
        record = self.record("failed-snp")
        self.assertEqual(record["status"], "failed")
        self.assertEqual([c["status"] for c in record["commands"]], ["failed"])
        self.assertEqual([c["returncode"] for c in record["commands"]], [7])
        self.assertIn("snp-call", record["commands"][0]["argv"])
        self.assertIn("R failed", (self.layout.runs_dir / "failed-snp" / "execution.log").read_text())
        stop.assert_called_once_with("a" * 64)
        self.assertEqual(record["commands"][0]["container_cleanup"]["status"], "absent")

    def test_dry_run_is_planned_and_launches_no_process(self):
        bam, reference, panel = self.bam_inputs()
        self.runner.dry_run = True
        with redirect_stdout(self.output), patch.object(self.runner, "_prepare_runtime") as prepare, patch(
            "newpat.experiments.runner.subprocess.Popen"
        ) as popen:
            Workflows(self.layout, self.runner).snp_call(
                bam=bam, reference=reference, panel=panel, run_name="planned"
            )
        prepare.assert_not_called()
        popen.assert_not_called()
        record = self.record("planned")
        self.assertEqual(record["status"], "planned")
        self.assertEqual([c["status"] for c in record["commands"]], ["planned"])
        self.assertTrue(all(c["returncode"] is None for c in record["commands"]))

    def test_keyboard_interrupt_is_recorded_and_propagated(self):
        run = self.layout.new_run_dir("test", "interrupted")
        with redirect_stdout(self.output), self.assertRaises(KeyboardInterrupt):
            with self.runner.record_run(run, workflow="test", inputs=[self.input], parameters={}):
                raise KeyboardInterrupt()
        self.assertEqual(self.record("interrupted")["status"], "interrupted")
        self.assertIsNone(self.runner._record)

    def test_cli_interrupt_preserves_cause_and_reports_save_failures(self):
        from newpat.cli import main
        from newpat.experiments.tracking import RunRecord

        bam, reference, panel = self.bam_inputs()
        original_save = RunRecord.save
        original_write = self.runner._write
        for failure in ("log", "command", "transient", "persistent"):
            with self.subTest(failure=failure):
                process = MagicMock()
                process.stdout.__iter__.side_effect = KeyboardInterrupt()
                process.poll.return_value = 130
                stderr = io.StringIO()
                errors = []

                def save(record):
                    final = bool(record.data["finished_at"])
                    commands = record.data["commands"]
                    command_finished = commands and commands[-1]["finished_at"]
                    if ((failure == "command" and command_finished and not final)
                            or (failure == "transient" and final and not errors)
                            or (failure == "persistent" and final)):
                        errors.append("run.json")
                        raise OSError(5, "Input/output error")
                    original_save(record)

                def write(text, **kw):
                    if failure == "log" and text.startswith("Annullamento richiesto"):
                        errors.append("execution.log")
                        raise OSError(5, "Input/output error")
                    original_write(text, **kw)

                with (redirect_stderr(stderr), redirect_stdout(self.output),
                      patch("newpat.cli.ProjectLayout.discover", return_value=self.layout),
                      patch("newpat.cli.activity_session", return_value=nullcontext()),
                      patch("newpat.cli.DockerComposeRunner", return_value=self.runner),
                      patch.object(self.runner, "_describe_bundled_engine"),
                      patch.object(self.runner, "_write", side_effect=write),
                      patch.object(RunRecord, "save", save),
                      patch("newpat.experiments.runner.subprocess.Popen", return_value=process)):
                    code = main(["snp-call", "--bam", str(bam), "--reference", str(reference),
                                 "--panel", str(panel), "--run-name", failure])
                self.assertEqual(code, 130, stderr.getvalue())
                self.assertTrue(errors)
                record = self.record(failure)
                command, = record["commands"]
                self.assertEqual(command["status"], "interrupted")
                if failure == "command":
                    self.assertIn("run.json", command["persistence_error"])
                else:
                    self.assertIn(errors[0], stderr.getvalue())
                if failure == "persistent":
                    self.assertEqual(len(errors), 2)
                    self.assertIn("Input/output error", stderr.getvalue())
                else:
                    self.assertEqual(record["status"], "interrupted")
                    self.assertEqual(record["error"]["type"], "KeyboardInterrupt")

    def test_peer_stop_requires_confirmed_live_command_ownership_not_exit_code(self):
        from newpat.experiments.recovery import ownership_labels

        for mode in ("none", "live", "finished", "unconfirmed", "other-run"):
            with self.subTest(mode=mode):
                name = "peer-" + mode
                run = self.layout.new_run_dir("test", name)
                peer = DockerComposeRunner(self.layout, transport=DockerTransport())
                process = MagicMock()
                process.poll.return_value = 143

                def finish():
                    if mode != "none":
                        data = self.record(name)
                        target = data["commands"][0]["container_name"]
                        observed = {"id": "c" * 64, "name": "/" + target, "image": data["runtime"]["image_id"],
                                    "state": "exited" if mode == "finished" else "running",
                                    "labels": ownership_labels(run, data["run_id"])}
                        cleanup = {"status": "not_confirmed" if mode == "unconfirmed" else "removed"}
                        with patch("newpat.experiments.recovery._inspect", return_value=observed), \
                                patch.object(peer, "_stop_container", return_value=cleanup):
                            peer.reconcile_run(run, stop=True)
                        if mode == "other-run":
                            journal = run / "recovery.json"
                            content = json.loads(journal.read_bytes())
                            content["observations"][0]["run_id"] = "d" * 32
                            journal.write_text(json.dumps(content))
                    return 143

                process.wait.side_effect = finish
                interrupted = mode == "live"
                with redirect_stdout(self.output), patch(
                    "newpat.experiments.runner.subprocess.Popen", return_value=process
                ), self.assertRaises(KeyboardInterrupt if interrupted else RuntimeExecutionError):
                    with self.runner.record_run(run, workflow="test", inputs=[], parameters={}):
                        self.runner.run(["Rscript", "test.R"])
                data = self.record(name)
                stage, = data["commands"]
                self.assertEqual(data["status"], "interrupted" if interrupted else "failed")
                self.assertEqual(stage["status"], data["status"])
                self.assertEqual(stage["returncode"], 143)

    def test_interrupt_stops_named_container_even_if_client_already_exited(self):
        self.inspection.side_effect = lambda *_: {"availability": "available", "owned": True,
                                                 "container_id": "a" * 64}
        run = self.layout.new_run_dir("test", "interrupted-client")
        process = MagicMock()
        process.stdout.__iter__.side_effect = KeyboardInterrupt()
        process.poll.return_value = 130
        with redirect_stdout(self.output), patch(
            "newpat.experiments.runner.subprocess.Popen", return_value=process
        ), patch.object(self.runner, "_stop_container", return_value={"status": "removed"}) as stop:
            with self.assertRaises(KeyboardInterrupt):
                with self.runner.record_run(run, workflow="test", inputs=[], parameters={}):
                    self.runner.run(["Rscript", "test.R"])
        stop.assert_called_once()
        self.assertEqual(stop.call_args.args[0], "a" * 64)
        self.assertEqual(self.record("interrupted-client")["status"], "interrupted")
        self.assertEqual(self.record("interrupted-client")["commands"][0]["returncode"], 130)

    def test_repeated_ctrl_c_cannot_abandon_container_stop_or_run_evidence(self):
        self.inspection.side_effect = lambda *_: {"availability": "available", "owned": True,
                                                 "container_id": "a" * 64}
        run = self.layout.new_run_dir("test", "repeated-interrupt")
        partial = run / "output" / "partial.txt"
        partial.write_text("preserve completed output\n")
        process = MagicMock()
        process.stdout.__iter__.side_effect = KeyboardInterrupt()
        process.poll.return_value = 130
        handler = signal.getsignal(signal.SIGINT)

        def cleanup(command, **kwargs):
            signal.raise_signal(signal.SIGINT)
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            self.assertIsNotNone(kwargs["timeout"])
            if os.name == "nt":
                self.assertEqual(kwargs["creationflags"],
                                 subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
            else:
                self.assertTrue(kwargs["start_new_session"])
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        with redirect_stdout(self.output), patch(
            "newpat.experiments.runner.subprocess.Popen", return_value=process,
        ), patch("newpat.experiments.runner.subprocess.run", side_effect=cleanup) as stop:
            with self.assertRaises(KeyboardInterrupt):
                with self.runner.record_run(run, workflow="test", inputs=[], parameters={}):
                    self.runner._bundled_workflow = "workflow-plan"
                    self.runner.run(["python3", "execute-plan"])
        self.assertEqual(stop.call_count, 2)
        self.assertEqual(signal.getsignal(signal.SIGINT), handler)
        record = self.record("repeated-interrupt")
        self.assertEqual(record["status"], "interrupted")
        self.assertEqual(record["commands"][0]["container_cleanup"]["status"], "removed")
        self.assertIsNotNone(record["finished_at"])
        self.assertEqual(partial.read_text(), "preserve completed output\n")
        self.assertEqual(self.runner.last_run_dir, run)
        self.assertIsNone(self.runner._record)

    def test_interrupt_rechecks_initial_absence_after_the_client_exits(self):
        for state, expected in (("absent", "absent"), ("owned", "removed"),
                                ("foreign", "not_confirmed"), ("timeout", "not_confirmed")):
            with self.subTest(state=state):
                name = "late-" + state
                run = self.layout.new_run_dir("test", name)
                process = MagicMock()
                process.stdout.__iter__.side_effect = KeyboardInterrupt()
                process.poll.return_value = None
                if state == "timeout":
                    process.wait.side_effect = subprocess.TimeoutExpired("client", 10)
                observations = []

                def inspect(_runner, container_name, labels):
                    observations.append((container_name, labels.copy()))
                    if len(observations) == 1:
                        return {"availability": "absent", "owned": False}
                    process.wait.assert_called_once_with(timeout=10)
                    self.assertEqual(observations[0], observations[1])
                    if state == "absent":
                        return {"availability": "absent", "owned": False}
                    return {"availability": "available", "owned": state == "owned", "container_id": "b" * 64}

                self.inspection.side_effect = inspect
                with redirect_stdout(self.output), patch(
                    "newpat.experiments.runner.subprocess.Popen", return_value=process,
                ), patch.object(self.runner, "_stop_container", return_value={"status": "removed"}) as stop:
                    with self.assertRaises(KeyboardInterrupt):
                        with self.runner.record_run(run, workflow="test", inputs=[], parameters={}):
                            self.runner.run(["Rscript", "test.R"])
                process.terminate.assert_called_once()
                self.assertEqual(len(observations), 1 if state == "timeout" else 2)
                if state == "owned":
                    stop.assert_called_once_with("b" * 64)
                else:
                    stop.assert_not_called()
                stage, = self.record(name)["commands"]
                self.assertEqual(stage["status"], "interrupted")
                self.assertEqual(stage["container_cleanup"]["status"], expected)

    def test_interrupt_bounds_client_kill_wait_and_keeps_original_interrupt(self):
        self.inspection.side_effect = lambda *_: {"availability": "available", "owned": True,
                                                 "container_id": "a" * 64}
        run = self.layout.new_run_dir("test", "unresponsive-client")
        process = MagicMock()
        process.stdout.__iter__.side_effect = KeyboardInterrupt()
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired("client", 10),
                                    subprocess.TimeoutExpired("client", 5)]
        with redirect_stdout(self.output), patch(
            "newpat.experiments.runner.subprocess.Popen", return_value=process,
        ), patch.object(self.runner, "_stop_container", return_value={"status": "removed"}):
            with self.assertRaises(KeyboardInterrupt):
                with self.runner.record_run(run, workflow="test", inputs=[], parameters={}):
                    self.runner.run(["Rscript", "test.R"])
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual([call.kwargs["timeout"] for call in process.wait.call_args_list], [10, 5])
        record = self.record("unresponsive-client")
        self.assertEqual(record["status"], "interrupted")
        self.assertIn("client_cleanup_error", record["commands"][0])
        self.assertIn("non confermato", self.output.getvalue())

    def test_cancelled_runtime_probe_is_removed_and_recorded_before_return(self):
        run = self.layout.new_run_dir("test", "cancelled-probe")
        probe = "newpat-probe-cancel-test"
        handler = signal.getsignal(signal.SIGINT)

        def execute(command, **kwargs):
            if command[1] == "run":
                raise KeyboardInterrupt
            self.assertEqual(command, ["docker", "rm", "--force", "--volumes", probe])
            signal.raise_signal(signal.SIGINT)
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        with redirect_stdout(self.output), patch(
            "newpat.experiments.runner.subprocess.run", side_effect=execute,
        ), self.assertRaises(KeyboardInterrupt):
            with self.runner.record_run(run, workflow="test", inputs=[], parameters={}):
                self.runner._capture_process(["docker", "run", "--name", probe, "image"],
                                             container_name=probe)
        record = self.record("cancelled-probe")
        self.assertEqual(record["status"], "interrupted")
        self.assertEqual(record["commands"], [])
        self.assertEqual(record["checks"][0]["container_cleanup"]["status"], "removed")
        self.assertIsNotNone(record["checks"][0]["finished_at"])
        self.assertEqual(signal.getsignal(signal.SIGINT), handler)

    def test_interrupted_runner_can_start_a_new_run_and_keeps_latest_directory(self):
        self.assertIsNone(self.runner.last_run_dir)
        first = self.layout.new_run_dir("test", "first-interrupted")
        with redirect_stdout(self.output), self.assertRaises(KeyboardInterrupt):
            with self.runner.record_run(first, workflow="test", inputs=[], parameters={}):
                raise KeyboardInterrupt()
        self.assertEqual(self.runner.last_run_dir, first)
        second = self.layout.new_run_dir("test", "second-planned")
        self.runner.dry_run = True
        with redirect_stdout(self.output):
            with self.runner.record_run(second, workflow="test", inputs=[], parameters={}):
                self.runner.run(["Rscript", "test.R"])
        self.assertEqual(self.runner.last_run_dir, second)
        self.assertEqual(self.record("first-interrupted")["status"], "interrupted")
        self.assertEqual(self.record("second-planned")["status"], "planned")

    def test_changed_scientific_source_fails_before_runtime(self):
        run = self.layout.new_run_dir("test", "changed-source")
        (self.layout.project_dir / "scientific" / "test.R").write_text("changed\n")
        with redirect_stdout(self.output), patch.object(self.runner, "_prepare_runtime") as prepare:
            with self.assertRaisesRegex(ValidationError, "modificata"):
                with self.runner.record_run(run, workflow="test", inputs=[self.input], parameters={}):
                    self.fail("Must not enter execution")
        prepare.assert_not_called()
        self.assertEqual(self.record("changed-source")["status"], "failed")

    def test_engine_request_write_failure_is_recorded(self):
        panel = self.layout.data_dir / "panel.txt"
        panel.write_text("chr1\t100\t101\tAA\tCC\n")
        self.input.write_text("chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\nchr1\t100\t101\tAA\tCC\t95\t5\t0\n")
        with redirect_stdout(self.output), patch(
            "newpat.experiments.workflows._write_engine_request", side_effect=OSError("disk full")
        ), patch.object(self.runner, "_describe_bundled_engine"):
            with self.assertRaisesRegex(OSError, "disk full"):
                Workflows(self.layout, self.runner).contamination(
                    inputs=[self.input], panel=panel, run_name="copy-failed"
                )
        record = self.record("copy-failed")
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["commands"], [])

    def test_large_input_hash_policy_is_explicit(self):
        large = self.layout.data_dir / "large.bam"
        with large.open("wb") as handle:
            handle.truncate(HASH_LIMIT_BYTES + 1)
        evidence = file_evidence(large)
        self.assertIsNone(evidence["sha256"])
        self.assertIn("exceeds 16 MiB", evidence["hash_note"])
        self.assertEqual(evidence["size_bytes"], HASH_LIMIT_BYTES + 1)

    def test_existing_record_is_never_overwritten(self):
        run = self.layout.new_run_dir("test", "existing")
        (run / "run.json").write_text('{"status":"running"}')
        with self.assertRaises(FileExistsError):
            with self.runner.record_run(run, workflow="test", inputs=[], parameters={}):
                self.fail("Existing evidence must be preserved")
        self.assertEqual(self.record("existing")["status"], "running")


class RuntimeResolutionTests(unittest.TestCase):
    def test_resolves_requested_image_and_pins_compose_execution(self):
        layout = ProjectLayout(Path("."), Path("."), Path("data"), Path("runs"), Path("compose.yaml"))
        runner = DockerComposeRunner(layout, transport=DockerTransport())
        image_id = "sha256:" + "a" * 64
        answers = [
            "linux", '{"services":{"scientific":{"image":"test-runtime:tag"}}}',
            json.dumps({"id": image_id, "os": "linux", "architecture": "amd64"}),
            "R version example\nsamtools example",
        ]
        with patch.object(runner, "_capture", side_effect=answers) as capture:
            runner._prepare_runtime()
        self.assertEqual(runner._environment()["NEWPAT_RUNTIME_IMAGE"], image_id)
        self.assertEqual(capture.call_args_list[2].args[0][3], "test-runtime:tag")
        self.assertIn(image_id, capture.call_args_list[3].args[0])
        self.assertIn("--pull=never", capture.call_args_list[3].args[0])

    def test_rejects_windows_container_engine(self):
        layout = ProjectLayout(Path("."), Path("."), Path("data"), Path("runs"), Path("compose.yaml"))
        runner = DockerComposeRunner(layout, transport=DockerTransport())
        with patch.object(runner, "_capture", return_value="windows") as capture:
            with self.assertRaisesRegex(RuntimeExecutionError, "container Linux"):
                runner._prepare_runtime()
        self.assertEqual(capture.call_count, 1)


if __name__ == "__main__":
    unittest.main()
