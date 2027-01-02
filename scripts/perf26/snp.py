"""Profile the stock SNPcall R script on the unpadded PERF-25 reference pileup."""

import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import time


PROJECT = Path(__file__).resolve().parents[2]
HELPERS = PROJECT / "src/newpat_scientific"
SCRIPT = PROJECT / "scientific/vendor/NEWPAT/SNPcall/SNPcall.R"
REFERENCE = PROJECT / "docs/validation/1.0-perf25-linux.json"
# The 128-locus fixture has 384,000 observations split into three complete blocks.
CALLS = dict(read=1, parse=3, group=3, counts=3, likelihood=3, format=3, write=2, plots=2)


def phase_seconds(path, elapsed):
    doc = json.loads(path.read_text())
    rows = doc["phases"]
    if doc["schema_version"] != 1 or set(rows) != CALLS.keys():
        raise ValueError("Missing or unexpected SNP phases")
    seconds = {}
    for name, count in CALLS.items():
        value = rows[name]["seconds"]
        if (type(value) not in (int, float) or not math.isfinite(value) or value < 0
                or type(rows[name]["calls"]) is not int or rows[name]["calls"] != count):
            raise ValueError(f"Invalid SNP phase {name}")
        seconds[name] = value
    # Keep package startup, phase bookkeeping and shutdown outside the R phases.
    seconds["residual"] = elapsed - sum(seconds.values())
    if seconds["residual"] < 0:
        raise ValueError("SNP phase durations exceed the Rscript interval")
    return seconds


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_results(out, expected):
    table = out / "SNPcall_output.txt"
    genotypes = out / "summary/SNPcall_AllGenotypes.txt"
    if sha(table) != expected["table_sha256"] or sha(genotypes) != expected["genotypes_sha256"]:
        raise ValueError("SNP table or genotype summary differs from PERF-25")
    with table.open() as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    counts = {(r["N_REF"], r["N_ALT"], r["N_Other"], r["GT"]) for r in rows}
    if len(rows) != 128 or counts != {("600", "400", "0", "0/1")}:
        raise ValueError("Unexpected SNP calls")
    return dict(**expected, loci=len(rows))


def verify_plots(output: Path) -> dict:
    """Run separately after the trial so rendering costs stay outside its clock."""
    # Cairo timestamps differ. Compare every page's pixels, preserving page order.
    out = output / "output"
    plots = {}
    for pdf in sorted(out.rglob("*.pdf")):
        pixels = subprocess.check_output(["pdftoppm", "-r", "72", pdf], timeout=30)
        if not pixels.startswith(b"P6\n"):
            raise ValueError(f"Cannot render {pdf.name}")
        plots[str(pdf.relative_to(out))] = hashlib.sha256(pixels).hexdigest()
    if len(plots) != 5:
        raise ValueError("Expected five SNP plot documents")
    return plots


def run(root, destination, profile):
    expected = json.loads(REFERENCE.read_text())["native_control"]["callers"]["snp"]
    pileup = root / "snp.pileup"
    if sha(pileup) != expected["pileup_sha256"]:
        raise ValueError("Expected the unpadded PERF-25 SNP pileup")
    work, out = destination / "work", destination / "output"
    work.mkdir()
    out.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("NEWPAT_")}
    env.update(TMPDIR=str(work), NEWPAT_EXECUTION_MODE="serial",
               NEWPAT_PARALLEL_HELPER=str(HELPERS / "parallel.R"),
               NEWPAT_SETTINGS_HELPER=str(HELPERS / "settings.R"),
               NEWPAT_SETTINGS_REGISTRY=str(HELPERS / "settings_data.json"),
               NEWPAT_PLOTS_HELPER=str(HELPERS / "plots.R"))
    if profile:
        env["NEWPAT_PERFORMANCE_DIR"] = str(work)
    args = ["Rscript", "--vanilla", SCRIPT, "--pileup", pileup, "--snplist", root / "snp.tsv",
            "--out", out / "SNPcall_output.txt"]
    started = time.monotonic()
    subprocess.run(args, cwd=destination, env=env, stdout=subprocess.DEVNULL, check=True, timeout=240)
    elapsed = time.monotonic() - started
    report = work / "snp-profile.json"
    if report.exists() != profile:
        raise ValueError("Unexpected SNP profiling state")
    phases = phase_seconds(report, elapsed) if profile else {"rscript": elapsed}
    result = dict(phases=phases, evidence=verify_results(out, expected))
    (destination / "result.json").write_text(json.dumps(result, allow_nan=False) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("mode", choices=("ordinary", "profile"))
    options = parser.parse_args()
    run(options.root.resolve(), options.output.resolve(), options.mode == "profile")
