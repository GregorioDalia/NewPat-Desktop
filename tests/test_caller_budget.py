import json
import os
import threading
import time
from unittest.mock import patch

import pytest

from newpat.resources import fixed_execution_budget
from newpat_scientific import caller_budget
from newpat_scientific.executor import _Cancellation, _record_caller_peak
from newpat_scientific.scratch import shared_input_indexes


@pytest.mark.parametrize(("peak", "expected"), [(128 * 2**20, 128 * 2**20), (0, None), (None, None), (True, None)])
def test_optional_peak_records_only_valid_cgroup_bytes(tmp_path, peak, expected):
    with patch("newpat_scientific.performance.cgroup_sample", return_value={"memory_peak_bytes": peak, "other": 1}):
        _record_caller_peak(tmp_path)
    assert json.loads((tmp_path / "parallel/caller-metrics.json").read_bytes()) == {
        "scope": "engine-cgroup-at-plan-completion", "memory_peak_bytes": expected}


def grant(cpus=4, mib=6144):
    return fixed_execution_budget({"runtime": {"effective": {"cpus": cpus, "memory_mib": mib}}})


def runtime(**limits):
    return {"workers": 2, "worker_ceiling": 4, "cpu_limit": 4, "memory_capacity_mib": 6144,
            "coordinator_rss_mib": 64, "dnp_estimate_mib": 2048, "dnp_site_samples": 200, **limits}


def decide(tmp_path, fixed, actual, sizes, cancellation=None):
    steps = [{"id": f"snp-{i}", "inputs": {"sample": "a"}} for i in range(len(sizes))]
    with patch.dict("os.environ", {"NEWPAT_FIXED_RESOURCE_BUDGET": json.dumps(fixed)}), \
            patch.object(caller_budget, "_runtime_budget", return_value=actual) as probe, \
            patch("newpat_scientific.snp_parallel._sample_estimate", side_effect=[
                (size * 1024**2 if size is not None else None, {"panel_sites": 100}) for size in sizes]):
        decision = caller_budget.caller_allocations({}, steps, {"a": "alignment"}, tmp_path,
                                                   cancellation or _Cancellation())
    evidence = tmp_path / "decision.json"
    return decision, json.loads(evidence.read_bytes()) if evidence.is_file() else None, probe.call_count


def test_odd_runtime_limits_fractional_cpus_and_reserve(tmp_path):
    children, evidence, _ = decide(tmp_path, grant(7.5, 8000), runtime(cpu_limit=5, worker_ceiling=5,
                                   memory_capacity_mib=7503), [1210, 1000])
    dnp, snp = children['dnp-call'], children['snp-call']
    assert [dnp['worker_ceiling'], snp['worker_ceiling']] == [3, 2]
    assert [dnp['cpu_limit'], snp['cpu_limit']] == [3, 2]
    assert [dnp['memory_capacity_mib'], snp['memory_capacity_mib']] == [4502, 3001]
    assert [dnp['memory_budget_mib'], snp['memory_budget_mib']] == [3601, 2400]
    for child in children.values():
        assert child['memory_reserve_fraction'] == 0.2
        assert child['memory_allocation_per_worker_mib'] == child['memory_budget_mib'] / child['worker_ceiling']
    assert evidence['reason'] == 'admitted'
    assert evidence['snp_task_estimates_mib'] == {'snp-0': 1210, 'snp-1': 1000}
    assert evidence["admission_seconds"] >= 0


@pytest.mark.parametrize(("dnp_work", "dnp_workers"), [(25, 1), (100, 2), (400, 3), (10**6, 3)])
def test_unbalanced_panels_scale_worker_shares_without_sacrificing_memory(tmp_path, dnp_work, dnp_workers):
    children, evidence, _ = decide(tmp_path, grant(), runtime(dnp_site_samples=dnp_work), [2500])
    assert evidence["site_samples"] == {"dnp-call": dnp_work, "snp-call": 100}
    assert children["dnp-call"]["worker_ceiling"] == dnp_workers
    assert children["snp-call"]["worker_ceiling"] == 4 - dnp_workers
    assert children["dnp-call"]["memory_budget_mib"] >= 2048 + 64
    assert children["snp-call"]["memory_budget_mib"] >= 2500 + 64
    for key in ("worker_ceiling", "memory_capacity_mib", "memory_budget_mib"):
        assert sum(c[key] for c in children.values()) <= grant()[key]


