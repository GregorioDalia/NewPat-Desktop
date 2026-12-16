"""Job lifecycle regressions with local records and a simulated engine."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import io
import json
from pathlib import Path
import threading
from unittest.mock import Mock, patch

from newpat.desktop.app import DesktopApplication
from newpat.desktop.jobs import GuiRunner, JobManager
from newpat.desktop.lifecycle import RunObserver
from newpat.desktop.plan import PreparedAnalysis, prepare_analysis
from newpat.errors import DesktopMessageError, RuntimeExecutionError, ValidationError
from newpat.experiments.result_receipts import check_receipt, receipt_database
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.tracking import read_run_metadata
from newpat.experiments.transport import DockerTransport, WslDockerTransport
from newpat.preferences import settings_file_lock
from test_gui_service import GuiRuntimeFixture, write_completed_calls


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
        write_completed_calls(output, self._record.data["parameters"]["plan"]["steps"])


class JobRecoveryTests(GuiRuntimeFixture):
    def test_native_close_during_file_check_prevents_pending_and_later_launches(self):
        for host_failure in (False, True):
            with self.subTest(host_failure=host_failure):
                self._close_during_input_verification(host_failure)

    def _close_during_input_verification(self, host_failure):
        checking, release = threading.Event(), threading.Event()
        manager = JobManager(runner_factory=OfflineRunner)
        service = self.service(jobs=manager)
        app = DesktopApplication(host=Mock(), service=service)
        self.addCleanup(app.server.close)
        tokens = [service.plan_preview(self.draft())["preview_id"] for _ in range(2)]
        verify = PreparedAnalysis.assert_inputs_unchanged

        def delayed(prepared):
            checking.set()
            self.assertTrue(release.wait(10))
            verify(prepared)

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(
                PreparedAnalysis, "assert_inputs_unchanged", delayed):
            start = pool.submit(app.call, "analysis.start", {"preview_id": tokens[0]})
            try:
                self.assertTrue(checking.wait(5))
                if host_failure:
                    app.host.run_window.side_effect = RuntimeError("native view lost")
                    with self.assertRaisesRegex(RuntimeError, "native view lost"):
                        app.run()
                else:
                    self.assertTrue(app.on_close())
            finally:
                release.set()
            with self.assertRaises(DesktopMessageError) as pending:
                start.result(timeout=5)
        with self.assertRaises(DesktopMessageError) as later:
            service.analysis_start(tokens[1])
        self.assertEqual(pending.exception.code, "session_closed")
        self.assertEqual(later.exception.code, "session_closed")
        self.assertEqual(manager.list(), [])
        app.host.confirm.assert_not_called()

    @contextmanager
    def _active_window(self):
        entered, release = threading.Event(), threading.Event()

        class PausedRunner(OfflineRunner):
            def _prepare_runtime(self):
                entered.set()
                if not release.wait(10):
                    raise TimeoutError

        manager = JobManager(runner_factory=PausedRunner, reconcile=lambda *_a, **_kw: {"containers": []})
        service = self.service(jobs=manager)
        app = DesktopApplication(host=Mock(), service=service)
        self.addCleanup(app.server.close)
        first = service.analysis_start(service.plan_preview(self.draft())["preview_id"])
        try:
            self.assertTrue(entered.wait(5))
            yield app, first["id"], release
        finally:
            release.set()
            for row in manager.active()["jobs"]:
                manager.wait(row["id"], 10)

    def test_native_close_covers_jobs_submitted_during_the_prompt_only_after_confirmation(self):
        for confirmed in (True, False):
            with self.subTest(confirmed=confirmed), self._active_window() as (app, first, release):
                manager = app.service.jobs
                token = app.service.plan_preview(self.draft())["preview_id"]
                queued = []

                def answer(*_args):
                    queued.append(app.service.analysis_start(token))
                    return confirmed

                app.host.confirm.side_effect = answer
                self.assertFalse(app.on_close())
                self.assertEqual(queued[0]["status"], "queued")
                release.set()
                expected = "interrupted" if confirmed else "succeeded"
                self.assertEqual(manager.wait(first, 5)["status"], expected)
                second = manager.wait(queued[0]["id"], 5)
                self.assertEqual(second["status"], expected)
                self.assertEqual(second["run_id"] is None, confirmed)
                self.assertTrue(app.on_close())

    def test_confirmed_stop_invalidates_inflight_preflight_but_allows_a_fresh_submission_after_stop(self):
        checking, resume = threading.Event(), threading.Event()
        with self._active_window() as (app, first, release):
            service, manager = app.service, app.service.jobs
            tokens = [service.plan_preview(self.draft())["preview_id"] for _ in range(3)]
            verify = service._verify_calling_source

            def delayed(prepared):
                checking.set()
                self.assertTrue(resume.wait(10))
                verify(prepared)

            app.host.confirm.return_value = True
            with ThreadPoolExecutor(max_workers=1) as pool:
                with patch.object(service, "_verify_calling_source", side_effect=delayed):
                    pending = pool.submit(service.analysis_start, tokens[0])
                    self.assertTrue(checking.wait(5))
                try:
                    self.assertFalse(app.on_close())
                    with self.assertRaises(DesktopMessageError) as during:
                        service.analysis_start(tokens[1])
                    self.assertEqual(during.exception.code, "session_closed")
                    release.set()
                    self.assertEqual(manager.wait(first, 5)["status"], "interrupted")
                finally:
                    resume.set()
                with self.assertRaises(DesktopMessageError) as late:
                    pending.result(timeout=5)
                self.assertEqual(late.exception.code, "session_closed")
            self.assertEqual([row["id"] for row in manager.list()], [first])
            fresh = service.analysis_start(tokens[2])
            self.assertEqual(manager.wait(fresh["id"], 5)["status"], "succeeded")
            self.assertTrue(app.on_close())

    def test_failed_cancel_at_native_close_keeps_analyses_visible_and_retryable(self):
        with self._active_window() as (app, first, release):
            service, manager = app.service, app.service.jobs
            app.host.confirm.return_value = True
            second = service.analysis_start(service.plan_preview(self.draft())["preview_id"])["id"]
            with patch.object(threading.Thread, "start", side_effect=RuntimeError("thread unavailable")):
                self.assertFalse(app.on_close())
            self.assertIn("riprova", app.host.notify.call_args.args[1])
            self.assertFalse(manager.get(first)["cancel_requested"])
            self.assertEqual(manager.get(second)["status"], "interrupted")
            self.assertFalse(app.on_close())
            self.assertTrue(manager.get(first)["cancel_requested"])
            release.set()
            self.assertEqual(manager.wait(first, 5)["status"], "interrupted")
            self.assertTrue(app.on_close())

    def test_successful_process_requires_verified_workflow_before_receipt_and_log(self):
        class InconsistentEngine(OfflineRunner):
            def _run_command(self, command, **kwargs):
                super()._run_command(command, **kwargs)
                path = self.last_run_dir / "output" / "workflow" / "workflow-state.json"
                state = json.loads(path.read_bytes())
                step, = state["steps"]
                tables = step["artifacts"]["dnp-tables"]
                first = path.parent / tables[0]["path"]
                if fault == "mismatch":
                    step["status"] = "failed"
                elif fault == "exit":
                    state["exit_code"] = 2
                elif fault == "step_exit":
                    step["exit_code"] = False
                elif fault == "missing":
                    first.unlink()
                elif fault == "changed":
                    first.write_bytes(first.read_bytes().replace(b"0/0", b"1/1"))
                elif fault == "missing_entry":
                    first.unlink()
                    tables.pop(0)
                elif fault == "empty":
                    step["artifacts"].clear()
                elif fault == "duplicate":
                    tables[0]["path"] = tables[1]["path"]
                elif fault == "no_digest":
                    del tables[0]["sha256"]
                elif fault == "wrong_scope":
                    tables[0]["path"] = "steps/other/output/foreign.tsv"
                    foreign = path.parent / tables[0]["path"]
                    foreign.parent.mkdir(parents=True)
                    foreign.write_bytes(first.read_bytes())
                elif fault == "nested":
                    step["artifacts"]["plots"] = [dict(tables[0], sha256="0" * 64)]
                elif fault != "truncated":
                    state["status"] = fault
                path.write_text("{" if fault == "truncated" else json.dumps(state), encoding="utf-8")

        manager = JobManager(runner_factory=InconsistentEngine)
        for fault in ("truncated", "running", "failed", "cancelled", "mismatch", "exit", "step_exit",
                      "missing", "changed", "missing_entry", "empty", "duplicate", "no_digest", "wrong_scope", "nested"):
            with self.subTest(fault=fault):
                job = manager.start(prepare_analysis(self.draft(), self.layout))
                result = manager.wait(job["id"], 10)
                run = self.layout.runs_dir / result["run_id"]
                archive = self.service().call("runs.get", {"run_id": run.name})
                self.assertEqual(result["error_code"], "unverified")
                for row in (result, read_run_metadata(run), archive):
                    self.assertEqual(row["status"], "failed")
                receipt = check_receipt(receipt_database(self.layout.data_dir), run, read_run_metadata(run))
                self.assertEqual(receipt, (True, "receipt"))
                log = (run / "execution.log").read_text(encoding="utf-8")
                self.assertIn("failed: RuntimeExecutionError", log)
                self.assertNotIn("succeeded: analysis", log)
                self.assertTrue(any(w["code"] == "archive.integrity" for w in archive["warnings"]))

    def test_lost_access_after_verified_outcome_does_not_reclassify_finished_job(self):
        class LaterFailure(OfflineRunner):
            def _write_run_report(self, record):
                nonlocal state
                state = record.run_dir / "output/workflow/workflow-state.json"
                state.rename(state.with_suffix(".offline"))

        state = None
        manager = JobManager(runner_factory=LaterFailure)
        result = manager.wait(manager.start(prepare_analysis(self.draft(), self.layout))["id"], 10)
        self.assertEqual(result["status"], "succeeded")
        service = self.service()
        run = self.layout.runs_dir / result["run_id"]
        record = read_run_metadata(run)
        self.assertEqual(service.run_observer.inspect(run, record)["status"], "unreadable")
        state.with_suffix(".offline").rename(state)
        archive = service.call("runs.get", {"run_id": result["run_id"]})
        self.assertEqual(archive["status"], "succeeded")
        self.assertEqual(check_receipt(receipt_database(self.layout.data_dir), run, record), (True, None))

    def test_unavailable_inventory_preserves_status_and_blocks_unverified_results(self):
        for status, error in (("succeeded", None),
                              ("failed", RuntimeExecutionError("runtime failed", code="runtime_unavailable")),
                              ("interrupted", KeyboardInterrupt("cancelled"))):
            with self.subTest(status=status):
                self._unavailable_inventory(status, error)

    def _unavailable_inventory(self, status, error):
        inventory = None

        class UnreadableOutput(OfflineRunner):
            def _run_command(self, command, **kwargs):
                nonlocal inventory
                super()._run_command(command, **kwargs)
                inventory = self.last_run_dir / "output" / "workflow" / "workflow-state.json"
                if error is not None:
                    raise error

        def deny_inventory(operation):
            def guarded(path, *args, **kwargs):
                if path == inventory:
                    raise PermissionError(13, "Permission denied", str(path))
                return operation(path, *args, **kwargs)
            return guarded

        manager = JobManager(runner_factory=UnreadableOutput)
        with (patch.object(Path, "stat", deny_inventory(Path.stat)),
              patch.object(Path, "open", deny_inventory(Path.open))):
            job = manager.start(prepare_analysis(self.draft(), self.layout))
            result = manager.wait(job["id"], 10)
        self.assertTrue(result["finished_at"])
        self.assertTrue(inventory.is_file())
        record = read_run_metadata(self.layout.runs_dir / result["run_id"])
        # Access has returned, but an unverified inventory cannot become trusted.
        archive = self.service().call("runs.get", {"run_id": result["run_id"]})
        for row in (result, record, archive):
            self.assertEqual(row["status"], status if error else "failed")
            self.assertTrue(row["finished_at"])
        self.assertEqual(record["error"], archive["error"])
        self.assertEqual(result["error"], record["error"]["message"])
        self.assertEqual(result["error_code"], record["error"]["code"])
        if error is None:
            self.assertEqual(result["error_code"], "unverified")
            self.assertIn("Permission denied", result["error"])
        else:
            self.assertEqual(result["error"], str(error))
            self.assertEqual(result["error_code"], "interrupted" if status == "interrupted" else "runtime_unavailable")
        self.assertTrue(any(w["code"] == "archive.integrity" for w in archive["warnings"]))

    def test_unavailable_receipt_database_preserves_verified_execution(self):
        manager = JobManager(runner_factory=OfflineRunner)
        with patch("newpat.experiments.result_receipts.record_receipt", side_effect=OSError("disk full")):
            job = manager.start(prepare_analysis(self.draft(), self.layout))
            result = manager.wait(job["id"], 10)
        archive = self.service().call("runs.get", {"run_id": result["run_id"]})
        self.assertEqual(result["status"], "succeeded")
        self.assertIsNone(result["error"])
        self.assertEqual(archive["status"], "succeeded")
        self.assertTrue(any(w["code"] == "archive.integrity" for w in archive["warnings"]))

    def test_log_open_failure_finishes_the_initial_record(self):
        original_open = Path.open

        def guarded_open(path, mode="r", *args, **kwargs):
            if path.name == "execution.log" and mode == "x":
                raise PermissionError(13, "Permission denied", str(path))
            return original_open(path, mode, *args, **kwargs)

        manager = JobManager(runner_factory=OfflineRunner)
        with patch.object(Path, "open", guarded_open), patch.object(OfflineRunner, "_prepare_runtime") as start:
            job = manager.start(prepare_analysis(self.draft(), self.layout))
            result = manager.wait(job["id"], 5)
        start.assert_not_called()
        run = self.layout.runs_dir / result["run_id"]
        record = read_run_metadata(run)
        archived = self.service().call("runs.get", {"run_id": result["run_id"]})
        self.assertTrue(record["finished_at"])
        self.assertEqual(record["error"]["type"], "PermissionError")
        self.assertEqual(record["error"]["message"], result["error"])
        for source in (result, record, archived):
            self.assertEqual(source["status"], "failed")
            self.assertEqual(source["log_error"], "execution.log (PermissionError, errno 13)")

    def test_unconfirmed_container_stop_preserves_reservation_and_warns_in_activity(self):
        class TrackedRunner(OfflineRunner):
            def _record_resource_snapshot(self):
                self._admission.try_admit(1, 1024, self.options, lambda *_: True)

            def _run_command(self, command, *, working_dir=None):
                self._record.data["commands"].append({
                    "started_at": "2026-12-15T20:00:00Z", "status": "succeeded",
                    "container_cleanup": {"status": cleanup},
                })
                super()._run_command(command, working_dir=working_dir)

        for cleanup in ("removed", "stopped", "absent", "not_confirmed"):
            with self.subTest(cleanup=cleanup):
                manager = JobManager(runner_factory=TrackedRunner)
                job = manager.start(prepare_analysis(self.draft(), self.layout))
                result = manager.wait(job["id"], 5)
                self.assertEqual(result["status"], "succeeded")
                self.assertEqual(result["admission_warning"], cleanup == "not_confirmed")
                ticket = manager._get(job["id"]).runner._admission.path
                self.assertEqual(ticket.exists(), cleanup == "not_confirmed")

    def test_resource_release_warning_does_not_replace_a_terminal_outcome(self):
        for session_lock in (False, True):
            with self.subTest(session_lock=session_lock):
                self._check_release_failure(session_lock)

    def _check_release_failure(self, session_lock):
        @contextmanager
        def session(_home, _backend, *, exclusive):
            yield
            raise OSError("session lock release failed")

        def guarded_lock(path):
            if path.name == "admission" and releasing:
                raise ValidationError("admission lock busy")
            return settings_file_lock(path)

        class CompletingRunner(OfflineRunner):
            def _run_command(self, command, *, working_dir=None):
                nonlocal releasing
                releasing = True
                if cause:
                    raise cause
                super()._run_command(command, working_dir=working_dir)

        for cause, status in (
                (None, "succeeded"), (KeyboardInterrupt("stop"), "interrupted"),
                (RuntimeExecutionError("runtime unavailable", code="runtime_unavailable"), "failed")):
            releasing = False
            guard = (patch("newpat.resources._resource_lock", session) if session_lock else
                     patch("newpat.desktop.admission.settings_file_lock", guarded_lock))
            with self.subTest(status=status), guard:
                manager = JobManager(runner_factory=CompletingRunner)
                job = manager.start(prepare_analysis(self.draft(), self.layout))
                result = manager.wait(job["id"], 5)
                archived = self.service().call("runs.get", {"run_id": result["run_id"]})
                self.assertEqual(result["status"], status)
                self.assertEqual(archived["status"], status)
                self.assertEqual(result["error"], str(cause) if cause else None)
                self.assertEqual(result["error_code"], (archived["error"] or {}).get("code"))
                self.assertTrue(result["admission_warning"])
                self.assertFalse(manager.active()["active"])

    def test_resource_registration_failure_still_prevents_starting_the_engine(self):
        manager = JobManager(runner_factory=OfflineRunner)
        with patch("newpat.desktop.admission.settings_file_lock", side_effect=ValidationError("busy")), \
                patch.object(OfflineRunner, "_prepare_runtime") as start:
            job = manager.start(prepare_analysis(self.draft(), self.layout))
            result = manager.wait(job["id"], 5)
        start.assert_not_called()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "busy")
        self.assertEqual(result["error_code"], "admission_failed")
        self.assertFalse(result["admission_warning"])
        self.assertIsNone(result["run_id"])
        service = self.service(jobs=manager)
        with self.assertRaises(DesktopMessageError) as error:
            service.job_result_id(job["id"])
        self.assertEqual(error.exception.code, "results_pending")
        self.assertEqual(service.call("runs.list")["total"], 0)
        self.assertTrue(service.job_remove(job["id"])["removed"])

    def test_preparing_record_is_only_published_under_the_execution_lock(self):
        paused, resume, locked, finish = (threading.Event() for _ in range(4))

        class SlowStart(OfflineRunner):
            @contextmanager
            def _analysis_session(self):
                paused.set()
                if not resume.wait(10):
                    raise TimeoutError
                with super()._analysis_session():
                    yield

            def _prepare_runtime(self):
                locked.set()
                if not finish.wait(10):
                    raise TimeoutError

        manager = JobManager(runner_factory=SlowStart)
        observer = self.service()
        job_id = manager.start(prepare_analysis(self.draft(), self.layout))["id"]
        try:
            self.assertTrue(paused.wait(5))
            self.assertIsNone(manager.get(job_id)["run_id"])
            self.assertEqual(observer.call("runs.list")["total"], 0)
            self.assertFalse(list(self.layout.runs_dir.glob("*/run.json")))
            resume.set()
            self.assertTrue(locked.wait(5))
            key = manager.get(job_id)["run_id"]
            self.assertTrue(key)
            record = read_run_metadata(self.layout.runs_dir / key)
            self.assertEqual(record["status"], "preparing")
            self.assertEqual(manager.get(job_id)["run_uuid"], record["run_id"])
            self.assertEqual(self.service(jobs=manager).job_result_id(job_id)["run_id"], key)
            with self.assertRaises(ValidationError):
                observer.run_remove(key)
        finally:
            resume.set()
            finish.set()
            result = manager.wait(job_id, 10)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(self.service().call("runs.list")["total"], 1)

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
        self.assertEqual(record["transport"], DockerTransport().metadata)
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

    def test_cancellation_between_verification_and_process_creation_never_launches(self):
        self.enterContext(patch("newpat.experiments.tracking.platform.platform", return_value="test"))
        for point in ("native_check", "launch"):
            entered, release = threading.Event(), threading.Event()

            def pause():
                entered.set()
                if not release.wait(5):
                    raise TimeoutError

            class Delayed(OfflineRunner):
                _run_command = DockerComposeRunner._run_command

                def _check_native_target(self, measured=None):
                    if point == "native_check":
                        pause()

                def _start_command(self, stage):
                    if point == "launch":
                        pause()
                    return super()._start_command(stage)

            with self.subTest(point=point), patch("subprocess.Popen") as launch:
                manager = JobManager(runner_factory=Delayed)
                job_id = manager.start(prepare_analysis(self.draft(), self.layout))["id"]
                try:
                    self.assertTrue(entered.wait(5))
                    self.assertTrue(manager.cancel(job_id)["cancel_requested"])
                finally:
                    release.set()
                    result = manager.wait(job_id, 5)
                launch.assert_not_called()
                self.assertEqual(result["status"], "interrupted")
                self.assertFalse(result["admission_warning"])
                self.assertFalse(manager._get(job_id).runner._admission.path.exists())
                record = read_run_metadata(self.layout.runs_dir / result["run_id"])
                self.assertEqual(record["status"], "interrupted")
                self.assertFalse(any(c["started_at"] for c in record["commands"]))

    def test_late_stop_during_cleanup_preserves_observed_failure(self):
        self.enterContext(patch("newpat.experiments.tracking.platform.platform", return_value="test"))
        for code, expected in ((137, "oom_confirmed"), (17, "failed")):
            entered, release = threading.Event(), threading.Event()

            class Delayed(OfflineRunner):
                _run_command = DockerComposeRunner._run_command

                def _stop_container(self, name):
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError
                    return {"status": "removed"}

            process = Mock(stdout=io.StringIO(""))
            process.poll.return_value = process.wait.return_value = code
            observed = {"owned": True, "availability": "available", "container_id": "a" * 64,
                        "state": {"status": "exited", "exit_code": code, "oom_killed": code == 137}}
            with (self.subTest(code=code), patch("subprocess.Popen", return_value=process),
                  patch("newpat.experiments.runner.inspect_container", return_value=observed)):
                manager = JobManager(runner_factory=Delayed)
                job_id = manager.start(prepare_analysis(self.draft(), self.layout))["id"]
                try:
                    self.assertTrue(entered.wait(5))
                    result = manager.cancel(job_id)
                    self.assertEqual(result["status"], "finalizing")
                    self.assertFalse(result["cancel_requested"])
                finally:
                    release.set()
                    result = manager.wait(job_id, 5)
                record = read_run_metadata(self.layout.runs_dir / result["run_id"])
                self.assertEqual((result["status"], result["error_code"]), ("failed", expected))
                self.assertEqual((record["status"], record["error"]["code"]), ("failed", expected))
                command, = record["commands"]
                self.assertEqual(command["status"], "failed")
                self.assertEqual(command["container_diagnostics"]["diagnosis"]["kind"], expected)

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
