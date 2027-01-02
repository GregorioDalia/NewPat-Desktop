"""Measure acquisition separately from correctness checks and BAM range tracing."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile
import time

import psutil

from probe import CALLERS


HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1] / "src/newpat_scientific"


def coverage(directory, size):
    """Count every positive read, then merge overlapping compressed-file intervals."""
    intervals = []
    for path in directory.glob("*.reads"):
        for line in path.read_text().splitlines():
            start, end = map(int, line.split())
            if not 0 <= start < end <= size:
                raise ValueError("Invalid source read interval")
            intervals.append((start, end))
    total = unique = right = 0
    for start, end in sorted(intervals):
        total += end - start
        unique += max(0, end - max(start, right))
        right = max(right, end)
    if unique != size:
        raise ValueError("A full BAM scan is missing from this trial")
    return dict(calls=len(intervals), source_bytes=total, unique_bytes=unique, reread_bytes=total-unique)


def tree_pss(pid):
    """Linux children of the coordinating processes. Threads share their parent's memory."""
    try:
        parent = psutil.Process(pid)
        tasks = [parent, *parent.children(recursive=True)]
    except psutil.NoSuchProcess:
        return 0
    total = 0
    for process in tasks:
        try:
            total += process.memory_full_info().pss
        except psutil.NoSuchProcess:
            continue
    return total / 1024**2


def cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_stime + usage.ru_utime


def measure(command, env):
    peak = samples = 0
    before, start = cpu(), time.monotonic()
    process = subprocess.Popen(command, stdout=subprocess.PIPE, start_new_session=True, env=env)
    try:
        # Helper stdout contains at most one small JSON summary. R consumes the
        # row map on a separate pipe before writing that summary.
        while process.poll() is None:
            if time.monotonic() - start > 180:
                raise TimeoutError("Qualification deadline exceeded")
            peak = max(peak, tree_pss(process.pid))
            samples += 1
            try:
                process.wait(timeout=0.02)
            except subprocess.TimeoutExpired:
                continue
        wall, used = time.monotonic() - start, cpu() - before
        if process.returncode:
            raise RuntimeError(f"Trial failed ({process.returncode})")
        if not peak:
            raise RuntimeError("Missing process-tree memory measurements")
        summary = json.loads(process.stdout.read() or b"{}")
        return dict(wall=wall, cpu=used, peak_pss_mib=peak, samples=samples, **summary)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        process.stdout.close()


def evidence(output, callers):
    digests = {}
    for name in ["private.bai", *(c + ".pileup" for c in CALLERS[callers])]:
        with (output / name).open("rb") as handle:
            digests[name] = hashlib.file_digest(handle, "sha256").digest()
    return digests


def trial(root, tools, callers, mode, trace):
    with tempfile.TemporaryDirectory(prefix="newpat-perf25-") as tmp:
        folder = Path(tmp)
        output = folder / "result"
        bam = root / "sample_0001.bam"
        env = dict(os.environ)
        for key in ("PERF25_INPUT", "PERF25_LOG", "PERF25_PIPE", "PERF25_INDEX", "NEWPAT_INPUT_INDEX_DIR"):
            env.pop(key, None)
        if trace:
            env.update(PERF25_INPUT=str(bam), PERF25_LOG=tmp)
        program = tools / ("count" if trace else "plain")
        command = [sys.executable]
        if "dnp" in CALLERS[callers]:
            command = ["Rscript", "--vanilla", HERE / "map.R", SOURCE / "dnp_blocks.R", tools / "dnp_index.so"]
        args = [HERE / "probe.py", root, program, callers, mode, output]
        timing = measure([*command, *args], env)
        info = json.loads((output / "metrics.json").read_text())
        if trace:
            values = coverage(folder, bam.stat().st_size)
        else:
            values = dict(timing, acquisition=info["seconds"])
        values["strategies"] = info["strategies"]
        if mode == "ordinary":
            # Inspect the supervisor reports outside all clocks. A second
            # panel check is valid when SNP extends beyond DNP's windows.
            for caller in CALLERS[callers]:
                report = output / f"{caller}.json"
                if report.is_file():
                    doc = json.loads(report.read_text())
                    values[caller + "_checks"] = {
                        "at_index": bool(doc.get("overlap_checked_at_index")),
                        "from_dnp": bool(doc.get("overlap_proof")),
                        "panel_tasks": sum(p["stage"] == "overlap-check" for p in doc["processes"]),
                    }
        observed = evidence(output, callers)
        if "dnp" in CALLERS[callers]:
            observed["map_counts"] = tuple(timing[k] for k in ("bytes", "rows", "repeated"))
            if timing["bytes"] != (output / "dnp.pileup").stat().st_size:
                raise RuntimeError("DNP map did not cover the whole pileup")
            values["reader"] = timing["reader"]
        return values, observed


def compare(root, tools, pairs, callers):
    _, reference = trial(root, tools, callers, "oracle", False)
    modes = ["ordinary", "fused"]
    for pair in range(pairs + 1):
        for mode in modes if pair % 2 == 0 else reversed(modes):
            values, observed = trial(root, tools, callers, mode, pair == 0)
            if observed != reference:
                raise RuntimeError(f"BAI, pileup or DNP map count mismatch for {callers} in {mode}")
            print(json.dumps(dict(callers=callers, mode=mode, pair=pair, **values)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("tools", type=Path)
    parser.add_argument("--pairs", type=int, default=2)
    parser.add_argument("--callers", choices=CALLERS, nargs="+", default=list(CALLERS))
    options = parser.parse_args()
    if options.pairs < 0:
        parser.error("--pairs must be nonnegative")
    for selected in options.callers:
        compare(options.fixture.resolve(), options.tools.resolve(), options.pairs, selected)
