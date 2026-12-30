"""Dispatch the installed field kit from either platform's launcher."""
import argparse
import os
from pathlib import Path
import sys

KIT = Path(__file__).resolve().parent
sys.path.insert(0, str(KIT))
import avvio


def main(argv):
    if any(arg == "--suite" or arg.startswith("--suite=") for arg in argv):
        from windows_suite import main as run_suite
        return run_suite(argv)
    if any(arg in {"--baseline", "--choose-versions"} or arg.startswith("--baseline=") for arg in argv):
        from version_comparison import main as compare_versions
        return compare_versions(argv)
    if not any(arg == "--bam" or arg.startswith("--bam=") for arg in argv):
        return avvio.run(avvio.arguments(argv))
    parser = argparse.ArgumentParser(description="Confronto accoppiato DNPcall e SNPcall su BAM locali.")
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--bam", type=Path, action="append", required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--dnp-panel", type=Path, required=True)
    parser.add_argument("--snp-panel", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--first", choices=("ordinary", "overlap"), default="ordinary")
    parser.add_argument("--output", type=Path)
    options = parser.parse_args(argv)
    if sys.platform not in {"win32", "darwin"}:
        raise ValueError("Il confronto installato richiede Windows 11 o macOS Apple Silicon.")
    app = options.app.expanduser().resolve(strict=True)
    avvio.read_identity(app)
    output = options.output
    if output is None:
        output = (Path(os.environ["LOCALAPPDATA"]) / "NewPat-Desktop" / "collaudi" if sys.platform == "win32"
                  else Path.home() / "Downloads" / "Collaudi-NewPat")
    sys.path.insert(0, str(KIT / "field_benchmark"))
    from caller_comparison import run
    return run(options, app, output.expanduser().resolve())


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError, EOFError) as exc:
        print(f"Avvio interrotto. {exc}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)
