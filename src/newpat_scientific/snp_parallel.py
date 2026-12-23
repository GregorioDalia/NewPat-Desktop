"""Supervise isolated caller steps under the experiment's resource budget.

Only the coordinator writes workflow-state.json. Each fresh Python worker owns
one step and one process group, including its R and samtools descendants.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
import gzip
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import zlib

from newpat_scientific.errors import PlanExecutionError, ValidationError
from newpat_scientific.files import cram_reference_options
from newpat_scientific.panels import (read_bam_dictionary, read_snp_positions, reference_lengths,
                                     require_bam_targets, require_reference_windows)
from newpat_scientific.parallel import THREAD_LIMITS, wait_for_pool_change
from newpat_scientific.settings import normalize_settings
from newpat_scientific.scratch import existing_alignment_index, prepare_alignment_index

_STARTED = time.monotonic()
_STATE_READ_ATTEMPTS = 20
_STATE_READ_DELAY = 0.05

def _utc():
    return datetime.now(timezone.utc).isoformat()


def _event(directory, event, budget, coordinator, index=None, outcome=None, *, label="snp-samples"):
    payload = {"schema_version": 1, "interface": "newpat-parallel-v1", "event": event,
               "label": label, "coordinator_pid": coordinator, "pid": os.getpid(),
               "task_index": index, "outcome": outcome, "observed_at_unix": time.time(),
               "elapsed_seconds": time.monotonic() - _STARTED, **budget}
    with (directory / f"worker-{os.getpid()}.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(payload, allow_nan=False, separators=(",", ":")) + "\n")


_MIB = 1024 * 1024
# Includes the fresh Python worker, the R scientific packages and plotting.
# Subsequent allowances size the arrays created from rows/observations. These
# are scheduling estimates, never a change to scientific depth or read filters.
_SAMPLE_BASE_BYTES = 768 * _MIB
_BYTES_PER_OBSERVATION = 2048
_SMALL_BAM_LIMIT = 1024 * 1024
_MAX_PROBE_SITES = 2048
_PROBE_SECONDS = 5
_PROBE_DEPTH = 2048
_MAX_BOUNDED_DEPTH = 8000


def _small_bam_records(path):
    """Bound record count by uncompressed bytes; never scan a large BAM."""
    if path.stat().st_size > _SMALL_BAM_LIMIT:
        return None
    try:
        with gzip.open(path, "rb") as stream:
            data = stream.read(_SMALL_BAM_LIMIT + 1)
    except (OSError, EOFError, zlib.error):
        return None
    if len(data) > _SMALL_BAM_LIMIT or not data.startswith(b"BAM\x01"):
        return None
    # Each alignment has a four-byte block length and a 32-byte fixed core.
    # Counting the header and variable fields as potential cores overestimates.
    return len(data) // 36


class _ProbeWindow:
    """Use the production runner's group cancellation for optional measurement."""
    def __init__(self, cancellation, *, seconds=None, extra_threads=0):
        self.cancellation = cancellation
        self.extra_threads = extra_threads
        self.deadline = time.monotonic() + (_PROBE_SECONDS if seconds is None else seconds)
        self.index_seconds = 0.0
        self.index_started = None

    @property
    def signum(self):
        return self.cancellation.signum or (signal.SIGTERM if time.monotonic() >= self.deadline else None)

    @property
    def exit_code(self):
        return self.cancellation.exit_code if self.cancellation.signum else 124

    def prepare_required_index(self, source, sequences, directory, identifier):
        """Charge required input indexing to the job, outside the optional coverage deadline."""
        from newpat_scientific.executor import _run_process
        from newpat_scientific.dnp_pileup import _SCAN_MIN_BYTES

        started = time.monotonic()
        self.index_started = started
        try:
            log = directory / f"coverage-{identifier}-index.log"
            extra = self.extra_threads if (self.extra_threads and source.suffix.lower() == ".bam"
                                           and source.stat().st_size >= _SCAN_MIN_BYTES) else 0
            record = prepare_alignment_index(source, sequences,
                lambda args: _run_process(args, directory, log, self.cancellation),
                extra_threads=extra,
                cancelled=lambda: self.cancellation.signum is not None)
            if record and record["action"] == "generated" and record["format"] == "BAI":
                record["extra_threads"] = extra
            return record
        finally:
            elapsed = time.monotonic() - started
            self.deadline += elapsed
            self.index_seconds += elapsed


