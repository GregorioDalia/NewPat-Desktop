"""Read measurements produced by the installed --performance-diagnostics observer.

Retain aggregated counters and step names in the portable report. Overlap of CPU-active sampling
intervals means the processes advanced during intersecting intervals, not that their
instructions executed on different cores at the same instant.
"""
from __future__ import annotations

import csv
from datetime import datetime
import json
import math
from pathlib import Path
import re


class _Metrics(dict):
    """Keep intervals available for aggregation without exporting per-sample traces."""

    def __init__(self):
        super().__init__()
        self.active_intervals = []


def _json(path):
    try:
        with path.open(encoding="utf-8-sig") as src:
            value = json.load(src)
        return value if isinstance(value, dict) else {}
    except (OSError, UnicodeError, ValueError):
        return {}


def _num(v):
    return (v if type(v) in (int, float) and math.isfinite(v) and v >= 0 else None)


def _epoch(v):
    if not isinstance(v, str):
        return None
    try:
        dt = datetime.fromisoformat(v)
        return dt.timestamp() if dt.utcoffset() is not None else None
    except (ValueError, OSError, OverflowError):
        return None


def _add_span(spans, start, end):
    if spans and spans[-1][1] == start:
        spans[-1] = (spans[-1][0], end)
    else:
        spans.append((start, end))


def _overlap(spans):
    """Peak count and wall seconds with at least two active half-open intervals."""
    events = {}
    for start, end in spans:
        if start is not None and end is not None and end > start:
            events[start] = events.get(start, 0) + 1
            events[end] = events.get(end, 0) - 1
    count, peak, seconds = 0, 0, 0.0
    previous = None
    for t in sorted(events):
        if previous is not None and count >= 2:
            seconds += t - previous
        count += events[t]
        peak = max(peak, count)
        previous = t
    return peak, round(seconds, 3)


def _cgroup_seconds(cg):
    cpu = cg.get("cpu")
    cpu_us = _num(cpu.get("usage_usec")) if isinstance(cpu, dict) else None
    if cpu_us is not None:
        return cpu_us / 1e6
    ns = _num(cg.get("cpu_usage_ns"))
    return ns / 1e9 if ns is not None else None


def _update_peak(peak, counts):
    for key, value in counts.items():
        peak[key] = value if peak[key] is None else max(peak[key], value)


def _processes(proc):
    counters = {}
    rows = proc.get("processes")
    if not isinstance(rows, list):
        return None
    for row in rows:
        if not isinstance(row, dict):
            return None
        name = row.get("name")
        if name not in {"R", "Rscript", "samtools"}:
            continue
        key = (row.get("pid"), row.get("start_time_ticks"), "samtools" if name == "samtools" else "R")
        user = _num(row.get("user_cpu_ticks"))
        system = _num(row.get("system_cpu_ticks"))
        if type(key[0]) is not int or type(key[1]) is not int or user is None or system is None:
            return None
        counters[key] = user + system
    return counters


def _counts(keys):
    counts = {"R": 0, "samtools": 0, "combined": 0}
    for _, _, kind in keys:
        counts[kind] += 1
        counts["combined"] += 1
    return counts


