"""Exercise unattended startup without a real installation, WSL or a file dialog."""

import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import venv
import zipfile

import pytest


KIT = Path(__file__).resolve().parents[1] / "scripts/field_kit"
COMMIT = "d" * 40
IMAGE = "sha256:" + "a" * 64
STATE = {"source_commit": COMMIT, "phase": "ready", "wsl_distro": "Test", "resolved_runtime_image": IMAGE}
BINDING = {"source_commit": COMMIT, "backend": "wsl", "wsl_distro": "Test", "runtime_image": IMAGE}


def _write(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8-sig")


def _installation(app, kit):
    runtime = app / ".runtime"
    if sys.platform == "win32":
        # A venv's launcher finds pyvenv.cfg in its parent, just as in Scripts/.
        venv.EnvBuilder(with_pip=False).create(runtime)
        (runtime / "Scripts").rename(runtime / "python")
    else:
        (runtime / "python").mkdir(parents=True)
        (runtime / "python/python.exe").symlink_to(sys.executable)
    version = (kit / "source-version.txt").read_text(encoding="ascii").strip()
    _write(app / ".distribution/installer-manifest.json", {"version": version, "source_commit": COMMIT})
    _write(runtime / "installer/state.json", STATE)
    _write(runtime / "backend.json", BINDING)


@pytest.fixture
def extracted(tmp_path):
    root = tmp_path / "Kit in città"
    archive = tmp_path / "kit.zip"
    runpy.run_path(str(KIT / "build.py"))["build"](archive, COMMIT)
    with zipfile.ZipFile(archive) as kit:
        kit.extractall(root)
    # Guard the interactive boundary even if the suite detection regresses.
    launcher = root / "avvio_windows.ps1"
    launcher.write_bytes(b"function Add-Type { throw 'Unexpected GUI' }\r\n" + launcher.read_bytes())
    # Keep the actual ZIP imports, CLI parser and identity checks. Replace only the workload.
    with (root / "field_benchmark/windows_suite.py").open("a", encoding="utf-8") as suite:
        suite.write("""
import json
sys.platform = "win32"

def run(options, app, output):
    assert sys.flags.isolated and sys.flags.utf8_mode and sys.flags.dont_write_bytecode
    focused = ("joint-60", "single-60", "perf22-60", "perf23-120", "perf23-defaults-120")
    assert options.suite in ("full", *focused) and output.name == "Risultati privati"
    assert options.show_archive is (options.suite in focused)
    Path("launched.json").write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
    return 17
""")
    return root


def _run(tmp_path, command):
    return subprocess.run(command, cwd=tmp_path, env=dict(os.environ, LOCALAPPDATA=str(tmp_path / "Local data")),
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)


@pytest.mark.parametrize("flags", [["--suite", "full"], ["--suite", "perf22-60"], ["--suite", "perf23-120"],
                                   ["--suite", "perf23-defaults-120"], ["--suite", "single-60", "--probe-io", "--compare-screen"]])
def test_isolated_python_dispatches_from_the_extracted_kit(tmp_path, extracted, flags):
    """Keep the real Python half executable on builders without PowerShell."""
    app = tmp_path / "ZIP con spazi è"
    _installation(app, extracted)
    assert "--suite perf23-120" in (extracted / "Benchmark-Sapienza-PERF23.cmd").read_text()
    assert "--suite perf23-defaults-120" in (extracted / "Benchmark-Sapienza-PERF23-Default.cmd").read_text()
    assert (extracted / "field_benchmark/caller_evidence.py").is_file()
    assert (extracted / "field_benchmark/sapienza_120.py").is_file()
    assert "--suite perf22-60" in (extracted / "Benchmark-Sapienza-PERF22.cmd").read_text()
    assert (extracted / "field_benchmark/preparation_probe.py").is_file()
    command = (extracted / "Benchmark-Sapienza-PERF21.cmd").read_text()
    assert "--suite single-60 --probe-io --compare-screen" in command
    assert (extracted / "field_benchmark/read_sample.py").is_file()
    args = ["--app", str(app), *flags, "--output", str(tmp_path / "Risultati privati")]
    result = _run(tmp_path, [app / ".runtime/python/python.exe", "-I", "-B", "-X", "utf8", "-u",
                             extracted / "avvia_kit.py", *args])
    assert result.returncode == 17, result.stdout
    assert json.loads((tmp_path / "launched.json").read_text(encoding="utf-8")) == args


def test_powershell_selects_exactly_one_ready_installation_without_dialogs(tmp_path, extracted):
    if sys.platform == "win32":
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    else:
        shell = shutil.which("pwsh")
        if not shell:
            pytest.skip("Requires Windows PowerShell or pwsh")
    command = [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
               "-File", extracted / "avvio_windows.ps1"]
    result_file = tmp_path / "launched.json"
    local = tmp_path / "Local data"
    standard = local / "Programs/NewPat-Desktop"
    app = tmp_path / "ZIP con spazi è"
    history = local / "NewPat-Desktop/installations"
    _installation(standard, extracted)
    _installation(app, extracted)
    # Both were registered before bootstrap finished. A stale WSL binding
    # disqualifies even an apparently ready installation of the right version.
    _write(standard / ".runtime/installer/state.json", dict(STATE, phase="verifying_installation"))
    _write(app / ".runtime/backend.json", dict(BINDING, source_commit="b" * 40))
    for i, folder in enumerate((standard, app, app)):
        _write(history / f"{i}.json", {"app_dir": str(folder)})
    result = _run(tmp_path, [*command, "--suite", "full"])
    assert result.returncode == 2 and b"Trovate 0 " in result.stdout, result.stdout
    assert not result_file.exists()

    _write(app / ".runtime/backend.json", BINDING)
    for flag in (["--suite=full"], ["--suite", "full"], ["--suite", "joint-60"], ["--suite", "single-60"],
                 ["--suite", "perf22-60"], ["--suite", "perf23-120"], ["--suite", "perf23-defaults-120"],
                 ["--suite", "single-60", "--probe-io", "--compare-screen"]):
        args = [*flag, "--output", str(tmp_path / "Risultati privati")]
        result = _run(tmp_path, [*command, *args])
        assert result.returncode == 17, result.stdout
        assert json.loads(result_file.read_text(encoding="utf-8")) == ["--app", str(app), *args]
        result_file.unlink()

    _write(standard / ".runtime/installer/state.json", STATE)
    result = _run(tmp_path, [*command, "--suite=full"])
    assert result.returncode == 2 and b"Trovate 2 " in result.stdout, result.stdout
    assert not result_file.exists()
