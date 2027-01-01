"""Measure the same two independent operations in the installed, isolated image.

The BAI goes straight into a digest via a pipe. Never write an index to disk
or supply one observation's work to another. Only timings leave this process.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time


def _index(bam):
    from newpat_scientific.scratch import _CHECKED_BAI, _screen_report

    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "screen"
        # HTSlib writes the exact serialized BAI to stdout for destination "-".
        with subprocess.Popen([_CHECKED_BAI, "index", "4", "-", report, bam],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as proc:
            try:
                signature = hashlib.sha256()
                header = proc.stdout.read(4)
                if header != b"BAI\x01":
                    raise ValueError("Missing BAI header")
                signature.update(header)
                while block := proc.stdout.read(1024 * 1024):
                    signature.update(block)
                if proc.wait():
                    raise ValueError("Indexing failed")
            finally:
                if proc.poll() is None:
                    proc.kill()
        return signature.digest(), _screen_report(report)["result"]


def _reference(fasta, fai):
    from newpat_scientific.reference_index import verify_layout

    metrics = {}
    digest = verify_layout(fasta, fai, False, "en", prefetch=True, metrics=metrics)
    if metrics["readers"] != 2:
        raise RuntimeError("Reference read window unavailable")
    if metrics["bytes_read"] != fasta.stat().st_size:
        raise ValueError("Incomplete FASTA verification")
    return digest


def _concurrent(bam, fasta, fai):
    # Propagate the first failure to the isolated entrypoint without waiting
    # for the other file to finish. Successful pairs always join both tasks.
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        index = pool.submit(_index, bam)
        reference = pool.submit(_reference, fasta, fai)
        for task in as_completed((index, reference)):
            task.result()
        return index.result(), reference.result()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def measure(bam, fasta, fai):
    expected = None
    durations = []
    for parallel in (False, True, True, False):
        start = time.perf_counter()
        if parallel:
            index, reference = _concurrent(bam, fasta, fai)
        else:
            reference = _reference(fasta, fai)
            index = _index(bam)
        durations.append(time.perf_counter() - start)
        if expected is not None and (index, reference) != expected:
            return {"status": "DATI_DIVERSI"}
        expected = index, reference
    return {"status": "PASS", "seconds": durations}


if __name__ == "__main__":
    # Killing the Windows client need not stop an already running WSL process.
    # This process is the container entrypoint. Its exit tears down its children.
    signal.signal(signal.SIGALRM, lambda *_: os._exit(124))
    signal.alarm(int(sys.argv[1]))
    sys.path.insert(0, "/opt/newpat/lib")
    from newpat_scientific import reference_index, scratch
    from newpat_scientific.errors import ValidationError

    try:
        result = measure(*map(Path, sys.argv[2:]))
    except (ValueError, ValidationError):
        # The container owns all threads, children and the scratch tmpfs.
        # Avoid Python's atexit join of a still running peer on either error.
        print(json.dumps({"status": "DATI_DIVERSI"}), flush=True)
        os._exit(0)
    except Exception:
        os._exit(1)
    print(json.dumps(result))
