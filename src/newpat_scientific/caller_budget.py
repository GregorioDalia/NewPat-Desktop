"""Admission for two independent callers inside a single fixed-resource experiment."""

from contextlib import closing
import json
import math
import os
import sys
import time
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
b$index_thread_limit <- d$index_thread_limit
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
    loci = read_dnp_list(Path(inputs["panel"]), contigs=reference_lengths(Path(reference + ".fai")))
    chromosomes = {row.chromosome for row in loci}
    request = directory / "dnp-probe.json"
    request.write_text(json.dumps({"reference": reference, "chromosomes": sorted(chromosomes),
        "samples": len(inputs["samples"]), "settings": normalize_settings("dnp-call", step["parameters"].get("scientific_settings"))}), encoding="utf-8")
    output = directory / "runtime-budget.json"
    args = ["Rscript", "-e", _R_ADMISSION, str(Path(__file__).with_name("parallel.R")),
            str(Path(__file__).with_name("dnp_blocks.R")), str(request)]
    code = _run_process(args, directory, output, cancellation)
    if cancellation.signum is not None:
        raise KeyboardInterrupt
    if code:
        return None
    runtime = json.loads(output.read_text(encoding="utf-8"))
    if isinstance(runtime, dict):
        runtime["dnp_site_samples"] = len(loci) * len(inputs["samples"])
    return runtime


def _minimum_capacity(rss, task_mib, usable):
    # Each child receives floor(capacity * usable) whole MiB. Round the
    # requirement first so a fractional RSS cannot invalidate a fitting split.
    required = math.ceil(rss + max(2 * rss, task_mib))
    capacity = math.ceil(required / usable)
    return capacity if math.floor(capacity * usable) >= required else capacity + 1


def _capacity(grant, runtime, evidence):
    """Reject impossible pairs before probing coverage or building an index."""
    from newpat_scientific.snp_parallel import _SAMPLE_BASE_BYTES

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
    rss = runtime["coordinator_rss_mib"]
    evidence["coordinator_rss_mib"] = rss
    evidence["dnp_task_estimate_mib"] = runtime["dnp_estimate_mib"]
    usable = 1 - grant["memory_reserve_fraction"]
    dnp_min = _minimum_capacity(rss, runtime["dnp_estimate_mib"], usable)
    # Every SNP estimate includes the sample base even at zero depth. Use it
    # only to rule out overlap, never to grant it without measuring the sample.
    snp_min = _minimum_capacity(rss, math.ceil(_SAMPLE_BASE_BYTES / 1024**2), usable)
    if dnp_min + snp_min > memory:
        evidence["minimum_capacity_mib"] = {"dnp-call": dnp_min, "snp-call": snp_min}
        evidence["reason"] = "caller-minimum-exceeds-share"
        return None
    return slots, memory, dnp_min


