"""Acquire DNP pileup within the shared scientific process budget.

Each input in a multi-sample call produces one independent BAM/CRAM pileup.
Chromosome tasks query the current BAM with its experiment-owned index.
Scientific filters apply in mpileup.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
import ctypes
import json
import math
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time

# R invokes this source-verified helper by its absolute filename. Resolve only
# the sibling installed package, never the caller's working directory.
if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from newpat_scientific import progress
from newpat_scientific.overlap import OverlapCheck
from newpat_scientific.parallel import Cancellation, Cancelled, cancellation_handlers, wait_for_pool_change
from newpat_scientific.errors import ValidationError
from newpat_scientific.scratch import bam_uses_bai, existing_alignment_index, prepare_alignment_index, verify_reference_md5
from newpat_scientific.files import alignment_index_suffixes, cram_reference_options, input_text, require_sidecar
from newpat_scientific.panels import read_bam_dictionary, reference_lengths, require_bam_targets, require_reference_windows
from newpat_scientific.settings import samtools_options, settings_from_environment

MPILEUP_OPTIONS = ["--output-QNAME", "--no-output-ins", "--no-output-del", "--no-output-ends"]

# A second samtools launch and a temporary selection rarely pay for tiny inputs.
_SCAN_MIN_BYTES = 16 * 1024**2
_SCAN_MAX_TARGET_BYTES = 64 * 1024**2


class PileupError(RuntimeError):
    pass


class _PileupMap:
    """Copy complete rows to the same parser as the native R reader."""

    WINDOW = 4 * 1024**2

    def __init__(self, compact, remaining):
        self.compact = compact
        self.remaining = remaining
        self.pending = bytearray()
        self.records = bytearray()
        self.size = 0
        self.last = b""

    def write(self, output, data):
        if not data:
            return
        if output.write(data) != len(data):
            raise PileupError("Short write in DNP pileup")
        self.size += len(data)
        self.last = data[-1:]
        if self.remaining:
            self.pending.extend(data)
            while len(self.pending) >= self.WINDOW:
                self._consume()

    def _consume(self):
        # A partial row belongs to the next window, never to the next fragment.
        end = self.pending.rfind(b"\n", 0, self.WINDOW) + 1
        used = self.compact(ctypes.byref(ctypes.c_char.from_buffer(self.pending)), end) if end else 0
        # Zero is the disabled sentinel. Drop the whole sample if the
        # shared transfer limit would be reached, including earlier windows.
        if not 0 < used < self.remaining:
            self.remaining = 0
            self.records.clear()
            self.pending.clear()
            return
        self.records.extend(memoryview(self.pending)[:used])
        self.remaining -= used
        del self.pending[:end]

    def boundary(self):
        if self.last and self.last != b"\n":
            raise PileupError("Truncated DNP pileup fragment")

    def finish(self, output):
        self.boundary()
        if self.pending:
            self._consume()
        output.flush()
        self.stat = os.fstat(output.fileno())
        if self.stat.st_size != self.size:
            raise PileupError("DNP pileup size changed during acquisition")


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


class _DnpMaps:
    """Bound the combined in-memory transfer, independently of cohort size."""

    def __init__(self, library, *, minimum_bytes=0):
        self.library = library
        self.minimum_bytes = minimum_bytes
        self.compact = None
        self.entries = []
        self.remaining = 8 * 1024**2

    @contextmanager
    def track(self, output, expected=None):
        enabled = expected is None or expected >= self.minimum_bytes
        if enabled and self.compact is None:
            self.compact = ctypes.CDLL(str(self.library)).newpat_compact_rows
            self.compact.argtypes = [ctypes.POINTER(ctypes.c_char), ctypes.c_int]
            self.compact.restype = ctypes.c_int
        entry = _PileupMap(self.compact, self.remaining if enabled else 0)
        yield entry
        entry.finish(output)
        if expected is not None and expected != entry.size:
            raise PileupError("DNP pileup fragments changed before assembly")
        self.remaining -= len(entry.records)
        self.entries.append(entry)

    def send(self, paths, channel):
        if self.entries and len(self.entries) != len(paths):
            raise PileupError("Incomplete DNP sample map")
        for number, path in enumerate(paths, 1):
            entry = self.entries[number - 1] if self.entries else None
            stamp = "-"
            records = b""
            if entry is not None:
                # A rename may update ctime. Capture the full stamp *after*
                # publication, still checking against the writing descriptor.
                info = path.lstat()
                if _identity(info) != _identity(entry.stat):
                    raise PileupError("DNP pileup changed before map transfer")
                stamp = ":".join(map(str, (*_identity(info), info.st_ctime_ns)))
                records = entry.records
            count = records.count(b"\n")
            channel.write(f"DNP1\t{number}\t{count}\t{stamp}\n".encode("ascii"))
            channel.write(records)
        channel.write(f"END\t{len(paths)}\n".encode("ascii"))
        channel.flush()


def _watch_guarded_pool(active, parallel):
    """Record memory and stop individual workers approaching their hard limits."""
    rss = 0
    largest = 0
    for child, started, record in active.values():
        if child.poll() is not None:
            continue
        try:
            status = Path(f"/proc/{child.pid}/status").read_text()
        except FileNotFoundError:
            if child.poll() is not None:
                continue
            status = ""
        except OSError:
            status = ""
        vm = re.search(r"^VmPeak:\s+(\d+) kB$", status, re.MULTILINE)
        resident = re.search(r"^VmRSS:\s+(\d+) kB$", status, re.MULTILINE)
        if vm is None or resident is None:
            if child.poll() is None:
                # Linux can drop both fields while a successful child is exiting.
                # A sibling exit can wake the pool repeatedly within one 50 ms
                # supervision tick. Keep the hard cap and let the normal poll
                # reap the child before treating the missing readings as persistent.
                elapsed = time.monotonic() - started
                first = record.setdefault("missing_memory_since_seconds", elapsed)
                record["missing_memory_samples"] = record.get("missing_memory_samples", 0) + 1
                if elapsed - first >= 0.05:
                    record["retry_reason"] = "memory-readings-unavailable"
                    _stop_processes([(child, started)])
            continue
        record.pop("missing_memory_samples", None)
        record.pop("missing_memory_since_seconds", None)
        peak = int(vm[1]) * 1024
        largest = max(largest, peak)
        rss += int(resident[1]) * 1024
        if peak >= parallel["worker_address_limit_bytes"] * 0.9:
            record["retry_reason"] = "near-address-space-limit"
            _stop_processes([(child, started)])
    parallel["sampled_pool_rss_peak_bytes"] = max(rss, parallel.get("sampled_pool_rss_peak_bytes", 0))
    parallel["sampled_worker_vm_peak_bytes"] = max(largest, parallel.get("sampled_worker_vm_peak_bytes", 0))


def _stop_processes(processes):
    """Reap our direct children; do not signal the supervising R process group."""
    for process, _ in processes:
        if process.poll() is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
    deadline = time.monotonic() + 2.0
    for process, _ in processes:
        try:
            process.wait(timeout=max(0.01, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        if process.stdout is not None:
            process.stdout.close()


def _wait(process, cancellation):
    cancellation.check()
    try:
        descriptor = os.pidfd_open(process.pid)
    except (AttributeError, OSError):
        # Older kernels and hosts without pidfds can still check cancellation.
        while True:
            try:
                code = process.wait(timeout=0.05)
                break
            except subprocess.TimeoutExpired:
                cancellation.check()
    else:
        try:
            # A pidfd becomes readable on exit. The timeout bounds cancellation
            # latency even if only the helper, not its child, receives SIGTERM.
            watcher = select.poll()
            watcher.register(descriptor, select.POLLIN)
            while not watcher.poll(50):
                cancellation.check()
            code = process.wait()
        finally:
            os.close(descriptor)
    cancellation.check()
    if code:
        raise PileupError(f"samtools process 1 failed with exit code {code}; see stderr")
    return code


def _execute(command, output, cancellation):
    processes = []
    try:
        cancellation.check()
        started = time.monotonic()
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output)
        processes.append((process, started))
        code = _wait(process, cancellation)
        return {"returncode": code, "elapsed_seconds": time.monotonic() - started}
    finally:
        _stop_processes(processes)


def _index_candidates(bam):
    # Report neighbouring sidecars for provenance only. Missing, inaccessible
    # or malformed external indexes do not participate in this acquisition.
    return list(dict.fromkeys(str(path) for suffix in alignment_index_suffixes(bam)
                              for path in (Path(str(bam) + suffix), bam.with_suffix(suffix))
                              if os.path.isfile(path)))


def _write_json(path, document):
    descriptor, name = tempfile.mkstemp(prefix=".dnp-pileup-", suffix=".json", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2, allow_nan=False)
            handle.write("\n")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _budget(value):
    """Consume the source-verified R policy; do not independently invent a pool."""
    if value is None:
        return None
    if isinstance(value, (str, os.PathLike)):
        with Path(value).open("r", encoding="utf-8") as handle:
            text = handle.read(65537)
        if len(text) > 65536:
            raise PileupError("Acquisition budget is too large")
        value = json.loads(text)
    if (not isinstance(value, dict) or not isinstance(value.get("mode"), str)
            or value["mode"] not in {"auto", "serial"}
            or type(value.get("workers")) is not int or value["workers"] < 1):
        raise PileupError("Acquisition budget requires a mode and positive whole worker count")
    depth_limit = value.get("verify_depth_limit")
    if depth_limit is not None and (type(depth_limit) is not int or not 1 <= depth_limit <= 8000):
        raise PileupError("Invalid acquisition depth envelope")
    workers = value["workers"]
    for key in ("max_workers", "memory_worker_limit", "cpu_limit"):
        limit = value.get(key)
        if limit is None:
            continue
        if (type(limit) not in {int, float} or not math.isfinite(limit) or limit <= 0
                or key != "cpu_limit" and int(limit) != limit):
            raise PileupError(f"Invalid acquisition budget {key}")
        workers = min(workers, max(1, math.floor(limit)))
    if value["mode"] == "serial":
        workers = 1
    return {"budget": value.copy(), "workers": workers, "tasks": 0,
            "observed_max_processes": 0, "reason": "planning"}


def _finish_record(record, process, started, cancellation):
    code = process.poll()
    record.update(returncode=code, finished_at_unix=time.time(),
                  elapsed_seconds=time.monotonic() - started,
                  outcome=("cancelled" if cancellation.signum is not None else
                           "succeeded" if code == 0 else "failed"))


def _tracked_execute(command, output, cancellation, document, record, *, metadata=None):
    """Run one planning/fallback child with the same cancellation and evidence."""
    process = None
    started = time.monotonic()
    record.update(pid=None, started_at_unix=time.time(), finished_at_unix=None,
                  elapsed_seconds=None, returncode=None, outcome="running")
    document["processes"].append(record)
    try:
        cancellation.check()
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output)
        record["pid"] = process.pid
        if "parallel" in document:
            document["parallel"]["observed_max_processes"] = max(
                1, document["parallel"]["observed_max_processes"])
        if metadata is not None:
            _write_json(metadata, document)
        _wait(process, cancellation)
    finally:
        if process is not None:
            _stop_processes([(process, started)])
            _finish_record(record, process, started, cancellation)
        else:
            record.update(outcome="cancelled" if cancellation.signum else "failed",
                          finished_at_unix=time.time(), elapsed_seconds=time.monotonic() - started)


def _probe_rows(command, deadline, cancellation):
    cancellation.check()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return []
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, timeout=remaining, check=True)
        return [row.split("\t") for row in result.stdout.decode().splitlines()]
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return []
    finally:
        cancellation.check()


def _sample_depth_evidence(bam, index, bed, windows, limit, samtools, deadline, cancellation):
    if len(windows) > 2048:
        # For a large panel, traverse the indexed regions once. Even if all
        # selected reads overlap, their total bounds the pileup depth.
        rows = _probe_rows([samtools, "view", "-c", "-M", "-L", str(bed), "-X", str(bam), str(index)],
                           deadline, cancellation)
        if len(rows) == 1 and len(rows[0]) == 1 and rows[0][0].isdecimal():
            return "indexed-panel-count", int(rows[0][0])
        return "target-counts-unavailable", None

    # mpileup with -l admits only reads overlapping a target. Between two
    # target intervals, every such live alignment crosses the nearest target
    # to the left or to the right. Twice the largest interval count therefore
    # bounds simultaneous reads, also outside the reported intervals.
    rows = _probe_rows([samtools, "bedcov", "-g", "0x704", "-c", "--max-depth", str(limit + 1),
                        "-X", str(bed), str(bam), str(index)], deadline, cancellation)
    if len(rows) != len(windows):
        return "target-counts-unavailable", None
    peak = 0
    for (chrom, first, last), row in zip(windows, rows):
        if (len(row) != 5 or row[:3] != [chrom, str(first - 1), str(last)]
                or not row[3].isdecimal() or not row[4].isdecimal()):
            return "target-counts-unavailable", None
        reads = int(row[4])
        if int(row[3]) > (last - first + 1) * reads or 2 * reads > limit:
            return "target-depth-outside-budget", None
        peak = max(peak, reads)
    return "indexed-target-counts", 2 * peak


def _guard_depth_pool(parallel, task_count):
    # The engine runs in Linux on all desktop platforms. Divide only the R
    # coordinator's acquisition allowance among its admitted workers. An OS
    # address-space limit bounds even fast-growing children between RSS samples.
    # This retains the original mpileup depth, BAQ and target coordinates.
    budget = parallel["budget"]
    pool = budget.get("acquisition_pool_budget_mib")
    estimate = budget.get("memory_per_worker_mib")
    workers = min(parallel["workers"], task_count)
    if (sys.platform == "linux" and shutil.which("prlimit") and
            type(pool) in (int, float) and math.isfinite(pool) and 0 < pool < 2**40 and
            type(estimate) in (int, float) and math.isfinite(estimate) and
            0 < estimate <= pool / workers):
        parallel.update(depth_budget="limited-address-space", workers=workers,
                        worker_address_limit_bytes=math.floor(pool * 2**20 / workers))
        return True
    return False


def _verify_depth_budget(bams, samples, bed, windows, targets, samtools, cancellation, parallel, *, indexes=None):
    limit = parallel["budget"].get("verify_depth_limit")
    planned = parallel.get("planned_workers", len(targets))
    if limit is None or parallel["workers"] < 2 or len(targets) < 2 or _guard_depth_pool(parallel, planned):
        return
    deadline = time.monotonic() + 5
    if indexes is None:
        indexes = [str(bam) + ".csi" for bam in bams]  # Staged inputs only.
    for bam, sample, index in zip(bams, samples, indexes, strict=True):
        try:
            basis, depth = _sample_depth_evidence(bam, index, bed, windows,
                                                  limit, samtools, deadline, cancellation)
        except OSError:
            basis, depth = "index-counts-unavailable", None
        sample["depth_evidence"] = {"basis": basis, "upper_bound": depth}
        if depth is None or depth > limit:
            parallel.update(workers=1, depth_budget="single-worker")
            return
    parallel["depth_budget"] = "verified-for-parallel-acquisition"


def _prepare_samples(action, bams, samples, workers):
    """Finish each pair before starting another or removing temporary files."""
    if workers == 1:
        for index, (bam, sample) in enumerate(zip(bams, samples, strict=True)):
            action(index, bam, sample)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(bams), workers):
            stop = min(start + workers, len(bams))
            list(pool.map(action, range(start, stop), bams[start:stop], samples[start:stop]))


def _index_thread_limit(parallel):
    """Keep the separate R indexing allocation within the caller's grant."""
    if not parallel or parallel["budget"]["mode"] != "auto":
        return 0
    budget = parallel["budget"]
    limit = budget.get("index_thread_limit")
    if type(limit) is not int or limit < 4:
        return 0
    for key in ("worker_ceiling", "cpu_limit", "max_workers"):
        bound = budget.get(key)
        if bound is None and key == "max_workers":
            continue
        if type(bound) not in (int, float) or not 0 < bound <= sys.float_info.max:
            return 0
        limit = min(limit, int(bound))
    return limit


