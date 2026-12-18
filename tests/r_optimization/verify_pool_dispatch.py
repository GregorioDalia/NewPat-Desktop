"""Compare pool policies on synthetic inputs in the R equivalence container.

Run after verify_indexed_pileup.py, with its output directory as argument.
All controls use the same checkout. Elapsed times are observations only.
"""

import hashlib
import itertools
import json
import os
from pathlib import Path
import random
import shutil
import sys
import tempfile
import time
from unittest.mock import patch

from verify_indexed_pileup import execute, process_budget

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from newpat_scientific import dnp_pileup as helper, snp_parallel
from newpat_scientific.executor import _Cancellation
from newpat_scientific.scratch import shared_input_indexes


def measure_dispatch(root):
    """Isolate pool wake-up latency on short jobs. Never gate on elapsed time."""
    paths = {"bed": root / "panel.bed", "reference": root / "reference.fa"}
    samtools = shutil.which("samtools")
    mpileup = [samtools, "mpileup", "-l", str(paths["bed"]), "-f", str(paths["reference"]),
               *helper.MPILEUP_OPTIONS, "-d", "2147483647"]

    # Use the same sparse input for short chromosome tasks and independent
    # per-sample tasks. Validate every warm-up and timed output against mpileup.
    source = root / "sparse.bam"
    expected = execute([*mpileup, str(source)])
    if not expected:
        raise AssertionError("No reads for the dispatch comparison")
    # The control reproduces just the former wait. All other code is identical.
    def fixed_poll(_children):
        time.sleep(0.05)

    variants = ("serial", "fixed_poll", "auto")
    report = []
    for count in (1, 2, 6):
        with tempfile.TemporaryDirectory(dir=root) as temporary:
            work = Path(temporary)
            inputs = [shutil.copyfile(source, work / f"sample-{i}.bam") for i in range(count)]
            bamlist = work / "bamlist.txt"
            bamlist.write_text("".join(f"{bam}\n" for bam in inputs), encoding="utf-8")
            samples = []
            for sequence in (variants, *itertools.permutations(variants)):
                trial = {}
                for variant in sequence:
                    serial = variant == "serial"
                    limit = 1 if serial else 2
                    budget = process_budget(limit, "serial" if serial else "auto")
                    output, metadata = work / "output", work / "run.json"
                    wait = fixed_poll if variant == "fixed_poll" else helper.wait_for_pool_change
                    with patch.object(helper, "wait_for_pool_change", wait):
                        start = time.perf_counter()
                        result = helper.generate_pileup(
                            bamlist, paths["bed"], paths["reference"], output, work, metadata,
                            samtools=samtools, budget=budget, per_sample=count > 1)
                        elapsed = time.perf_counter() - start
                    outputs = [output] if count == 1 else sorted(output.glob("*.pileup"))
                    if len(outputs) != count or any(p.read_bytes() != expected for p in outputs):
                        raise AssertionError(f"Different dispatch output for {count} BAM(s), {variant}")
                    pool = result["parallel"]
                    peak = pool["observed_max_processes"]
                    if pool["workers"] != limit or not 1 <= peak <= limit:
                        raise AssertionError(f"Incorrect dispatch allocation for {count} BAM(s), {variant}")
                    trial[variant] = {"ms": round(elapsed * 1000, 3), "peak": peak}
                    metadata.unlink()
                    if count == 1:
                        output.unlink()
                    else:
                        shutil.rmtree(output)
                samples.append(trial)
            report.append({"bams": count, "pileup_sha256": hashlib.sha256(expected).hexdigest(),
                           "bam_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                           "warmup": samples[0], "trials": samples[1:]})
    return report


def make_bam_pair(root, work):
    """Preserve distinct on-panel counts and add deterministic off-panel I/O."""
    rows = (root / "sparse.sam").read_bytes().splitlines(keepends=True)
    alphabet = bytes(ord("ACGT"[i % 4]) for i in range(256))
    quality = bytes(33 + i % 40 for i in range(256))
    samples = {}
    for number in (0, 1):
        name = f"sample{number}"
        bam = work / (name + ".bam")
        rng = random.Random(1700 + number)
        sam = work / "batch.sam"
        with sam.open("wb") as stream:
            stream.writelines(rows[:len(rows) - number])
            for i in range(750_000):
                stream.write(f"off{i}\t0\tchr3\t501\t60\t80M\t*\t0\t0\t".encode()
                             + rng.randbytes(80).translate(alphabet) + b"\t"
                             + rng.randbytes(80).translate(quality) + b"\n")
        execute(["samtools", "view", "--no-PG", "-b", "-o", str(bam), str(sam)])
        sam.unlink()
        if bam.stat().st_size < 16 * 1024**2:
            raise AssertionError("SNP trial did not reach the paired index threshold")
        samples[name] = str(bam)
    return samples


def measure_snp(root, work):
    samples = make_bam_pair(root, work)
    panel = work / "panel.tsv"
    panel.write_text("chr\tpos\tref\talt\nchr3\t50\tC\tT\n", encoding="utf-8")
    steps = [{"id": name, "inputs": {"sample": name, "panel": str(panel),
              "reference": str(root / "reference.fa")}, "parameters": {"mode": "bam"}}
             for name in samples]
    policy = snp_parallel._pending_bam_batch
    observations = []
    for round_number in range(7):
        pair = {}
        order = ("sequential", "auto") if round_number % 2 else ("auto", "sequential")
        for mode in order:
            directory = work / f"{round_number}-{mode}"
            directory.mkdir()
            selector = policy if mode == "auto" else lambda *_: False
            with shared_input_indexes(work), patch.object(snp_parallel, "_pending_bam_batch", selector):
                start = time.perf_counter()
                budget, _ = snp_parallel._query_budget(steps, samples, directory, _Cancellation())
                elapsed = time.perf_counter() - start
            estimates = json.loads((directory / "sample-estimates.json").read_text())
            spans = []
            for name, count in zip(samples, (10, 9), strict=True):
                item = estimates[name]
                if (item.get("observations") != 3 * count or item.get("peak_depth_bound") != count
                        or item.get("index_action") != "generated"
                        or item.get("index_access") != "private-alignment-index"):
                    raise AssertionError(f"Incorrect SNP index or coverage for {mode}, {name}: {item}")
                begin = item["index_started_seconds"]
                spans.append((begin, begin + item["index_seconds"]))
            overlap = max(0, min(end for _, end in spans) - max(begin for begin, _ in spans))
            width = budget["estimate_worker_limit"]
            if not 1 <= width <= (2 if mode == "auto" else 1) or (width == 1 and overlap):
                raise AssertionError("SNP index preparation exceeded its worker allowance")
            pair[mode] = {"ms": round(elapsed * 1000, 3), "limit": width, "sample_workers": budget["workers"],
                          "index_overlap_ms": round(overlap * 1000, 3)}
        if pair["auto"]["sample_workers"] != pair["sequential"]["sample_workers"]:
            raise AssertionError("The comparable SNP inputs changed sample admission")
        observations.append(pair)
    return {"inputs": [{"bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                       for p in map(Path, samples.values())],
            "planner_limits": {"cpus": 2, "memory_mib": 3072}, "warmup": observations[0],
            "trials": observations[1:]}


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    dispatch = measure_dispatch(root)
    with tempfile.TemporaryDirectory(dir=root) as temporary, patch.dict(
            os.environ, NEWPAT_EXECUTION_MODE="auto", NEWPAT_CPU_LIMIT="2", NEWPAT_MEMORY_LIMIT_MIB="3072"):
        snp = measure_snp(root, Path(temporary))
    print(json.dumps({"dispatch": dispatch, "snp": snp}))
