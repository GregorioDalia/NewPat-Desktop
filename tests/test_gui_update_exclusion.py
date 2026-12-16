"""Both sides of the update vs analysis race, without network or installers."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from newpat.desktop.jobs import JobManager
from newpat.desktop.plan import PreparedAnalysis
from newpat.errors import DesktopMessageError
from newpat.resources import analysis_session, ResourceLockBusy
from test_gui_job_recovery import OfflineRunner
from test_gui_service import GuiRuntimeFixture


class UpdateExclusionTests(GuiRuntimeFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(Path, "home", return_value=self.root))
        self.manager = JobManager(runner_factory=OfflineRunner)
        self.gui = self.service(jobs=self.manager)
        self.addCleanup(self.gui.release_handoff)
        self.token = self.gui.plan_preview(self.draft())["preview_id"]
        self.launch = self.enterContext(patch("newpat.update_handoff.begin_update"))
        self.offer = Mock()
        self.offer.asset.platform = "linux-x86_64"
        self.package = self.enterContext(patch.object(
            self.gui, "_downloaded_update", return_value=(self.offer, self.root / "sample.deb")))

    def rejected(self, code, method, **params):
        with self.assertRaises(DesktopMessageError) as error:
            self.gui.call(method, params)
        self.assertEqual(error.exception.code, code)

    def test_analysis_owns_the_slot_from_input_check_until_completion(self):
        entered, release, running, finish = (Event() for _ in range(4))
        verify = PreparedAnalysis.assert_inputs_unchanged
        command = OfflineRunner._run_command

        def delayed_check(prepared):
            entered.set()
            self.assertTrue(release.wait(10))
            verify(prepared)

        def delayed_engine(runner, *args, **kwargs):
            running.set()
            self.assertTrue(finish.wait(10))
            return command(runner, *args, **kwargs)

        def check_blocked():
            self.rejected("update_after_run", "updates.download", offer_id="a")
            self.rejected("update_after_run", "updates.reveal", offer_id="a")
            self.rejected("update_after_run", "updates.install", offer_id="a", confirmed=True)
            self.launch.assert_not_called()
            self.package.assert_not_called()

        with (patch.object(PreparedAnalysis, "assert_inputs_unchanged", delayed_check),
              patch.object(OfflineRunner, "_run_command", delayed_engine),
              ThreadPoolExecutor(1) as pool):
            future = pool.submit(self.gui.analysis_start, self.token)
            try:
                self.assertTrue(entered.wait(5))
                self.assertFalse(self.manager.active()["active"])
                check_blocked()
                release.set()
                job = future.result(5)
                self.assertTrue(running.wait(5))
                check_blocked()
            finally:
                release.set()
                finish.set()
            self.assertEqual(self.manager.wait(job["id"], 10)["status"], "succeeded")
        self.launch.return_value = True
        self.assertTrue(self.gui.updates_install("a", confirmed=True)["close_required"])

    def test_another_client_cannot_update_while_first_worker_is_starting(self):
        entered, release = Event(), Event()

        def wait_before_runner(*args):
            entered.set()
            self.assertTrue(release.wait(10))
            return OfflineRunner(*args)

        other = self.service(jobs=JobManager(runner_factory=OfflineRunner))
        self.manager._runner_factory = wait_before_runner
        first = self.gui.analysis_start(self.token)
        try:
            self.assertTrue(entered.wait(5))
            second = self.gui.analysis_start(self.gui.plan_preview(self.draft())["preview_id"])
            self.assertEqual(second["status"], "queued")
            self.manager.cancel(second["id"])
            with self.assertRaises(DesktopMessageError) as error:
                other.updates_install("a", confirmed=True)
            self.assertEqual(error.exception.code, "update_runtime_busy")
        finally:
            release.set()
        self.assertEqual(self.manager.wait(first["id"], 10)["status"], "succeeded")
        with self.assertRaises(DesktopMessageError) as error:
            other.updates_install("a", confirmed=True)
        self.assertEqual(error.exception.code, "update_download_first")

    def test_failed_release_warns_without_losing_completed_result(self):
        lease = Mock()
        lease.__enter__ = Mock()
        lease.__exit__ = Mock(side_effect=OSError("release failed"))
        with patch("newpat.desktop.service.analysis_reservation", return_value=lease):
            first = self.gui.analysis_start(self.token)
        result = self.manager.wait(first["id"], 10)
        self.assertEqual(result["status"], "succeeded")
        self.assertTrue(result["admission_warning"])
        self.assertFalse(self.manager.active()["active"])

    def test_update_blocks_analysis_during_verification_and_after_handoff(self):
        entered, release = Event(), Event()

        def during_verification(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(10))
            return True

        self.launch.side_effect = during_verification
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.gui.updates_install, "a", confirmed=True)
            try:
                self.assertTrue(entered.wait(5))
                self.rejected("analysis_after_update", "analysis.start", preview_id=self.token)
                with self.assertRaises(ResourceLockBusy), analysis_session():
                    self.fail("A concurrent client entered during verification")
            finally:
                release.set()
            self.assertTrue(future.result(5)["close_required"])
        self.rejected("analysis_after_update", "analysis.start", preview_id=self.token)
        self.assertEqual(self.manager.list(), [])

    def test_other_session_waits_for_actual_close_and_can_reuse_its_preview(self):
        other = self.service(jobs=JobManager(runner_factory=OfflineRunner))
        token = other.plan_preview(self.draft())["preview_id"]
        self.launch.return_value = True
        self.assertTrue(self.gui.updates_install("a", confirmed=True)["close_required"])
        with self.assertRaises(DesktopMessageError) as error:
            other.analysis_start(token)
        self.assertEqual(error.exception.code, "analysis_runtime_busy")
        self.assertEqual(other.jobs.list(), [])
        self.gui.release_handoff()
        job = other.analysis_start(token)
        self.assertEqual(other.jobs.wait(job["id"], 10)["status"], "succeeded")

    def test_busy_runtime_and_declined_update_preserve_the_preview(self):
        with analysis_session():
            self.rejected("update_runtime_busy", "updates.install", offer_id="a", confirmed=True)
        self.launch.assert_not_called()

        def decline(*args, **kwargs):
            self.rejected("analysis_after_update", "analysis.start", preview_id=self.token)
            return False

        self.launch.side_effect = decline
        self.assertFalse(self.gui.updates_install("a", confirmed=True)["close_required"])
        job = self.gui.analysis_start(self.token)
        self.assertEqual(self.manager.wait(job["id"], 10)["status"], "succeeded")
