"""Create the Windows/macOS field benchmark kit from this source checkout."""

import argparse
import re
import stat
import subprocess
import tempfile
import tomllib
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNNER = HERE.parent / "field_benchmark"
PROJECT = HERE.parents[1] / "pyproject.toml"
DRIVERS = ("field_benchmark.py", "measurements.py", "synthetic.py", "downstream.py", "caller_comparison.py",
           "kit_identity.py", "version_comparison.py", "windows_suite.py", "paired_summary.py", "field_archive.py",
           "suite_smoke.py", "sapienza_120.py", "caller_evidence.py", "io_probe.py", "read_sample.py", "preparation_probe.py")
LAUNCHERS = ("LEGGIMI.txt", "Avvia-Collaudo-Mac.command", "Avvia-Collaudo-Windows.cmd",
             "avvio.py", "avvia_kit.py", "avvio_windows.ps1", "Confronto-caller.txt",
             "Confronta-Versioni-Windows.cmd", "Confronto-versioni.txt", "Benchmark-Sapienza-Windows.cmd",
             "Benchmark-Sapienza-60.cmd", "Benchmark-Sapienza-PERF20.cmd", "Benchmark-Sapienza-PERF21.cmd",
             "Benchmark-Sapienza-PERF22.cmd", "Benchmark-Sapienza-PERF23.cmd",
             "Benchmark-Sapienza-PERF23-Default.cmd")


def member(name):
    entry = zipfile.ZipInfo(name)
    entry.create_system = 3
    permissions = 0o755 if name.endswith(".command") else 0o644
    entry.external_attr = (stat.S_IFREG | permissions) << 16
    entry.compress_type = zipfile.ZIP_DEFLATED
    return entry


def build(output, source_commit):
    if not isinstance(source_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise ValueError("source-commit must be a full hexadecimal Git commit")
    version = tomllib.loads(PROJECT.read_text(encoding="utf-8"))["project"]["version"]
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Unexpected project version")
    files = {name: HERE / name for name in LAUNCHERS}
    for name in DRIVERS:
        files["field_benchmark/" + name] = RUNNER / name
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "kit.zip"
        with zipfile.ZipFile(stage, "x") as archive:
            for name, path in files.items():
                data = path.read_bytes().replace(b"\r\n", b"\n")
                if name.endswith((".ps1", ".cmd")):
                    data = data.replace(b"\n", b"\r\n")
                archive.writestr(member(name), data)
            archive.writestr(member("source-version.txt"), version + "\n")
            archive.writestr(member("source-commit.txt"), source_commit + "\n")
        with zipfile.ZipFile(stage) as archive:
            if archive.testzip() is not None:
                raise ValueError("Checksum error in generated kit")
            for entry in archive.infolist():
                if entry.create_system != 3 or entry.external_attr != member(entry.filename).external_attr:
                    raise ValueError(f"Extraction permissions changed for {entry.filename}")
        stage.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--source-commit", help="Verify that the checked-out commit matches the installer build.")
    args = parser.parse_args()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=HERE, text=True).strip()
    if args.source_commit is not None and args.source_commit != head:
        parser.error("The checkout does not match the requested installer commit.")
    build(args.output, head)
