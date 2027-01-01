"""Measure admission and release in one isolated Linux container.

The real file-backed queue coordinates two clients. Each independent
payload streams the same checked alignment file through single-threaded
samtools. There is no Docker socket, user workspace or speed threshold.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from newpat.desktop.admission import DesktopAdmission
from newpat.experiments.options import ExecutionOptions


CPUS, MEMORY = 4, 3905
FULL = (CPUS, MEMORY)
CAP = (1, 1024)
REMAINDER = (3, MEMORY - CAP[1])
SPLIT = ((2, MEMORY // 2), (2, MEMORY - MEMORY // 2))
CASES = ("single", "single-cap", "ready", "ready-cap", "late", "late-cap", "queued-peer-cap")
BAM = Path(__file__).resolve().parents[1] / "examples/synthetic-trio/timing/timing.bam"
COUNTERS = (Path("/sys/fs/cgroup/memory.current"), Path("/sys/fs/cgroup/memory/memory.usage_in_bytes"))


def read_bam(launched=None):
    """Stream rather than materialize the alignment text in coordinator memory."""
    with subprocess.Popen(["samtools", "view", "--no-PG", str(BAM)], stdout=subprocess.PIPE) as child:
        if launched is not None:
            launched.set()
        digest = hashlib.file_digest(child.stdout, "sha256").hexdigest()
        if child.wait():
            raise RuntimeError("Failed to stream the timing BAM")
        return digest


@contextmanager
def observe_memory(counter):
    """Sample total usage of this container, including both payloads and cache."""
    observation = {"samples": 0, "max_bytes": None}
    if counter is None:
        yield observation
        return
    stop = threading.Event()

    def sample():
        while True:
            try:
                value = int(counter.read_text())
                if value <= 0:
                    raise ValueError("Invalid group memory count")
            except (OSError, ValueError) as exc:
                observation.update(samples=0, max_bytes=None, error=type(exc).__name__)
                return
            observation["samples"] += 1
            observation["max_bytes"] = max(observation["max_bytes"] or 0, value)
            if stop.wait(0.005):
                return

    with ThreadPoolExecutor(max_workers=1) as monitor:
        reading = monitor.submit(sample)
        try:
            yield observation
        finally:
            stop.set()
            reading.result()


def wait_for(event):
    if not event.wait(15):
        raise TimeoutError("Admission clients did not reach the expected ordering")


def expected_grants(case, policy):
    if case.startswith("single"):
        return [CAP if case == "single-cap" else FULL]
    if case == "late":
        return [FULL, FULL]
    if case == "ready":
        return list(SPLIT)
    if case == "queued-peer-cap":
        return [SPLIT[0] if policy == "poll" else REMAINDER, CAP]
    return [CAP, REMAINDER]


def trial(home, case, policy, expected_digest):
    capped = ExecutionOptions(cpus=CAP[0], memory_mb=CAP[1])
    automatic = ExecutionOptions()
    first_options = capped if case in {"single-cap", "ready-cap", "late-cap"} else automatic
    second_options = capped if case == "queued-peer-cap" else automatic
    pair = not case.startswith("single")
    together = case.startswith("ready")
    late = case.startswith("late")
    ready, start, attempted = (threading.Event() for _ in range(3))
    first, second = [DesktopAdmission({"backend": "native"}, name, home=home) for name in ("first", "second")]

    def snapshot(_):
        if case == "queued-peer-cap":
            return (1, {}) if policy == "poll" else (0, {second.id: second_options})
        return 0, {}

    def admit(queue, options):
        def wait(_):
            if queue is first:
                raise AssertionError("The first request cannot be blocked")
            attempted.set()
            if time.monotonic() - started > 20:
                raise TimeoutError("The second request did not acquire its resources")
            if policy == "poll":
                time.sleep(0.3)
            else:
                queue.wait_for_change()

        grant, attempts, elapsed = queue.acquire(
            CPUS, MEMORY, options, None, queue_snapshot=snapshot if queue is first else lambda _: (0, {}),
            wait=wait, daemon_id="qualification")
        return {"grant": [grant.cpus, grant.memory_mib], "attempts": attempts,
                "admission_ms": round(elapsed * 1000, 3)}

    def other():
        if not together:
            wait_for(start)
        submitted = time.monotonic()
        with second.registration(second_options):
            if together:
                ready.set()
                wait_for(start)
            item = admit(second, second_options)
            admitted = time.monotonic()
            attempted.set()
            if read_bam() != expected_digest:
                raise AssertionError("Second alignment stream changed")
        end = time.monotonic()
        item.update(submitted_ms=round((submitted - started) * 1000, 3),
                    elapsed_ms=round((end - submitted) * 1000, 3))
        return item, admitted, end

    with ThreadPoolExecutor(max_workers=1) as clients:
        started = time.monotonic()
        with first.registration(first_options):
            if pair:
                peer = clients.submit(other)
                if together:
                    wait_for(ready)
            item = admit(first, first_options)
            if not late:
                start.set()
            if read_bam(start if late else None) != expected_digest:
                raise AssertionError("First alignment stream changed")
            if pair:
                # The staggered request must have attempted admission while
                # the first reservation is live, even on a busy CI runner.
                wait_for(attempted)
        released = time.monotonic()
        item.update(submitted_ms=0, elapsed_ms=round((released - started) * 1000, 3))
        items = [item]
        end, delay = released, None
        if pair:
            second_item, admitted, finished = peer.result()
            items.append(second_item)
            end = max(released, finished)
            if (second_item["attempts"] > 1) != (case == "late"):
                raise AssertionError(f"Incorrect waiting decision: {case}, {items}")
            if case == "late":
                # Cleanup can return just after the next admission.
                delay = round(max(0.0, admitted - released) * 1000, 3)
    if [tuple(row["grant"]) for row in items] != expected_grants(case, policy):
        raise AssertionError(f"Unexpected allocation: {case}, {policy}, {items}")
    if list(first.directory.glob("*.json")) or list(first.directory.glob("*.daemon")):
        raise AssertionError("Reservation leaked after completion")
    return {"clients": items, "group_ms": round((end - started) * 1000, 3), "handoff_ms": delay}


def benchmark():
    counter = next((p for p in COUNTERS if p.is_file()), None)
    digest = read_bam()
    count = int(subprocess.check_output(["samtools", "view", "-c", str(BAM)]))
    if count != 128000 or digest == hashlib.sha256(b"").hexdigest():
        raise AssertionError("Unexpected synthetic timing input")
    results = {}
    for case in CASES:
        pairs = []
        for number in range(7):
            pair = {}
            for policy in (("poll", "notify") if number % 2 else ("notify", "poll")):
                with tempfile.TemporaryDirectory() as home, observe_memory(counter) as memory:
                    item = trial(Path(home), case, policy, digest)
                pair[policy] = {**item, "memory": memory}
            pairs.append(pair)
        results[case] = {"warmup": pairs[0], "trials": pairs[1:]}
    return {"capacity": {"cpus": CPUS, "memory_mib": MEMORY}, "memory_counter": str(counter) if counter else None,
            "bam_sha256": hashlib.sha256(BAM.read_bytes()).hexdigest(), "alignments": count,
            "sam_sha256": digest, "cases": results}


if __name__ == "__main__":
    print(json.dumps(benchmark()))
