import json
from unittest.mock import patch

import pytest

from newpat.resources import fixed_execution_budget
from newpat_scientific import caller_budget
from newpat_scientific.executor import _Cancellation, _record_caller_peak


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
