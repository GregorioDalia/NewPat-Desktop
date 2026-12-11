"""Admission for two independent callers inside a single fixed-resource experiment."""

import json
import math
import os
import sys
from pathlib import Path

from newpat_scientific.errors import ValidationError
from newpat_scientific.panels import read_dnp_list, reference_lengths
from newpat_scientific.settings import normalize_settings


# Ask the same R capacity and workload planners used by the scientific steps.
# Neither an admission estimate nor the resulting grant enforces a peak RSS.
_R_ADMISSION = """
a <- commandArgs(TRUE)
source(a[[1]])
source(a[[2]])
request <- jsonlite::fromJSON(a[[3]])
b <- newpat_parallel_budget(2L)
d <- newpat_dnp_acquisition_budget(request$chromosomes, request$samples,
                                   request$settings, request$reference)
block <- newpat_dnp_estimate_mib(newpat_dnp_requested_bytes())
b$dnp_estimate_mib <- if (!is.null(d$memory_per_worker_mib) &&
    d$workload_model %in% c('single-bam-bounded-depth-reference-and-rss',
                            'per-sample-bounded-depth-reference-and-rss'))
    max(d$memory_per_worker_mib, block) else NULL
cat(jsonlite::toJSON(b, auto_unbox=TRUE, null='null', digits=NA))
"""


def _positive(value):
    # Comparing an int directly with a float rejects oversized JSON integers
    # without converting them to a double (which can raise OverflowError).
    return type(value) in (int, float) and 0 < value <= sys.float_info.max


def _fixed_grant():
    try:
        grant = json.loads(os.environ.get("NEWPAT_FIXED_RESOURCE_BUDGET", "null"))
    except ValueError:
        return None
    if (not isinstance(grant, dict) or type(grant.get("schema_version")) is not int or grant["schema_version"] != 1
            or grant.get("interface") != "newpat-fixed-resources-v1" or grant.get("basis") != "assigned-capacity-at-run-start"
            or type(grant.get("worker_ceiling")) is not int or grant["worker_ceiling"] < 2
            or not _positive(grant.get("cpu_limit")) or grant["cpu_limit"] < 2
            or grant["worker_ceiling"] > math.floor(grant["cpu_limit"])
            or not _positive(grant.get("memory_capacity_mib"))
            or type(grant.get("memory_reserve_fraction")) not in (int, float)
            or not 0 <= grant["memory_reserve_fraction"] < 1
            or type(grant.get("memory_budget_mib")) is not int or grant["memory_budget_mib"] <= 0
            or grant["memory_budget_mib"] != math.floor(grant["memory_capacity_mib"] * (1 - grant["memory_reserve_fraction"]))):
        return None
    return grant


def _runtime_budget(step, directory, cancellation):
    from newpat_scientific.executor import _run_process

    inputs = step["inputs"]
    reference = inputs["reference"]
    chromosomes = {row.chromosome for row in read_dnp_list(Path(inputs["panel"]),
                   contigs=reference_lengths(Path(reference + ".fai")))}
    request = directory / "dnp-probe.json"
    request.write_text(json.dumps({"reference": reference, "chromosomes": sorted(chromosomes),
        "samples": len(inputs["samples"]), "settings": normalize_settings("dnp-call", step["parameters"].get("scientific_settings"))}), encoding="utf-8")
    output = directory / "runtime-budget.json"
    args = ["Rscript", "-e", _R_ADMISSION, str(Path(__file__).with_name("parallel.R")),
            str(Path(__file__).with_name("dnp_blocks.R")), str(request)]
    code = _run_process(args, directory, output, cancellation)
    if cancellation.signum is not None:
        raise KeyboardInterrupt
    return None if code else json.loads(output.read_text(encoding="utf-8"))