def _index_extra_threads(limit, concurrent):
    # HTSlib adds one I/O thread alongside the main thread and the -@ pool.
    # One decoder alone costs more than the ordinary single-threaded path.
    decoders = limit // concurrent - 2
    return min(4, decoders) if decoders >= 2 else 0


def _validated_targets(bams, samples, bed, reference, staging, samtools, cancellation, document):
    """Check all inputs against the panel, reference and common sequence dictionary."""
    windows = []
    with input_text(bed) as handle:
        for line in handle:
            cancellation.check()
            if not line.strip() or line.startswith("#"):
                continue
            fields = line.split()
            if (len(fields) < 3 or not fields[1].isdecimal() or not fields[2].isdecimal()
                    or int(fields[2]) <= int(fields[1])):
                raise PileupError(f"{bed.name}: invalid target interval")
            windows.append((fields[0], int(fields[1]) + 1, int(fields[2])))
    lengths = reference_lengths(require_sidecar(reference, ".fai", "Indice FASTA"))
    targets = require_reference_windows(lengths, windows)
    if not targets:
        raise PileupError(f"{bed.name}: no target intervals")
    dictionary = None
    alignment_lengths = {}
    all_coordinate_sorted = True
    tagged_headers = []
    for number, (bam, sample) in enumerate(zip(bams, samples, strict=True), 1):
        header = staging / f"header-{number:04d}.sam"
        with header.open("xb") as handle:
            _tracked_execute([samtools, "view", "--no-PG", *cram_reference_options(bam, reference), "-H", str(bam)], handle,
                             cancellation, document, {"stage": "header", "sample_id": sample["sample_id"]})
        md5s = {}
        alignment_lengths, coordinate_sorted = read_bam_dictionary(header, bam, md5s=md5s)
        require_bam_targets(bam, alignment_lengths, targets, lengths)
        order = list(alignment_lengths.items())
        if dictionary is not None and order != dictionary:
            raise PileupError(
                f"Dizionari BAM incompatibili: i contig e le lunghezze di {bam.name} "
                f"devono coincidere nello stesso ordine con {bams[0].name}."
            )
        dictionary = order
        all_coordinate_sorted &= coordinate_sorted
        if md5s:
            tagged_headers.append((bam, header))
    # Keep header preflight cheap even for a large cohort. A later incompatible
    # dictionary must not trigger a scan of the reference or any alignment.
    for bam, header in tagged_headers:
        md5s = {}
        read_bam_dictionary(header, bam, md5s=md5s)
        verify_reference_md5(bam, md5s, reference, staging, lambda command: _tracked_execute(
            command, subprocess.DEVNULL, cancellation, document, {"stage": "reference-md5"}), samtools=samtools,
            cancelled=lambda: cancellation.signum is not None)

    # Indexing starts after all headers have passed. Each batch finishes
    # before the next, so the final unpaired sample can use the whole grant.
    parallel = document.get("parallel")
    managed_bams = (os.name == "posix" and os.getenv("NEWPAT_INPUT_INDEX_DIR")
                    and all(bam.suffix.lower() == ".bam" for bam in bams))
    limit = _index_thread_limit(parallel) if managed_bams and bam_uses_bai(alignment_lengths) else 0
    large = sum(sample["input_bytes"] >= _SCAN_MIN_BYTES for sample in samples)
    if managed_bams and parallel and parallel["workers"] >= 2 and large >= 2:
        # Five to seven slots fit one build with three or four decoders,
        # but not two threaded builds. Keep panel selection independent.
        if 5 <= limit < 8 and large == len(samples):
            document.update(index_worker_limit=1, selection_worker_limit=2)
        else:
            document["index_worker_limit"] = 2
    workers = document.get("index_worker_limit", 1)

    def prepare(position, bam, sample):
        cancellation.check()
        extra = 0
        if limit and sample["input_bytes"] >= _SCAN_MIN_BYTES:
            batch_start = position - position % workers
            extra = _index_extra_threads(limit, min(workers, len(bams) - batch_start))
        try:
            index = prepare_alignment_index(bam, alignment_lengths, lambda command: _tracked_execute(
                command, subprocess.DEVNULL, cancellation, document,
                {"stage": "alignment-index", "sample_id": sample["sample_id"], "extra_threads": extra}),
                samtools=samtools, cancelled=lambda: cancellation.signum is not None, extra_threads=extra,
                screen_pairs=(len(bams) == 1 and all_coordinate_sorted and len(targets) > 1
                              and parallel is not None and parallel["workers"] > 1))
        except PileupError as exc:
            raise PileupError(f"{bam.name}: impossibile indicizzare il campione. "
                              f"Verificare integrità e ordinamento per coordinate. {exc}") from exc
        if index:
            sample["alignment_index"] = index

    # Time the whole batch once, even when individual builds overlap.
    index_started = time.monotonic()
    _prepare_samples(prepare, bams, samples, workers)
    if all("alignment_index" in sample for sample in samples):
        document["alignment_index_seconds"] = time.monotonic() - index_started
        document["external_indexes_selected"] = any(s["alignment_index"]["action"] == "external" for s in samples)
    return windows, lengths, targets, dictionary, all_coordinate_sorted


