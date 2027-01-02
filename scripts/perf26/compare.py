"""Run one PERF-26 factor at a time in independent processes on Linux."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import resource
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time

import psutil


HERE = Path(__file__).resolve().parent
MODES = {"snp": "profile", "prep": "parallel", "hash": "integrated"}


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def workspace(folder):
    """Count regular files once. Short-lived files can disappear while sampling."""
    logical = allocated = 0
    seen = set()
    for path in folder.rglob("*"):
        try:
            item = path.lstat()
        except FileNotFoundError:
            continue
        key = (item.st_dev, item.st_ino)
        if stat.S_ISREG(item.st_mode) and key not in seen:
            seen.add(key)
            logical += item.st_size
            allocated += item.st_blocks * 512
    return logical, allocated


def tree_pss(pid):
    try:
        parent = psutil.Process(pid)
        processes = [parent, *parent.children(recursive=True)]
    except psutil.NoSuchProcess:
        return 0
    total = 0
    for process in processes:
        try:
            total += process.memory_full_info().pss
        except psutil.NoSuchProcess:
            continue
    return total


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def measure(command, output, timeout=300):
    """Measure a fresh invocation. Result comparison and the observer are external."""
    io = output.parent / "io"
    env = {k: v for k, v in os.environ.items() if not k.startswith("NEWPAT_")}
    env.update(TMPDIR=str(output), PYTHONDONTWRITEBYTECODE="1", OMP_NUM_THREADS="1",
               OPENBLAS_NUM_THREADS="1")
    peak = space = allocated = samples = 0
    before, start = child_cpu(), time.monotonic()
    process = subprocess.Popen([sys.executable, HERE / "worker.py", io, *command],
                               cwd=output, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, start_new_session=True)
    fd = None
    try:
        fd = os.pidfd_open(process.pid)
        watcher = select.poll()
        watcher.register(fd, select.POLLIN)
        while True:
            if time.monotonic() - start > timeout:
                raise TimeoutError("PERF-26 trial exceeded its deadline")
            peak = max(peak, tree_pss(process.pid))
            size, blocks = workspace(output)
            space, allocated = max(space, size), max(allocated, blocks)
            samples += 1
            if watcher.poll(10):
                break
        if process.wait():
            raise subprocess.CalledProcessError(process.returncode, command)
        elapsed, cpu = time.monotonic() - start, child_cpu() - before
    finally:
        if fd is not None:
            os.close(fd)
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    counters = {k.rstrip(":"): int(v) for k, v in (s.split() for s in io.read_text().splitlines())}
    if not peak or not counters["rchar"] or not counters["wchar"]:
        raise RuntimeError("Missing process measurements")
    size, blocks = workspace(output)
    return dict(wall=elapsed, cpu=cpu, peak_pss_mib=peak / 2**20, samples=samples,
                peak_workspace_bytes=max(size, space), peak_allocated_bytes=max(blocks, allocated),
                final_workspace_bytes=size, io=counters)


def inputs(root):
    return {f.name: dict(bytes=f.stat().st_size, sha256=sha256(f))
            for f in sorted(root.iterdir()) if f.is_file()}


def reference(case, root, files, scratch):
    """Use stock samtools and an independent file digest outside all clocks."""
    if case == "snp":
        return {"pileup_sha256": files["snp.pileup"]["sha256"]}
    bam = root / "sample_0001.bam"
    with tempfile.TemporaryDirectory(dir=scratch) as name:
        bai = Path(name) / "independent.bai"
        subprocess.run(["samtools", "index", "-b", "-o", bai, bam], check=True, timeout=180)
        expected = dict(bai_sha256=sha256(bai), bai_bytes=bai.stat().st_size)
    if case == "hash":
        expected["bam_sha256"] = files[bam.name]["sha256"]
    else:
        expected["fasta_sha256"] = files["reference.fa"]["sha256"]
    return expected


def trial(case, root, mode, scratch, expected):
    with tempfile.TemporaryDirectory(dir=scratch) as name:
        output = Path(name) / "result"
        output.mkdir()
        stats = measure([HERE / (case + ".py"), root, output, mode], output)
        result = json.loads((output / "result.json").read_text())
        evidence = result.pop("evidence")
        if any(evidence.get(k) != v for k, v in expected.items()):
            raise ValueError(f"{case}/{mode} differs from independent verification")
        if case == "snp":
            from snp import verify_plots
            evidence["plot_pixels_sha256"] = verify_plots(output)
        if not result["phases"] or any(not math.isfinite(s) or s < 0 or s > stats["wall"]
                                       for s in result["phases"].values()):
            raise ValueError("Invalid phase timing")
        return evidence, dict(mode=mode, **stats, **result)


def compare(case, root, scratch, pairs):
    files = inputs(root)
    expected = reference(case, root, files, scratch)
    baseline = None
    rows = []
    modes = ["ordinary", MODES[case]]
    for pair in range(pairs + 1):
        for mode in modes if pair % 2 == 0 else reversed(modes):
            evidence, row = trial(case, root, mode, scratch, expected)
            if baseline is None:
                baseline = evidence
            elif evidence != baseline:
                raise ValueError(f"Result mismatch for {case}/{mode}, pair {pair}")
            print(f"{case} {pair} {mode} {row['wall']:.3f}s", file=sys.stderr, flush=True)
            rows.append(dict(pair=pair, **row))
    if files != inputs(root):
        raise ValueError("Input files changed during measurement")
    return dict(case=case, inputs=files, evidence=baseline, trials=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=MODES)
    parser.add_argument("root", type=Path)
    parser.add_argument("scratch", type=Path)
    parser.add_argument("--pairs", type=int, default=4)
    args = parser.parse_args()
    if args.pairs < 2 or args.pairs % 2:
        parser.error("Use a positive even pair count to balance trial order")
    report = compare(args.case, args.root.resolve(), args.scratch.resolve(), args.pairs)
    print(json.dumps(report, allow_nan=False, indent=2))
