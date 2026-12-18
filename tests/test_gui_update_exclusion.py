"""Both sides of the update vs analysis race, without network or installers."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from threading import Event
from unittest.mock import ANY, Mock, patch

from newpat.desktop.admission import DesktopAdmission
from newpat.desktop.jobs import JobManager
from newpat.desktop.plan import PreparedAnalysis
from newpat.errors import DesktopMessageError, RuntimeExecutionError
from newpat.experiments.options import ExecutionOptions
from newpat.experiments.transport import WslDockerTransport
from newpat.resources import analysis_session, ResourceLockBusy, update_session
from test_gui_job_recovery import OfflineRunner
from test_gui_service import GuiRuntimeFixture


class UpdateExclusionTests(GuiRuntimeFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(Path, "home", return_value=self.root))
        self.enterContext(patch.dict(os.environ, NEWPAT_BACKEND="native"))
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

    def orphan(self, runtime=None):
        ticket = DesktopAdmission(runtime or {"backend": "native"}, "previous")
        with ticket.registration():
            self.assertIsNotNone(ticket.try_admit(4, 4096, ExecutionOptions(cpus=1), None, daemon_id="alpha"))
            ticket.unconfirmed_cleanup = True
        return ticket

    def test_orphan_blocks_all_update_actions_until_two_spaced_idle_observations(self):
        ticket = self.orphan()
        original = ticket.path.read_bytes()
        with (patch("newpat.desktop.admission.subprocess.run") as inspect,
              patch("newpat.desktop.admission.time") as clock):
            inspect.return_value.stdout = b"container"
            self.rejected("update_runtime_busy", "updates.download", offer_id="a")
            command = inspect.call_args.args[0]
            self.assertIn("label=com.docker.compose.project=newpat-previous", command)
            self.assertIn("status=created", command)
            self.assertIn("status=paused", command)
            inspect.side_effect = OSError("runtime offline")
            self.rejected("update_runtime_busy", "updates.reveal", offer_id="a")
            clock.sleep.assert_not_called()
            inspect.side_effect = [Mock(stdout=b""), Mock(stdout=b"alpha"), Mock(stdout=b"container")]
            self.rejected("update_runtime_busy", "updates.install", offer_id="a", confirmed=True)
            self.assertEqual(ticket.path.read_bytes(), original)
            self.package.assert_not_called()
            self.launch.assert_not_called()
            clock.sleep.assert_called_once_with(2.0)

            def idle(*args, **kwargs):
                with self.assertRaises(ResourceLockBusy), analysis_session():
                    self.fail("An analysis entered between runtime observations")
                with self.assertRaises(ResourceLockBusy), DesktopAdmission({"backend": "native"}, "new").registration():
                    self.fail("A new reservation entered while checking the previous one")
                return Mock(stdout=b"alpha" if "info" in args[0] else b"")

            inspect.reset_mock()
            inspect.side_effect = idle
            self.launch.return_value = True
            self.assertTrue(self.gui.updates_install("a", confirmed=True)["close_required"])
            self.assertEqual(inspect.call_count, 4)
            self.assertFalse(ticket.path.exists())
            self.assertFalse(ticket.path.with_suffix(".daemon").exists())
            self.launch.assert_called_once()

    def test_repointed_native_context_does_not_retire_a_running_reservation(self):
        ticket = DesktopAdmission({"backend": "native"}, "previous")
        with ticket.registration():
            self.assertIsNotNone(ticket.try_admit(4, 4096, ExecutionOptions(), None, daemon_id="alpha"))
            ticket.unconfirmed_cleanup = True
        original = ticket.path.read_bytes()
        empty, alpha, beta = Mock(stdout=b""), Mock(stdout=b"alpha\n"), Mock(stdout=b"beta\n")
        with (patch("newpat.desktop.admission.subprocess.run") as inspect,
              patch("newpat.desktop.admission.time.sleep")):
            for observations in ([empty, beta], [empty, alpha, empty, beta], [empty, OSError()]):
                inspect.side_effect = observations
                self.rejected("update_runtime_busy", "updates.install", offer_id="a", confirmed=True)
                self.assertEqual(inspect.call_args.args[0], ["docker", "info", "--format", "{{.ID}}"])
                self.assertEqual(ticket.path.read_bytes(), original)
                self.launch.assert_not_called()
            inspect.side_effect = [empty, alpha, empty, alpha]
            self.launch.return_value = True
            self.assertTrue(self.gui.updates_install("a", confirmed=True)["close_required"])
            self.assertFalse(ticket.path.exists())
            self.launch.assert_called_once()

    def test_damaged_native_grant_never_uses_another_daemons_empty_listing(self):
        for fault in ("missing-field", "legacy", "truncated", "deleted", "preparing"):
            with self.subTest(fault=fault), patch("newpat.desktop.admission.subprocess.run") as inspect, \
                    patch("newpat.desktop.admission.time.sleep"):
                ticket = self.orphan()
                backup = ticket.path.with_suffix(".daemon")
                self.assertEqual(json.loads(backup.read_bytes()), "alpha")
                if fault == "deleted":
                    ticket.path.unlink()
                elif fault == "truncated":
                    ticket.path.write_bytes(b"{")
                elif fault == "preparing":
                    ticket.path.write_bytes(b'{"state":"preparing"}')
                else:
                    data = json.loads(ticket.path.read_bytes())
                    del data["participants"]
                    ticket.path.write_text(json.dumps(data))
                    if fault == "legacy":
                        backup.unlink()
                empty, alpha, beta = Mock(stdout=b""), Mock(stdout=b"alpha"), Mock(stdout=b"beta")
                inspect.side_effect = [empty, beta]
                self.rejected("update_runtime_busy", "updates.install", offer_id="a", confirmed=True)
                self.assertEqual(inspect.call_args.args[0], ["docker", "info", "--format", "{{.ID}}"])
                self.launch.assert_not_called()
                self.assertEqual(ticket.path.exists(), fault != "deleted")
                self.assertEqual(backup.exists(), fault != "legacy")
                inspect.side_effect = [empty, alpha, empty, alpha]
                with update_session():
                    self.assertFalse(ticket.path.exists())
                    self.assertFalse(backup.exists())
                    with self.assertRaises(ResourceLockBusy), ticket.registration():
                        self.fail("A new client entered during the update")

    def test_missing_conflicting_or_changed_identity_blocks_reclamation(self):
        ticket = self.orphan()
        backup = ticket.path.with_suffix(".daemon")
        with patch("newpat.desktop.admission._project_idle", return_value=True) as idle, \
                patch("newpat.desktop.admission.time.sleep") as delay:
            delay.side_effect = lambda _: backup.write_text('"beta"')
            self.rejected("update_runtime_busy", "updates.install", offer_id="a", confirmed=True)
            idle.assert_called_with(ANY, "previous", daemon_id="alpha")
            self.assertTrue(ticket.path.is_file())
            idle.reset_mock()
            self.rejected("update_runtime_busy", "updates.install", offer_id="a", confirmed=True)
            ticket.path.write_bytes(b"{")
            backup.unlink()
            self.rejected("update_runtime_busy", "updates.install", offer_id="a", confirmed=True)
            idle.assert_not_called()
            self.assertEqual(ticket.path.read_bytes(), b"{")

    def test_different_daemons_can_be_reconciled_one_at_a_time_before_update(self):
        first = self.orphan()
        with patch.dict(os.environ, DOCKER_CONTEXT="lab"):
            second = DesktopAdmission({"backend": "native"}, "second")
            with second.registration():
                for _ in range(2):
                    grant = second.try_admit(4, 4096, ExecutionOptions(), lambda *_a, **_kw: False, daemon_id="beta")
                self.assertIsNotNone(grant)
                second.unconfirmed_cleanup = True
        # The second daemon also has a granted ticket after the first client exited.
        with patch("newpat.desktop.admission._project_idle") as idle, patch("newpat.desktop.admission.time.sleep"):
            idle.side_effect = lambda *args, daemon_id: daemon_id == active
            active = "alpha"
            with self.assertRaises(ResourceLockBusy), update_session():
                self.fail("An unverified second daemon must veto the update")
            self.assertFalse(first.path.exists())
            self.assertTrue(second.path.exists())
            active = "beta"
            with update_session():
                self.assertFalse(second.path.exists())

    def test_waiter_preserves_the_damaged_grant_until_the_original_engine_is_idle(self):
        ticket = self.orphan()
        ticket.path.write_bytes(b"{")
        waiting = DesktopAdmission({"backend": "native"}, "waiting")
        with waiting.registration(), patch("newpat.desktop.admission.time") as clock:
            clock.monotonic_ns.return_value = 1
            observes = Mock(side_effect=[False, True, True])
            for instant in (1, 4, 7):
                clock.monotonic.return_value = instant
                self.assertIsNone(waiting.try_admit(4, 4096, ExecutionOptions(), observes, daemon_id="alpha"))
                observes.assert_called_with("previous", daemon_id="alpha")
                self.assertEqual(ticket.path.exists(), instant < 7)
                self.rejected("update_runtime_busy", "updates.install", offer_id="a", confirmed=True)
            self.assertEqual(waiting.try_admit(4, 4096, ExecutionOptions(), observes, daemon_id="alpha").cpus, 4)
        self.launch.assert_not_called()
        with update_session():
            pass

    def test_changed_reservation_cannot_be_removed_or_authorize_an_update(self):
        ticket = self.orphan()
        with (patch("newpat.desktop.admission._project_idle", return_value=True),
              patch("newpat.desktop.admission.time") as clock):
            clock.sleep.side_effect = lambda _: ticket.path.write_bytes(b"replaced")
            self.rejected("update_runtime_busy", "updates.install", offer_id="a", confirmed=True)
        self.assertEqual(ticket.path.read_bytes(), b"replaced")
        with (patch("newpat.desktop.admission._project_idle", side_effect=[True, False]),
              patch("newpat.desktop.admission.time") as clock):
            clock.sleep.side_effect = lambda _: ticket.path.unlink()
            self.rejected("update_runtime_busy", "updates.install", offer_id="a", confirmed=True)
        self.launch.assert_not_called()

    def test_unowned_preparation_needs_no_runtime_check_but_unknown_wsl_owner_blocks(self):
        ticket = DesktopAdmission({"backend": "native"}, "preparing")
        with ticket.registration():
            ticket.unconfirmed_cleanup = True
        with patch("newpat.desktop.admission._project_idle") as idle:
            with update_session():
                self.assertFalse(ticket.path.exists())
            with (patch.dict(os.environ, NEWPAT_BACKEND="wsl"),
                  patch("newpat.desktop.admission.DockerTransport.from_environment",
                        return_value=WslDockerTransport("Current"))):
                unknown = self.orphan(WslDockerTransport("Other").metadata)
                unknown.path.with_suffix(".wsl").unlink()
                unknown.path.write_bytes(b'{"state":"running"}')
                self.rejected("update_runtime_busy", "updates.download", offer_id="a")
                self.assertTrue(unknown.path.exists())
            idle.assert_not_called()

    def test_wsl_missing_grant_and_conflicting_backup_block_update_and_new_job(self):
        ticket = self.orphan(WslDockerTransport("Research").metadata)
        backup = ticket.path.with_suffix(".wsl")
        current = WslDockerTransport("Other")
        with (patch.dict(os.environ, NEWPAT_BACKEND="wsl"),
              patch("newpat.desktop.admission.DockerTransport.from_environment", return_value=current),
              patch("newpat.desktop.admission._project_idle", return_value=False) as idle,
              patch("newpat.desktop.admission.time.sleep")):
            backup.write_text('"Other"')
            self.rejected("update_runtime_busy", "updates.download", offer_id="a")
            next_job = DesktopAdmission(current.metadata, "waiting")
            with next_job.registration(), self.assertRaises(RuntimeExecutionError):
                next_job.try_admit(4, 4096, ExecutionOptions(), idle)
            idle.assert_not_called()
            self.assertTrue(ticket.path.exists())
            backup.write_text('"RESEARCH"')
            self.rejected("update_runtime_busy", "updates.download", offer_id="a")
            idle.assert_called_once_with(ANY, "previous", wsl_distro="RESEARCH")
            ticket.path.unlink()
            self.rejected("update_runtime_busy", "updates.install", offer_id="a", confirmed=True)
            with next_job.registration():
                self.assertIsNone(next_job.try_admit(4, 4096, ExecutionOptions(), idle))
            idle.assert_called_with("previous", wsl_distro="RESEARCH")
            self.assertTrue(backup.exists())
            idle.reset_mock()
            idle.return_value = True
            with update_session():
                self.assertFalse(backup.exists())
            self.assertEqual(idle.call_count, 2)
            self.launch.assert_not_called()

    def test_shared_wsl_queue_checks_original_distribution_and_never_starts_it(self):
        ticket = self.orphan(WslDockerTransport("Old").metadata)
        with (patch.dict(os.environ, NEWPAT_BACKEND="wsl"),
              patch("newpat.desktop.admission.DockerTransport.from_environment",
                    return_value=WslDockerTransport("Current")),
              patch("newpat.resources.ResourceManager._wsl") as listing,
              patch("newpat.desktop.admission.subprocess.run") as inspect,
              patch("newpat.desktop.admission.time")):
            listing.return_value = "Old\nCurrent"
            inspect.return_value.stdout = b"container"
            self.rejected("update_runtime_busy", "updates.download", offer_id="a")
            self.assertIn("Old", inspect.call_args.args[0])
            listing.return_value = "Current"
            with update_session():
                self.assertFalse(ticket.path.exists())
            inspect.assert_called_once()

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

    def test_recovered_reply_is_bound_to_attempt_and_cannot_replay_or_release_handoff(self):
        from newpat.update_handoff import ManualInstallRequired

        self.launch.side_effect = ManualInstallRequired("Missing", "test command", reason="missing")
        first = self.gui.updates_install("a", confirmed=True, attempt_id="first")
        self.assertEqual(self.gui.updates_handoff_status("a", "first"), first)
        self.assertEqual(self.gui.updates_handoff_status("a", "second")["status"], "not_started")
        self.launch.side_effect = None
        self.launch.return_value = True
        second = self.gui.updates_install("a", confirmed=True, attempt_id="second")
        self.assertEqual(self.gui.updates_handoff_status("a", "first")["status"], "not_started")
        self.assertFalse(self.gui.updates_handoff_status("b", "second")["close_required"])
        self.assertEqual(self.gui.updates_handoff_status("a", "second"), second)
        self.assertEqual(self.launch.call_count, 2)
        with self.assertRaises(ResourceLockBusy), analysis_session():
            self.fail("An obsolete status check released the pending handoff")
        self.gui.release_handoff()
        self.assertFalse(self.gui.updates_handoff_status("a", "second")["close_required"])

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

    def test_closing_window_reclaims_only_its_partial_while_http_read_is_blocked(self):
        from newpat.updates import UpdateError
        from test_updates import Response, UpdateDiscoveryTests, release_fixture

        entered, resume = Event(), Event()

        class Slow(Response):
            def read(self, size):
                if self.tell():
                    entered.set()
                    if not resume.wait(10):
                        raise AssertionError("Missing signal to resume HTTP")
                return super().read(size)

        payload = b"A" * (1024 * 1024 + 1)
        trial = UpdateDiscoveryTests()
        trial.setUp()
        release, manifest = release_fixture("1.1.0", platform="linux-x86_64", payload=payload)
        trial.install((release, manifest))
        asset = manifest["assets"][0]
        trial.network.routes[asset["url"]] = lambda url: Slow(payload, url)
        first = self.service(update_opener=trial.network)
        other = self.service(update_opener=trial.network)
        cache = self.root / "cache"
        directory = cache / "1.1.0"
        directory.mkdir(parents=True)
        old_package = directory / asset["name"]
        old_package.write_bytes(b"prior cache")
        unrelated = directory / (asset["name"] + ".unrelated.part")
        unrelated.write_bytes(b"untouched")
        orphan = directory / (asset["name"] + ".newpat-abcde123.part")
        orphan.write_bytes(b"old transfer")
        with (patch("newpat.desktop.service.__version__", "1.0.0"),
              patch("newpat.updates.detect_platform", return_value="linux-x86_64"),
              patch("newpat.update_handoff.update_cache_directory", return_value=cache),
              ThreadPoolExecutor(1) as pool):
            token = first.updates_check()["offer_id"]
            retry = other.updates_check()["offer_id"]
            task = pool.submit(first.updates_download, token)
            try:
                self.assertTrue(entered.wait(5))
                self.assertFalse(orphan.exists())
                part, = directory.glob("*.newpat-*.part")
                self.assertEqual(part.stat().st_size, 1024 * 1024)
                with self.assertRaises(DesktopMessageError) as error:
                    other.updates_download(retry)
                self.assertEqual(error.exception.code, "update_runtime_busy")
                self.assertTrue(part.exists())
                first.release_handoff()
                self.assertFalse(part.exists())
                self.assertEqual(old_package.read_bytes(), b"prior cache")
            finally:
                resume.set()
            with self.assertRaises(UpdateError):
                task.result(5)
            self.assertNotIn(token, first._downloads)
            self.assertEqual(other.updates_download(retry)["status"], "verified")
            self.assertEqual(old_package.read_bytes(), payload)
            self.assertEqual(set(directory.iterdir()), {old_package, unrelated})
            self.assertEqual(unrelated.read_bytes(), b"untouched")
