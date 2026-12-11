"""Exercise default desktop admissions under bursts, staggered starts and cancellation."""

from collections import deque
from contextlib import ExitStack
from functools import partial
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from newpat.experiments.options import ExecutionOptions
from newpat.desktop.admission import CoordinatedComposeRunner, DesktopAdmission
from newpat.desktop.jobs import JobManager, _preparation_limit
from newpat.errors import RuntimeExecutionError
from newpat.experiments.transport import WslDockerTransport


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
            self.admit(old)
            old.unconfirmed_cleanup = True
        runner = CoordinatedComposeRunner(Mock(), transport=WslDockerTransport("NewDistro"))
        with (current.registration(), patch.object(runner, "_environment", return_value={}),
              patch("newpat.resources.ResourceManager._wsl") as listing,
              patch("newpat.desktop.admission.subprocess.run") as inspect,
              patch("newpat.desktop.admission.time", wraps=time) as clock):
            clock.monotonic.side_effect = [1, 4, 7]
            listing.return_value = "NewDistro\nOLDDISTRO\n"
            inspect.return_value.stdout = b"container\n"
            for attempt in range(3):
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