@pytest.mark.parametrize(("work", "limited", "minimum"), [(25, "dnp-call", 2644), (400, "snp-call", 2003)])
def test_fractional_rss_needs_a_whole_usable_mib_before_splitting(tmp_path, work, limited, minimum):
    # 2643 MiB would give DNP only 2114 usable MiB for a 2114.1015625 MiB task.
    actual = runtime(coordinator_rss_mib=66.1015625, dnp_site_samples=work)
    for total in (6144, 4647, 4646):
        grants, evidence, _ = decide(tmp_path / str(total), grant(mib=total), actual, [1535])
        if total < 4647:
            assert grants is None and evidence["reason"] == "snp-estimate-exceeds-share"
            continue
        assert evidence["reason"] == "admitted"
        assert grants[limited]["memory_capacity_mib"] == minimum
        assert grants["dnp-call"]["memory_budget_mib"] >= 2115
        assert grants["snp-call"]["memory_budget_mib"] >= 1602
        assert sum(child["memory_budget_mib"] for child in grants.values()) <= grant(mib=total)["memory_budget_mib"]


def test_asymmetric_working_sets_can_fit_when_equal_halves_would_not(tmp_path):
    children, evidence, _ = decide(tmp_path, grant(), runtime(dnp_estimate_mib=2900), [1000, 1100])
    assert children["dnp-call"]["memory_budget_mib"] >= 2964
    assert children["snp-call"]["memory_budget_mib"] >= 1164
    assert evidence["reason"] == "admitted"


@pytest.mark.parametrize('bad', [None, [], {}, grant(1), {**grant(), "cpu_limit": 10**400},
                                 {**grant(), "memory_capacity_mib": 10**400}, {**grant(), 'memory_budget_mib': 10},
                                 {**grant(), 'worker_ceiling': True}, {**grant(), 'memory_capacity_mib': None},
                                 {**grant(), 'basis': 'assigned-capacity-at-step-boundary'}])
def test_invalid_or_single_worker_rejects_before_any_measurement(tmp_path, bad):
    assert decide(tmp_path, bad, None, []) == (None, None, 0)


@pytest.mark.parametrize(('actual', 'sizes', 'reason'), [
    (runtime(workers=1), [], 'runtime-capacity-or-dnp-estimate-unavailable'),
    (runtime(memory_capacity_mib=10**400), [], 'runtime-capacity-or-dnp-estimate-unavailable'),
    (runtime(cpu_limit=10**400), [], 'runtime-capacity-or-dnp-estimate-unavailable'),
    (runtime(dnp_estimate_mib=None), [], 'runtime-capacity-or-dnp-estimate-unavailable'),
    (runtime(cpu_limit=1.5), [], 'runtime-worker-ceiling'),
    (runtime(memory_capacity_mib=1), [], 'caller-minimum-exceeds-share'),
    (runtime(dnp_estimate_mib=4900), [], 'caller-minimum-exceeds-share'),
    (runtime(), [2200, 2900], 'snp-estimate-exceeds-share'),
    (runtime(), [], 'admission-input-unavailable'),
    (runtime(dnp_site_samples=None), [100], 'admission-input-unavailable'),
    (runtime(), [None], 'snp-estimate-unavailable'),
    (runtime(), [0], 'snp-estimate-unavailable'),
])
def test_absent_or_oversize_workloads_retain_the_ordinary_plan(tmp_path, actual, sizes, reason):
    children, evidence, _ = decide(tmp_path, grant(), actual, sizes)
    assert children is None
    assert evidence['reason'] == reason


def test_impossible_first_sample_skips_remaining_index_probes(tmp_path):
    children, evidence, _ = decide(tmp_path, grant(), runtime(), [3000, 100])
    assert children is None and evidence["reason"] == "snp-estimate-exceeds-share"
    assert evidence["snp_task_estimates_mib"] == {"snp-0": 3000}