def _indexed_observations(source, positions, reference, directory, identifier, probe, fasta=None, *,
                          source_index=None, admission_indexes=None):
    """Measure each three-base window from the actual BAM; overlapping windows may overcount."""
    from newpat_scientific.dnp_pileup import target_scan_command
    from newpat_scientific.executor import _run_process

    if len(positions) > _MAX_PROBE_SITES:
        return None, "panel-exceeds-probe-limit"
    if probe.signum is not None:
        return None, "probe-budget-exhausted"
    header = directory / f"coverage-{identifier}.sam"
    log = directory / f"coverage-{identifier}.log"
    if _run_process(["samtools", "view", "--no-PG", *cram_reference_options(source, fasta), "-H", "-o", str(header), str(source)],
                    directory, log, probe) or probe.signum is not None:
        return None, "header-timeout" if probe.signum else "header-command-failed"
    sequences, sorted_header = read_bam_dictionary(header, source)
    if not sorted_header:
        return None, "unsorted-bam"
    require_bam_targets(source, sequences, {chrom for chrom, _ in positions}, reference)
    bed = directory / f"coverage-{identifier}.bed"
    output = directory / f"coverage-{identifier}.tsv"
    with bed.open("x", encoding="utf-8") as handle:
        for chrom, position in positions:
            handle.write(f"{chrom}\t{position - 2}\t{position + 1}\n")
    # Managed callers need this index even when only one sample fits. Reuse
    # it for the optional probe. Outside a managed run keep the bounded scan.
    with ExitStack() as stack:
        target, index = source, source_index
        command = ["samtools", "bedcov", "-g", "0x704", "-c", "--max-depth", str(_PROBE_DEPTH)]
        if index is None and admission_indexes is not None:
            record = probe.prepare_required_index(source, sequences, directory, identifier)
            if record:
                admission_indexes[identifier] = record
                index = stack.enter_context(existing_alignment_index(source))
                if index != Path(record["path"]):
                    raise ValidationError(f"{source.name}: indice privato cambiato prima della misura della copertura.")
        if index is None:
            scratch = stack.enter_context(TemporaryDirectory(prefix=".coverage-targets-", dir=directory))
            target = Path(scratch) / "targets.bam"
            index = Path(str(target) + ".csi")
            scan_log = directory / f"coverage-{identifier}-selection.log"
            selection = target_scan_command("samtools", source, bed, target, fasta)
            if _run_process(selection, directory, scan_log, probe) or probe.signum is not None:
                return None, "selection-timeout" if probe.signum else "selection-failed"
            if not all(path.is_file() and path.stat().st_size for path in (target, index)):
                return None, "selection-incomplete"
        elif source.suffix.lower() == ".cram":
            command.extend(["--reference", str(fasta)])
        # Include all mapped flags and D/N. Retreat before the probe can clip
        # depth; the actual mpileup retains its scientific settings.
        command.extend(["-X", str(bed), str(target), str(index)])
        if _run_process(command, directory, output, probe) or probe.signum is not None:
            return None, "coverage-timeout" if probe.signum else "coverage-command-failed"
    total = peak = count = 0
    with output.open(encoding="utf-8") as rows:
        for row in rows:
            fields = row.rstrip("\n").split("\t")
            if count >= len(positions) or len(fields) != 5:
                return None, "invalid-coverage-rows"
            chrom, position = positions[count]
            if fields[:3] != [chrom, str(position - 2), str(position + 1)] or not all(
                    x.isdecimal() for x in fields[3:]):
                return None, "invalid-coverage-rows"
            coverage, reads = map(int, fields[3:])
            if reads >= _PROBE_DEPTH // 2:
                return None, "coverage-outside-qualified-range"
            if coverage > 3 * reads:
                return None, "invalid-coverage-rows"
            total += coverage
            peak = max(peak, reads)
            count += 1
    if count != len(positions):
        return None, "invalid-coverage-rows"
    return (total, peak), "measured"