def _split(grant, runtime, evidence):
    """Split measured capacity once and preserve the parent's reserve in both grants."""
    evidence["reason"] = "runtime-capacity-or-dnp-estimate-unavailable"
    if (not isinstance(runtime, dict) or type(runtime.get("workers")) is not int or runtime["workers"] < 2
            or type(runtime.get("worker_ceiling")) is not int or runtime["worker_ceiling"] < 2
            or not _positive(runtime["worker_ceiling"])
            or any(not _positive(runtime.get(key)) for key in ("cpu_limit", "memory_capacity_mib", "coordinator_rss_mib", "dnp_estimate_mib"))):
        return None
    slots = min(grant["worker_ceiling"], runtime["worker_ceiling"], math.floor(min(grant["cpu_limit"], runtime["cpu_limit"])))
    memory = math.floor(min(grant["memory_capacity_mib"], runtime["memory_capacity_mib"]))
    if slots < 2:
        evidence["reason"] = "runtime-worker-ceiling"
        return None
    slots_snp, memory_snp = slots // 2, memory // 2
    allocations = {}
    for workflow, workers, capacity in (("dnp-call", slots - slots_snp, memory - memory_snp), ("snp-call", slots_snp, memory_snp)):
        usable = math.floor(capacity * (1 - grant["memory_reserve_fraction"]))
        allocations[workflow] = {**grant, "cpu_limit": workers, "worker_ceiling": workers,
            "memory_capacity_mib": capacity, "memory_budget_mib": usable,
            "memory_allocation_per_worker_mib": usable / workers}
    rss = runtime["coordinator_rss_mib"]
    evidence["usable_memory_mib"] = {workflow: child["memory_budget_mib"] for workflow, child in allocations.items()}
    evidence["coordinator_rss_mib"] = rss
    evidence["dnp_task_estimate_mib"] = runtime["dnp_estimate_mib"]
    # Each active caller carries a coordinator and at least one scientific task.
    if (allocations["dnp-call"]["memory_budget_mib"] < rss + max(2 * rss, runtime["dnp_estimate_mib"])
            or allocations["snp-call"]["memory_budget_mib"] < 3 * rss):
        evidence["reason"] = "caller-minimum-exceeds-share"
        return None
    return allocations


def caller_allocations(dnp_step, snp_steps, samples, directory, cancellation):
    """Return child grants when current runtime and estimated working sets allow overlap."""
    from newpat_scientific.executor import _atomic_json
    from newpat_scientific.snp_parallel import _ProbeWindow, _sample_estimate

    if cancellation.signum is not None:
        raise KeyboardInterrupt
    grant = _fixed_grant()
    if not grant:
        return None
    evidence = {"interface": "caller-overlap-admission-v1", "snp_task_estimates_mib": {},
                "alignment_indexes": {}, "snp_probes": {}}
    try:
        directory.mkdir(parents=True, exist_ok=True)
        runtime = _runtime_budget(dnp_step, directory, cancellation)
        allocations = _split(grant, runtime, evidence)
        if allocations is None:
            return None
        probe = _ProbeWindow(cancellation)
        # The SNP lane runs one sample at a time. Every sample must fit alongside DNP.
        available = allocations["snp-call"]["memory_budget_mib"] - runtime["coordinator_rss_mib"]
        for step in snp_steps:
            alignment = Path(samples[step["inputs"]["sample"]])
            size, measured = _sample_estimate(step, alignment, directory, probe, admission_indexes=evidence["alignment_indexes"])
            if cancellation.signum is not None:
                raise KeyboardInterrupt
            evidence["snp_task_estimates_mib"][step["id"]] = math.ceil(size / 1024**2) if size is not None else None
            evidence["snp_probes"][step["id"]] = {key: measured[key] for key in ("basis", "probe_status", "index_access")
                                                 if key in measured}
            if size is None:
                evidence["reason"] = "snp-estimate-unavailable"
                return None
            if size > available * 1024**2:
                evidence["reason"] = "snp-estimate-exceeds-share"
                return None
        evidence["reason"] = "admitted"
        return allocations
    except (OSError, ValueError, OverflowError, ValidationError):
        evidence["reason"] = "admission-input-unavailable"
        # Admission is optional. The ordinary step retains authoritative error reporting.
        if cancellation.signum is not None:
            raise KeyboardInterrupt
        return None
    finally:
        if cancellation.signum is None:
            try:
                _atomic_json(directory / "decision.json", evidence)
            except OSError:
                pass
