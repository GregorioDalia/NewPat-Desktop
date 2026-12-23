"""Foreground POSIX signal checks; these do not qualify a macOS guest VM."""
from __future__ import annotations

import importlib.util
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("mac_launcher_signals", PROJECT / "installer/macos/launch.py")
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


@unittest.skipUnless(sys.platform in {"linux", "darwin"}, "POSIX foreground process-group signals")
class MacLauncherSignalTests(unittest.TestCase):
    @contextmanager
    def relocated_launch(self):
        import fcntl
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = root / "Applications/NewPat.app/Contents/Resources/app"
            app.mkdir(parents=True)
            user = root / "user"
            state = user / "Library/Application Support/NewPat-Desktop/.runtime/macos/runtime.json"
            state.parent.mkdir(parents=True)
            state.write_text(json.dumps({"runtime_image": "sha256:" + "a" * 64}))
            lock = root / "activity.lock"
            lock.touch()
            leases = []

            @contextmanager
            def session(*, exclusive=False):
                leases.append(exclusive)
                with lock.open("rb") as stream:
                    fcntl.flock(stream, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
                    yield stream

            with patch.object(launcher.sys, "platform", "darwin"), patch.object(launcher.os, "geteuid", return_value=501), patch.object(launcher.platform, "mac_ver", return_value=("14.7", (), "")), patch.object(launcher.platform, "machine", return_value="arm64"), patch.object(launcher.Path, "home", return_value=user), patch.object(launcher, "load_manifest", return_value={"architecture": "arm64"}), patch.object(launcher, "mount_repair_required", return_value=True), patch.object(launcher, "installation_session", side_effect=session):
                yield app, lock, leases

    def test_field_callers_reach_only_the_installed_cli(self):
        with patch.object(sys, "path", [str(PROJECT / "scripts/field_benchmark"), *sys.path]):
            import caller_comparison as compare

        for overlap in (False, True):
            with self.subTest(overlap=overlap), self.relocated_launch() as (app, _, leases):
                cli = app.parent / "NewPat.command"
                install = compare.bench.Installation(app, [cli], "lima", "", "", [], "")
                samples = {"A": "one file.bam"}
                if overlap:
                    samples["B"] = "two.bam"
                with patch.object(subprocess, "Popen") as spawn:
                    spawn.return_value.wait.return_value = 0
                    compare.time_job(install, app, "paired", overlap, samples, "ref.fa", "dnp.tsv", "snp.tsv")
                command, = spawn.call_args.args
                self.assertEqual(command[0], cli)
                inherited = dict(spawn.call_args.kwargs["env"], NEWPAT_EXPERIMENTAL_INDEX_REUSE="1",
                                 NEWPAT_EXPERIMENTAL_CALLER_OVERLAP="1")
                # The overlap case also exercises the launcher's stale-mount retry.
                returns = [os.EX_TEMPFAIL, 0, 0] if overlap else [0, 0]
                with (patch.dict(os.environ, inherited, clear=True),
                      patch.object(launcher, "mount_repair_required", return_value=False),
                      patch.object(launcher, "run_foreground", side_effect=returns) as run):
                    self.assertEqual(launcher.launch(command[1:], app), 0)
                self.assertEqual(leases, [False, True] if overlap else [False])
                *preparations, client = run.call_args_list
                self.assertEqual(len(preparations), len(leases))
                self.assertIn(launcher.CLI_CODE, client.args[0])
                self.assertEqual(client.args[0][6:], [
                    "--data-dir", str(app / "data"), "--runs-dir", str(app / "runs"),
                    "--execution-mode", "auto", "workflow", "analyze", "--caller", "both",
                    "--reference", "ref.fa", "--dnp-panel", "dnp.tsv", "--snp-panel", "snp.tsv",
                    "--run-name", "paired", "--sample", "A", "one file.bam"]
                    + (["--sample", "B", "two.bam"] if overlap else []))
                for prepare in preparations:
                    self.assertIn(launcher.RUNTIME_CODE, prepare.args[0])
                    for flag in ("NEWPAT_CALLER_BENCHMARK", "NEWPAT_EXPERIMENTAL_CALLER_OVERLAP",
                                 "NEWPAT_EXPERIMENTAL_INDEX_REUSE"):
                        self.assertNotIn(flag, prepare.kwargs["env"])
                env = client.kwargs["env"]
                self.assertEqual(env.get("NEWPAT_CALLER_BENCHMARK"), "1")
                self.assertEqual(env.get("NEWPAT_EXPERIMENTAL_CALLER_OVERLAP"), "1" if overlap else None)
                self.assertNotIn("NEWPAT_EXPERIMENTAL_INDEX_REUSE", env)

    def test_field_callers_ignore_ambient_flags_and_reject_other_commands(self):
        flags = {"NEWPAT_CALLER_BENCHMARK": "1", "NEWPAT_EXPERIMENTAL_CALLER_OVERLAP": "1"}
        analysis = ["--data-dir", "data", "--runs-dir", "runs", "--execution-mode", "auto",
                    "workflow", "analyze", "--caller", "both"]
        inputs = ["--reference", "ref.fa", "--dnp-panel", "dnp.tsv", "--snp-panel", "snp.tsv",
                  "--run-name", "paired", "--sample", "A", "a.bam"]
        with (self.relocated_launch() as (app, _, _), patch.dict(os.environ, flags),
              patch.object(launcher, "gui_startup"),
              patch.object(launcher, "run_foreground", return_value=0) as run):
            for args in (["gui"], ["--runtime", "prepare"], analysis + inputs):
                self.assertEqual(launcher.launch(args, app), 0)
            for call in run.call_args_list:
                self.assertTrue(flags.keys().isdisjoint(call.kwargs["env"]))
            run.reset_mock()
            for args in (["overlap", "gui"], ["ordinary", "--runtime", "prepare"],
                         ["unknown", *analysis, *inputs], ["ordinary", *analysis[:-1], "snp", *inputs],
                         ["overlap", *analysis, *inputs, "--caller", "dnp"],
                         ["overlap", *analysis, *inputs, "--sample", "B"]):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    launcher.launch(["--field-callers", *args], app)
            self.assertEqual(run.call_count, 0)

    def test_relocation_holds_exclusive_lease_then_downgrades_before_cli(self):
        import fcntl
        with self.relocated_launch() as (app, lock, leases):
            calls = []

            def run(command, *, env, cwd=None):
                preparing = command[-1] == "prepare"
                calls.append(preparing)
                with lock.open("rb") as competing:
                    if preparing:
                        self.assertEqual(env["NEWPAT_RUNTIME_MAINTENANCE"], "1")
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(competing, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    else:
                        self.assertNotIn("NEWPAT_RUNTIME_MAINTENANCE", env)
                        fcntl.flock(competing, fcntl.LOCK_SH | fcntl.LOCK_NB)
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(competing, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return 0

            with patch.object(launcher, "run_foreground", side_effect=run):
                self.assertEqual(launcher.launch(["doctor", "--runtime"], app), 0)
            self.assertEqual(leases, [True])
            self.assertEqual(calls, [True, False])

    def test_relocation_never_starts_maintenance_while_old_app_session_is_open(self):
        import fcntl
        with self.relocated_launch() as (app, lock, leases), lock.open("rb") as existing:
            fcntl.flock(existing, fcntl.LOCK_SH | fcntl.LOCK_NB)
            with patch.object(launcher, "run_foreground") as run:
                with self.assertRaises(BlockingIOError):
                    launcher.launch(["doctor", "--runtime"], app)
                run.assert_not_called()
            self.assertEqual(leases, [True])

    def test_runtime_prepare_retries_stale_mount_once_with_exclusive_access(self):
        for args in (["--runtime", "prepare"], ["doctor", "--runtime"]):
            with self.subTest(arguments=args), self.relocated_launch() as (app, lock, leases):
                def run(command, *, env, cwd=None):
                    if command[-1] == "prepare":
                        return 0 if env.get("NEWPAT_RUNTIME_MAINTENANCE") == "1" else os.EX_TEMPFAIL
                    self.assertNotIn("NEWPAT_RUNTIME_MAINTENANCE", env)
                    return 0

                with (patch.object(launcher, "mount_repair_required", return_value=False),
                      patch.object(launcher, "run_foreground", side_effect=run)):
                    self.assertEqual(launcher.launch(args, app), 0)
                self.assertEqual(leases, [False, True])

    def test_stale_mount_retry_does_not_interrupt_another_session(self):
        import fcntl
        with self.relocated_launch() as (app, lock, leases), lock.open("rb") as existing:
            fcntl.flock(existing, fcntl.LOCK_SH | fcntl.LOCK_NB)
            with (patch.object(launcher, "mount_repair_required", return_value=False),
                  patch.object(launcher, "run_foreground", return_value=os.EX_TEMPFAIL) as run):
                with self.assertRaises(BlockingIOError):
                    launcher.launch(["--runtime", "prepare"], app)
                self.assertEqual(run.call_count, 1)
            self.assertEqual(leases, [False, True])

    def test_foreground_child_retains_installation_lease_after_supervisor_descriptor_closes(self):
        import fcntl
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            lock = state / "activity.lock"
            lock.touch()
            spawn = subprocess.Popen

            def drop_supervisor_lease(*args, **kwargs):
                child = spawn(*args, stdin=subprocess.PIPE, **kwargs)
                try:
                    lease.close()
                    with lock.open("rb") as competing, self.assertRaises(BlockingIOError):
                        fcntl.flock(competing, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    child.stdin.close()
                    child.wait(timeout=5)
                return child

            # Only the ownership metadata needs a stand-in on unprivileged CI.
            with (patch.object(Path, "lstat", return_value=SimpleNamespace(st_uid=0, st_mode=0o600)),
                  launcher.installation_session(state) as lease,
                  patch.object(subprocess, "Popen", side_effect=drop_supervisor_lease)):
                command = [sys.executable, "-c", "import sys; sys.stdin.read()"]
                self.assertEqual(launcher.run_foreground(command, env=dict(os.environ)), 0)
            with lock.open("rb") as competing:
                fcntl.flock(competing, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_restores_signal_handler_after_child_exit_and_spawn_failure(self):
        previous = signal.getsignal(signal.SIGINT)
        self.assertEqual(launcher.run_foreground(
            [sys.executable, "-c", "raise SystemExit(17)"], env=dict(os.environ)), 17)
        self.assertIs(signal.getsignal(signal.SIGINT), previous)
        with self.assertRaises(OSError):
            launcher.run_foreground(["/nonexistent/newpat-child"], env=dict(os.environ))
        self.assertIs(signal.getsignal(signal.SIGINT), previous)

    def test_cli_survives_terminal_ctrl_c_until_explicit_exit(self):
        import fcntl
        import pty

        with tempfile.TemporaryDirectory() as directory:
            lock_path = Path(directory) / "activity.lock"
            lock_path.touch()
            script = (
                "import importlib.util, pathlib, os, sys, fcntl; "
                f"p=pathlib.Path({str(PROJECT)!r}); "
                "s=importlib.util.spec_from_file_location('launcher',p/'installer/macos/launch.py'); "
                "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
                f"root=pathlib.Path({directory!r}); "
                "lease=(root/'activity.lock').open('rb'); "
                "fcntl.flock(lease,fcntl.LOCK_SH); "
                "env=m.environment(p,p.parent,dict(os.environ,TERM='dumb')); "
                "env.update(NEWPAT_DATA_DIR=str(root/'data'),NEWPAT_RUNS_DIR=str(root/'runs')); "
                "command=[sys.executable,'-I','-B','-c',m.CLI_CODE,str(p/'src'),'--dry-run','wizard']; "
                "code=m.run_foreground(command,env=env); "
                "print('CLIENT_RETURNED',code,flush=True); raise SystemExit(code)"
            )
            child, descriptor = pty.fork()
            if child == 0:
                os.execv(sys.executable, [sys.executable, "-c", script])
            status = None
            output = bytearray()

            def until(marker):
                recent = bytearray()
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if select.select([descriptor], [], [], .1)[0]:
                        try:
                            chunk = os.read(descriptor, 65536)
                        except OSError:
                            break
                        if not chunk:
                            break
                        recent.extend(chunk)
                        output.extend(chunk)
                        if marker in recent:
                            return
                self.fail(f"Launcher did not show {marker!r}: {output!r}")

            def require_lease():
                # A separate file description must remain unable to start a
                # package transaction while the foreground client is alive.
                with lock_path.open("rb") as stream:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)

            try:
                until(b"Scelta:")
                require_lease()
                os.write(descriptor, b"\x03")
                until(b"Menu principale. Per uscire scegliere 0.")
                # Give the supervisor the normal subprocess interrupt grace
                # period before requiring a still-live interactive session.
                time.sleep(.4)
                require_lease()
                os.write(descriptor, b"1\n1\n")
                until(b"Percorso del primo BAM o CRAM:")
                os.write(descriptor, b"\x03")
                until(b"Operazione annullata. Ritorno al menu principale.")
                require_lease()
                os.write(descriptor, b"0\n")
                until(b"CLIENT_RETURNED 0")
                _, status = os.waitpid(child, 0)
                self.assertEqual(os.waitstatus_to_exitcode(status), 0)
                with lock_path.open("rb") as stream:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertFalse((Path(directory) / "runs").exists())
            finally:
                if status is None:
                    try:
                        os.killpg(child, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    os.waitpid(child, 0)
                os.close(descriptor)


if __name__ == "__main__":
    unittest.main()