def _sample_metrics(folder, summary, out):
    peak_present = dict.fromkeys(("R", "samtools", "combined"))
    peak_active = peak_present.copy()
    nominal = _num(summary.get("interval_seconds")) or 1.0
    prior_elapsed = prior_epoch = prior_cpu = prior_proc = None
    cpu_peak = None
    cpu_sum, seconds_sum = 0.0, 0.0
    samples = proc_samples = usable = missing = 0
    first_epoch = last_epoch = None
    cpu_samples = 0
    partial = bool(summary.get("truncated") or summary.get("errors"))
    first_io = last_io = None
    first_oom = last_oom = None
    io_samples = oom_samples = 0
    io_reset = oom_reset = False
    try:
        with (folder / "samples.jsonl").open(encoding="utf-8") as src:
            for line in src:
                try:
                    sample = json.loads(line)
                    elapsed = _num(sample["elapsed_seconds"])
                    epoch = _epoch(sample["observed_utc"])
                    proc = sample.get("proc") or {}
                    cg = sample.get("cgroup") or {}
                    if not isinstance(proc, dict) or not isinstance(cg, dict):
                        raise ValueError("Invalid sample counters")
                except (ValueError, KeyError, AttributeError, TypeError):
                    elapsed = epoch = None
                if elapsed is None or epoch is None:
                    missing += 1
                    prior_elapsed = prior_epoch = prior_cpu = prior_proc = None
                    continue
                samples += 1
                if first_epoch is None:
                    first_epoch = epoch
                last_epoch = epoch
                current = _processes(proc) if proc.get("available") else None
                cpu = _cgroup_seconds(cg)
                cpu_samples += cpu is not None
                events = cg.get("memory_events")
                oom = _num(events.get("oom_kill")) if isinstance(events, dict) else None
                if oom is not None:
                    oom_samples += 1
                    oom_reset |= last_oom is not None and oom < last_oom
                    if first_oom is None:
                        first_oom = oom
                    last_oom = oom
                devices = cg.get("io_devices")
                if isinstance(devices, list) and devices and all(
                    isinstance(d, dict) and all(_num(d.get(k)) is not None for k in ("rbytes", "wbytes"))
                    for d in devices
                ):
                    io = [sum(d[k] for d in devices) for k in ("rbytes", "wbytes")]
                    io_samples += 1
                    io_reset |= last_io is not None and any(x < y for x, y in zip(io, last_io))
                    if first_io is None:
                        first_io = io
                    last_io = io
                if current is not None:
                    proc_samples += 1
                    _update_peak(peak_present, _counts(current))
                partial |= bool(proc.get("truncated"))
                if prior_elapsed is not None:
                    delta = elapsed - prior_elapsed
                    wall_delta = epoch - prior_epoch
                    if 0 < delta <= 2.5 * nominal and 0 < wall_delta <= 2.5 * nominal:
                        if current is not None and prior_proc is not None:
                            usable += 1
                            active = _counts(key for key in current.keys() & prior_proc.keys()
                                             if current[key] > prior_proc[key])
                            _update_peak(peak_active, active)
                            if active["combined"]:
                                _add_span(out.active_intervals, prior_epoch, epoch)
                        if cpu is not None and prior_cpu is not None and cpu < prior_cpu:
                            partial = True
                        if cpu is not None and prior_cpu is not None and cpu >= prior_cpu and delta >= 0.5 * nominal:
                            change = cpu - prior_cpu
                            cores = change / delta
                            cpu_peak = max(cores, cpu_peak or 0)
                            cpu_sum += change
                            seconds_sum += delta
                    else:
                        missing += 1
                prior_elapsed, prior_epoch, prior_cpu, prior_proc = elapsed, epoch, cpu, current
    except (OSError, UnicodeError):
        missing += 1
    declared = summary.get("samples")
    start = _epoch(summary.get("started_utc"))
    end = _epoch(summary.get("finished_utc"))
    covers_run = (start is not None and end is not None and first_epoch is not None
                  and start <= first_epoch <= last_epoch <= end
                  and max(first_epoch - start, end - last_epoch) <= 2.5 * nominal)
    count_matches = type(declared) is int and declared == samples
    raw_status = summary.get("status")
    if not samples or not proc_samples:
        status = "unavailable"
    elif (raw_status != "complete" or partial or missing or not usable or proc_samples != samples
          or not count_matches or not covers_run or cpu_samples != samples or not seconds_sum):
        status = "partial"
    else:
        status = "complete"
    out.update(telemetry_status=status, samples=samples,
               declared_samples=declared if type(declared) is int else None,
               covers_run_boundaries=covers_run, cpu_interval_seconds=round(seconds_sum, 3),
               proc_sample_count=proc_samples,
               proc_interval_count=usable, sample_interval_seconds=_num(summary.get("interval_seconds")),
               peak_present=peak_present, peak_cpu_active=peak_active,
               peak_container_cpu_cores=round(cpu_peak, 3) if cpu_peak is not None else None,
               mean_container_cpu_cores=round(cpu_sum / seconds_sum, 3) if seconds_sum else None)
    out["oom_kill_initial"] = first_oom
    out["oom_kill_final"] = last_oom
    out["oom_kill_delta"] = last_oom - first_oom if oom_samples >= 2 and not oom_reset else None
    for i, target in enumerate(("sampled_block_io_read_bytes", "sampled_block_io_write_bytes")):
        out[target] = last_io[i] - first_io[i] if io_samples >= 2 and not io_reset else None
    for source, dest in (("observed_kernel_memory_peak_bytes", "memory_kernel_peak_mib"),
                         ("sampled_memory_max_bytes", "memory_sampled_mib")):
        value = _num(summary.get(source))
        out[dest] = round(value / 2**20, 2) if value is not None else None


