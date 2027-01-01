"""Exercise default desktop admissions under bursts, staggered starts and cancellation."""

from collections import deque
from contextlib import ExitStack
from functools import partial
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from newpat.experiments.options import ExecutionOptions
from newpat.desktop import admission
from newpat.desktop.admission import CoordinatedComposeRunner, DesktopAdmission
from newpat.desktop.jobs import GuiRunner, JobManager, _preparation_limit
from newpat.errors import RuntimeExecutionError
from newpat.experiments.transport import DockerTransport, WslDockerTransport


class DesktopAdmissionTests(unittest.TestCase):
    cpus = 4
    memory = 3905

    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.home = Path(temporary)
        self.options = ExecutionOptions()

    def register(self, stack, index):
        job = DesktopAdmission({"backend": "native"}, f"job-{index:03d}", home=self.home)
        lease = stack.enter_context(ExitStack())
        lease.enter_context(job.registration())
        return job, lease

    def admit(self, job, *, queued=0):
        def unexpected_orphan_check(job_id):
            self.fail(f"Live registrations should never require a runtime lookup: {job_id}")
        return job.try_admit(self.cpus, self.memory, self.options, unexpected_orphan_check, queued=queued)

    def check_limits(self, active):
        allocations = [self.admit(job) for job in active]
        self.assertTrue(all(a is not None for a in allocations))
        for a in allocations:
            self.assertGreater(a.cpus, 0)
            self.assertGreaterEqual(a.memory_mib, 128)
        self.assertLessEqual(sum(round(a.cpus * 10**9) for a in allocations), self.cpus * 10**9)
        self.assertLessEqual(sum(a.memory_mib for a in allocations), self.memory)

    def test_wsl_distributions_share_one_capacity_but_lima_instances_stay_independent(self):
        first, second = [DesktopAdmission(WslDockerTransport(name).metadata, name, home=self.home)
                         for name in ("NewPatFirst", "NewPatSecond")]
        self.assertEqual(first.directory, second.directory)
        with first.registration(), second.registration():
            self.check_limits([first, second])
            self.assertEqual(self.admit(first).cpus + self.admit(second).cpus, self.cpus)
        with first.registration():
            self.assertEqual(self.admit(first).cpus, self.cpus)
            with second.registration():
                self.assertIsNone(self.admit(second))
        lima = {"backend": "lima", "lima_home": str(self.home)}
        a, b = [DesktopAdmission({**lima, "lima_instance": name}, name, home=self.home)
                for name in ("first", "second")]
        self.assertNotEqual(a.directory, b.directory)

    def test_wsl_orphan_is_checked_on_the_original_daemon_without_starting_it(self):
        old, current = [DesktopAdmission(WslDockerTransport(name).metadata, name, home=self.home)
                        for name in ("OldDistro", "NewDistro")]
        with old.registration():
            old.try_admit(self.cpus, self.memory, self.options, None, daemon_id="alpha")
            old.unconfirmed_cleanup = True
        runner = CoordinatedComposeRunner(Mock(), transport=WslDockerTransport("NewDistro"))
        with (current.registration(), patch.object(runner, "_environment", return_value={}),
              patch("newpat.resources.ResourceManager._wsl") as listing,
              patch("newpat.desktop.admission.subprocess.run") as inspect,
              patch("newpat.desktop.admission.time", wraps=time) as clock):
            listing.return_value = "NewDistro\nOLDDISTRO\n"
            inspect.return_value.stdout = b"container\n"
            for attempt in range(3):
                clock.monotonic.return_value = 1 + 3 * attempt
                self.assertIsNone(current.try_admit(self.cpus, self.memory, self.options, runner._project_idle))
                if attempt == 0:
                    command = inspect.call_args.args[0]
                    self.assertEqual(command[command.index("--distribution") + 1], "OldDistro")
                    self.assertIn("label=com.docker.compose.project=newpat-OldDistro", command)
                    listing.return_value = "NewDistro\n"
                self.assertEqual(old.path.exists(), attempt < 2)
            inspect.assert_called_once()
            self.assertEqual(self.admit(current).cpus, self.cpus)
            with self.assertRaises(RuntimeExecutionError):
                runner._project_idle("unknown", wsl_distro=None)

    def test_corrupt_orphan_requires_two_idle_observations_then_preserves_evidence(self):
        for contents in (b"", b'{"state":"runn', b'{}', b'{"state":"running"}',
                         b'{"state":"running","cpus":-2,"memory_mib":2048,"participants":1}'):
            with self.subTest(contents=contents), ExitStack() as stack:
                current, _ = self.register(stack, 0)
                bad = current.directory / "old.json"
                bad.with_suffix(".daemon").write_text('"alpha"')
                bad.write_bytes(contents)
                clock = stack.enter_context(patch("newpat.desktop.admission.time", wraps=time))
                probe = Mock(side_effect=[False, True, True])
                for instant in (1, 4, 4.1, 7):
                    clock.monotonic.return_value = instant
                    self.assertIsNone(current.try_admit(self.cpus, self.memory, self.options, probe))
                    if instant < 7:
                        self.assertEqual(bad.read_bytes(), contents)
                self.assertEqual(probe.call_count, 3)
                self.assertFalse(bad.exists())
                self.assertIn(contents, [p.read_bytes() for p in bad.parent.glob("old.*.invalid")])
                self.assertEqual(self.admit(current).cpus, self.cpus)

    def test_live_or_replaced_corrupt_tickets_cannot_be_quarantined(self):
        with ExitStack() as stack:
            current, _ = self.register(stack, 0)
            old, lease = self.register(stack, 1)
            old.try_admit(4, 4096, self.options, None, daemon_id="alpha")
            old.path.write_bytes(b"{")
            probe = Mock(return_value=True)
            with self.assertRaises(RuntimeExecutionError):
                current.try_admit(self.cpus, self.memory, self.options, probe)
            probe.assert_not_called()
            self.assertEqual(old.path.read_bytes(), b"{")
            old.unconfirmed_cleanup = True
            lease.close()
            clock = stack.enter_context(patch("newpat.desktop.admission.time", wraps=time))
            clock.monotonic.return_value = 1
            self.assertIsNone(current.try_admit(self.cpus, self.memory, self.options, probe))

            def replace(_, *, daemon_id):
                old.path.write_bytes(b'{"new":1}')
                return True

            clock.monotonic.return_value = 4
            self.assertIsNone(current.try_admit(self.cpus, self.memory, self.options, replace))
            self.assertEqual(old.path.read_bytes(), b'{"new":1}')
            self.assertEqual(list(old.directory.glob("*.invalid")), [])

    def test_corrupt_wsl_ticket_keeps_original_daemon_or_blocks_if_unknown(self):
        old, current = [DesktopAdmission(WslDockerTransport(name).metadata, name, home=self.home)
                        for name in ("Original", "Other")]
        with old.registration():
            self.admit(old)
            old.path.write_bytes(b"{")
            old.unconfirmed_cleanup = True
        with current.registration(), patch("newpat.desktop.admission.time", wraps=time) as clock:
            probe = Mock(return_value=True)
            for instant in (1, 4):
                clock.monotonic.return_value = instant
                self.assertIsNone(current.try_admit(self.cpus, self.memory, self.options, probe))
            self.assertEqual(probe.call_count, 2)
            probe.assert_called_with("Original", wsl_distro="Original")
            self.assertFalse(old.path.with_suffix(".wsl").exists())
            old.path.write_bytes(b"{}")
            with self.assertRaises(RuntimeExecutionError):
                current.try_admit(self.cpus, self.memory, self.options, probe)
            self.assertEqual(probe.call_count, 2)
            self.assertTrue(old.path.exists())

    def test_slow_orphan_checks_do_not_starve_jobs_that_fit_the_free_capacity(self):
        limited = ExecutionOptions(cpus=1, memory_mb=512)
        old = [DesktopAdmission(WslDockerTransport(name).metadata, name, home=self.home)
               for name in ("First", "Second")]
        current = DesktopAdmission(WslDockerTransport("Current").metadata, "next", home=self.home)
        with ExitStack() as stack, patch("newpat.desktop.admission.time", wraps=time) as clock:
            leases = [stack.enter_context(ExitStack()) for _ in old]
            for job, lease in zip(old, leases):
                lease.enter_context(job.registration(limited))
                self.assertIsNotNone(job.try_admit(self.cpus, self.memory, limited, None))
                job.unconfirmed_cleanup = True
            stack.enter_context(current.registration())
            clock.monotonic.return_value = 1.0
            checked = []

            def busy(job_id, *, wsl_distro):
                checked.append((job_id, wsl_distro))
                clock.monotonic.return_value += 2.1
                return False

            # Each old client disappears just before a poll. A slow check
            # for the second must not make us recheck the first forever.
            for lease in leases:
                lease.close()
                self.assertIsNone(current.try_admit(self.cpus, self.memory, self.options, busy))
                clock.monotonic.return_value += 0.3
            grant = current.try_admit(self.cpus, self.memory, self.options, busy)
            self.assertIsNotNone(grant)
            self.assertEqual((grant.cpus, grant.memory_mib), (2, self.memory - 1024))
            self.assertCountEqual(checked, [("First", "First"), ("Second", "Second")])
            self.assertTrue(all(job.path.is_file() for job in old))

    def test_slow_idle_observations_still_require_a_quiet_interval_before_reclamation(self):
        with ExitStack() as stack:
            old, lease = self.register(stack, 0)
            old.try_admit(self.cpus, self.memory, self.options, None, daemon_id="alpha")
            old.unconfirmed_cleanup = True
            lease.close()
            current, _ = self.register(stack, 1)
            clock = stack.enter_context(patch("newpat.desktop.admission.time", wraps=time))
            clock.monotonic.return_value = 1.0

            def idle(_job_id, *, daemon_id):
                clock.monotonic.return_value += 2.1
                return True

            self.assertIsNone(current.try_admit(self.cpus, self.memory, self.options, idle))
            clock.monotonic.return_value += 0.3
            self.assertIsNone(current.try_admit(self.cpus, self.memory, self.options, idle))
            self.assertTrue(old.path.exists())
            clock.monotonic.return_value += 2.0
            self.assertIsNone(current.try_admit(self.cpus, self.memory, self.options, idle))
            self.assertFalse(old.path.exists())
            self.assertEqual(self.admit(current).cpus, self.cpus)

    def test_failed_probe_invalidates_an_earlier_idle_observation(self):
        with ExitStack() as stack:
            old, lease = self.register(stack, 0)
            old.try_admit(self.cpus, self.memory, self.options, None, daemon_id="alpha")
            old.unconfirmed_cleanup = True
            lease.close()
            current, _ = self.register(stack, 1)
            clock = stack.enter_context(patch("newpat.desktop.admission.time", wraps=time))
            probe = Mock(side_effect=[True, RuntimeExecutionError("offline"), True, True])
            attempt = partial(current.try_admit, self.cpus, self.memory, self.options, probe)
            clock.monotonic.return_value = 1
            self.assertIsNone(attempt())
            clock.monotonic.return_value = 4
            with self.assertRaises(RuntimeExecutionError):
                attempt()
            self.assertIsNone(attempt())
            self.assertTrue(old.path.is_file())
            clock.monotonic.return_value = 7
            self.assertIsNone(attempt())
            self.assertFalse(old.path.exists())
            self.assertEqual(probe.call_count, 4)

    def test_default_docker_socket_shares_the_installed_queue_but_other_engines_do_not(self):
        def client(name, **environment):
            with patch.dict(os.environ, environment, clear=True):
                return DesktopAdmission({"backend": "native"}, name, home=self.home)

        local = "unix:///var/run/docker.sock"
        cli = client("cli")
        installed = client("gui", DOCKER_HOST=local, DOCKER_CONFIG=str(self.home / "installer-config"))
        with cli.registration(), installed.registration():
            a, b = self.admit(cli), self.admit(installed)
            self.assertEqual((a.cpus + b.cpus, a.memory_mib + b.memory_mib), (self.cpus, self.memory))
        self.assertEqual(cli.directory, client("explicit", DOCKER_CONTEXT="default").directory)
        self.assertNotEqual(cli.directory, client("other", DOCKER_HOST="unix:///tmp/other.sock").directory)
        self.assertNotEqual(cli.directory, client("named", DOCKER_CONTEXT="lab").directory)
        context = self.home / ".docker"
        context.mkdir()
        (context / "config.json").write_text('{"currentContext":"lab"}', encoding="utf-8")
        self.assertNotEqual(cli.directory, client("configured").directory)
        self.assertEqual(cli.directory, client("override", DOCKER_HOST=local).directory)
        self.assertEqual(client("named", DOCKER_CONTEXT="lab").directory, client("configured").directory)
        other = client("other", DOCKER_CONTEXT="lab", DOCKER_CONFIG=str(self.home / "other"))
        self.assertNotEqual(other.directory, client("configured").directory)
        (context / "config.json").write_text("{", encoding="utf-8")
        self.assertNotEqual(cli.directory, client("unresolved").directory)

    def test_native_aliases_share_grants_and_distinct_daemons_remain_independent(self):
        def client(name, context):
            with patch.dict(os.environ, DOCKER_CONTEXT=context, DOCKER_HOST=""):
                return DesktopAdmission(DockerTransport().metadata, name, home=self.home)

        first, second, third = client("a", "default"), client("b", "lab"), client("c", "extra")
        with ExitStack() as stack:
            active = stack.enter_context(ExitStack())
            active.enter_context(first.registration())
            full = first.try_admit(4, 4096, self.options, None, daemon_id="alpha")
            self.assertEqual(full.cpus, 4)
            stack.enter_context(second.registration())
            self.assertIsNone(second.try_admit(4, 4096, self.options, None, daemon_id="alpha"))
            stack.enter_context(third.registration())
            self.assertEqual(third.try_admit(4, 4096, self.options, None, daemon_id="beta"), full)
            active.close()
            self.assertEqual(second.try_admit(4, 4096, self.options, None, daemon_id="alpha"), full)

    def test_native_capacity_comes_from_execution_target_and_rechecks_after_wait(self):
        requested = ExecutionOptions(cpus=6, memory_mb=6144)
        host = {"cpus": 8, "memory_mib": 8192}
        def measure(command, **_kwargs):
            self.assertEqual(command[:2], ["docker", "info"])
            self.assertIn(".ID", command[-1])
            return json.dumps({"cpus": 2, "memory": 2048 * 2**20, "docker_daemon_id": measured})

        for target in ({"DOCKER_HOST": "unix:///other.sock"}, {"DOCKER_CONTEXT": "lab"}):
            with (self.subTest(target=target), patch.dict(os.environ, target, clear=True,
                                                                       HOME=str(self.home), USERPROFILE=str(self.home)),
                  patch("newpat.resources._run", side_effect=measure),
                  patch("newpat.resources.host_resources", return_value=host)):
                runner = CoordinatedComposeRunner(Mock(), options=requested, transport=DockerTransport())
                runner._record = Mock(data={"runtime": {"docker_daemon_id": "alpha"}, "inputs": []})
                runner._admission = DesktopAdmission(runner._transport.metadata, "job", home=self.home)
                with runner._admission.registration(requested):
                    measured = "other"
                    with self.assertRaises(RuntimeExecutionError):
                        runner._record_resource_snapshot()
                    self.assertNotIn("concurrent_execution", runner._record.data)
                    measured = "alpha"
                    runner._record_resource_snapshot()
                    self.assertEqual((runner.options.cpus, runner.options.memory_mb), (2, 2048))
                    with patch("newpat.desktop.admission._native_daemon_matches", return_value=False):
                        with self.assertRaises(RuntimeExecutionError):
                            runner._verify_inputs("before_execution")

    def test_absence_on_a_repointed_context_preserves_the_original_grant(self):
        runner = CoordinatedComposeRunner(Mock(), transport=DockerTransport())
        runner._admission = DesktopAdmission(runner._transport.metadata, "orphan", home=self.home)
        runner._record = Mock(data={"runtime": {"docker_daemon_id": "alpha"}, "commands": [
            {"started_at": "start", "container_cleanup": {"status": "absent"}}]})
        with (runner._admission.registration(), patch("newpat.experiments.runner.DockerComposeRunner.run"),
              patch("newpat.desktop.admission._native_daemon_matches", return_value=False)):
            runner._admission.try_admit(4, 4096, self.options, None, daemon_id="alpha")
            runner.run([])
        self.assertTrue(runner._admission.path.exists())
        self.assertTrue(runner.admission_warning)

    def test_default_bursts_serve_all_survivors_within_aggregate_capacity(self):
        for count in (3, 5, 13):
            with self.subTest(count=count), ExitStack() as stack:
                registrations = [self.register(stack, n) for n in range(count)]
                active, waiting, admitted = [], [], []
                for i, (job, _) in enumerate(registrations):
                    if self.admit(job) is None:
                        waiting.append(i)
                    else:
                        active.append(i)
                        admitted.append(i)
                    self.check_limits([registrations[j][0] for j in active])
                self.assertEqual(len(active), min(self.cpus, count))
                cancelled = set()
                if waiting:
                    i = waiting.pop(0)
                    registrations[i][1].close()
                    cancelled.add(i)
                while waiting:
                    finished = active.pop(0)
                    registrations[finished][1].close()
                    i = waiting.pop(0)
                    self.assertIsNotNone(self.admit(registrations[i][0]))
                    active.append(i)
                    admitted.append(i)
                    self.check_limits([registrations[j][0] for j in active])
                self.assertEqual(admitted, [i for i in range(count) if i not in cancelled])

    def test_first_quota_counts_requests_waiting_to_prepare(self):
        for count in (3, 5, 13):
            with self.subTest(count=count), ExitStack() as stack:
                first, _ = self.register(stack, 0)
                self.register(stack, 1)
                # Only two preparers have files in the registry. The other GUI
                # requests still count when sizing the first scientific process.
                quota = self.admit(first, queued=count - 2)
                lanes = min(self.cpus, count)
                self.assertEqual(quota.participants, count)
                self.assertEqual(round(quota.cpus * 10**9), self.cpus * 10**9 // lanes)
                self.assertEqual(quota.memory_mib, self.memory // lanes)

    def test_single_active_run_keeps_its_quota_until_exit_and_waiters_keep_arrival_order(self):
        with ExitStack() as stack:
            first, first_lease = self.register(stack, 0)
            full = self.admit(first)
            self.assertEqual((full.cpus, full.memory_mib), (self.cpus, self.memory))
            second, _ = self.register(stack, 1)
            third, _ = self.register(stack, 2)
            self.assertIsNone(self.admit(second))
            self.assertIsNone(self.admit(third))
            self.assertEqual(self.admit(first), full)
            first_lease.close()
            self.assertIsNone(self.admit(third))  # The second job was ready first.
            for job in (second, third):
                share = self.admit(job)
                expected_memory = self.memory // 2 if job is second else self.memory - self.memory // 2
                self.assertEqual((share.cpus, share.memory_mib), (2, expected_memory))

    def test_preparing_peer_declares_limits_before_another_run_is_admitted(self):
        with ExitStack() as stack:
            first, first_lease = self.register(stack, 0)
            other = DesktopAdmission({"backend": "native"}, "capped", home=self.home)
            caps = ExecutionOptions(cpus=1, memory_mb=512)
            stack.enter_context(other.registration(caps))
            assigned = self.admit(first)
            self.assertEqual((assigned.cpus, assigned.memory_mib), (3, self.memory - 512))
            capped = other.try_admit(self.cpus, self.memory, caps, None)
            self.assertEqual((capped.cpus, capped.memory_mib), (1, 512))
            first_lease.close()
            self.assertEqual(self.admit(other), capped)
            newcomer, _ = self.register(stack, 2)
            free = self.admit(newcomer)
            self.assertEqual((free.cpus, free.memory_mib), (3, self.memory - 512))

    def test_release_before_wait_is_not_lost_and_subscriptions_are_removed(self):
        with ExitStack() as stack:
            active, lease = self.register(stack, 0)
            self.admit(active)
            peer, _ = self.register(stack, 1)
            calls = []

            def wait(first):
                calls.append(first)
                self.assertFalse(peer.wakeup.is_set())
                lease.close()  # Release after the check but before wait().
                self.assertTrue(peer.wakeup.is_set())
                self.assertTrue(peer.wait_for_change())

            grant, attempts, elapsed = peer.acquire(
                self.cpus, self.memory, self.options, None, queue_snapshot=lambda _: (0, {}), wait=wait)
            self.assertEqual((grant.cpus, grant.memory_mib, attempts, calls), (4, 3905, 2, [True]))
            self.assertGreaterEqual(elapsed, 0)
            self.assertNotIn(peer.guard, admission._waiters)

    def test_earlier_ready_ticket_keeps_priority_and_its_grant_wakes_the_next(self):
        with ExitStack() as stack:
            active, lease = self.register(stack, 0)
            self.admit(active)
            earlier, _ = self.register(stack, 1)
            later, _ = self.register(stack, 2)
            self.assertIsNone(self.admit(earlier))
            self.assertIsNone(self.admit(later))
            lease.close()
            calls = []

            def wait(first):
                calls.append(first)
                self.assertFalse(later.wakeup.is_set())
                if first:
                    # An unrelated notification must never bypass the earlier ticket.
                    later.wakeup.set()
                else:
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(self.admit(earlier).cpus, 2)
                    self.assertTrue(later.wakeup.is_set())

            grant, attempts, _ = later.acquire(
                4, self.memory, self.options, None, queue_snapshot=lambda _: (0, {}), wait=wait)
            self.assertEqual((attempts, calls, grant.cpus, grant.memory_mib), (3, [True, False], 2, 1953))
            self.check_limits([earlier, later])

    def test_timeout_checks_other_process_releases_and_interrupt_removes_subscription(self):
        with ExitStack() as stack:
            active, lease = self.register(stack, 0)
            self.admit(active)
            peer, _ = self.register(stack, 1)
            with self.assertRaises(KeyboardInterrupt):
                peer.acquire(4, self.memory, self.options, None, queue_snapshot=lambda _: (0, {}),
                             wait=Mock(side_effect=KeyboardInterrupt))
            self.assertNotIn(peer.guard, admission._waiters)

            def wait(first):
                self.assertTrue(first)
                with patch.object(active, "_notify_waiters"), patch.object(admission, "_ADMISSION_POLL_SECONDS", 0):
                    lease.close()
                    self.assertFalse(peer.wait_for_change())

            grant, attempts, _ = peer.acquire(
                4, self.memory, self.options, None, queue_snapshot=lambda _: (0, {}), wait=wait)
            self.assertEqual((attempts, grant.cpus), (2, 4))
            self.assertNotIn(peer.guard, admission._waiters)

    def test_queued_peer_is_counted_once_if_it_registered_after_the_snapshot(self):
        with ExitStack() as stack:
            first, _ = self.register(stack, 0)
            second = DesktopAdmission({"backend": "native"}, "second", home=self.home)
            # The live ticket is authoritative even when the stale snapshot
            # had a different ceiling for this id.
            actual = ExecutionOptions(cpus=1, memory_mb=512)
            stack.enter_context(second.registration(actual))
            grant = first.try_admit(4, self.memory, self.options, None,
                                    queued_limits={"second": ExecutionOptions(cpus=2, memory_mb=2048)})
            self.assertEqual((grant.participants, grant.cpus, grant.memory_mib), (2, 3, 3393))
            other = second.try_admit(4, self.memory, actual, None)
            self.assertEqual((other.cpus, other.memory_mib), (1, 512))

    def test_unregistered_gui_peer_caps_apply_to_first_container_without_an_extra_probe(self):
        manager = JobManager()
        active = self.prepared()
        active.execution, active.language = self.options, "it"
        other = self.prepared()
        other.execution = ExecutionOptions(cpus=1, memory_mb=512)
        with patch("newpat.desktop.jobs.threading.Thread"), patch.object(Path, "home", return_value=self.home), \
                patch.object(DockerTransport, "from_environment", return_value=DockerTransport()):
            job = manager._get(manager.start(active)["id"])
            pending = manager.start(other)["id"]
            self.assertEqual(manager.queue_snapshot(1), (1, {}))
            self.assertEqual(manager.queue_snapshot(4), (0, {pending: other.execution}))
            runner = GuiRunner(active, job)
            runner._record = Mock(data={})
            job.queue_seconds = 0.0
            snapshot = {"runtime": {"effective": {"cpus": 4, "memory_mib": self.memory}}}
            with runner._admission.registration(self.options), patch(
                    "newpat.resources.ResourceManager.snapshot", return_value=snapshot) as probe:
                runner._record_resource_snapshot()
                probe.assert_called_once()
                self.assertEqual((runner.options.cpus, runner.options.memory_mb), (3, 3393))
                data = runner._record.data["concurrent_execution"]
                self.assertEqual((data["admission_attempts"], data["waited"], data["participants_at_admission"]),
                                 (1, False, 2))
                self.assertEqual(data["desktop_queue_seconds"], 0.0)
                self.assertGreaterEqual(data["submission_to_admission_seconds"], data["admission_seconds"])
                self.assertEqual(manager.waiting_to_prepare(), 0)
                job.admission_wakeup.clear()
                self.assertEqual(manager.cancel(job.id)["status"], "cancel_requested")
                self.assertTrue(runner._admission.wakeup.is_set())
                with self.assertRaises(KeyboardInterrupt):
                    runner._wait_for_admission(False)

    def test_queued_peers_respect_independent_ceilings_and_cancellation(self):
        with patch("newpat.desktop.jobs.threading.Thread"), ExitStack() as stack:
            manager = JobManager()
            manager.start(self.prepared())
            for options in (ExecutionOptions(cpus=0.5), ExecutionOptions(memory_mb=256)):
                peer = self.prepared()
                peer.execution = options
                manager.start(peer)
            cancelled = manager.start(self.prepared())["id"]
            manager.cancel(cancelled)
            first, _ = self.register(stack, 0)
            grant, attempts, _ = first.acquire(
                4, 4096, self.options, None, queue_snapshot=manager.queue_snapshot,
                wait=Mock(side_effect=AssertionError("unexpected wait")))
            self.assertEqual((grant.cpus, grant.memory_mib, grant.participants, attempts), (1.75, 1920, 3, 1))

    def test_unknown_capacity_waits_for_current_owner_to_finish(self):
        with ExitStack() as stack:
            first, lease = self.register(stack, 0)
            self.assertIsNone(first.try_admit(4, None, self.options, None).memory_mib)
            second, _ = self.register(stack, 1)
            self.assertIsNone(self.admit(second))
            lease.close()
            self.assertEqual(self.admit(second).cpus, self.cpus)

    def prepared(self):
        return SimpleNamespace(
            assert_inputs_unchanged=Mock(), inputs={}, scientific_settings={},
            layout=SimpleNamespace(runs_dir=self.home),
            draft={"name": "test", "caller": "dnp", "samples": []},
        )

    def complete_run(self, run_name):
        path = Path(tempfile.mkdtemp(prefix=run_name + "-", dir=self.home))
        (path / "run.json").write_text('{"schema_version":1,"status":"succeeded"}', encoding="utf-8")
        return path

    def test_preparation_limit_uses_measured_capacity_with_a_serial_fallback(self):
        for cpu, memory, host, configured, expected in (
                (1, 8192, {}, {}, 1), (64, 32768, {}, {}, 7), (64, 256, {}, {}, 1),
                (64, 32768, {"cpus": 4}, {}, 3), (64, 32768, {}, {"cpus": 1.5}, 1),
                (None, 32768, {"cpus": 64}, {}, 1), (64, None, {}, {}, 1)):
            with self.subTest(cpu=cpu, memory=memory, host=host, configured=configured):
                snapshot = {"runtime": {"effective": {"cpus": cpu, "memory_mib": memory},
                                        "configured": configured}, "host": host}
                self.assertEqual(_preparation_limit(snapshot), expected)

    def test_job_manager_keeps_large_fifo_burst_without_thread_per_request(self):
        # Start the real JobManager worker callbacks under explicit test control.
        # Queueing their entry points lets us count submitted OS threads.
        callbacks = deque()
        started = []
        backlog = []

        def deferred_thread(*, target, args, **_):
            return SimpleNamespace(start=lambda: callbacks.append(partial(target, *args)))

        def runner(_prepared, job):
            started.append(job.id)
            backlog.append(job.queued_siblings())
            return SimpleNamespace(last_run_dir=None, job=job)

        def workflows(_layout, runner, _settings):
            def analyze(*, run_name, **_):
                runner.job.admission_ready({"runtime": {"effective": {"cpus": 16, "memory_mib": 8192}}})
                return self.complete_run(run_name)
            return SimpleNamespace(analyze=analyze)

        prepared = self.prepared()
        manager = JobManager(runner_factory=runner, workflows_factory=workflows)
        with patch("newpat.desktop.jobs.threading.Thread", new=deferred_thread):
            ids = [manager.start(prepared)["id"] for _ in range(1003)]
            self.assertEqual({j["id"] for j in manager.active()["jobs"]}, set(ids))
            self.assertEqual(len(callbacks), 1)
            self.assertEqual(manager.get(ids[-1])["status"], "queued")
            self.assertEqual(manager.cancel(ids[-1])["status"], "interrupted")
            self.assertEqual(manager.wait(ids[-1], 0)["status"], "interrupted")
            self.assertEqual(len(callbacks), 1)
            latest = manager.start(prepared)["id"]
            expected = ids[:-1] + [latest]
            self.assertEqual({j["id"] for j in manager.active()["jobs"]}, set(expected))
            self.assertEqual({j["id"] for j in manager.list()}, set(expected))
            while callbacks:
                self.assertLessEqual(len(callbacks), 5)
                callbacks.popleft()()
            self.assertEqual(started, expected)
            self.assertEqual((backlog[0], backlog[-1]), (1002, 0))
            self.assertFalse(manager.active()["active"])
            self.assertTrue(all(manager.get(i)["status"] == "succeeded" for i in expected))
            # A resize or maintenance may have taken place while idle.
            second_burst = [manager.start(prepared)["id"] for _ in range(3)]
            self.assertEqual(len(callbacks), 1)
            self.assertTrue(all(manager.cancel(i)["status"] == "interrupted" for i in second_burst[1:]))
            callbacks.popleft()()
            self.assertEqual(manager.wait(second_burst[0], 0)["status"], "succeeded")

    def test_preparation_limit_does_not_limit_scientific_calculations(self):
        release_preparation, release_science = threading.Event(), threading.Event()
        first_admission, measured_slots_full, all_computing = threading.Event(), threading.Event(), threading.Event()
        lock = threading.Lock()
        preparing, computing = set(), set()
        peak_preparing = 0
        count = 7

        def workflows(_layout, runner, _settings):
            def analyze(*, run_name, **_):
                nonlocal peak_preparing
                job = runner.job
                with lock:
                    first = not computing and not preparing
                    preparing.add(job.id)
                    peak_preparing = max(peak_preparing, len(preparing))
                    if len(preparing) == 3:
                        measured_slots_full.set()
                gate = first_admission if first else release_preparation
                if not gate.wait(10):
                    raise TimeoutError("Timed out releasing preparation")
                with lock:
                    preparing.remove(job.id)
                    computing.add(job.id)
                job.admission_ready({"runtime": {"effective": {"cpus": 4, "memory_mib": 4096}}})
                with lock:
                    if len(computing) == count:
                        all_computing.set()
                if not release_science.wait(10):
                    raise TimeoutError("Timed out releasing computation")
                return self.complete_run(run_name)
            return SimpleNamespace(analyze=analyze)

        manager = JobManager(runner_factory=lambda _, job: SimpleNamespace(job=job, last_run_dir=None),
                             workflows_factory=workflows)
        ids = []
        try:
            for _ in range(count):
                ids.append(manager.start(self.prepared())["id"])
            self.assertEqual([manager.get(i)["status"] for i in ids[1:]], ["queued"] * 6)
            first_admission.set()
            self.assertTrue(measured_slots_full.wait(5))
            self.assertEqual([manager.get(i)["status"] for i in ids[4:]], ["queued"] * 3)
            release_preparation.set()
            self.assertTrue(all_computing.wait(5))
            self.assertEqual(peak_preparing, 3)
            self.assertEqual(computing, set(ids))
        finally:
            first_admission.set()
            release_preparation.set()
            release_science.set()
            results = [manager.wait(i, 5) for i in ids]
        self.assertEqual([r["status"] for r in results], ["succeeded"] * count)