@pytest.mark.parametrize(("fixed_mib", "runtime_mib"), [(3072, 6144), (6144, 3072), (3679, 6144)])
def test_minimum_snp_cost_prevents_probe_before_any_index(tmp_path, fixed_mib, runtime_mib):
    fixed = grant(mib=fixed_mib)
    step = {"id": "snp", "inputs": {"sample": "a"}}
    with patch.dict("os.environ", {"NEWPAT_FIXED_RESOURCE_BUDGET": json.dumps(fixed)}), \
            patch.object(caller_budget, "_runtime_budget", return_value=runtime(memory_capacity_mib=runtime_mib)), \
            patch("newpat_scientific.snp_parallel._sample_estimate") as measure:
        measure.return_value = (1000 * 1024**2, {"panel_sites": 100})
        assert caller_budget.caller_allocations({}, [step], {"a": "alignment"}, tmp_path, _Cancellation()) is None
    measure.assert_not_called()
    evidence = json.loads((tmp_path / "decision.json").read_bytes())
    assert evidence["reason"] == "caller-minimum-exceeds-share"
    assert evidence["minimum_capacity_mib"] == {"dnp-call": 2640, "snp-call": 1040}
    assert evidence["snp_task_estimates_mib"] == evidence["snp_probes"] == evidence["alignment_indexes"] == {}


def test_minimum_capacity_is_not_used_as_a_measured_snp_cost(tmp_path):
    # At exactly 2640 + 1040 MiB there is still room for the lower bound.
    # A larger measured task must fall back, while a fitting task may run.
    for size, accepted in ((768, True), (769, False)):
        children, evidence, _ = decide(tmp_path / str(size), grant(mib=3680), runtime(), [size])
        assert (children is not None) is accepted
        assert evidence["snp_task_estimates_mib"] == {"snp-0": size}
        assert evidence["reason"] == ("admitted" if accepted else "snp-estimate-exceeds-share")


def test_optional_probe_io_failure_retains_the_ordinary_plan(tmp_path):
    with patch.dict("os.environ", {"NEWPAT_FIXED_RESOURCE_BUDGET": json.dumps(grant())}), \
            patch.object(caller_budget, "_runtime_budget", side_effect=OSError('unreadable')):
        assert caller_budget.caller_allocations({}, [], {}, tmp_path, _Cancellation()) is None
    assert json.loads((tmp_path / 'decision.json').read_bytes())['reason'] == 'admission-input-unavailable'


def test_abort_during_optional_observation_propagates(tmp_path):
    cancel = _Cancellation()

    def stop(*args):
        cancel.receive(15, None)
        raise OSError('stopped during optional observation')

    with patch.dict("os.environ", {"NEWPAT_FIXED_RESOURCE_BUDGET": json.dumps(grant())}), \
            patch.object(caller_budget, "_runtime_budget", side_effect=stop), pytest.raises(KeyboardInterrupt):
        caller_budget.caller_allocations({}, [], {}, tmp_path, cancel)
    assert not (tmp_path / 'decision.json').exists()


def _pending_inputs(root, names):
    steps, samples = [], {}
    for name in names:
        source = root / (name + ".bam")
        with source.open("wb") as stream:
            stream.truncate(16 * 1024**2)
        samples[name] = str(source)
        steps.append({"id": name, "inputs": {"sample": name}, "parameters": {"mode": "bam"}})
    return steps, samples


@pytest.mark.skipif(os.name != "posix", reason="POSIX engine only")
@pytest.mark.parametrize("outcome", ["admit", "unmeasured", "oversize", "cancel"])
def test_admission_finishes_the_pair_and_keeps_private_indexes_before_deciding(tmp_path, outcome):
    steps, samples = _pending_inputs(tmp_path, "abc")
    cancel = _Cancellation()
    barrier = threading.Barrier(2, timeout=5)
    directory = tmp_path / "admission"
    observations = {}

    def estimate(step, source, work, probe, *, admission_indexes):
        name = step["id"]
        observations[name] = (threading.get_ident(), probe.deadline - time.monotonic())
        if name != "c":
            barrier.wait()
        if name == "a" and outcome == "cancel":
            cancel.receive(15, None)
        admission_indexes[name] = {"action": "generated", "source": str(source), "path": str(work / name)}
        probe.index_started = time.monotonic()
        probe.index_seconds = 0.000001
        mib = {"unmeasured": None, "oversize": 3000}.get(outcome, 900) if name == "a" else 800
        return (mib * 1024**2 if mib else None), {"panel_sites": 100, "basis": "fixture"}

    with shared_input_indexes(tmp_path), patch.dict(os.environ, {"NEWPAT_FIXED_RESOURCE_BUDGET": json.dumps(grant())}), \
            patch.object(caller_budget, "_runtime_budget", return_value=runtime()) as budget, \
            patch("newpat_scientific.snp_parallel._sample_estimate", side_effect=estimate):
        if outcome == "cancel":
            with pytest.raises(KeyboardInterrupt):
                caller_budget.caller_allocations({}, steps, samples, directory, cancel)
            assert set(observations) == {"a", "b"}
            assert not (directory / "decision.json").exists()
            return
        grants = caller_budget.caller_allocations({}, steps, samples, directory, cancel)

    budget.assert_called_once()
    decision = json.loads((directory / "decision.json").read_bytes())
    assert decision["estimate_worker_limit"] == 2
    assert observations["a"][0] != observations["b"][0]
    assert max(observations[name][1] for name in "ab") <= 2.5
    assert set(observations) == set("abc" if outcome == "admit" else "ab")
    assert set(decision["alignment_indexes"]) == set(decision["snp_probes"]) == set(observations)
    for name, record in decision["alignment_indexes"].items():
        assert record["source"] == samples[name]
        assert decision["snp_probes"][name]["index_seconds"] > 0
    assert (grants is not None) == (outcome == "admit")
    assert decision["reason"] == {"admit": "admitted", "unmeasured": "snp-estimate-unavailable",
                                  "oversize": "snp-estimate-exceeds-share"}[outcome]
    if grants:
        assert decision["site_samples"] == {"dnp-call": 200, "snp-call": 300}
        assert sum(g["memory_budget_mib"] for g in grants.values()) <= grant()["memory_budget_mib"]