def _sample_estimate(step, source, directory, cancellation, *, admission_indexes=None):
    parameters = step["parameters"]
    bam = parameters["mode"] == "bam"
    if bam:
        fasta = Path(step["inputs"]["reference"])
        reference = reference_lengths(Path(str(fasta) + ".fai"))
    positions = read_snp_positions(Path(step["inputs"]["panel"]), for_bed=bam, contigs=reference if bam else None)
    input_bytes = source.stat().st_size
    # Materialized R tables and plots grow with panel size even at zero depth.
    base = _SAMPLE_BASE_BYTES + 8192 * len(positions)
    evidence = {"input_bytes": input_bytes, "panel_sites": len(positions)}
    if not bam:
        # Plain-text pileups are already expanded. Charge a generous per-byte
        # multiplier for token vectors, joins, read groups and fallback parsing.
        return base + 512 * input_bytes, {**evidence, "basis": "pileup-bytes"}
    targets = require_reference_windows(reference, ((chrom, pos - 1, pos + 1) for chrom, pos in positions))
    reference_bytes = max(targets.values())
    depth = normalize_settings("snp-call", parameters.get("scientific_settings"))["max_depth"]
    evidence.update(max_depth=depth, largest_target_contig=reference_bytes)
    records = _small_bam_records(source)
    if records is not None:
        peak = min(records, depth) if depth else records
        basis = "small-bam-uncompressed-record-bound"
    elif 0 < depth <= _MAX_BOUNDED_DEPTH:
        peak = depth
        basis = "configured-bam-depth"
    else:
        peak = None
    observations = None if peak is None else 3 * len(positions) * peak
    # A whole-file/depth upper bound is enough for small jobs. Across a large
    # sparse panel it can overstate the workload by orders of magnitude.
    if observations is None or observations * _BYTES_PER_OBSERVATION > _SAMPLE_BASE_BYTES:
        with existing_alignment_index(source) as source_index:
            measured, evidence["probe_status"] = _indexed_observations(
                source, positions, reference, directory, step["id"], cancellation, fasta,
                source_index=source_index, admission_indexes=admission_indexes)
        if measured is not None:
            observations, peak = measured
            basis = "indexed-window-coverage"
            full_index = source_index is not None or step["id"] in (admission_indexes or {})
            evidence["index_access"] = "private-alignment-index" if full_index else "private-target-index"
    if observations is None:
        return None, {**evidence, "basis": "bam-coverage-unavailable"}
    # The largest referenced chromosome can be resident during acquisition.
    # Allow for read buffers independently of R's expanded observations.
    size = base + 2 * reference_bytes + 16384 * peak + _BYTES_PER_OBSERVATION * observations
    return size, {**evidence, "basis": basis, "observations": observations, "peak_depth_bound": peak}


def _fixed_single_worker():
    """The desktop grant cannot grow, so measuring inputs cannot admit a second worker."""
    try:
        fixed = json.loads(os.environ["NEWPAT_FIXED_RESOURCE_BUDGET"])
    except (KeyError, ValueError):
        return False
    return (isinstance(fixed, dict) and fixed.get("interface") == "newpat-fixed-resources-v1"
            and type(fixed.get("worker_ceiling")) is int and fixed["worker_ceiling"] == 1)


def _r_budget(tasks, memory, directory, cancellation):
    from newpat_scientific.executor import _run_process

    expression = ('a <- commandArgs(TRUE); source(a[[1]]); observed <- a[[3]] != "unknown"; '
                  'm <- if (observed) as.numeric(a[[3]]) else NULL; '
                  'b <- newpat_parallel_budget(as.integer(a[[2]]), memory_mib=m, workload_observed=observed); '
                  'b$index_thread_limit <- newpat_parallel_budget(b$worker_ceiling)$workers; '
                  'cat(jsonlite::toJSON(b, auto_unbox=TRUE, null="null", digits=NA))')
    target = directory / "budget.json"
    code = _run_process(["Rscript", "-e", expression, str(Path(__file__).with_name("parallel.R")), str(tasks), memory],
                        directory, target, cancellation)
    if cancellation.signum is not None:
        raise KeyboardInterrupt
    if code:
        raise PlanExecutionError("execution.parallel_budget", "Cannot determine the shared SNP process budget; see parallel/snp/budget.json.")
    try:
        budget = json.loads(target.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise PlanExecutionError("execution.parallel_budget", "The R process budget is invalid.") from exc
    if (not isinstance(budget, dict) or type(budget.get("workers")) is not int
            or not 1 <= budget["workers"] <= tasks or budget.get("tasks") != tasks
            or (memory == "unknown" and budget["workers"] != 1)):
        raise PlanExecutionError("execution.parallel_budget", "The R process budget is inconsistent with the batch.")
    if budget["workers"] > 1:
        capacity, rss, floor = (budget.get(key) for key in
                                ("memory_budget_mib", "coordinator_rss_mib", "memory_per_worker_mib"))
        if any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0
               for value in (capacity, rss, floor)):
            raise PlanExecutionError("execution.parallel_budget", "The R process budget lacks a usable memory limit.")
    return budget