def _caller_phase_durations(folder):
    """Use only the engine's recorded end of a successfully returned step phase."""
    durations = {}
    try:
        with (folder / "phases.jsonl").open(encoding="utf-8") as src:
            for line in src:
                try:
                    event = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(event, dict) or event.get("workflow") not in ("snp-call", "dnp-call"):
                    continue
                step, phase = event.get("step"), event.get("phase")
                if (isinstance(step, str) and phase in ("preparation", "pileup", "r-execution", "output-validation")
                        and event.get("event") == "end" and event.get("outcome") == "returned"):
                    key = (event["workflow"], step, phase)
                    # Multiple invocations cannot be attributed to one unambiguous interval.
                    durations[key] = None if key in durations else _num(event.get("duration_seconds"))
    except (OSError, UnicodeError):
        pass
    return durations


def _union(spans):
    """Merge concurrent process intervals without counting shared wall time twice."""
    union = []
    for start, end in sorted(spans):
        if union and start <= union[-1][1]:
            union[-1] = (union[-1][0], max(end, union[-1][1]))
        else:
            union.append((start, end))
    return union


def _caller_overlap(intervals):
    """Intersect the two unions so parallel tasks of the same caller count only once."""
    if not all(intervals.values()):
        return None
    return _overlap([span for group in intervals.values() for span in _union(group)])[1]