@pytest.mark.parametrize("case", ["insufficient-preparation-memory", "small", "same-file", "unmanaged"])
def test_sequential_probes_keep_the_original_caller_decision(tmp_path, case):
    steps, samples = _pending_inputs(tmp_path, "ab")
    capacity = runtime()
    if case == "same-file":
        samples["b"] = samples["a"]
    if case == "small":
        (tmp_path / "a.bam").write_bytes(b"small")
    if case == "insufficient-preparation-memory":
        # Enough for one cheap DNP task and one SNP, but not two SNP probe floors.
        capacity = runtime(memory_capacity_mib=1700, dnp_estimate_mib=200)
    directory = tmp_path / "admission"
    with shared_input_indexes(tmp_path), patch.dict(os.environ, {"NEWPAT_FIXED_RESOURCE_BUDGET": json.dumps(grant())}), \
            patch.object(caller_budget, "_runtime_budget", return_value=capacity), \
            patch("newpat_scientific.snp_parallel._sample_estimate",
                  return_value=(768 * 1024**2, {"panel_sites": 100})) as estimate:
        if case == "unmanaged":
            os.environ.pop("NEWPAT_INPUT_INDEX_DIR")
        grants = caller_budget.caller_allocations({}, steps, samples, directory, _Cancellation())
    assert estimate.call_count == 2
    assert estimate.call_args_list[0].args[3] is estimate.call_args_list[1].args[3]
    assert grants and json.loads((directory / "decision.json").read_bytes())["estimate_worker_limit"] == 1


@pytest.mark.skipif(os.name != "posix", reason="POSIX engine only")
@pytest.mark.parametrize(("fixed", "expected"), [(8, [2, 2, 4]), (4, [0, 0, 2])])
def test_preparation_splits_the_smaller_of_fixed_and_runtime_grants(tmp_path, fixed, expected):
    steps, samples = _pending_inputs(tmp_path, "abc")
    actual = runtime(mode="auto", worker_ceiling=8, cpu_limit=8, index_thread_limit=8)
    directory = tmp_path / "admission"

    def estimate(step, source, work, probe, *, admission_indexes):
        admission_indexes[step["id"]] = {"action": "generated", "extra_threads": probe.extra_threads}
        probe.index_started = time.monotonic()
        probe.index_seconds = 0.000001
        return 800 * 1024**2, {"panel_sites": 100}

    with shared_input_indexes(tmp_path), patch.dict(os.environ, NEWPAT_FIXED_RESOURCE_BUDGET=json.dumps(grant(fixed))), \
            patch.object(caller_budget, "_runtime_budget", return_value=actual), \
            patch("newpat_scientific.snp_parallel._sample_estimate", side_effect=estimate):
        grants = caller_budget.caller_allocations({}, steps, samples, directory, _Cancellation())
    assert sum(item["worker_ceiling"] for item in grants.values()) <= fixed
    probes = json.loads((directory / "decision.json").read_text())["snp_probes"]
    assert [probes[key]["index_extra_threads"] for key in "abc"] == expected
