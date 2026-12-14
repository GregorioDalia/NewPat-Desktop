"""Job lifecycle regressions with local records and a simulated engine."""
from contextlib import nullcontext
import json
from pathlib import Path
import threading
from unittest.mock import patch

from newpat.desktop.jobs import GuiRunner, JobManager
from newpat.desktop.lifecycle import RunObserver
from newpat.desktop.plan import prepare_analysis
from newpat.errors import DesktopMessageError, RuntimeExecutionError
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.tracking import read_run_metadata
from newpat.experiments.transport import DockerTransport, WslDockerTransport
from test_gui_service import GuiRuntimeFixture


class OfflineRunner(GuiRunner):
    def _prepare_runtime(self):
        pass

    def _record_resource_snapshot(self):
        pass

    def _describe_bundled_engine(self):
        self._image_id = "sha256:" + "1" * 64

    def _run_command(self, command, *, working_dir=None):
        output = self.last_run_dir / "output" / "workflow"
        output.mkdir()
        state = {"schema_version": 1, "interface": "workflow-plan-execution-v2",
                 "status": "succeeded", "steps": [
                     {**step, "status": "succeeded"}
                     for step in self._record.data["parameters"]["plan"]["steps"]
                 ]}
        (output / "workflow-state.json").write_text(json.dumps(state), encoding="utf-8")


class JobRecoveryTests(GuiRuntimeFixture):
    def test_record_while_hashing_identifies_backend_before_any_runtime_command(self):
        class CaptureRunner(OfflineRunner):
            def _hash_progress(self, path, completed, total):
                if completed:
                    saved.append(self._record.path.read_bytes())
                    raise KeyboardInterrupt

        saved = []
        manager = JobManager(runner_factory=CaptureRunner)
        job = manager.start(prepare_analysis(self.draft(), self.layout))
        result = manager.wait(job["id"], 10)
        self.assertEqual(result["status"], "interrupted", result)
        run = self.layout.runs_dir / result["run_id"]
        # Restore just the bytes that a crash during the first hash would have left.
        (run / "run.json").write_bytes(saved[0])
        record = read_run_metadata(run)
        self.assertEqual(record["status"], "preparing")
        self.assertEqual(record["commands"], [])
        self.assertEqual(record["transport"], {"backend": "native"})
        with patch("newpat.experiments.recovery._inspect", side_effect=AssertionError):
            for transport, expected in ((WslDockerTransport("Other"), "unknown"),
                                        (DockerTransport(), "interrupted")):
                observer = RunObserver(
                    lambda: self.layout, JobManager(), guard=nullcontext,
                    runner_factory=lambda layout: DockerComposeRunner(layout, transport=transport))
                observation = observer.inspect(run, record)
                self.assertEqual(observation["status"], expected)
                self.assertEqual(observation["can_remove"], expected == "interrupted")
            service = self.service(run_observer=observer)
            self.assertTrue(service.run_remove(run.name)["outputs_preserved"])
        self.assertEqual((run / "run.json").read_bytes(), saved[0])

    def test_final_log_errors_preserve_job_and_archive_outcomes(self):
        original_open = Path.open

        class Log:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.close()

            def write(self, text):
                if text.startswith(fail_at):
                    raise OSError(5, "I/O error", "private-folder/execution.log")
                return self.stream.write(text)

            def flush(self):
                self.stream.flush()

            def close(self):
                self.stream.close()
                if fail_at == "close":
                    raise OSError(5, "I/O error", "private-folder/execution.log")

        def guarded_open(path, mode="r", *args, **kwargs):
            stream = original_open(path, mode, *args, **kwargs)
            return Log(stream) if path.name == "execution.log" and mode == "x" else stream

        class FailingRunner(OfflineRunner):
            def _prepare_runtime(self):
                raise RuntimeExecutionError("runtime unavailable")

        for fail_at, factory, status in (
                ("succeeded:", OfflineRunner, "succeeded"),
                ("Resoconto:", OfflineRunner, "succeeded"),
                ("close", OfflineRunner, "succeeded"),
                ("failed:", FailingRunner, "failed"),
                ("close", FailingRunner, "failed")):
            with self.subTest(fail_at=fail_at, status=status), patch.object(Path, "open", guarded_open):
                manager = JobManager(runner_factory=factory)
                job = manager.start(prepare_analysis(self.draft(), self.layout))
                result = manager.wait(job["id"], 10)
                self.assertEqual(result["status"], status, result)
                self.assertIsNone(result["persistence_error"])
                self.assertEqual(result["error"], "runtime unavailable" if status == "failed" else None)
                record = read_run_metadata(self.layout.runs_dir / result["run_id"])
                self.assertIn("report", record)
                self.assertNotIn("report_error", record)
                archived = self.service(jobs=manager).call("runs.get", {"run_id": result["run_id"]})
                for source in (result, record, archived):
                    self.assertEqual(source["status"], status)
                    self.assertEqual(source["log_error"], "execution.log (OSError, errno 5)")

    def test_stop_worker_start_failure_can_be_retried_without_duplicate_stops(self):
        entered, stopped = threading.Event(), threading.Event()
        calls = []

        def block(runner, *_args, **_kwargs):
            entered.set()
            self.assertTrue(stopped.wait(8))
            raise RuntimeExecutionError("container stopped")

        def reconcile(runner, directory, *, stop=False):
            calls.append(stop)
            if stop:
                stopped.set()
            return {"backend_matches": True, "containers": [
                {"owned": True, "state": "running", "cleanup": {"status": "removed"} if stop else {}}
            ]}

        manager = JobManager(runner_factory=OfflineRunner, reconcile=reconcile)
        service = self.service(jobs=manager)
        with patch.object(DockerComposeRunner, "run", block):
            job_id = manager.start(prepare_analysis(self.draft(), self.layout))["id"]
            try:
                self.assertTrue(entered.wait(5))
                with patch.object(threading.Thread, "start", side_effect=RuntimeError("thread unavailable")):
                    with self.assertRaises(DesktopMessageError) as failed:
                        service.call("jobs.cancel", {"job_id": job_id})
                self.assertEqual(failed.exception.code, "stop_start_failed")
                active = manager.get(job_id)
                self.assertFalse(active["cancel_requested"])
                self.assertEqual(active["status"], "running")
                self.assertEqual(calls, [])
                self.assertTrue(manager.cancel(job_id)["cancel_requested"])
                with patch.object(threading.Thread, "start", side_effect=AssertionError("duplicate stop")):
                    manager.cancel(job_id)
                result = manager.wait(job_id, 7)
            finally:
                stopped.set()
                manager.wait(job_id, 5)
        self.assertEqual(calls, [False, True])
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(read_run_metadata(self.layout.runs_dir / result["run_id"])["status"], "interrupted")
