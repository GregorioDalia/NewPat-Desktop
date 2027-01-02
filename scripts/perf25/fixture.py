"""Generate disposable NewPat timing inputs without editing the distributed trio."""
import argparse
from base64 import b64encode
from pathlib import Path
import random
import shutil
import subprocess


TIMING = Path(__file__).resolve().parents[2] / "examples/synthetic-trio/timing"


def fixture(root, *, padding=144, sparse=False):
    """Keep the original base calls. Add two records beyond the final target."""
    root.mkdir()
    for name in ("reference.fa", "reference.fa.fai", "snp.tsv", "dnp.tsv"):
        shutil.copyfile(TIMING / name, root / name)
    rng = random.Random(25)
    bam = root / "sample_0001.bam"
    with subprocess.Popen(["samtools", "view", "-h", "--no-PG", TIMING / "timing.bam"],
                          stdout=subprocess.PIPE) as source, subprocess.Popen(
            ["samtools", "view", "-b", "--no-PG", "-o", bam, "-"], stdin=subprocess.PIPE) as sink:
        with source.stdout, sink.stdin:
            for line in source.stdout:
                if not line.startswith(b"@"):
                    line = b64encode(rng.randbytes(padding)) + line
                sink.stdin.write(line)
            sink.stdin.write(b"last\t0\tchrTiming04\t4090\t60\t4M\t*\t0\t0\tCGTA\tIIII\n"
                             b"unplaced\t4\t*\t0\t0\t*\t*\t0\t0\tA\tI\n")
        if source.wait() or sink.wait():
            raise RuntimeError("Cannot create timing fixture")
    if sparse:
        for name, header in (("dnp.tsv", 0), ("snp.tsv", 1)):
            path = root / name
            lines = path.read_bytes().splitlines(keepends=True)
            path.write_bytes(b"".join(lines[:header] + lines[header:header+3]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--small", action="store_true")
    parser.add_argument("--sparse", action="store_true")
    args = parser.parse_args()
    fixture(args.destination, padding=0 if args.small else 144, sparse=args.sparse)