def _chromosome_plan(validated, parallel, *, outputs=1):
    windows, lengths, targets, dictionary, all_coordinate_sorted = validated
    if parallel is not None:
        parallel["planned_workers"] = min(parallel["workers"], max(len(targets), outputs))
    if not all_coordinate_sorted:
        return [], "non-coordinate-header", {}, windows
    if parallel is None:
        return [], "single-worker", {}, windows
    selected = [name for name, _ in dictionary if name in targets]
    # ':' and region metacharacters can change -r interpretation. Exotic but
    # valid BAM names still work through the unpartitioned fallback.
    if any(name == "." or not re.fullmatch(r"[A-Za-z0-9_.-]+", name) for name in selected):
        return [], "ambiguous-contig", {}, windows
    if len(targets) == 1:
        return [], "single-chromosome", {}, windows
    if parallel["workers"] == 1:
        return [], "single-worker", {}, windows
    return selected, "indexed-chromosomes", bounded_regions(windows, lengths), windows


def bounded_regions(windows, lengths):
    """Bound regional reads to the outermost validated windows on each long contig."""
    regions = {}
    # One bounding interval retains every BED window for this contig without
    # splitting depth/overlap handling across tasks or staging new BAMs.
    bounds = {}
    for name, first, last in windows:
        lo, hi = bounds.get(name, (first, last))
        bounds[name] = min(lo, first), max(hi, last)
    for name, (first, last) in bounds.items():
        width = last - first + 1
        # Keep the existing scan for dispersed panels and small contigs.
        if width * 2 <= lengths[name] and lengths[name] - width >= 1_000_000:
            regions[name] = f"{{{name}}}:{first}-{last}"
    return regions


