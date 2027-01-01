"""Descriptive statistics for the installed-version comparison, after its eligibility checks.

The order of the input rows is execution order. All deltas are candidate minus stable,
computed within a pair. MAD is the unscaled median absolute deviation from the median.
Durations belong to individual intervals or steps and can overlap. They are never added.
Only known numeric measurements, flags and anonymous step positions leave this module.
"""

import math
from statistics import median


_ARMS = ("stable", "candidate")
_KINDS = ("dnp-call", "snp-call")
_TIMES = ("assembly_seconds", "block_read_seconds", "block_compute_seconds", "wall_seconds", "alignment_index_seconds", "index_seconds", "pileup_seconds",
          "outside_dnp_acquisition_seconds", "index_build_seconds",
          "index_scan_seconds", "index_cpu_seconds", "reference_check_seconds", "reference_cpu_seconds",
          "index_main_cpu_seconds", "index_worker_cpu_seconds", "reference_read_seconds", "reference_reader_cpu_seconds",
          "target_selection_seconds", "overlap_check_seconds", "mpileup_seconds", "r_seconds")
_COUNTERS = ("assembly_bytes", "index_rows", "index_bytes", "sample_block_count", "repeated_qname_rows",
             "unmatched_coordinate_rows", "block_read_count", "block_logical_bytes_read", "index_read_calls", "index_read_bytes", "reference_readers", "reference_bytes_read",
             "staged_bytes", "target_selection_processes", "overlap_check_processes",
             "index_build_processes", "index_max_extra_threads", "selection_sigxfsz", "selection_failures",
             "selection_min_limit_bytes", "selection_max_limit_bytes",
             "mpileup_processes", "budget_workers", "planned_samtools", "assigned_samtools",
             "observed_samtools", "planned_r", "observed_r", "worker_address_limit_bytes")
_USAGE = ("mean_container_cpu_cores", "peak_container_cpu_cores", "memory_kernel_peak_mib",
          "memory_sampled_mib", "cgroup_peak_mib", "samples", "cpu_interval_seconds",
          "sampled_block_io_read_bytes", "sampled_block_io_write_bytes", "oom_kill_delta")


def _number(value):
    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
        return value
    return None


def _stats(values, *, spread=False):
    data = [v for v in values if v is not None]
    center = median(data) if data else None
    result = {"n": len(data), "median": center}
    if spread:
        result.update(min=min(data, default=None), max=max(data, default=None),
                      mad=median(abs(v - center) for v in data) if data else None)
    return result


def _comparison(pairs):
    times = [(p["stable"]["wall_seconds"], p["candidate"]["wall_seconds"]) for p in pairs]
    return {"n": len(times), "candidate_faster": sum(b < a for a, b in times),
            "stable_faster": sum(b > a for a, b in times), "ties": sum(a == b for a, b in times),
            "delta_seconds": _stats((b - a for a, b in times), spread=True),
            "delta_percent": _stats((100 * (b / a - 1) for a, b in times), spread=True)}


def _arm(rows):
    # Configured / assigned limits are distinct from measured consumption.
    result = {"wall_seconds": _stats((r["wall_seconds"] for r in rows), spread=True)}
    for key in ("caller_active_seconds", "outside_callers_seconds", "host_reference_check_seconds"):
        result[key] = _stats(_number(r.get(key)) for r in rows)
    for group, fields in (("vm", ("cpus", "memory_mib")),
                          ("budget", ("cpu_limit", "worker_ceiling", "memory_capacity_mib", "memory_budget_mib")),
                          ("admission", ("assigned_cpus", "assigned_memory_mib"))):
        result[group] = {k: _stats(_number((r.get(group) or {}).get(k)) for r in rows) for k in fields}
    result.update(_consumption(rows))
    return result


def _consumption(rows):
    result = {}
    usage = [r.get("usage") or {} for r in rows]
    result["usage"] = {k: _stats(_number(u.get(k)) for u in usage) for k in _USAGE}
    result["telemetry_status"] = {status: sum(u.get("telemetry_status") == status for u in usage)
                                  for status in ("complete", "partial", "unavailable")}
    return result


