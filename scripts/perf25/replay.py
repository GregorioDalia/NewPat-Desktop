"""Test-only replacement for the single-sample DNP acquisition subprocess."""
import argparse
import os
from pathlib import Path
import shutil


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bamlist", "bed", "reference", "output", "scratch-dir", "metadata", "budget"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    trial = Path(os.environ["PERF25_REPLAY"])
    if args.bed.read_bytes() != (trial / "dnp.bed").read_bytes():
        raise ValueError("Unexpected DNP windows")
    if len(args.bamlist.read_text().splitlines()) != 1:
        raise ValueError("Expected one BAM")
    with (trial / "dnp.pileup").open("rb") as source, args.output.open("xb") as target:
        shutil.copyfileobj(source, target)