def _run_pileup_tasks(tasks, cancellation, document, metadata, *, monitor=None, retry_limited=True):
    """Run bounded samtools tasks, retaining successful outputs through guarded retries."""
    parallel = document["parallel"]
    workers = parallel["workers"]
    address_limit = parallel.get("worker_address_limit_bytes")
    prefix = ["prlimit", f"--as={address_limit}", "--core=0", "--"] if address_limit is not None else []
    active = {}
    retries = []
    next_index = 0
    try:
        while next_index < len(tasks) or active:
            cancellation.check()
            while next_index < len(tasks) and len(active) < workers:
                cancellation.check()
                index = next_index
                command, path, details = tasks[index]
                record = {**details, "task_index": index + 1, "pid": None, "started_at_unix": time.time(),
                          "finished_at_unix": None, "elapsed_seconds": None,
                          "returncode": None, "outcome": "running"}
                document["processes"].append(record)
                started = time.monotonic()
                try:
                    with path.open("xb") as handle:
                        process = subprocess.Popen([*prefix, *command],
                                                   stdin=subprocess.DEVNULL, stdout=handle)
                except BaseException:
                    record.update(outcome="failed", finished_at_unix=time.time(),
                                  elapsed_seconds=time.monotonic() - started)
                    raise
                record["pid"] = process.pid
                # Key by task, not PID: polling may reap a short-lived child
                # before its record is collected, allowing its PID to be reused.
                active[index] = (process, started, record)
                document["parallel"]["observed_max_processes"] = max(
                    document["parallel"]["observed_max_processes"],
                    sum(child.poll() is None for child, _, _ in active.values()))
                next_index += 1
                _write_json(metadata, document)
            if monitor is not None:
                monitor(process for process, _, _ in active.values())
            if address_limit is not None:
                _watch_guarded_pool(active, parallel)
            completed = []
            failed = None
            for index, (process, started, record) in active.items():
                code = process.poll()
                if code is None:
                    continue
                process.wait()
                _finish_record(record, process, started, cancellation)
                completed.append(index)
                if address_limit is not None and (code or "retry_reason" in record):
                    cancellation.check()
                    if not retry_limited:
                        # An incomplete safety check already forces an ordered scan.
                        raise PileupError("Incomplete guarded overlap check")
                    record.setdefault("retry_reason", "limited-worker-failed")
                    retries.append(index)
                elif code and failed is None:
                    failed = record
            for index in completed:
                del active[index]
            if completed:
                _write_json(metadata, document)
            if failed is not None:
                cancellation.check()
                task = failed.get("contig", failed.get("sample_id"))
                raise PileupError(f"samtools {task} failed with exit code {failed['returncode']}; see stderr")
            if active and not completed:
                wait_for_pool_change(item[0] for item in active.values())
        if retries:
            # Successful files stay private while failed tasks retry without a memory cap.
            parallel["serial_retry"] = {"workers": 1, "tasks": len(retries)}
            _write_json(metadata, document)
            for index in sorted(retries):
                cancellation.check()
                command, path, details = tasks[index]
                record = {**details, "task_index": index + 1, "attempt": "serial-retry"}
                with path.open("wb") as handle:
                    _tracked_execute(command, handle, cancellation, document, record)
    finally:
        _stop_processes([(process, started) for process, started, _ in active.values()])
        for process, started, record in active.values():
            _finish_record(record, process, started, cancellation)
            if cancellation.signum is None:
                record["outcome"] = "aborted"


def _parallel_chromosomes(contigs, command, staging, output, cancellation, document, metadata, *,
                          monitor=None, inputs=(), regions=None, maps=None):
    """Assemble independently acquired chromosome fragments in dictionary order."""
    tasks = _chromosome_tasks(contigs, regions, command, inputs, staging)
    _run_pileup_tasks(tasks, cancellation, document, metadata, monitor=monitor)
    _assemble_fragments(tasks, output, cancellation, document, maps=maps)


def _chromosome_tasks(contigs, regions, command, inputs, staging, *, sample_id=None):
    tasks = []
    for index, contig in enumerate(contigs):
        region = (regions or {}).get(contig, contig)
        details = {"stage": "mpileup-chromosome", "contig": contig}
        if sample_id is not None:
            details["sample_id"] = sample_id
        if region != contig:
            details["region"] = region
        tasks.append(([*command, "-r", region, *inputs], staging / f"chromosome-{index:06d}.pileup", details))
    return tasks