def _pending_bam_batch(steps, samples):
    """Only overlap probes for distinct large BAMs still needing private indexes."""
    from newpat_scientific.dnp_pileup import _SCAN_MIN_BYTES

    if (os.name != "posix" or not os.getenv("NEWPAT_INPUT_INDEX_DIR") or len(steps) < 2
            or len({step["inputs"]["sample"] for step in steps}) != len(steps)):
        return False
    seen = set()
    try:
        for step in steps:
            if step["parameters"]["mode"] != "bam":
                return False
            source = Path(samples[step["inputs"]["sample"]])
            info = source.stat()
            key = (info.st_dev, info.st_ino) if info.st_ino else source.resolve()
            if source.suffix.lower() != ".bam" or info.st_size < _SCAN_MIN_BYTES or key in seen:
                return False
            seen.add(key)
            with existing_alignment_index(source) as index:
                if index is not None:
                    return False
    except (OSError, ValidationError):
        return False
    return True


def _estimate_step(step, samples, directory, probe, *, keep_index=False):
    if probe.cancellation.signum is not None:
        raise KeyboardInterrupt
    source = Path(samples[step["inputs"]["sample"]])
    prepared = {} if os.getenv("NEWPAT_INPUT_INDEX_DIR") else None
    index_before = probe.index_seconds
    started = time.monotonic()
    try:
        size, evidence = _sample_estimate(step, source, directory, probe, admission_indexes=prepared)
    except (OSError, ValidationError, UnicodeError):
        # Normal execution retains the detailed scientific/input error.
        size, evidence = None, {"basis": "sample-size-unavailable"}
    record = (prepared or {}).get(step["id"])
    if keep_index and record is not None:
        evidence["alignment_index"] = record
    if probe.index_seconds > index_before:
        evidence["index_started_seconds"] = probe.index_started - _STARTED
        evidence["index_seconds"] = probe.index_seconds - index_before
        evidence["index_action"] = record["action"] if record else "unavailable"
        if record and "extra_threads" in record:
            evidence["index_extra_threads"] = record["extra_threads"]
    return {**evidence, "estimate_seconds": time.monotonic() - started,
            "memory_mib": (size + _MIB - 1) // _MIB if size else None}


def _estimate_batches(steps, samples, directory, cancellation, *, width, keep_indexes=False, budget=None):
    """Finish each batch before deciding whether another one is necessary."""
    from newpat_scientific.dnp_pileup import _index_extra_threads, _index_thread_limit

    limit = _index_thread_limit({"budget": budget}) if budget and budget.get("mode") == "auto" else 0
    if width == 1:
        probe = _ProbeWindow(cancellation, extra_threads=_index_extra_threads(limit, 1))
        for step in steps:
            yield {step["id"]: _estimate_step(step, samples, directory, probe, keep_index=keep_indexes)}
        return
    if width != 2:
        raise ValueError("Expected one or two estimate workers")
    remaining = _PROBE_SECONDS
    with ThreadPoolExecutor(max_workers=2) as pool:
        for start in range(0, len(steps), 2):
            if cancellation.signum is not None:
                raise KeyboardInterrupt
            pair = steps[start:start + 2]
            share = remaining / len(pair)
            extra = _index_extra_threads(limit, len(pair))
            estimates = {}
            jobs = [pool.submit(_estimate_step, step, samples, directory,
                                _ProbeWindow(cancellation, seconds=share, extra_threads=extra),
                                keep_index=keep_indexes) for step in pair]
            for step, job in zip(pair, jobs, strict=True):
                item = job.result()
                estimates[step["id"]] = item
                # Charge both probes even when they overlap. Required indexing
                # uses the job's cancellation signal and is outside this clock.
                used = max(0.0, item["estimate_seconds"] - item.get("index_seconds", 0.0))
                remaining = max(0.0, remaining - used)
            yield estimates


def _query_budget(steps, samples, directory, cancellation):
    if cancellation.signum is not None:
        raise KeyboardInterrupt
    skip_estimates = _fixed_single_worker()
    budget = None
    width = 1
    if not skip_estimates and _pending_bam_batch(steps, samples):
        # Ask R once, before either index starts. Every real sample costs at
        # least this base. The measured costs below can only reduce admission.
        base = _SAMPLE_BASE_BYTES // _MIB
        budget = _r_budget(len(steps), str(base), directory, cancellation)
        if budget["workers"] >= 2:
            available = budget["memory_budget_mib"] - budget["coordinator_rss_mib"]
            if available >= 2 * max(base, math.ceil(budget["memory_per_worker_mib"])):
                width = 2
    started = time.monotonic()
    if skip_estimates:
        estimates = {step["id"]: {"basis": "fixed-capacity-serial", "memory_mib": None, "estimate_seconds": 0.0}
                     for step in steps}
    else:
        estimates = {}
        for batch in _estimate_batches(steps, samples, directory, cancellation, width=width, budget=budget):
            estimates.update(batch)
    if cancellation.signum is not None:
        raise KeyboardInterrupt
    elapsed = time.monotonic() - started
    sizes = [item["memory_mib"] for item in estimates.values() if item["memory_mib"] is not None]
    if budget is None:
        memory = str(min(sizes)) if len(sizes) >= 2 else "unknown"
        budget = _r_budget(len(steps), memory, directory, cancellation)
    budget.update(estimate_worker_limit=0 if skip_estimates else width, estimate_elapsed_seconds=elapsed)
    costs = {}
    if skip_estimates:
        budget["reason"] = "fixed-capacity-serial"
    elif len(sizes) < 2:
        budget.update(workers=1, reason="workload-not-observed")
    if budget["workers"] > 1:
        remaining = max(0, math.floor(budget["memory_budget_mib"] - budget["coordinator_rss_mib"]))
        floor = budget["memory_per_worker_mib"]
        charges = sorted(max(math.ceil(floor), size) for size in sizes)
        used = slots = 0
        for charge in charges:
            if used + charge > remaining or slots == budget["workers"]:
                break
            used += charge
            slots += 1
        if slots < budget["workers"]:
            budget["reason"] = "workload-memory-budget"
        budget.update(workers=max(1, slots), sample_budget_mib=remaining)
        for identifier, item in estimates.items():
            size = item["memory_mib"]
            charge = max(math.ceil(floor), size) if size is not None else None
            # A sample that cannot share with even the smallest runs alone and
            # retains the ordinary inner R/samtools budget.
            costs[identifier] = charge if charge is not None and charge + charges[0] <= remaining else None
            item["charge_mib"] = charge
            item["exclusive"] = costs[identifier] is None
    (directory / "sample-estimates.json").write_text(json.dumps(estimates, indent=2), encoding="utf-8")
    (directory / "budget.json").write_text(json.dumps(budget, indent=2), encoding="utf-8")
    return budget, costs


def _kill_group(process, signum):
    try:
        os.killpg(process.pid, signum)
    except ProcessLookupError:
        pass
    except PermissionError:
        # Darwin can retain an exited group's zombies and return EPERM when
        # no signalable members remain. Never hide denial for a live worker
        # or on platforms where this is not the exited-group convention.
        if sys.platform != "darwin" or process.poll() is None:
            raise


def _stop_workers(active):
    # Python receives SIGTERM as cancellation while R/samtools receive it in
    # their inherited group. SIGKILL also reaches any stubborn grandchildren.
    for process, _record, _path, _log in active.values():
        _kill_group(process, signal.SIGTERM)
    deadline = time.monotonic() + 3
    while any(item[0].poll() is None for item in active.values()) and time.monotonic() < deadline:
        time.sleep(0.05)
    for process, _record, _path, log in active.values():
        _kill_group(process, signal.SIGKILL)
        process.wait()
        log.close()


def _merge_record(record, path, *, attempts=_STATE_READ_ATTEMPTS):
    """Read a stopped worker's final record, without accepting a stale snapshot.

    Host-backed mounts may briefly delay visibility of the last replacement.
    Retry only read/decoding failures, with at most 0.95 seconds of delay.
    Identity errors are permanent and must never be merged or retried.
    """
    for attempt in range(attempts):
        try:
            updated = json.loads(path.read_text(encoding="utf-8"))
            break
        except (OSError, ValueError) as exc:
            if attempt + 1 == attempts:
                raise PlanExecutionError(
                    "execution.worker_state",
                    f"Cannot read completed step state {path.name} after {attempts} attempt(s): "
                    f"{type(exc).__name__}: {exc}",
                ) from exc
            time.sleep(_STATE_READ_DELAY)
    if (not isinstance(updated, dict) or updated.get("id") != record["id"]
            or updated.get("workflow") != record["workflow"]
            or updated.get("script_sha256") != record["script_sha256"]):
        raise PlanExecutionError("execution.worker_state", f"Step state {path.name} has a different identity.")
    record.clear()
    record.update(updated)


def execute_independent_snp_steps(plan, state, root, scripts, cancellation, *, atomic_json):
    """Run all ready SNP callers in a mixed plan within the global budget.

    Only the coordinator writes the global state. Fresh worker interpreters
    import the production step runner instead of serializing Python state.
    """
    records = {record["id"]: record for record in state["steps"]}
    steps = [step for step in plan["steps"] if step["workflow"] == "snp-call" and records[step["id"]]["status"] == "pending"]
    if (os.name != "posix" or len(steps) < 2
            or os.environ.get("NEWPAT_EXECUTION_MODE", "auto") == "serial"
            or os.environ.get("NEWPAT_MAX_WORKERS") == "1"
            or os.environ.get("NEWPAT_PARALLEL_CHILD") == "1"):
        return False
    if cancellation.signum is not None:
        raise KeyboardInterrupt
    directory = root / "parallel" / "snp"
    directory.mkdir(parents=True)
    samples = {sample["id"]: sample["path"] for sample in plan["samples"]}
    budget, costs = _query_budget(steps, samples, directory, cancellation)
    state["snp_parallel"] = {"interface": "newpat-parallel-v1", **budget,
                             "diagnostics": "parallel/snp"}
    _event(directory, "plan", budget, os.getpid())
    atomic_json(root / "workflow-state.json", state)
    if budget["workers"] == 1:
        return False

    def admissions(pending, active):
        available = budget["sample_budget_mib"] - sum(
            costs[identifier] or budget["sample_budget_mib"] for identifier in active)
        count = len(active)
        for identifier in pending:
            if count >= budget["workers"] or available <= 0:
                break
            charge = costs[identifier]
            if (charge is None and count) or (charge is not None and charge > available):
                continue
            count += 1
            available -= charge if charge is not None else budget["sample_budget_mib"]
            yield identifier, {"exclusive": charge is None}

    _run_step_pool(steps, state, root, scripts, cancellation, directory, atomic_json,
                   admissions, budget, "snp-samples")
    return True


def execute_ready_callers(plan, state, root, scripts, cancellation, *, atomic_json):
    """Run independent source-only callers ahead of their downstream consumers."""
    # The optional performance observer records phase boundaries in the parent
    # interpreter. Keep its ordinary DNP phase evidence until workers can forward it.
    if (os.name != "posix" or os.environ.get("NEWPAT_EXPERIMENTAL_CALLER_OVERLAP") != "1"
            or os.environ.get("NEWPAT_EXECUTION_MODE", "auto") != "auto"
            or os.environ.get("NEWPAT_PERFORMANCE_DIR")
            or any(os.environ.get(key) for key in ("NEWPAT_PARALLEL_CHILD", "NEWPAT_MAX_WORKERS",
                   "NEWPAT_DNP_PILEUP_WORKERS", "NEWPAT_DNP_R_WORKERS", "NEWPAT_DESKTOP_SCHEDULER"))):
        return False

    # Canonical ordering can place a DNP consumer before the SNP producers.
    # Both caller contracts read only external inputs already validated by preflight.
    steps = [step for step in plan["steps"] if step["workflow"] in {"dnp-call", "snp-call"}]
    dnp = [step for step in steps if step["workflow"] == "dnp-call"]
    snp = [step for step in steps if step["workflow"] == "snp-call"]
    # DNP's parallel parameter controls its own native algorithm independently
    # of experiment scheduling and is passed unchanged to its worker.
    if len(dnp) != 1 or not snp:
        return False
    inputs = dnp[0]["inputs"]
    # Regional jobs can call the same sample repeatedly with multiple panels.
    # Qualify the common single-panel-per-caller case independently first.
    if (len({step["inputs"]["sample"] for step in snp}) != len(snp)
            or len({step["inputs"]["panel"] for step in snp}) != 1):
        return False
    if any(step["parameters"]["mode"] != "bam" or step["inputs"]["sample"] not in inputs["samples"]
           or step["inputs"]["reference"] != inputs["reference"] for step in snp):
        return False
    if cancellation.signum is not None:
        raise KeyboardInterrupt
    from newpat_scientific.caller_budget import caller_allocations
    samples = {sample["id"]: sample["path"] for sample in plan["samples"]}
    grants = caller_allocations(dnp[0], snp, samples, root / "parallel" / "caller-admission", cancellation)
    if grants is None:
        return False
    directory = root / "parallel" / "callers"
    directory.mkdir(parents=True)
    state["caller_overlap"] = {"interface": "newpat-caller-overlap-v1", "allocations": grants,
                               "diagnostics": "parallel/callers", "steps": [step["id"] for step in steps]}
    atomic_json(root / "workflow-state.json", state)
    workflow = {step["id"]: step["workflow"] for step in steps}

    def admissions(pending, active):
        occupied = {workflow[identifier] for identifier in active}
        for identifier in pending:
            kind = workflow[identifier]
            if kind not in occupied:
                occupied.add(kind)
                yield identifier, {"allocation": grants[kind]}

    budget = {"workers": len(grants), "tasks": len(steps)}
    _event(directory, "plan", budget, os.getpid(), label="caller-overlap")
    _run_step_pool(steps, state, root, scripts, cancellation, directory, atomic_json,
                   admissions, budget, "caller-overlap")
    return True


def _run_step_pool(steps, state, root, scripts, cancellation, directory, atomic_json,
                   admissions, budget, label):
    """Supervise isolated step processes. Only this process publishes global state."""
    records = {record["id"]: record for record in state["steps"]}
    environment = {**os.environ, **THREAD_LIMITS}
    module_root = str(Path(__file__).resolve().parent.parent)
    environment["PYTHONPATH"] = module_root + (os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else "")
    pending = {step["id"]: index for index, step in enumerate(steps, 1)}
    active = {}
    try:
        while pending or active:
            if cancellation.signum is not None:
                raise KeyboardInterrupt
            changed = False
            # Inspect all completed jobs before adding work: a failed sample
            # must not cause a fresh sample to start in the same polling cycle.
            for identifier, (process, record, record_path, log) in list(active.items()):
                code = process.poll()
                if code is None:
                    continue
                process.wait()
                # Intermediate states are worker-owned and may be replaced on
                # Windows/WSL host mounts. Progress already uses its own events;
                # only read the final state once its writer has exited.
                if code < 0:
                    # POSIX reports signals as negative return codes. Keep the
                    # same shell convention for both the step and the batch.
                    code = 128 - code
                if code:
                    state["exit_code"] = code
                _merge_record(record, record_path)
                changed = True
                log.close()
                del active[identifier]
                if code or record.get("status") != "succeeded":
                    _kill_group(process, signal.SIGKILL)
                    if record.get("status") not in {"failed", "cancelled"}:
                        record.update(status="failed", exit_code=code or 2, finished_utc=_utc(),
                                      error={"code": "execution.worker", "message": "Worker exited without a successful result."})
                    state["exit_code"] = record.get("exit_code") or 2
                    atomic_json(root / "workflow-state.json", state)
                    raise PlanExecutionError("execution.process", f"{identifier}: isolated worker failed; see {directory.relative_to(root)}/worker-{identifier}.log.")
            if active and not changed:
                wait_for_pool_change(item[0] for item in active.values())
                continue
            # Snapshot keys before removing admitted work. The policy accounts for
            # every yielded job against the slots and resources still available.
            for identifier, admission in admissions(list(pending), active):
                if cancellation.signum is not None:
                    raise KeyboardInterrupt
                index = pending[identifier]
                record = records[identifier]
                job = directory / f"job-{identifier}.json"
                record_path = directory / f"state-{identifier}.json"
                atomic_json(job, {"schema_version": 1, "root": str(root), "step_id": identifier,
                                  "record": record, "scripts": {key: str(value) for key, value in scripts.items()},
                                  "budget": budget, "coordinator_pid": os.getpid(), "task_index": index,
                                  "label": label, **admission})
                log = (directory / f"worker-{identifier}.log").open("xb")
                try:
                    process = subprocess.Popen([sys.executable, "-m", "newpat_scientific.snp_parallel", "--worker", str(job)],
                                               cwd=root, env=environment,
                                               stdin=subprocess.DEVNULL,
                                               stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                except BaseException:
                    log.close()
                    raise
                active[identifier] = (process, record, record_path, log)
                record.update(status="running", started_utc=_utc())
                changed = True
                del pending[identifier]
            if changed:
                atomic_json(root / "workflow-state.json", state)
            if active:
                wait_for_pool_change(item[0] for item in active.values())
    finally:
        _stop_workers(active)
        for _process, record, record_path, _log in active.values():
            try:
                _merge_record(record, record_path, attempts=1)
            except PlanExecutionError as exc:
                # Keep the primary failure/cancellation and still finalize all
                # siblings if a killed worker could not commit a readable state.
                record["state_read_error"] = {"code": exc.code, "message": str(exc)}
            if record.get("status") in {"pending", "running"}:
                record.update(status="cancelled", exit_code=cancellation.exit_code, finished_utc=_utc(),
                              error={"code": "execution.stopped", "message": "Stopped with the parallel batch."})
        atomic_json(root / "workflow-state.json", state)


def _worker_process(command, cwd, log_path, cancellation):
    """Keep every command in the worker's group, which its coordinator owns."""
    from newpat_scientific.snp import observe_direct_scan

    with log_path.open("xb") as output:
        finish_scan = observe_direct_scan(command, cwd)
        process = subprocess.Popen(command, cwd=cwd, stdout=output, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, start_new_session=False)
        try:
            while True:
                if cancellation.signum is not None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                    return cancellation.exit_code
                try:
                    code = process.wait(timeout=0.05)
                    return code if code >= 0 else 128 - code
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            process.kill()
            process.wait()
            raise
        finally:
            if finish_scan is not None and process.returncode is not None:
                finish_scan(process, cancelled=cancellation.signum is not None)


def _worker(job_path):
    from newpat_scientific.executor import _atomic_json, _Cancellation, _execute_step

    job = json.loads(job_path.read_text(encoding="utf-8"))
    root = Path(job["root"])
    plan = json.loads((root / "plan.json").read_text(encoding="utf-8"))
    step = next(item for item in plan["steps"] if item["id"] == job["step_id"])
    record = job["record"]
    state_path = job_path.parent / f"state-{step['id']}.json"
    cancellation = _Cancellation()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, cancellation.receive)
    os.environ.update(THREAD_LIMITS)
    if "allocation" in job:
        grant = job["allocation"]
        os.environ.update(NEWPAT_FIXED_RESOURCE_BUDGET=json.dumps(grant),
                          NEWPAT_CPU_LIMIT=str(grant["cpu_limit"]),
                          NEWPAT_MEMORY_LIMIT_MIB=str(grant["memory_capacity_mib"]))
    elif not job["exclusive"]:
        os.environ.update(NEWPAT_PARALLEL_CHILD="1", NEWPAT_MAX_WORKERS="1")
    label = job.get("label", "snp-samples")
    _event(job_path.parent, "task-start", job["budget"], job["coordinator_pid"], job["task_index"], label=label)
    try:
        _execute_step(plan, step, record, root, {key: Path(value) for key, value in job["scripts"].items()},
                      {sample["id"]: sample for sample in plan["samples"]}, {}, cancellation,
                      lambda command, cwd, log: _worker_process(command, cwd, log, cancellation),
                      lambda: _atomic_json(state_path, record))
    except KeyboardInterrupt:
        record.update(status="cancelled", exit_code=cancellation.exit_code, finished_utc=_utc(),
                      error={"code": "execution.cancelled", "message": "Worker was cancelled."})
    except Exception as exc:
        record.update(status="failed", exit_code=record.get("exit_code") or 2, finished_utc=_utc(),
                      error={"code": getattr(exc, "code", "execution.worker"), "message": str(exc)})
    finally:
        _atomic_json(state_path, record)
        _event(job_path.parent, "task-end", job["budget"], job["coordinator_pid"], job["task_index"],
               record["status"], label=label)
    return 0 if record["status"] == "succeeded" else record.get("exit_code") or 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", required=True, type=Path)
    return _worker(parser.parse_args().worker)


if __name__ == "__main__":
    raise SystemExit(main())