def is_overlap_proof(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _acquisition_costs(acq):
    """Export aggregate evidence only. Older engines may lack process or size records."""
    access = acq.get("index_access")
    allowed = ("private-alignment-index", "private-target-index", "private-target-scan", "sequential-scan")
    result = {"index_access": access if access in allowed else None,
              "staged_bytes": _num(acq.get("staged_bytes"))}
    processes = acq.get("processes") or []
    # All desktop engines run on Linux. Interpret the engine's negative
    # subprocess return code here, including when this reader runs on Windows.
    selections = [p for p in processes if p.get("stage") == "scan-targets"]
    codes = [p.get("returncode") for p in selections]
    limits = [_num(p.get("selection_limit_bytes")) for p in selections]
    if codes and all(type(c) is int for c in codes):
        result["selection_failures"] = sum(c != 0 for c in codes)
        result["selection_sigxfsz"] = codes.count(-25)
    if limits and all(v is not None for v in limits):
        result.update(selection_min_limit_bytes=min(limits), selection_max_limit_bytes=max(limits))
    if selections:
        result["selection_fallback"] = bool(acq.get("selection_fallback"))
    reason = acq.get("regional_fallback") or (acq.get("parallel") or {}).get("reason")
    if reason in ("paired-read-overlap", "overlap-check-unavailable", "depth-budget"):
        result["regional_fallback"] = reason
    threads = [_num(p.get("extra_threads")) for p in processes if p.get("stage") == "alignment-index"]
    if not threads and isinstance(acq.get("alignment_index"), dict):
        threads = [_num(acq["alignment_index"].get("extra_threads"))]
    if threads and all(n is not None for n in threads):
        result["index_max_extra_threads"] = max(threads)
    result["overlap_covered_by_dnp"] = is_overlap_proof(acq.get("overlap_proof"))
    samples = acq.get("samples", [acq])
    if isinstance(samples, list) and len(samples) == 1 and isinstance(samples[0], dict):
        index = samples[0].get("alignment_index")
        screen = index.get("pair_screen") if isinstance(index, dict) else None
        if isinstance(screen, dict) and screen.get("result") in ("clear", "review"):
            result.update(index_screen=screen["result"], index_scan_seconds=_num(screen.get("elapsed_seconds")),
                          index_cpu_seconds=_num(screen.get("cpu_seconds")),
                          index_main_cpu_seconds=_num(screen.get("main_cpu_seconds")),
                          index_worker_cpu_seconds=_num(screen.get("worker_cpu_seconds")),
                          index_read_calls=_num(screen.get("read_calls")),
                          index_read_bytes=_num(screen.get("read_bytes")),
                          overlap_checked_at_index=acq.get("overlap_checked_at_index") is True)
    for key, stages in (
        ("index_build", ("alignment-index",)),
        ("target_selection", ("scan-targets",)),
        ("overlap_check", ("overlap-check",)),
        ("mpileup", ("mpileup", "mpileup-chromosome", "mpileup-sample", "mpileup-sequential")),
    ):
        spans = [(_num(p.get("started_at_unix")), _num(p.get("finished_at_unix")))
                 for p in processes if p.get("stage") in stages]
        # A standalone SNP index may be built outside the process ledger.
        result[key + "_processes"] = len(spans) if processes and (key != "index_build" or spans) else None
        measured = spans and all(a is not None and b is not None and b >= a for a, b in spans)
        result[key + "_seconds"] = round(sum(b - a for a, b in _union(spans)), 6) if measured else None
    return result


def _restored_probe(estimates):
    return any(isinstance(v, dict) and v.get("index_action") == "restored" for v in estimates.values())


def _index_actions(acquisition, dnp):
    """Only export counts, never identifiers or private index paths."""
    counts = {}
    samples = (acquisition.get("samples") or []) if dnp else [acquisition]
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        index = sample.get("alignment_index")
        action = index.get("action") if isinstance(index, dict) else None
        if action in ("generated", "reused", "restored"):
            counts[action] = counts.get(action, 0) + 1
    return counts


SNP_PHASES = ("read", "parse", "group", "counts", "likelihood", "format", "write", "plots")
DNP_COUNTERS = ("index_rows", "index_bytes", "sample_block_count", "repeated_qname_rows",
                "unmatched_coordinate_rows", "block_read_count", "block_logical_bytes_read",
                "block_read_seconds", "block_compute_seconds")


def _phase_details(work, blocks, dnp):
    if dnp:
        if blocks.get("status") != "succeeded":
            return {}
        return {**{k: _num(blocks.get(k)) for k in DNP_COUNTERS},
                "compatibility_reasons": blocks.get("compatibility_reasons")}
    doc = _json(work / "snp-profile.json")
    rows = doc.get("phases")
    if doc.get("schema_version") != 1 or not isinstance(rows, dict):
        return {}
    return {"snp_profile": {k: {m: _num(rows[k].get(m)) for m in ("seconds", "calls", "rss_mib")}
                            for k in SNP_PHASES if isinstance(rows.get(k), dict)}}


def _step_metrics(root, state, phases):
    rows = []
    intervals = {"dnp-call": [], "snp-call": []}
    complete_times = True
    for step in state.get("steps", []):
        kind = step.get("workflow")
        if kind not in intervals:
            continue
        step_id = step.get("id")
        if not isinstance(step_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", step_id):
            complete_times = False
            continue
        work = root / "steps" / step_id / "work"
        start, end = _epoch(step.get("started_utc")), _epoch(step.get("finished_utc"))
        duration = None
        if start is not None and end is not None and end >= start:
            intervals[kind].append((start, end))
            duration = round(end-start, 3)
        else:
            complete_times = False
        dnp = kind == "dnp-call"
        acq = _json(work / ("dnp-pileup.json" if dnp else "snp-acquisition.json"))
        pool = acq.get("parallel") or {}
        blocks = _json(work / "dnp-blocks.json") if dnp else {}
        calc = _num(blocks.get("processing_seconds"))
        pileup = _num(acq.get("elapsed_seconds")) if dnp else None
        if not dnp:
            # The acquisition file for the direct serial mpileup may contain no timers.
            processes = acq.get("processes") or []
            spans = [(_num(p.get("started_at_unix")), _num(p.get("finished_at_unix"))) for p in processes]
            if spans and all(s is not None and e is not None and e >= s for s, e in spans):
                pileup = max(e for _, e in spans) - min(s for s, _ in spans)
            try:
                with (work.parent / "output/summary/resources.tsv").open(encoding="utf-8-sig") as src:
                    calc = _num(float(next(csv.DictReader(src, delimiter="\t"))["seconds"]))
            except (OSError, UnicodeError, ValueError, KeyError, StopIteration):
                pass
        pileup_source = "dnp-acquisition" if dnp else "samtools-process-intervals"
        r_source = "dnp-block-processing" if dnp else "snp-resources-summary"
        if not dnp:
            phase = phases.get((kind, step_id, "pileup"))
            if phase is not None:
                pileup, pileup_source = phase, "engine-pileup"
            phase = phases.get((kind, step_id, "r-execution"))
            if phase is not None:
                calc, r_source = phase, "engine-r-execution"
        outside = None
        if dnp and duration is not None and pileup is not None and pileup <= duration:
            outside = round(duration - pileup, 6)
        ref = _json(work / "input-validation.json").get("reference_check")
        ref = ref if isinstance(ref, dict) else {}
        rows.append(dict(**_acquisition_costs(acq), **_phase_details(work, blocks, dnp),
                         assembly_seconds=_num(acq.get("assembly_seconds")), assembly_bytes=_num(acq.get("assembly_bytes")),
                         kind=kind, ordinal=1 + sum(r["kind"] == kind for r in rows),
                         reference_check_seconds=_num(ref.get("elapsed_seconds")),
                         reference_cpu_seconds=_num(ref.get("cpu_seconds")),
                         reference_readers=_num(ref.get("readers")),
                         reference_read_seconds=_num(ref.get("read_seconds")),
                         reference_reader_cpu_seconds=_num(ref.get("reader_cpu_seconds")),
                         reference_bytes_read=_num(ref.get("bytes_read")),
                         reference_check_reused=ref.get("reused") if type(ref.get("reused")) is bool else None,
                         outside_dnp_acquisition_seconds=outside,
                         preparation_seconds=phases.get((kind, step_id, "preparation")),
                         output_validation_seconds=phases.get((kind, step_id, "output-validation")),
                         wall_seconds=duration, pileup_seconds=pileup, index_seconds=_num(blocks.get("index_seconds")),
                         index_block_scans=_num(blocks.get("index_block_scans")),
                         index_stream_scans=_num(blocks.get("index_stream_scans", 0)) if dnp else None,
                         alignment_index_seconds=_num(acq.get("alignment_index_seconds")),
                         alignment_index_actions=_index_actions(acq, dnp),
                         planned_samtools=_num(pool.get("planned_workers")), assigned_samtools=_num(pool.get("workers")),
                         observed_samtools=_num(pool.get("observed_max_processes")),
                         budget_workers=_num((pool.get("budget") or {}).get("workers")),
                         depth_budget=pool.get("depth_budget"), strategy=acq.get("strategy"),
                         worker_address_limit_bytes=_num(pool.get("worker_address_limit_bytes")),
                         serial_retry=bool(pool.get("serial_retry")) if pool else None,
                         depth_checks=[s.get("depth_evidence", {}).get("basis") for s in acq.get("samples", [])],
                         pileup_time_source=pileup_source if pileup is not None else None,
                         r_time_source=r_source if calc is not None else None,
                         r_seconds=calc, planned_r=_num(blocks.get("workers")), observed_r=_num(blocks.get("observed_workers"))))
    overlap = _caller_overlap(intervals) if complete_times else None
    snp_peak = _overlap(intervals["snp-call"])[0] if complete_times and intervals["snp-call"] else None
    spans = [span for group in intervals.values() for span in group]
    active = round(sum(b - a for a, b in _union(spans)), 6) if spans and complete_times else None
    return rows, overlap, snp_peak, active


def read_run_metrics(run_dir: Path) -> dict:
    run = Path(run_dir)
    out = _Metrics()
    record = _json(run / "run.json")
    capacity = record.get("resource_budget") or {}
    workflow = run / "output/workflow"
    state = _json(workflow / "workflow-state.json")
    folder = run / "performance/engine"
    rows, overlap, snp_peak, active = _step_metrics(workflow, state, _caller_phase_durations(folder))
    for row in rows:
        required = ["wall_seconds", "pileup_seconds", "r_seconds", "alignment_index_seconds"]
        if row["kind"] == "dnp-call":
            required.append("index_seconds")
        row["missing_phase_timings"] = [field for field in required if row[field] is None]
    out["phase_timing_status"] = ("unavailable" if not rows else
                                  "partial" if any(r["missing_phase_timings"] for r in rows) else "complete")
    summary = _json(folder / "summary.json")
    snapshot = record.get("resource_snapshot") or {}
    host = snapshot.get("host") or {}
    vm = (snapshot.get("runtime") or {}).get("effective") or {}
    admission = record.get("concurrent_execution") or {}
    out["host"] = {k: _num(host.get(k)) for k in ("cpus", "memory_mib")}
    out["vm"] = {k: _num(vm.get(k)) for k in ("cpus", "memory_mib")}
    out["host_limits"] = {k: _num(host.get(k)) for k in
                          ("effective_cpus", "effective_memory_mib", "available_memory_mib")}
    for key, source in (("vm_configured", (snapshot.get("runtime") or {}).get("configured")),
                        ("vm_suggested", snapshot.get("suggested"))):
        out[key] = {k: _num((source or {}).get(k)) for k in ("cpus", "memory_mib")}
    out["admission"] = {k: admission.get(k) for k in
                        ("participants_at_admission", "assigned_cpus", "assigned_memory_mib", "waited")}
    out.update(cpu_limit=_num(capacity.get("cpu_limit")), memory_capacity_mib=_num(capacity.get("memory_capacity_mib")),
               steps=rows, caller_active_seconds=active, dnp_snp_step_overlap_seconds=overlap, peak_overlapping_snp_steps=snp_peak)
    for name in ("started_utc", "finished_utc"):
        val = summary.get(name)
        out["engine_"+name] = val if _epoch(val) is not None else None
    snp_budget = _json(workflow / "parallel/snp/budget.json")
    estimates = _json(workflow / "parallel/snp/sample-estimates.json")
    out["snp_sample_budget"] = {k: snp_budget[k] for k in
                                ("workers", "reason", "memory_budget_mib", "sample_budget_mib")
                                if k in snp_budget}
    out["restored_snp_probe"] = _restored_probe(estimates)
    out["snp_sample_estimates"] = [
        {"step": step, "index_seconds": _num(estimate.get("index_seconds")),
         "index_extra_threads": _num(estimate.get("index_extra_threads")),
         **{k: estimate[k] for k in ("basis", "memory_mib", "charge_mib", "exclusive",
                                     "estimate_seconds", "probe_status") if k in estimate}}
        for step, estimate in sorted(estimates.items()) if re.fullmatch(r"snp_[0-9]+", step) and isinstance(estimate, dict)
    ]
    _sample_metrics(folder, summary, out)
    for command in record.get("commands", []):
        diagnostic = command.get("container_diagnostics") or {}
        counters = diagnostic.get("cgroup_oom_kill") or {}
        if diagnostic.get("owned") and (diagnostic.get("state") or {}).get("oom_killed") is True:
            out["oom_kill_confirmed"] = True
        if counters.get("source") in ("engine", "engine_samples"):
            before, after = _num(counters.get("before")), _num(counters.get("after"))
            if before is not None and after is not None and after >= before:
                out["engine_oom_kill_delta"] = after - before
    return out


def wave_metrics(runs: list[dict]) -> dict:
    engine = []
    for data in runs:
        start, end = _epoch(data.get("engine_started_utc")), _epoch(data.get("engine_finished_utc"))
        if start is not None and end is not None and end > start:
            engine.append((start, end))
    peak, overlap = _overlap(engine)
    active = [data for data in runs if hasattr(data, "active_intervals") and data.get("proc_interval_count", 0) > 0]
    active_peak, active_overlap = _overlap([p for data in active for p in data.active_intervals])
    return dict(engine_intervals_observed=len(engine), runs_expected=len(runs),
                peak_overlapping_engines=peak if engine else None,
                engine_overlap_seconds=overlap if len(engine) == len(runs) and engine else None,
                cpu_traces_observed=len(active),
                peak_cpu_active_interval_experiments=active_peak if len(active) == len(runs) and active else None,
                cpu_active_interval_overlap_seconds=active_overlap if len(active) == len(runs) and active else None)


def _worker_spans(work, limit, step_id):
    """Pair R events in each worker's file. Task indexes restart for every block."""
    plans, spans = [], []
    reasons = set()
    expected = 0
    complete = True
    for log in (work / "parallel").glob("*.jsonl"):
        active = {}
        with log.open(encoding="utf-8") as stream:
            for line in stream:
                event = json.loads(line)
                if event["event"] == "plan":
                    if (event["workers"] > limit["worker_ceiling"] or event["worker_ceiling"] > limit["worker_ceiling"]
                            or event["cpu_limit"] > limit["cpu_limit"] or event["memory_budget_mib"] > limit["memory_budget_mib"]):
                        raise ValueError(f"{step_id}: R phase exceeds its assigned grant")
                    if event.get("label") == "dnp-pileup":
                        continue  # The acquisition has its own samtools process records.
                    plans.append(event["workers"])
                    if event.get("reason"):
                        reasons.add(event["reason"])
                    if type(event.get("tasks")) is int and event["tasks"] >= 0:
                        expected += event["tasks"]
                    else:
                        complete = False
                elif event["event"] in ("task-start", "task-end"):
                    key = tuple(event.get(k) for k in ("label", "coordinator_pid", "pid", "task_index"))
                    stamp = _num(event.get("observed_at_unix"))
                    if stamp is None or None in key:
                        complete = False
                    elif event["event"] == "task-start":
                        if key in active:
                            complete = False
                        active[key] = stamp
                    else:
                        start = active.pop(key, None)
                        if start is None or stamp <= start:
                            complete = False
                        else:
                            spans.append((start, stamp))
        if active:
            complete = False
    if not plans:
        raise ValueError(f"{step_id}: no R worker budget recorded")
    return max(plans), spans, complete and len(spans) == expected, sorted(reasons)


def caller_schedule_evidence(run, state, fixed, overlap, *, experimental):
    """Verify the requested caller schedule against its actual state, allocations and phase logs."""
    fields = ("worker_ceiling", "cpu_limit", "memory_capacity_mib", "memory_budget_mib")
    if _num(overlap) is None:
        raise ValueError("Missing or invalid caller step overlap")
    group = state.get("caller_overlap")
    if not experimental and group is not None:
        raise ValueError("The ordinary control enabled experimental scheduling")
    if (group is not None) != (overlap > 0):
        raise ValueError("Caller admission and observed step overlap disagree")
    grants = {}
    if group is not None:
        grants = {kind: {k: group["allocations"][kind][k] for k in fields} for kind in ("dnp-call", "snp-call")}
        for key in fields:
            if any(g[key] <= 0 for g in grants.values()) or sum(g[key] for g in grants.values()) > fixed[key]:
                raise ValueError(f"Child grants exceed the experiment's {key}")
    phases = {}
    intervals = {"dnp-call": [], "snp-call": []}
    complete = True
    for step in state["steps"]:
        limit = grants.get(step["workflow"], fixed)
        work = run / step["work_dir"]
        planned, tasks, tasks_complete, reasons = _worker_spans(work, limit, step["id"])
        peak_tasks = _overlap(tasks)[0] if tasks else None
        if peak_tasks and peak_tasks > planned:
            raise ValueError(f"{step['id']}: simultaneous R tasks exceed their planned workers")
        kind = step["workflow"]
        name = "dnp-pileup.json" if kind == "dnp-call" else "snp-acquisition.json"
        record = json.loads((work / name).read_bytes())
        acquisition = record["parallel"]
        intervals[kind].extend(tasks)
        processes = record.get("processes") or []
        if not tasks_complete or not processes:
            complete = False
        for process in processes:
            start, end = (_num(process.get(k)) for k in ("started_at_unix", "finished_at_unix"))
            if start is None or end is None or end <= start:
                complete = False
            else:
                intervals[kind].append((start, end))
        observed = acquisition.get("observed_max_processes")
        if max(acquisition["workers"], observed or 0) > limit["worker_ceiling"]:
            raise ValueError(f"{step['id']}: acquisition exceeds its assigned worker ceiling")
        actions = _index_actions(record, kind == "dnp-call")
        if "restored" in actions:
            raise ValueError("Caller comparison cannot use an index from another experiment")
        phases[step["id"]] = {"r_workers_planned_max": planned, "r_tasks_observed_max": peak_tasks,
                              "r_task_records_complete": tasks_complete, "r_plan_reasons": reasons,
                              "alignment_index_seconds": _num(record.get("alignment_index_seconds")),
                              "alignment_index_actions": actions,
                              "acquisition_workers": acquisition["workers"], "acquisition_reason": acquisition.get("reason"),
                              "acquisition_observed_max": observed}
    estimates = _json(run / "parallel/snp/sample-estimates.json")
    if _restored_probe(estimates):
        raise ValueError("SNP estimation cannot use an index from another experiment")
    decision = "ordinary" if not experimental else "admitted" if grants else "fallback"
    metrics = _json(run / "parallel/caller-metrics.json")
    peak = metrics.get("memory_peak_bytes") if metrics.get("scope") == "engine-cgroup-at-plan-completion" else None
    worker_overlap = _caller_overlap(intervals)
    evidence = {"decision": decision, "allocations": grants, "phases": phases,
                "worker_overlap_seconds": worker_overlap if complete or worker_overlap else None,
                "worker_records_complete": complete and worker_overlap is not None,
                "cgroup_peak_mib": peak / 2**20 if type(peak) is int and 0 < peak < 2**63 else None}
    # Admission can build an index before either caller starts, including on fallback.
    # Keep one interval per SNP step. Concurrent probes must not be added together.
    evidence["admission_index_timings"] = {}
    record = run / "parallel/caller-admission/decision.json"
    if record.is_file():
        admission = json.loads(record.read_bytes())
        if not experimental or (admission["reason"] == "admitted") != bool(grants):
            raise ValueError("The admission decision disagrees with the experiment state")
        if any(index.get("action") == "restored" for index in admission.get("alignment_indexes", {}).values()):
            raise ValueError("Caller admission cannot use an index from another experiment")
        probes = admission.get("snp_probes")
        if isinstance(probes, dict):
            for step in state["steps"]:
                probe = probes.get(step["id"])
                if step["workflow"] == "snp-call" and isinstance(probe, dict):
                    evidence["admission_index_timings"][step["id"]] = {
                        k: _num(probe.get(k)) for k in ("index_started_seconds", "index_seconds")
                    }
        # Index records include machine-specific source paths. Keep them in the local run.
        evidence["admission"] = {key: admission[key] for key in (
            "interface", "reason", "admission_seconds", "site_samples", "minimum_capacity_mib",
            "usable_memory_mib", "dnp_task_estimate_mib", "coordinator_rss_mib",
            "snp_task_estimates_mib", "snp_probes", "estimate_worker_limit") if key in admission}
    elif experimental and fixed["worker_ceiling"] > 1:
        raise ValueError("The integrated trial is missing its admission decision")
    return evidence