def _assemble_fragments(tasks, output, cancellation, document, *, maps=None):
    started = time.monotonic()
    size = 0
    expected = sum(path.stat().st_size for _, path, _ in tasks) if maps else None
    with maps.track(output, expected) if maps else nullcontext() as index:
        for _, path, _ in tasks:
            cancellation.check()
            with path.open("rb") as source:
                before = os.fstat(source.fileno()) if index else None
                while chunk := source.read(1024 * 1024):
                    cancellation.check()
                    if index:
                        index.write(output, chunk)
                    else:
                        output.write(chunk)
                    size += len(chunk)
                if index:
                    index.boundary()
                    after = path.lstat()
                    if (source.tell() != before.st_size or _identity(before) != _identity(after)
                            or before.st_ctime_ns != after.st_ctime_ns):
                        raise PileupError("DNP pileup fragment changed during assembly")
            path.unlink()
    # Only complete fragments contribute. These are logical bytes, not disk counters.
    document["assembly_bytes"] = document.get("assembly_bytes", 0) + size
    document["assembly_seconds"] = document.get("assembly_seconds", 0) + (time.monotonic() - started)


def target_scan_command(samtools, bam, bed, target, reference, *, index=None, write_index=True):
    """Select overlapping records in alignment order, using only an engine-built index."""
    access = ["-M", "-X"] if index else []
    inputs = [str(bam), index["path"]] if index else [str(bam)]
    output_index = ["--write-index"] if write_index else []
    return [samtools, "view", "--no-PG", *cram_reference_options(bam, reference), *access,
            "-b", "-L", str(bed), *output_index, "-o", str(target), *inputs]


def can_select_for_scan(bam, index):
    """Only accelerate full scans with an engine-owned BAM index and a disk guard."""
    return bool(index and bam.suffix.lower() == ".bam" and bam.stat().st_size >= _SCAN_MIN_BYTES
                and sys.platform == "linux" and shutil.which("prlimit"))


