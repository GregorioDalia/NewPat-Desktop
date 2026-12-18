"""Launch one installed desktop session against a pinned, staged delivery."""

import argparse
import importlib.util
import os
from pathlib import Path
import re
import sys


SCRIPT = Path(__file__).resolve()
LINUX_APP = Path("/opt/newpat-desktop")


def _load(path):
    """Load exactly the requested file without adding its directory to sys.path."""
    if path.is_symlink() or not path.is_file() or path.resolve() != path:
        raise ValueError(f"Missing or redirected module: {path.name}")
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _installed_source(app):
    source = app / "src"
    expected = source / "newpat/__init__.py"
    if not expected.is_file() or expected.resolve() != expected:
        raise ValueError("Missing or redirected installed client")
    sys.path.insert(0, str(source))
    spec = importlib.util.find_spec("newpat")
    if spec is None or spec.origin != str(expected):
        raise ValueError("The client must be imported from the selected installation")


def _gui(app, trial, digest):
    """The client itself exits with the installer's handoff code."""
    from newpat.activity import activity_session
    from newpat.paths import ProjectLayout

    layout = ProjectLayout.discover()
    if layout.project_dir != app or not os.environ.get("NEWPAT_RUNTIME_IMAGE"):
        raise ValueError("Missing preparation or wrong active installation")
    with activity_session(project_dir=app):
        from newpat.desktop.app import DesktopApplication
        from newpat.desktop.service import GuiService

        for name, module in tuple(sys.modules.items()):
            if name.split(".")[0] in {"newpat", "newpat_scientific"}:
                if not Path(module.__file__).resolve().is_relative_to(app / "src"):
                    raise ValueError("Unexpected client module outside the installed application")
        delivery = _load(SCRIPT.with_name("upgrade_trial.py"))
        transport = delivery.installed_transport(app, trial, digest)
        if not callable(transport):
            raise ValueError("No staged delivery available")
        print("Staged update trial only. Public delivery is not being tested.", flush=True)
        return DesktopApplication(service=GuiService(layout, update_opener=transport)).run()


def _unix_launch(app, trial, digest):
    """Retain the installed supervisor, startup notice, runtime checks and leases."""
    mac = sys.platform == "darwin"
    child = [str(SCRIPT), "--prepared", "--app", str(app), "--trial", str(trial), "--sha256", digest]

    def gui_command(command):
        # Refuse launcher drift. Inputs are separate argv values, never Python source.
        if command[1:] != ["-I", "-B", "-c", launcher.CLI_CODE, str(app / "src"), "gui"]:
            raise ValueError("Unsupported installed GUI command")
        return [command[0], "-I", "-B", *child]

    if mac:
        launcher = _load(app / "installer/macos/launch.py")
        foreground = launcher.run_foreground

        def run_foreground(command, *, env, cwd=None):
            if command[1:5] != ["-I", "-B", "-c", launcher.RUNTIME_CODE]:
                command = gui_command(command)
            return foreground(command, env=env, cwd=cwd)

        launcher.run_foreground = run_foreground
        return launcher.launch(["gui"], app)

    from newpat.activity import activity_session

    def cli_command(project, arguments):
        command = original(project, arguments)
        return gui_command(command) if arguments == ["gui"] else command

    # /usr/bin/newpat holds this shared lease during preparation and the GUI.
    # Call launch directly, as the normal main maps an approved handoff to zero.
    with activity_session(project_dir=app):
        launcher = _load(app / "installer/linux/launch.py")
        original = launcher.cli_command
        launcher.cli_command = cli_command
        return launcher.launch(["gui"])


def _check_host(app):
    if sys.platform == "linux" and app == LINUX_APP:
        python = Path("/usr/bin/python3.12")
    elif sys.platform == "darwin" and app.name == "app" and app.parent.name == "Resources":
        python = app.parent / "python/bin/python3.12"
    elif sys.platform == "win32":
        python = app / ".runtime/python/python.exe"
    else:
        raise ValueError("Select the installed application directory on a supported desktop")
    if not python.samefile(sys.executable):
        raise ValueError(f"Run the trial with the installed interpreter {python}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--trial", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--prepared", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
            raise ValueError("Run the launcher with python -I -B")
        if not re.fullmatch("[a-f0-9]{64}", args.sha256):
            raise ValueError("Supply the expected lowercase SHA-256 of trial.json")
        app, trial = args.app.resolve(strict=True), args.trial.resolve(strict=True)
        if (not trial.is_dir() or args.trial.is_symlink() or app.is_relative_to(trial)
                or trial.is_relative_to(app) or SCRIPT.is_relative_to(trial)):
            raise ValueError("Keep the delivery directory separate from the bench and installed code")
        _check_host(app)
        if sys.platform == "darwin" and not args.prepared:
            # The bundled supervisor checks its source inventory before importing NewPat.
            return _unix_launch(app, trial, args.sha256)
        _installed_source(app)
        from newpat.errors import NewPatError
        try:
            if sys.platform == "linux" and not args.prepared:
                return _unix_launch(app, trial, args.sha256)
            if sys.platform != "win32":
                if os.environ.get("NEWPAT_LAUNCHER_PID") != str(os.getppid()):
                    raise ValueError("The installed supervisor is not active")
            return _gui(app, trial, args.sha256)
        except NewPatError as error:
            raise ValueError(str(error)) from error
    except (ImportError, OSError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
