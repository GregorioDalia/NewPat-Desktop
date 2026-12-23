"""Linux handoff and package transaction coordination, without installing software."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from newpat import linux_update as update
from newpat.resources import ResourceLockBusy, admission_directory, analysis_session

SPEC = importlib.util.spec_from_file_location("linux_update_builder", PROJECT / "scripts/build_linux_installer.py")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


@unittest.skipUnless(sys.platform == "linux", "Linux update handoff")
class LinuxUpdateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(patch.dict(os.environ, HOME=str(self.root), NEWPAT_BACKEND="native",
                                     DOCKER_CONTEXT="", DOCKER_HOST="unix:///var/run/docker.sock"))
        self.package = self.root / "newpat-desktop_0.6.1_amd64.deb"
        self.package.write_bytes(b"verified package fixture")
        self.checksum = hashlib.sha256(self.package.read_bytes()).hexdigest()
        self.size = self.package.stat().st_size
        self.state = self.root / "activity"
        self.state.mkdir()
        self.lock = self.state / "activity.lock"
        self.lock.touch()
        self.marker = self.state / "update-in-progress"
        self.request = self.root / "request.json"
        self.request.write_text(json.dumps({
            "schema_version": 1, "package": str(self.package), "sha256": self.checksum,
            "size": self.size, "parents": [{"pid": 9876, "start": "1234"}],
        }))

    def test_verified_package_rejects_tampering_symlink_and_hardlink(self):
        update.verify_package(self.package, self.checksum, self.size)
        with self.assertRaises(update.LinuxUpdateError):
            update.verify_package(self.package, "0" * 64, self.size)
        alias = self.root / "alias" / self.package.name
        alias.parent.mkdir()
        alias.symlink_to(self.package)
        with self.assertRaises(update.LinuxUpdateError):
            update.verify_package(alias, self.checksum, self.size)
        alias.unlink()
        os.link(self.package, alias)
        with self.assertRaises(update.LinuxUpdateError):
            update.verify_package(self.package, self.checksum, self.size)

    def test_only_newpat_deb_names_are_eligible(self):
        unexpected = self.root / "other-desktop_0.9.99_amd64.deb"
        unexpected.write_bytes(self.package.read_bytes())
        with self.assertRaises(update.LinuxUpdateError):
            update.verify_package(unexpected, self.checksum, self.size)

    def test_unsupported_distro_is_rejected(self):
        with patch.object(update.platform, "freedesktop_os_release", return_value={"ID": "debian", "VERSION_ID": "12"}), \
                self.assertRaisesRegex(update.LinuxUpdateError, "Ubuntu 24.04"):
            update.require_supported_host()

    def test_prepare_detached_handoff_retains_no_session_file_descriptors(self):
        def acknowledge(command, **kwargs):
            request = json.loads(Path(command[-1]).read_text())
            ready = Path(command[-1]).parent / "ready.json"
            ready.write_text(json.dumps({"schema_version": 1, "worker_pid": 9876,
                                        "parents": request["parents"]}))
            return Mock(poll=Mock(return_value=None))

        with patch.object(update, "require_supported_host"), \
                patch.object(update.os, "geteuid", return_value=1000), \
                patch.object(update.os, "access", return_value=True), \
                patch.object(update, "LOCK", self.lock), patch.object(update, "MARKER", self.marker), \
                patch.object(update, "_cache_directory", return_value=self.root), \
                patch.object(update, "_process_identity", return_value="123"), \
                patch.dict(os.environ, {"NEWPAT_LAUNCHER_PID": "5678"}), \
                patch.object(update.subprocess, "Popen", side_effect=acknowledge) as launch:
            result = update.start_linux_update(self.package, self.checksum, self.size,
                                                parent_pid=1234, project_dir=update.APP)
        self.assertTrue(result)
        command = launch.call_args.args[0]
        self.assertEqual(command[:5], [str(update.TERMINAL), "-e", str(update.PYTHON), "-I", "-B"])
        self.assertTrue(launch.call_args.kwargs["close_fds"])
        self.assertTrue(launch.call_args.kwargs["start_new_session"])
        self.assertNotIn("shell", launch.call_args.kwargs)
        request = json.loads(Path(command[-1]).read_text())
        self.assertEqual(request["parents"], [{"pid": 1234, "start": "123"}, {"pid": 5678, "start": "123"}])
        self.assertTrue(Path(command[-3]).is_file())
        self.assertFalse(Path(command[-3]).is_relative_to(update.APP))

    def test_no_privilege_frontend_leaves_actionable_manual_command(self):
        with patch.object(update, "require_supported_host"), \
                patch.object(update.os, "geteuid", return_value=1000), \
                patch.object(update.os, "access", return_value=False), \
                patch.object(update.subprocess, "Popen") as launch, \
                self.assertRaisesRegex(update.LinuxUpdateError, "sudo apt install"):
            update.start_linux_update(self.package, self.checksum, self.size, project_dir=update.APP)
        launch.assert_not_called()
        self.assertTrue(self.package.is_file())

    def test_failed_terminal_cancels_late_worker_and_keeps_application_open(self):
        with patch.object(update, "require_supported_host"), \
                patch.object(update.os, "geteuid", return_value=1000), \
                patch.object(update.os, "access", return_value=True), \
                patch.object(update, "LOCK", self.lock), patch.object(update, "MARKER", self.marker), \
                patch.object(update, "_cache_directory", return_value=self.root), \
                patch.object(update, "_process_identity", return_value="123"), \
                patch.dict(os.environ, {"NEWPAT_LAUNCHER_PID": ""}), \
                patch.object(update.subprocess, "Popen", return_value=Mock(poll=Mock(return_value=1))), \
                self.assertRaisesRegex(update.LinuxUpdateError, "NewPat rimane aperto"):
            update.start_linux_update(self.package, self.checksum, self.size,
                                      parent_pid=1234, project_dir=update.APP)
        pending = list(self.root.glob("handoff-*/request.json"))
        self.assertEqual(len(pending), 1)
        self.assertTrue(pending[0].with_name("cancel").is_file())
        with patch.object(update, "require_supported_host"), patch.object(update.subprocess, "run") as run:
            self.assertEqual(update.run_handoff(pending[0]), 1)
        run.assert_not_called()

    def test_unconfirmed_terminal_cannot_offer_a_package_changed_during_launch(self):
        def modify(*args):
            self.package.write_bytes(b"?" * self.size)
            return False

        with (patch.object(update, "require_supported_host"),
              patch.object(update.os, "geteuid", return_value=1000),
              patch.object(update.os, "access", return_value=True),
              patch.object(update, "LOCK", self.lock), patch.object(update, "MARKER", self.marker),
              patch.object(update, "_cache_directory", return_value=self.root),
              patch.object(update, "_process_identity", return_value="123"),
              patch.object(update.subprocess, "Popen"),
              patch.object(update, "_wait_for_acknowledgement", side_effect=modify),
              self.assertRaises(update.LinuxPackageError)):
            update.start_linux_update(self.package, self.checksum, self.size, project_dir=update.APP)
        directory, = self.root.glob("handoff-*")
        self.assertTrue((directory / "cancel").is_file())

    def test_timeout_and_interrupt_cancel_the_pending_handoff(self):
        for phase in ("timeout", "interrupt_wait", "interrupt_spawn", "spawn_error"):
            expected = KeyboardInterrupt if phase.startswith("interrupt") else update.LinuxUpdateError
            spawn_error = {"interrupt_spawn": KeyboardInterrupt(), "spawn_error": OSError()}.get(phase)
            with self.subTest(phase=phase):
                self.request.unlink(missing_ok=True)
                with patch.object(update, "require_supported_host"), \
                        patch.object(update.os, "geteuid", return_value=1000), \
                        patch.object(update.os, "access", return_value=True), \
                        patch.object(update, "LOCK", self.lock), patch.object(update, "MARKER", self.marker), \
                        patch.object(update, "_cache_directory", return_value=self.root), \
                        patch.object(update, "_process_identity", return_value="123"), \
                        patch.dict(os.environ, {"NEWPAT_LAUNCHER_PID": ""}), \
                        patch.object(update.subprocess, "Popen", side_effect=spawn_error), \
                        patch.object(update, "_wait_for_acknowledgement", return_value=False,
                                     side_effect=KeyboardInterrupt if phase == "interrupt_wait" else None), \
                        self.assertRaises(expected):
                    update.start_linux_update(self.package, self.checksum, self.size,
                                              parent_pid=1234, project_dir=update.APP)
                requests = list(self.root.glob("handoff-*/request.json"))
                self.assertTrue(requests)
                self.assertTrue(all(path.with_name("cancel").exists() for path in requests))

    def test_acknowledgement_deadline_is_bounded(self):
        with patch.object(update.time, "monotonic", side_effect=[0, 16]):
            self.assertFalse(update._wait_for_acknowledgement(self.root, [], Mock()))

    def test_slow_verification_acknowledges_start_and_rejects_package_changed_after_launch(self):
        # Block the real worker at its checksum read. The parent's launch
        # handshake must finish without waiting for that read to complete.
        (self.root / "state.json").write_text(json.dumps({"phase": "waiting_for_application"}))
        script = (
            "import pathlib, subprocess, sys, time; "
            f"sys.path.insert(0,{str(PROJECT / 'src')!r}); "
            "from newpat import linux_update as m; "
            f"root=pathlib.Path({str(self.root)!r}); "
            "m.require_supported_host=lambda:None; m.wait_for_parents=lambda *a,**k:None; "
            "m._other_sessions_running=lambda:False; original_verify=m.verify_package; "
            "subprocess.run=lambda *a,**k: (root/'apt-called').touch(); "
            "\ndef slow_verify(*args):\n"
            "    (root/'hash-started').touch()\n"
            "    deadline=time.monotonic()+10\n"
            "    while not (root/'release-hash').exists():\n"
            "        if time.monotonic()>deadline: raise RuntimeError('test verification timed out')\n"
            "        time.sleep(.01)\n"
            "    original_verify(*args)\n"
            "m.verify_package=slow_verify\n"
            "raise SystemExit(m.run_handoff(root/'request.json'))\n"
        )
        process = subprocess.Popen([sys.executable, "-c", script],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            self.assertTrue(update._wait_for_acknowledgement(
                self.root, [{"pid": 9876, "start": "1234"}], process))
            self.assertIsNone(process.poll())
            self.assertFalse((self.root / "apt-called").exists())
            # Even though the parent accepted the launch, APT must see only a
            # package whose current bytes still match the advertised digest.
            self.package.write_bytes(b"x" * self.size)
            (self.root / "release-hash").touch()
            output, _ = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 1, output)
            self.assertIn("checksum", output)
            self.assertFalse((self.root / "apt-called").exists())
            self.assertEqual(json.loads((self.root / "state.json").read_text())["phase"], "failed")
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)

    def test_cancel_during_package_verification_prevents_apt(self):
        original_verify = update.verify_package

        def cancel_during_read(*args):
            self.assertTrue((self.root / "ready.json").exists())
            self.assertEqual(json.loads((self.root / "state.json").read_text())["phase"],
                             "verifying_package")
            original_verify(*args)
            (self.root / "cancel").touch()

        with patch.object(update, "require_supported_host"), patch.object(update, "wait_for_parents"), \
                patch.object(update, "_other_sessions_running", return_value=False), \
                patch.object(update, "verify_package", side_effect=cancel_during_read) as verify, \
                patch.object(update.subprocess, "run") as run:
            self.assertEqual(update.run_handoff(self.request), 1)
        verify.assert_called_once()
        run.assert_not_called()

    def test_malformed_package_metadata_is_rejected_before_acknowledgement(self):
        original = json.loads(self.request.read_text())
        for mutation in ({"sha256": None}, {"sha256": "bad"}, {"size": True},
                         {"package": 12}, {"package": "relative.deb"}):
            with self.subTest(mutation=mutation):
                self.request.write_text(json.dumps(dict(original, **mutation)))
                with patch.object(update, "require_supported_host"), \
                        patch.object(update.subprocess, "run") as run:
                    self.assertEqual(update.run_handoff(self.request), 1)
                self.assertFalse((self.root / "ready.json").exists())
                run.assert_not_called()

    def test_cache_parent_symlink_is_rejected_without_changing_target_permissions(self):
        actual = self.root / "actual"
        actual.mkdir(mode=0o755)
        alias = self.root / "alias"
        alias.symlink_to(actual, target_is_directory=True)
        with patch.dict(os.environ, {"XDG_CACHE_HOME": str(alias)}), \
                self.assertRaisesRegex(update.LinuxUpdateError, "collegamenti simbolici"):
            update._cache_directory()
        self.assertEqual(list(actual.iterdir()), [])
        self.assertEqual(actual.stat().st_mode & 0o777, 0o755)

    def test_manual_installation_requires_current_package_and_channel(self):
        from newpat.errors import NewPatError

        original = self.package.read_bytes()
        with (patch.object(update, "require_supported_host"),
              patch.object(update.os, "geteuid", return_value=1000),
              patch.object(update.os, "access", return_value=False),
              patch.object(update.subprocess, "Popen") as launch):
            for project in (self.root, update.APP):
                for fault in ("intact", "changed", "missing", "channel"):
                    with self.subTest(project=project, fault=fault):
                        self.package.write_bytes(original)
                        channel = Mock()
                        if fault == "changed":
                            self.package.write_bytes(b"?" * self.size)
                        elif fault == "missing":
                            self.package.unlink()
                        elif fault == "channel":
                            channel.side_effect = NewPatError("Channel changed")
                        expected = {"intact": update.LinuxUpdateError, "channel": NewPatError}
                        with self.assertRaises(expected.get(fault, update.LinuxPackageError)) as caught:
                            update.start_linux_update(self.package, self.checksum, self.size,
                                                      project_dir=project, before_handoff=channel)
                        self.assertEqual(update.manual_install_command(self.package) in str(caught.exception),
                                         fault == "intact")
                        self.assertEqual(channel.call_count, int(fault in ("intact", "channel")))
                        if project == self.root and fault == "intact":
                            self.assertIn("pacchetto installato", str(caught.exception))
            launch.assert_not_called()

    def test_handoff_waits_then_installs_prepares_and_reopens_as_original_user(self):
        completed = subprocess.CompletedProcess([], 0)
        with patch.object(update, "require_supported_host"), \
                patch.object(update, "wait_for_parents") as wait, \
                patch.object(update, "_other_sessions_running", return_value=False), \
                patch.object(update, "MARKER", self.marker), \
                patch.object(update.subprocess, "run", return_value=completed) as run, \
                patch.object(update.os, "execv", side_effect=SystemExit(0)) as reopen:
            with self.assertRaises(SystemExit) as exited:
                update.run_handoff(self.request)
            self.assertEqual(exited.exception.code, 0)
        wait.assert_called_once_with([{"pid": 9876, "start": "1234"}], cancel=self.root / "cancel")
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands, [
            [str(update.PKEXEC), str(update.APT), "install", "--", str(self.package)],
            ["/usr/bin/newpat", "--setup"],
        ])
        reopen.assert_called_once_with("/usr/bin/newpat", ["/usr/bin/newpat"])
        self.assertEqual(json.loads((self.root / "state.json").read_text())["phase"], "ready")

    def test_reopened_session_keeps_running_and_holds_lease_after_terminal_sigint(self):
        import fcntl

        # The installed launcher is replaced only with a small foreground client
        # fixture; the handoff, process replacement and group signals are real.
        client = self.root / "client.py"
        client.write_text(
            "import fcntl, pathlib, signal, time\n"
            f"root=pathlib.Path({str(self.root)!r})\n"
            "lease=(root/'activity/activity.lock').open('rb')\n"
            "fcntl.flock(lease,fcntl.LOCK_SH)\n"
            "signal.signal(signal.SIGINT,lambda *_: (root/'interrupted').touch())\n"
            "(root/'client-ready').touch()\n"
            "while not (root/'finish').exists(): time.sleep(.01)\n"
        )
        script = (
            "import pathlib, subprocess, sys, os; "
            f"sys.path.insert(0,{str(PROJECT / 'src')!r}); "
            "from newpat import linux_update as m; "
            f"root=pathlib.Path({str(self.root)!r}); "
            "m.require_supported_host=lambda:None; m.wait_for_parents=lambda *a,**k:None; "
            "m._other_sessions_running=lambda:False; m.MARKER=root/'activity/update-in-progress'; "
            "realrun=subprocess.run; realexec=os.execv; "
            "command=[sys.executable,str(root/'client.py')]; "
            "subprocess.run=lambda args,**kw: realrun(command,**kw) if args==['/usr/bin/newpat'] "
            "else subprocess.CompletedProcess(args,0); "
            "os.execv=lambda path,args: realexec(command[0],command) if "
            "(path,args)==('/usr/bin/newpat',['/usr/bin/newpat']) else realexec(path,args); "
            "raise SystemExit(m.run_handoff(root/'request.json'))"
        )
        process = subprocess.Popen([sys.executable, "-c", script], start_new_session=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

        def await_file(name):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if (self.root / name).exists():
                    return
                if process.poll() is not None:
                    self.fail(f"Handoff exited before {name}: {process.communicate()[0]}")
                time.sleep(.01)
            self.fail(f"Handoff did not produce {name}")

        try:
            await_file("client-ready")
            os.killpg(process.pid, signal.SIGINT)
            await_file("interrupted")
            time.sleep(.4)
            self.assertIsNone(process.poll(), "Handoff killed the recovered foreground client")
            with self.lock.open("rb") as stream:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            (self.root / "finish").touch()
            output, _ = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, output)
            with self.lock.open("rb") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate(timeout=10)

    def test_detached_worker_also_rejects_an_orphan_registered_via_native_alias(self):
        from newpat.desktop.admission import DesktopAdmission
        from newpat.experiments.options import ExecutionOptions
        with patch.dict(os.environ, DOCKER_CONTEXT="lab"):
            ticket = DesktopAdmission({"backend": "native"}, "alias")
            with ticket.registration():
                ticket.try_admit(4, 4096, ExecutionOptions(), None, daemon_id="alpha")
                ticket.unconfirmed_cleanup = True
        with self.assertRaises(update.LinuxUpdateError), update._native_installation_lease():
            self.fail("An alias reservation was not checked before installation")
        self.assertTrue(ticket.path.is_file())

    def test_late_reservation_vetoes_apt_and_helper_keeps_resource_lock_until_apt_exits(self):
        queue = admission_directory(self.root, {"backend": "native"})
        queue.mkdir(parents=True)
        ticket = queue / "late.json"

        def apt(*args, **kwargs):
            with self.assertRaises(ResourceLockBusy), analysis_session():
                self.fail("Analysis started during installation")
            return subprocess.CompletedProcess(args, 1)

        with (patch.object(update, "require_supported_host"), patch.object(update, "wait_for_parents"),
              patch.object(update, "LOCK", self.lock), patch.object(update, "MARKER", self.marker),
              patch.object(update.subprocess, "run", side_effect=apt) as run):
            with analysis_session():
                self.assertEqual(update.run_handoff(self.request), 1)
            ticket.write_bytes(b'{"state":"running"}')
            self.assertEqual(update.run_handoff(self.request), 1)
            self.assertTrue(ticket.exists())
            run.assert_not_called()
            ticket.unlink()
            self.assertEqual(update.run_handoff(self.request), 1)
            run.assert_called_once()
            with analysis_session():
                self.assertTrue(self.package.is_file())

    def test_other_session_prevents_apt_or_any_process_termination(self):
        with patch.object(update, "require_supported_host"), patch.object(update, "wait_for_parents"), \
                patch.object(update, "_other_sessions_running", return_value=True), \
                patch.object(update.subprocess, "run") as run:
            self.assertEqual(update.run_handoff(self.request), 1)
        run.assert_not_called()
        self.assertTrue(self.package.exists())

    def test_failed_apt_or_runtime_never_reopens_wizard(self):
        for results, calls in (([1], 1), ([0, 1], 2)):
            with self.subTest(results=results), \
                    patch.object(update, "require_supported_host"), patch.object(update, "wait_for_parents"), \
                    patch.object(update, "_other_sessions_running", return_value=False), \
                    patch.object(update, "MARKER", self.marker), \
                    patch.object(update.subprocess, "run", side_effect=[subprocess.CompletedProcess([], code) for code in results]) as run:
                self.assertEqual(update.run_handoff(self.request), 1)
                self.assertEqual(run.call_count, calls)
                self.assertEqual(json.loads((self.root / "state.json").read_text())["phase"], "failed")

    def test_reused_pid_does_not_block_handoff(self):
        with patch.object(update, "_process_identity", return_value="different"), \
                patch.object(update.time, "sleep") as sleep:
            update.wait_for_parents([{"pid": 1234, "start": "old"}])
        sleep.assert_not_called()

    def test_shared_session_lock_is_visible_to_handoff(self):
        import fcntl
        with self.lock.open("rb") as stream, patch.object(update, "LOCK", self.lock):
            fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
            self.assertTrue(update._other_sessions_running())
        with patch.object(update, "LOCK", self.lock):
            self.assertFalse(update._other_sessions_running())


@unittest.skipUnless(sys.platform == "linux" and shutil.which("flock"), "Linux package flock coordination")
class PackageCoordinationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / "package-state"
        self.hooks = {}
        for name, raw in builder.maintainer_scripts().items():
            # Only fixture destination/owner are changed; actual transaction and
            # lock operations are executed by /bin/sh in separate processes.
            text = raw.decode().replace("state=/var/lib/newpat-desktop", f"state={self.state}")
            text = text.replace('!= 0 ]', f'!= {os.getuid()} ]')
            path = self.root / name
            path.write_text(text)
            self.hooks[name] = path

    def hook(self, name, argument):
        return subprocess.run(["/bin/sh", str(self.hooks[name]), argument], capture_output=True, text=True)

    def test_preinst_and_configure_guard_full_unpack_interval(self):
        import fcntl
        self.assertEqual(self.hook("preinst", "install").returncode, 0)
        lock = self.state / "activity.lock"
        marker = self.state / "update-in-progress"
        inode = lock.stat().st_ino
        self.assertTrue(marker.exists())
        self.assertEqual(self.hook("postinst", "configure").returncode, 0)
        self.assertFalse(marker.exists())
        with lock.open("rb") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
            result = self.hook("preinst", "upgrade")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("wait for analyses", result.stderr)
            self.assertFalse(marker.exists())
        self.assertEqual(self.hook("preinst", "upgrade").returncode, 0)
        self.assertTrue(marker.exists())
        # The old package's postrm upgrade must not reopen launch during unpack.
        self.assertEqual(self.hook("postrm", "upgrade").returncode, 0)
        self.assertTrue(marker.exists())
        self.assertEqual(self.hook("postinst", "configure").returncode, 0)
        self.assertFalse(marker.exists())
        self.assertEqual(lock.stat().st_ino, inode)

    def test_removal_refuses_live_session_and_keeps_lock_inode(self):
        import fcntl
        self.assertEqual(self.hook("preinst", "install").returncode, 0)
        self.assertEqual(self.hook("postinst", "configure").returncode, 0)
        lock = self.state / "activity.lock"
        inode = lock.stat().st_ino
        with lock.open("rb") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
            self.assertNotEqual(self.hook("prerm", "remove").returncode, 0)
        self.assertEqual(self.hook("prerm", "remove").returncode, 0)
        self.assertTrue((self.state / "update-in-progress").exists())
        self.assertEqual(self.hook("postrm", "purge").returncode, 0)
        self.assertFalse((self.state / "update-in-progress").exists())
        self.assertEqual(lock.stat().st_ino, inode)

    def test_unsafe_symlink_state_is_never_followed(self):
        victim = self.root / "victim"
        victim.mkdir()
        self.state.symlink_to(victim, target_is_directory=True)
        self.assertNotEqual(self.hook("preinst", "install").returncode, 0)
        self.assertEqual(list(victim.iterdir()), [])

    def test_update_remains_blocked_until_configure_or_completed_rollback(self):
        marker = self.state / "update-in-progress"
        self.assertEqual(self.hook("preinst", "upgrade").returncode, 0)
        self.assertEqual(self.hook("postrm", "abort-upgrade").returncode, 0)
        self.assertTrue(marker.exists())
        self.assertEqual(self.hook("postinst", "abort-upgrade").returncode, 0)
        self.assertFalse(marker.exists())
        self.assertEqual(self.hook("preinst", "upgrade").returncode, 0)
        self.assertTrue(marker.exists())
        self.assertEqual(self.hook("postinst", "configure").returncode, 0)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