def _selection_limit(bam):
    return min(_SCAN_MAX_TARGET_BYTES, bam.stat().st_size // 8)


def select_for_scan(bam, index, bed, target, samtools, cancellation, document, sample_id):
    """Keep the original alignment order and visit a read spanning several windows once.

    No chromosome split and no index of the selected file. Bound this optional
    copy even when a small panel happens to contain most of the reads.
    """
    limit = _selection_limit(bam)
    record = {"stage": "scan-targets", "sample_id": sample_id, "selection_limit_bytes": limit}
    with existing_alignment_index(bam) as private:
        if index.get("action") == "external":
            document["external_indexes_used"] = True
        if private is None or str(private) != index["path"]:
            raise ValidationError(f"{bam.name}: indice privato non più valido.")
        guard = ["prlimit", f"--fsize={limit}", "--core=0", "--"]
        command = target_scan_command(samtools, bam, bed, target, None, index=index, write_index=False)
        _tracked_execute([*guard, *command], subprocess.DEVNULL, cancellation, document, record)
    size = target.stat().st_size
    if not 0 < size < limit:
        raise PileupError(f"Unusable target selection for {bam.name}")
    return size


def _scan_inputs(bams, samples, bed, staging, samtools, cancellation, document):
    """Use one access strategy for the batch, including on projection failure."""
    if not all(can_select_for_scan(bam, sample.get("alignment_index"))
               for bam, sample in zip(bams, samples, strict=True)):
        return bams, "sequential-scan"
    # The index phase has finished. Selection can use both admitted sample
    # workers even when the indexes were built one at a time.
    selected = [staging / f"scan-{number:04d}.bam" for number in range(1, len(bams) + 1)]
    workers = document.get("selection_worker_limit", document.get("index_worker_limit", 1))
    document["selection_worker_limit"] = workers

    def select_sample(index, bam, sample):
        cancellation.check()
        with progress.phase("dnp-target-selection", workflow="dnp-call", sample_ids=[sample["sample_id"]]):
            size = select_for_scan(bam, sample["alignment_index"], bed, selected[index], samtools,
                                   cancellation, document, sample["sample_id"])
        sample.update(selected_bytes=size, staged_bytes=size)

    try:
        _prepare_samples(select_sample, bams, samples, workers)
    except (OSError, PileupError) as exc:
        cancellation.check()
        document["selection_fallback"] = str(exc)
        for path in selected:
            path.unlink(missing_ok=True)
        return bams, "sequential-scan"
    return selected, "private-target-scan"


def _stage_target_bam(bam, bed, target, samtools, cancellation, document, record, *, reference, metadata=None, index=None):
    command = target_scan_command(samtools, bam, bed, target, reference, index=index)
    try:
        with existing_alignment_index(bam) as private:
            if index is not None and (private is None or str(private) != index["path"]):
                raise ValidationError(f"{bam.name}: indice privato non più valido.")
            _tracked_execute(command, subprocess.DEVNULL, cancellation, document, record, metadata=metadata)
        size = target.stat().st_size
        index_bytes = Path(str(target) + ".csi").stat().st_size
    except (PileupError, OSError) as exc:
        raise PileupError(f"Could not prepare target reads for {bam.name}: {exc}") from exc
    if not size or not index_bytes:
        raise PileupError(f"Empty private target BAM or CSI for {bam.name}")
    return size, index_bytes


@contextmanager
def direct_alignment_indexes(bams, indexes):
    """Keep the original BAMs bound to the exact indexes built in this experiment."""
    with ExitStack() as stack:
        paths = []
        for bam, index in zip(bams, indexes, strict=True):
            private = stack.enter_context(existing_alignment_index(bam))
            if private is None or str(private) != index["path"]:
                raise ValidationError(f"{bam.name}: indice privato non più valido.")
            paths.append(str(private))
        yield paths


def chromosome_overlap_reason(bam, mpileup_options, samtools, cancellation, document, sample_id, *,
                              index=None, bed=None, scratch=None, metadata=None, snp=False, monitor=None,
                              alignment=None):
    """Check whether HTSlib's template overlap state must span chromosome boundaries."""
    if "-x" in mpileup_options:
        return None
    # No --ff means samtools' own mask (1796). New calls explicitly request
    # 3844, which additionally excludes supplementary alignments.
    excluded = (int(mpileup_options[mpileup_options.index("--ff") + 1], 0)
                if "--ff" in mpileup_options else 0x704)
    paired = 0x1 if "-A" in mpileup_options else 0x3  # also require PROPER_PAIR without -A
    if excluded & paired:
        return None
    # HTSlib indexes overlapping mates by QNAME and rules out cross-contig
    # pairs only when RNEXT is known. Non-primary or multi-segment records,
    # or the shared QNAME "*", can also change that state across a split.
    overlap_filter = ('((flag & 2304) != 0 || (flag & 192) == 0 || (flag & 192) == 192'
                      ' || qname == "*" || mrefid < 0)')
    command = [samtools, "view", "-c", "-f", str(paired), "-e", overlap_filter, "-F", str(excluded | 0x4)]
    if "-q" in mpileup_options:
        command.extend(["-q", mpileup_options[mpileup_options.index("-q") + 1]])
    cancellation.check()
    check = OverlapCheck.prepare(bam, index, bed, command) if index is not None else None
    if check and snp:
        proof = check.covered_by_dnp()
        if proof:
            cancellation.check()
            document["overlap_proof"] = proof
            return None

    # The whole-file screen includes supplementary records. A clear screen
    # also proves zero hits for the stricter 3844 mask. Any possible hit,
    # including a supplementary record, still requires the exact panel check.
    if (check and paired == 3 and excluded in (0x704, 0xF04) and "-q" not in mpileup_options
            # The field control still builds and screens the same private BAI.
            # Only the control repeats the ordinary panel check after a clear screen.
            and os.getenv("NEWPAT_BENCHMARK_PANEL_CHECK") != "1" and check.cleared_at_index(alignment)):
        check.verify()
        cancellation.check()
        document["overlap_checked_at_index"] = True
        if not snp:
            proof = check.publish_zero(cancellation)
            if proof:
                alignment["panel_proof"] = proof
        return None

    record = {"stage": "overlap-check", "sample_id": sample_id}
    try:
        # -M visits a record spanning multiple BED windows only once. Partition
        # whole contigs, never individual windows, under the existing caller grant.
        plan = document.get("parallel")
        if (check and plan and plan["workers"] > 1 and len(check.regions) > 1
                and bam.stat().st_size >= _SCAN_MIN_BYTES and metadata is not None):
            records = _partitioned_overlap(check, command, bam, index, scratch, record, cancellation,
                                           document, metadata, monitor)
        else:
            if index is not None:
                command.extend(["-M", "-L", str(bed), "-X", str(bam), str(index)])
            else:
                command.append(str(bam))
            with tempfile.TemporaryFile(dir=scratch or bam.parent) as count:
                _tracked_execute(command, count, cancellation, document, record)
                count.seek(0)
                record["potential_overlap_records"] = _overlap_count(count)
            records = [record]
    except (PileupError, OSError):
        cancellation.check()
        return "overlap-check-unavailable"
    if check:
        check.verify()
    cancellation.check()
    if any(item["potential_overlap_records"] for item in records):
        return "paired-read-overlap"
    if check and not snp:
        proof = check.publish_zero(cancellation)
        if proof:
            for item in records:
                item.update(overlap_proof=proof, overlap_index_path=str(index), overlap_parts=len(records))
    return None


def _overlap_count(handle):
    raw = handle.read(65)
    if len(raw) > 64 or not raw.strip().isdigit():
        raise PileupError("Invalid count from samtools view")
    return int(raw)


def _partitioned_overlap(check, command, bam, index, scratch, record, cancellation, document, metadata, monitor):
    """Only numeric counts are collected. A missing or failed part cannot certify the panel."""
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        tasks = []
        groups = check.partitions(min(4, document["parallel"]["workers"]))
        for number, data in enumerate(groups):
            cancellation.check()
            part = Path(tmp) / f"{number}.bed"
            part.write_bytes(data)
            args = [*command, "-M", "-L", str(part), "-X", str(bam), str(index)]
            tasks.append((args, part.with_suffix(".count"), record))
        first = len(document["processes"])
        _run_pileup_tasks(tasks, cancellation, document, metadata, monitor=monitor, retry_limited=False)
        records = document["processes"][first:]
        for item, (_, path, _) in zip(records, tasks, strict=True):
            with path.open("rb") as handle:
                item["potential_overlap_records"] = _overlap_count(handle)
        return records


def _stage_target_bams(bams, samples, bed, directory, samtools, cancellation, document, metadata, reference):
    selected = []
    for number, (bam, sample) in enumerate(zip(bams, samples), 1):
        cancellation.check()
        sample_dir = directory / f"sample-{number:04d}"
        sample_dir.mkdir()
        target = sample_dir / (bam.stem + ".bam")
        record = {"stage": "scan-targets", "sample_id": sample["sample_id"]}
        with progress.phase("dnp-target-selection", workflow="dnp-call", sample_ids=[sample["sample_id"]]):
            size, index_bytes = _stage_target_bam(bam, bed, target, samtools, cancellation, document, record,
                                                  reference=reference, metadata=metadata, index=sample.get("alignment_index"))
        sample.update(elapsed_seconds=record["elapsed_seconds"], selected_bytes=size,
                      staged_bytes=size + index_bytes)
        selected.append(target)
    return selected


def _region_blocker(inputs, samples, bed, windows, contigs, samtools, cancellation,
                    document, indexes, staging, metadata):
    """Both joint and independent outputs need the same depth and mate safeguards."""
    parallel = document["parallel"]
    _verify_depth_budget(inputs, samples, bed, windows, contigs, samtools, cancellation, parallel, indexes=indexes)
    if parallel["workers"] == 1:
        return "depth-budget"
    for number, (bam, sample) in enumerate(zip(inputs, samples, strict=True)):
        reason = chromosome_overlap_reason(
            bam, document["mpileup_options"], samtools, cancellation, document, sample["sample_id"],
            index=indexes[number] if indexes else None, bed=bed, scratch=staging, metadata=metadata,
            alignment=sample.get("alignment_index"))
        if reason:
            return reason
    return None


def _acquire(bams, samples, bed, reference, staging, output, cancellation, document, metadata, samtools, maps=None):
    validated = _validated_targets(bams, samples, bed, reference, staging, samtools, cancellation, document)
    parallel = document.get("parallel")
    contigs, reason, regions, windows = _chromosome_plan(validated, parallel)
    inputs = bams
    access = "sequential-scan"
    if not contigs and reason in {"single-worker", "single-chromosome"}:
        inputs, access = _scan_inputs(bams, samples, bed, staging, samtools, cancellation, document)
    managed = [sample.get("alignment_index") for sample in samples]
    direct = contigs and all(managed) and all(bam.suffix.lower() == ".bam" for bam in bams)
    if contigs and not direct and all(managed):
        # A mixed/CRAM batch must not index intermediate BAMs.
        contigs, reason = [], "cram-sequential"
    if contigs and not direct:
        # Standalone helpers retain the compatibility path. Never
        # project a managed BAM in response to a failed direct read.
        private = staging / "targets"
        try:
            private.mkdir()
            inputs = _stage_target_bams(bams, samples, bed, private, samtools, cancellation, document, metadata, reference)
        except (PileupError, OSError) as exc:
            cancellation.check()
            # Release space occupied by complete or partial targets before the
            # original BAMs are read again, including after a disk-full error.
            if private.exists():
                shutil.rmtree(private)
            inputs = bams
            contigs = []
            reason = "target-index-unavailable"
            document["preparation_error"] = str(exc)
    validation = direct_alignment_indexes(bams, managed) if direct else nullcontext()
    with validation as indexes:
        if contigs:
            document["external_indexes_used"] = bool(document.get("external_indexes_selected"))
            blocker = _region_blocker(inputs, samples, bed, windows, contigs, samtools, cancellation,
                                      document, indexes, staging, metadata)
            if blocker:
                contigs, reason = [], blocker
            if indexes is None:
                access = "private-target-index" if contigs else "private-target-scan"
            elif contigs:
                access = "private-alignment-index"

        document["index_access"] = access
        for sample in samples:
            sample["strategy"] = access
        document["strategy"] = ("indexed-chromosomes" if contigs else
                                "sequential-budgeted" if parallel is not None else "sequential")
        if parallel is not None:
            parallel.update(tasks=len(contigs) or 1, workers=min(parallel["workers"], len(contigs)) if contigs else 1,
                            reason=reason)
        _write_json(metadata, document)
        command = [samtools, "mpileup", "-l", str(bed), "-f", str(reference), *document["mpileup_options"]]
        regional_inputs = []
        if contigs and indexes:
            # mpileup -X requires all BAMs followed by all indexes in sample order.
            # It is incompatible with -b. Only regional reads need an index.
            command.append("-X")
            regional_inputs = [*map(str, inputs), *indexes]
        else:
            selected_list = staging / "bamlist.txt"
            selected_list.write_text("".join(str(path) + "\n" for path in inputs), encoding="utf-8")
            command.extend(["-b", str(selected_list)])
        sample_ids = [sample["sample_id"] for sample in samples]
        with progress.phase("dnp-indexed-pileup" if contigs else "dnp-pileup", workflow="dnp-call", sample_ids=sample_ids):
            if contigs:
                _parallel_chromosomes(contigs, command, staging, output, cancellation, document, metadata,
                                      inputs=regional_inputs, regions=regions, maps=maps)
            else:
                # BED position filtering alone does not request indexed I/O. In
                # particular, there is no regional prefilter on a mixed BAM list.
                try:
                    _tracked_execute(command, output, cancellation, document, {"stage": "mpileup"})
                except (PileupError, OSError) as exc:
                    if "preparation_error" in document:
                        raise PileupError(f"Private target preparation failed ({document['preparation_error']}); "
                                          f"sequential acquisition failed: {exc}") from exc
                    raise


def _regional_samples(bams, samples, indexes, contigs, regions, bed, reference, staging, directory,
                      cancellation, document, metadata, samtools, maps=None):
    """One bounded pool for the whole cohort. Never join sample columns or budget per BAM."""
    parallel = document["parallel"]
    document.update(index_access="private-alignment-index", strategy="indexed-chromosomes")
    command = [samtools, "mpileup", "-l", str(bed), "-f", str(reference), *document["mpileup_options"], "-X"]
    groups = []
    for number, (bam, index, sample) in enumerate(zip(bams, indexes, samples, strict=True), 1):
        parts = staging / f"sample-{number:04d}"
        parts.mkdir()
        sample.update(strategy=document["index_access"], pileup=f"sample-{number:04d}.pileup")
        groups.append(_chromosome_tasks(contigs, regions, command, (str(bam), index), parts,
                                        sample_id=sample["sample_id"]))
    # Interleave samples, but concatenate each output in BAM dictionary order.
    tasks = [task for column in zip(*groups, strict=True) for task in column]
    parallel.update(tasks=len(tasks), workers=min(parallel["workers"], parallel["planned_workers"]),
                    reason="indexed-chromosomes")
    _write_json(metadata, document)
    with progress.phase("dnp-indexed-pileup", workflow="dnp-call", sample_ids=[s["sample_id"] for s in samples]):
        _run_pileup_tasks(tasks, cancellation, document, metadata)
        for sample, fragments in zip(samples, groups, strict=True):
            with (directory / sample["pileup"]).open("xb") as handle:
                _assemble_fragments(fragments, handle, cancellation, document, maps=maps)
                sample["pileup_bytes"] = handle.tell()


def _acquire_per_sample(bams, samples, bed, reference, staging, directory, cancellation, document, metadata, samtools, maps=None):
    validated = _validated_targets(bams, samples, bed, reference, staging, samtools, cancellation, document)
    parallel = document.get("parallel")
    *_, sorted_inputs = validated
    contigs, _, regions, windows = _chromosome_plan(validated, parallel, outputs=len(samples))
    managed = [s.get("alignment_index") for s in samples]
    if (contigs and all(managed) and all(b.suffix.lower() == ".bam" for b in bams)
            and all(s["input_bytes"] >= _SCAN_MIN_BYTES for s in samples)):
        with direct_alignment_indexes(bams, managed) as indexes:
            document["external_indexes_used"] = bool(document.get("external_indexes_selected"))
            blocker = _region_blocker(bams, samples, bed, windows, contigs, samtools, cancellation,
                                      document, indexes, staging, metadata)
            if blocker is None:
                return _regional_samples(bams, samples, indexes, contigs, regions, bed, reference, staging,
                                         directory, cancellation, document, metadata, samtools, maps=maps)
            document["regional_fallback"] = blocker
            return _sample_scans(bams, samples, "sequential-scan", bed, reference, directory, cancellation,
                                 document, metadata, samtools)
    inputs, access = bams, "sequential-scan"
    if sorted_inputs:
        inputs, access = _scan_inputs(bams, samples, bed, staging, samtools, cancellation, document)
    _sample_scans(inputs, samples, access, bed, reference, directory, cancellation, document, metadata, samtools)


def _sample_scans(inputs, samples, access, bed, reference, directory, cancellation, document, metadata, samtools):
    tasks = []
    options = [samtools, "mpileup", "-l", str(bed), "-f", str(reference), *document["mpileup_options"]]
    for index, (bam, sample) in enumerate(zip(inputs, samples, strict=True), 1):
        output = directory / f"sample-{index:04d}.pileup"
        sample.update(strategy=access, pileup=output.name)
        details = {"stage": "mpileup-sample", "sample_id": sample["sample_id"]}
        tasks.append(([*options, str(bam)], output, details))
    document.update(index_access=access, strategy="per-sample")
    parallel = document.get("parallel")
    if parallel is not None:
        parallel.update(tasks=len(tasks), planned_workers=min(len(tasks), parallel["workers"]))
        parallel["workers"] = parallel["planned_workers"]
        parallel["reason"] = document.get("regional_fallback", "sample-budget")
        if (parallel["budget"].get("verify_depth_limit") and parallel["workers"] > 1
                and not _guard_depth_pool(parallel, len(tasks))):
            # Per-sample pileups do not rely on a depth probe.
            parallel.update(workers=1, reason="depth-budget", depth_budget="single-worker")
    _write_json(metadata, document)
    with progress.phase("dnp-pileup", workflow="dnp-call", sample_ids=[sample["sample_id"] for sample in samples]):
        if parallel is not None and parallel["workers"] > 1:
            _run_pileup_tasks(tasks, cancellation, document, metadata)
        else:
            for index, (command, output, details) in enumerate(tasks, 1):
                with output.open("xb") as handle:
                    _tracked_execute(command, handle, cancellation, document, {**details, "task_index": index})
    for sample, (_, path, _) in zip(samples, tasks, strict=True):
        sample["pileup_bytes"] = path.stat().st_size


def generate_pileup(bamlist, bed, reference, output, scratch_dir, metadata, *,
                    samtools="samtools", budget=None, per_sample=False, maps=None):
    """Publish a pileup only after the selected acquisition path succeeds."""
    scientific = settings_from_environment("dnp-call")
    mpileup_options = [*MPILEUP_OPTIONS, *samtools_options("dnp-call", scientific)]
    parallel = _budget(budget)
    bamlist, bed, reference = (Path(value).resolve() for value in (bamlist, bed, reference))
    scratch_dir = Path(scratch_dir)
    if not scratch_dir.is_absolute() or scratch_dir.is_symlink() or not scratch_dir.is_dir():
        raise PileupError("Scratch must be an existing absolute disk directory")
    scratch_dir = scratch_dir.resolve()
    output, metadata = Path(output).absolute(), Path(metadata).absolute()
    for path in (output, metadata):
        if path.exists() or path.is_symlink():
            raise PileupError(f"Refusing to overwrite an existing acquisition file: {path}")
        if not path.parent.is_dir():
            raise PileupError(f"Acquisition parent directory does not exist: {path.parent}")
    if not output.parent.resolve().is_relative_to(scratch_dir):
        raise PileupError("The seekable pileup must be written inside the selected disk scratch")
    if output == metadata:
        raise PileupError("Pileup and metadata destinations must be distinct")
    for path in (bamlist, bed, reference):
        if not path.is_file():
            raise PileupError(f"Missing acquisition input: {path}")
    # DNP's native list contains one mounted BAM path per line. Resolve relative
    # entries from the invocation directory, matching samtools -b behavior.
    bams = [Path(line.strip()).resolve() for line in bamlist.read_text(encoding="utf-8").splitlines()
            if line.strip()]
    if not bams or any(not bam.is_file() for bam in bams):
        raise PileupError("BAM list is empty or identifies a missing file")
    samples = [{"sample_id": bam.stem, "bam": str(bam), "input_bytes": bam.stat().st_size,
                "index_candidates": _index_candidates(bam), "staged_bytes": 0,
                "selected_bytes": None, "elapsed_seconds": 0.0}
               for bam in bams]
    for sample in samples:
        sample["indexed"] = bool(sample["index_candidates"])
    disk = os.statvfs(scratch_dir)
    started = time.monotonic()
    document = {
        "schema_version": 1, "status": "running", "strategy": "planning", "samples": samples,
        "external_indexes_used": False,
        "scratch": {"storage": "disk", "available_bytes_before": disk.f_bavail * disk.f_frsize},
        "mpileup_options": mpileup_options, "scientific_settings": scientific,
        "processes": [], "output_bytes": None,
        "elapsed_seconds": None,
        "timing_scope": "all acquisition work, including any private indexes built here and any panel selection",
        "byte_scope": "input_bytes counts original file sizes. staged_bytes counts only completed panel BAMs and their optional CSI files.",
    }
    if parallel is not None:
        document["parallel"] = parallel
    # Claim only the explicitly supplied new metadata destination. Subsequent
    # atomic replacements update this invocation's own record.
    with metadata.open("x", encoding="utf-8") as handle:
        json.dump(document, handle, indent=2)
        handle.write("\n")
    cancellation = Cancellation()
    partial = None
    try:
        with cancellation_handlers(cancellation), tempfile.TemporaryDirectory(
                prefix="indexed-", dir=scratch_dir) as temporary:
            staging = Path(temporary)
            if per_sample:
                # Stage on the destination filesystem, including for a nested scratch mount.
                partial = Path(tempfile.mkdtemp(prefix=".pileups-", dir=output.parent))
                _acquire_per_sample(bams, samples, bed, reference, staging, partial,
                                    cancellation, document, metadata, samtools, maps=maps)
                output_bytes = sum(sample["pileup_bytes"] for sample in samples)
            else:
                descriptor, name = tempfile.mkstemp(prefix=".pileup-", suffix=".partial", dir=output.parent)
                partial = Path(name)
                with os.fdopen(descriptor, "wb") as handle:
                    _acquire(bams, samples, bed, reference, staging, handle,
                             cancellation, document, metadata, samtools, maps=maps)
                output_bytes = partial.stat().st_size
            cancellation.check()
            os.replace(partial, output)
            partial = None
            if maps is not None:
                paths = [output / sample["pileup"] for sample in samples] if per_sample else [output]
                maps.send(paths, sys.stdout.buffer)
            document.update(status="succeeded", output_bytes=output_bytes)
    except Cancelled as error:
        document.update(status="cancelled", exit_code=128 + error.signum,
                        error={"type": "cancelled", "signal": error.signum})
        raise
    except BaseException as error:
        document.update(status="cancelled" if isinstance(error, KeyboardInterrupt) else "failed",
                        error={"type": type(error).__name__, "message": str(error)})
        raise
    finally:
        if partial is not None:
            if per_sample:
                shutil.rmtree(partial)
            else:
                partial.unlink(missing_ok=True)
        document["elapsed_seconds"] = time.monotonic() - started
        document["staged_bytes"] = sum(sample["staged_bytes"] for sample in samples)
        try:
            _write_json(metadata, document)
        except OSError as error:
            print(f"Could not retain pileup acquisition metadata: {error}", file=sys.stderr)
    return document


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("bamlist", "bed", "reference", "output", "scratch-dir", "metadata"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--budget", type=Path, help="Shared process budget generated by the R coordinator")
    parser.add_argument("--per-sample", action="store_true", help="Publish one seven-column pileup per input")
    parser.add_argument("--stream-index", type=Path, help="Packaged DNP writer library for the R coordinator")
    args = parser.parse_args(argv)
    # Avoid the transfer overhead below one default DNP block. Native
    # comparisons can force assembly-time indexing for small fixtures.
    minimum = 0 if os.getenv("NEWPAT_DNP_STREAM_INDEX") == "1" else 32 * 1024**2
    maps = _DnpMaps(args.stream_index, minimum_bytes=minimum) if args.stream_index else None
    try:
        generate_pileup(args.bamlist, args.bed, args.reference, args.output, args.scratch_dir, args.metadata,
                        budget=args.budget, per_sample=args.per_sample, maps=maps)
    except Cancelled as error:
        print(str(error), file=sys.stderr)
        return 128 + error.signum
    except (OSError, ValueError, ValidationError, PileupError) as error:
        print(f"DNP pileup acquisition failed: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
