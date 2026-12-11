"""Create the Windows/macOS field benchmark kit from this source checkout."""

import argparse
import re
import stat
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNNER = HERE.parent / "field_benchmark"
DRIVERS = ("field_benchmark.py", "measurements.py", "synthetic.py", "downstream.py", "caller_comparison.py")
LAUNCHERS = ("LEGGIMI.txt", "Avvia-Collaudo-Mac.command", "Avvia-Collaudo-Windows.cmd",
             "avvio.py", "avvia_kit.py", "avvio_windows.ps1", "Confronto-caller.txt")


def member(name):
    entry = zipfile.ZipInfo(name)
    entry.create_system = 3
    permissions = 0o755 if name.endswith(".command") else 0o644
    entry.external_attr = (stat.S_IFREG | permissions) << 16
    entry.compress_type = zipfile.ZIP_DEFLATED
    return entry


def build(output, source_commit=None):
    if source_commit is not None and not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise ValueError("source-commit must be a full hexadecimal Git commit")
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
            if source_commit:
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
    parser.add_argument("--source-commit", help="Require this exact installed build on both test machines.")
    args = parser.parse_args()
    build(args.output, args.source_commit)