def _split(grant, runtime, capacity, snp_work, evidence):
    """Size the two fixed grants from panel work and minimum working sets."""
    slots, memory, dnp_min = capacity
    dnp_work = runtime.get("dnp_site_samples")
    if type(dnp_work) is not int or dnp_work < 1 or snp_work < 1:
        evidence["reason"] = "admission-input-unavailable"
        return None
    # Use counts already read for admission. These are work proxies, not times.
    total = dnp_work + snp_work
    dnp_slots = min(slots - 1, max(1, (slots * dnp_work + total // 2) // total))
    usable = 1 - grant["memory_reserve_fraction"]
    rss = runtime["coordinator_rss_mib"]
    # SNP samples run successively. Bound the largest, not the sum of all samples.
    largest = max(evidence["snp_task_estimates_mib"].values())
    snp_min = _minimum_capacity(rss, largest, usable)
    evidence["site_samples"] = {"dnp-call": dnp_work, "snp-call": snp_work}
    evidence["minimum_capacity_mib"] = {"dnp-call": dnp_min, "snp-call": snp_min}
    if dnp_min + snp_min > memory:
        evidence["reason"] = "snp-estimate-exceeds-share"
        return None
    dnp_memory = max(dnp_min, min(memory - snp_min, (memory * dnp_slots + slots - 1) // slots))
    allocations = {}
    for workflow, workers, amount in (("dnp-call", dnp_slots, dnp_memory),
                                      ("snp-call", slots - dnp_slots, memory - dnp_memory)):
        budget = math.floor(amount * usable)
        allocations[workflow] = {**grant, "cpu_limit": workers, "worker_ceiling": workers,
            "memory_capacity_mib": amount, "memory_budget_mib": budget,
            "memory_allocation_per_worker_mib": budget / workers}
    evidence["usable_memory_mib"] = {name: child["memory_budget_mib"] for name, child in allocations.items()}
    if (allocations["dnp-call"]["memory_budget_mib"] < rss + max(2 * rss, runtime["dnp_estimate_mib"])
            or allocations["snp-call"]["memory_budget_mib"] < rss + max(2 * rss, largest)
            or sum(evidence["usable_memory_mib"].values()) > grant["memory_budget_mib"]):
        evidence["reason"] = "caller-minimum-exceeds-share"
        return None
    return allocations


def _probe_samples(steps, samples, directory, cancellation, capacity, grant, runtime, evidence):
    """Use the unpartitioned grant only for preparation, before either caller starts."""
    from newpat_scientific.snp_parallel import _estimate_batches, _pending_bam_batch, _SAMPLE_BASE_BYTES

    slots, memory, dnp_min = capacity
    usable = 1 - grant["memory_reserve_fraction"]
    rss = runtime["coordinator_rss_mib"]
    # _capacity already established two available workers. Check the memory
    # floor for two simultaneous preparations separately from the caller split.
    floor = max(math.ceil(_SAMPLE_BASE_BYTES / 1024**2), math.ceil(2 * rss))
    enough = math.floor(memory * usable) - rss >= 2 * floor
    width = 2 if enough and _pending_bam_batch(steps, samples) else 1
    evidence["estimate_worker_limit"] = width
    work = 0
    preparation = dict(runtime, worker_ceiling=slots)
    with closing(_estimate_batches(steps, samples, directory, cancellation,
                                    width=width, keep_indexes=True, budget=preparation)) as batches:
        for batch in batches:
            if cancellation.signum is not None:
                raise KeyboardInterrupt
            # A sibling may have published a reusable index even if the
            # first sample cannot be admitted. Retain both records on fallback.
            for identifier, item in batch.items():
                if "alignment_index" in item:
                    evidence["alignment_indexes"][identifier] = item["alignment_index"]
                evidence["snp_task_estimates_mib"][identifier] = item["memory_mib"]
                evidence["snp_probes"][identifier] = {key: item[key] for key in (
                    "basis", "probe_status", "index_access", "estimate_seconds",
                    "index_started_seconds", "index_seconds", "index_extra_threads") if key in item}
            for item in batch.values():
                estimate = item["memory_mib"]
                if not _positive(estimate):
                    evidence["reason"] = "snp-estimate-unavailable"
                    return None
                if estimate + rss > math.floor((memory - dnp_min) * usable):
                    evidence["reason"] = "snp-estimate-exceeds-share"
                    return None
                sites = item.get("panel_sites")
                if type(sites) is not int or sites <= 0:
                    evidence["reason"] = "admission-input-unavailable"
                    return None
                work += sites
    return work


def caller_allocations(dnp_step, snp_steps, samples, directory, cancellation):
    """Return child grants when current runtime and estimated working sets allow overlap."""
    from newpat_scientific.executor import _atomic_json

    if cancellation.signum is not None:
        raise KeyboardInterrupt
    grant = _fixed_grant()
    if not grant:
        return None
    started = time.monotonic()
    evidence = {"interface": "caller-overlap-admission-v1", "snp_task_estimates_mib": {},
                "alignment_indexes": {}, "snp_probes": {}}
    try:
        directory.mkdir(parents=True, exist_ok=True)
        runtime = _runtime_budget(dnp_step, directory, cancellation)
        capacity = _capacity(grant, runtime, evidence)
        if capacity is None:
            return None
        snp_work = _probe_samples(snp_steps, samples, directory, cancellation,
                                  capacity, grant, runtime, evidence)
        if snp_work is None:
            return None
        allocations = _split(grant, runtime, capacity, snp_work, evidence)
        if allocations is None:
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
                evidence["admission_seconds"] = time.monotonic() - started
                _atomic_json(directory / "decision.json", evidence)
            except OSError:
                pass
