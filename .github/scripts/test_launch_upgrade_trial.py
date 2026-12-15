"""Exercise the external bench without installing a package or starting a runtime."""

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import launch_upgrade_trial as bench


ROOT = bench.SCRIPT.parents[2]
PIN = "a" * 64


class InstalledSessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.app, self.trial = root / "installed client", root / "trial 'A' (1)"
        self.trial.mkdir()
        self.script = root / "review" / bench.SCRIPT.name
        self.script.parent.mkdir()
        shutil.copyfile(bench.SCRIPT, self.script)
        source = self.app / "src/newpat"
        (source / "desktop").mkdir(parents=True)
        (source / "__init__.py").touch()
        (source / "desktop/__init__.py").touch()
        (source / "errors.py").write_text("class NewPatError(Exception): pass\n")
        (source / "activity.py").write_text("""
from contextlib import contextmanager
@contextmanager
def activity_session(*, project_dir):
    print("entered")
    try:
        yield
    finally:
        print("released")
""")
        (source / "paths.py").write_text("""
import os
from pathlib import Path
class ProjectLayout:
    project_dir = Path(os.environ["NEWPAT_PROJECT_DIR"])
    @classmethod
    def discover(cls):
        return cls()
""")
        (source / "desktop/service.py").write_text("""
class GuiService:
    def __init__(self, layout, *, update_opener):
        self.result = update_opener(layout.project_dir)
""")
        (source / "desktop/app.py").write_text("""
class DesktopApplication:
    def __init__(self, *, service):
        self.service = service
    def run(self):
        print(self.service.result)
        return 85
""")
        self.script.with_name("upgrade_trial.py").write_text("""
from newpat.errors import NewPatError
def installed_transport(project, directory, digest):
    if directory.name != "trial 'A' (1)" or digest != "a" * 64:
        raise NewPatError("trial refused")
    return lambda app: "installed GUI" if app == project else "wrong project"
""")
        for name in ("newpat.py", "upgrade_trial.py", "sitecustomize.py"):
            (self.trial / name).write_text("raise RuntimeError('loaded untrusted code')\n")

    def run_gui(self, digest=PIN, *, trial=None, isolated=True, project=None):
        # Substitute only the machine-specific interpreter location in this fixture.
        driver = (
            "import runpy, sys; main=runpy.run_path(sys.argv.pop(1))['main']; "
            "main.__globals__['_check_host']=lambda app: None; raise SystemExit(main())"
        )
        env = dict(os.environ, PYTHONPATH=str(self.trial), NEWPAT_LAUNCHER_PID=str(os.getpid()),
                   NEWPAT_PROJECT_DIR=str(project or self.app), NEWPAT_RUNTIME_IMAGE="prepared")
        command = [sys.executable, *(["-I"] if isolated else []), "-B", "-c", driver,
                   str(self.script), "--prepared", "--app", str(self.app), "--trial",
                   str(trial or self.trial), "--sha256", digest]
        return subprocess.run(command, cwd=self.trial, env=env, text=True, capture_output=True, timeout=30)

    def test_isolated_gui_holds_and_releases_activity_and_preserves_exit_code(self):
        run = self.run_gui()
        self.assertEqual(run.returncode, 85, run.stderr)
        self.assertEqual(run.stdout.splitlines()[0], "entered")
        self.assertEqual(run.stdout.splitlines()[-2:], ["installed GUI", "released"])
        self.assertFalse(list(self.app.rglob("__pycache__")))

    def test_transport_refusal_releases_activity_without_starting_gui(self):
        run = self.run_gui("b" * 64)
        self.assertEqual(run.returncode, 2)
        self.assertIn("trial refused", run.stderr)
        self.assertEqual(run.stdout.splitlines(), ["entered", "released"])

    def test_bad_arguments_or_crossed_installation_do_not_reach_gui(self):
        for change in (dict(trial=self.app), dict(project=self.trial), dict(digest=""),
                       dict(isolated=False)):
            with self.subTest(change=change):
                run = self.run_gui(**change)
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertNotIn("installed GUI", run.stdout)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        # Load the repository launchers in a private module namespace.
        for context in (patch.dict(sys.modules), patch.object(sys, "path", list(sys.path))):
            context.start()
            self.addCleanup(context.stop)
        self.trial = ROOT.parent / "trial 'A' (1)"
        self.gui = [str(bench.SCRIPT), "--prepared", "--app", str(ROOT),
                    "--trial", str(self.trial), "--sha256", PIN]

    def test_linux_setup_uses_original_cli_and_only_gui_receives_trial(self):
        linux = bench._load(ROOT / "installer/linux/launch.py")
        checks = (["doctor", "--runtime"], ["self-test"])
        originals = [linux.cli_command(ROOT, args) for args in checks]

        def prepare(*args, **kwargs):
            self.assertEqual([linux.cli_command(ROOT, values) for values in checks], originals)
            return "prepared-image"

        def run(app, args, environment):
            self.assertEqual(environment["NEWPAT_RUNTIME_IMAGE"], "prepared-image")
            self.assertEqual(linux.cli_command(app, args), [sys.executable, "-I", "-B", *self.gui])
            return 85

        with patch.object(bench, "_load", return_value=linux), patch.object(sys, "platform", "linux"), \
                patch.object(linux, "require_host"), patch.object(linux, "gui_startup"), \
                patch.object(linux, "ensure_ready", side_effect=prepare) as ready, \
                patch.object(linux, "run_cli", side_effect=run):
            self.assertEqual(bench._unix_launch(ROOT, self.trial, PIN), 85)
            ready.assert_called_once()

    def test_linux_failed_preparation_does_not_open_the_client(self):
        linux = bench._load(ROOT / "installer/linux/launch.py")
        with patch.object(bench, "_load", return_value=linux), patch.object(sys, "platform", "linux"), \
                patch.object(linux, "require_host"), patch.object(linux, "gui_startup"), \
                patch.object(linux, "ensure_ready", side_effect=linux.SetupError("offline")), \
                patch.object(linux, "run_cli") as run, patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(bench._unix_launch(ROOT, self.trial, PIN), 1)
            run.assert_not_called()

    def test_mac_preserves_preparation_and_cwd_and_rejects_unexpected_command(self):
        mac = bench._load(ROOT / "installer/macos/launch.py")
        foreground = mac.run_foreground = Mock(side_effect=[0, 85])
        prefix = ["bundled-python", "-I", "-B", "-c"]
        runtime = [*prefix, mac.RUNTIME_CODE, str(ROOT / "src"), "prepare"]

        def launch(args, app):
            self.assertEqual(mac.run_foreground(runtime, env={}), 0)
            foreground.assert_called_once_with(runtime, env={}, cwd=None)
            with self.assertRaises(ValueError):
                mac.run_foreground([*prefix, "unexpected", "gui"], env={})
            gui = [*prefix, mac.CLI_CODE, str(app / "src"), *args]
            return mac.run_foreground(gui, env={"ready": "1"}, cwd=ROOT.parent)

        with patch.object(bench, "_load", return_value=mac), patch.object(sys, "platform", "darwin"), \
                patch.object(mac, "launch", side_effect=launch):
            self.assertEqual(bench._unix_launch(ROOT, self.trial, PIN), 85)
        foreground.assert_called_with(["bundled-python", "-I", "-B", *self.gui],
                                      env={"ready": "1"}, cwd=ROOT.parent)

    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell bridge")
    def test_windows_checks_readiness_before_starting_the_installed_interpreter(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            app, trial = root / "active version", root / "trial data"
            for path in (trial, app / "scripts/windows", app / "installer/windows",
                         app / ".runtime/installer", app / ".distribution"):
                path.mkdir(parents=True)
            (app / "scripts/windows/common.ps1").write_text(r"""
function Get-NewPatPython($Project) { Join-Path $Project 'python.cmd' }
function Set-NewPatEnvironment($Project) { $env:NEWPAT_PROJECT_DIR = $Project }
""")
            (app / "installer/windows/bootstrap-common.ps1").write_text("""
function Read-NewPatInstallerManifest($Path) { Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json }
function Assert-NewPatRuntimeBinding($Manifest, $State, $Configuration) {
    if (-not $Configuration.bound) { throw 'unbound' }
}
""")
            # Report each argument separately, including the two directories with spaces.
            arguments = "".join(f'echo "%~{i}"\n' for i in range(1, 10))
            (app / "python.cmd").write_text(
                '@echo off\necho "%NEWPAT_PROJECT_DIR%"\n' + arguments + 'exit /b 85\n')
            manifest = dict(version="1.0.0", source_commit="a" * 40, runtime_image="image")
            (app / ".distribution/installer-manifest.json").write_text(json.dumps(manifest))
            for phase, bound in (("ready", True), ("failed", True), ("ready", False)):
                state = dict(manifest, schema_version=1, phase=phase)
                (app / ".runtime/installer/state.json").write_text(json.dumps(state))
                (app / ".runtime/backend.json").write_text(json.dumps(dict(bound=bound)))
                reply = subprocess.run(["powershell.exe", "-NoProfile", "-File", str(bench.SCRIPT.with_suffix(".ps1")),
                                        "-App", str(app), "-Trial", str(trial), "-Sha256", PIN],
                                       capture_output=True, text=True, timeout=30)
                if phase == "ready" and bound:
                    self.assertEqual(reply.returncode, 85, reply.stderr)
                    # The runner can expose TEMP through an 8.3 alias while PowerShell
                    # expands it. Compare filesystem identities and keep the argument order.
                    values = [line.strip('"') for line in reply.stdout.splitlines()]
                    self.assertEqual(len(values), 10, reply.stdout)
                    self.assertTrue(app.samefile(values[0]))
                    self.assertEqual(values[1:3], ["-I", "-B"])
                    self.assertTrue(bench.SCRIPT.samefile(values[3]))
                    self.assertEqual(values[4], "--app")
                    self.assertTrue(app.samefile(values[5]))
                    self.assertEqual(values[6], "--trial")
                    self.assertTrue(trial.samefile(values[7]))
                    self.assertEqual(values[8:], ["--sha256", PIN])
                else:
                    self.assertNotEqual(reply.returncode, 0)
                    self.assertNotIn("--trial", reply.stdout)