def _steps(row):
    positions = {}
    for step in row.get("steps") or ():
        kind, ordinal = step.get("kind"), step.get("ordinal")
        if kind not in _KINDS or type(ordinal) is not int or ordinal < 1:
            continue
        if (kind, ordinal) in positions:
            raise ValueError("Posizione di un passaggio duplicata.")
        positions[kind, ordinal] = step
    return positions


def _coverage(step):
    if step.get("kind") != "snp-call":
        return None
    if step.get("overlap_covered_by_dnp") is False:
        return False
    count = step.get("overlap_check_processes")
    elapsed = step.get("overlap_check_seconds")
    if (step.get("overlap_covered_by_dnp") is True and type(count) is int and count == 0
            and (elapsed is None or _number(elapsed) == 0)):
        return True
    return None


def _time(step, key):
    if key == "overlap_check_seconds" and step.get("overlap_check_processes") == 0:
        # Older releases can also report zero processes, without proving DNP coverage.
        integrated = step.get("overlap_checked_at_index") is True and step.get("index_screen") == "clear"
        return 0 if _coverage(step) or integrated else None
    return _number(step.get(key))


def _action_count(step, key):
    actions = step.get("alignment_index_actions") or {}
    # The engine only lists observed actions. An empty map means no evidence.
    if any(k in actions for k in ("generated", "reused", "restored")):
        return _number(actions.get(key, 0))
    return None


def _step_arm(steps):
    coverage = [_coverage(s) for s in steps]
    return {
        "n": len(steps),
        "timings": {k: _stats(_time(s, k) for s in steps) for k in _TIMES},
        "counters": {k: _stats(_number(s.get(k)) for s in steps) for k in _COUNTERS},
        "alignment_index_actions": {k: _stats(_action_count(s, k) for s in steps)
                                    for k in ("generated", "reused", "restored")},
        "serial_retry": {"n": sum(type(s.get("serial_retry")) is bool for s in steps),
                         "yes": sum(s.get("serial_retry") is True for s in steps)},
        "overlap_covered_by_dnp": {"n": len(coverage) - coverage.count(None), "yes": coverage.count(True)},
    }


def _step_summaries(pairs):
    by_pair = [(_steps(p["stable"]), _steps(p["candidate"])) for p in pairs]
    positions = sorted({key for pair in by_pair for steps in pair for key in steps})
    for position in positions:
        stable = _step_arm([a[position] for a, _ in by_pair if position in a])
        candidate = _step_arm([b[position] for _, b in by_pair if position in b])
        paired = {}
        for key in _TIMES:
            values = [(_time(a.get(position, {}), key), _time(b.get(position, {}), key)) for a, b in by_pair]
            paired[key] = _stats(b - a for a, b in values if a is not None and b is not None)
        yield {"kind": position[0], "ordinal": position[1], "stable": stable,
               "candidate": candidate, "paired_delta_seconds": paired}


def analyze(trials):
    """Return a JSON-ready description of validated timed pairs, without an acceptance verdict.

    The n accompanying each median counts actual observations. For phase differences
    only pairs with both observations count. The two arm medians use all available values.
    """
    grouped = {}
    for row in trials:
        if row.get("stage") != "paired":
            continue
        if row.get("performance_diagnostics", False) is not False:
            raise ValueError("Diagnostica estesa presente in una coppia.")
        number, arm = row.get("pair"), row.get("arm")
        if type(number) is not int or number < 1 or arm not in _ARMS or not _number(row.get("wall_seconds")):
            raise ValueError("Numero, versione o durata della coppia non validi.")
        pair = grouped.setdefault(number, {})
        if arm in pair:
            raise ValueError("Versione duplicata nella stessa coppia.")
        pair[arm] = row
    pairs = list(grouped.values())
    if any(len(pair) != 2 for pair in pairs):
        raise ValueError("Coppia incompleta.")
    return {
        "stable": _arm([p["stable"] for p in pairs]),
        "candidate": _arm([p["candidate"] for p in pairs]),
        "paired": _comparison(pairs),
        "diagnostics": {arm: _consumption([r for r in trials if r.get("stage") in ("first-access", "warmup")
                                           and r.get("performance_diagnostics") is True and r.get("arm") == arm])
                        for arm in _ARMS},
        "by_order": {arm + "_first": _comparison([p for p in pairs if next(iter(p)) == arm]) for arm in _ARMS},
        "steps": list(_step_summaries(pairs)),
    }
