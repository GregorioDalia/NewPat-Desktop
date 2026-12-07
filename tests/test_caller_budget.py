import json
from unittest.mock import patch

import pytest

from newpat.resources import fixed_execution_budget
from newpat_scientific import caller_budget
from newpat_scientific.executor import _Cancellation


def grant(cpus=4, mib=6144):
    return fixed_execution_budget({"runtime": {"effective": {"cpus": cpus, "memory_mib": mib}}})


def runtime(**limits):
    return {"workers": 2, "worker_ceiling": 4, "cpu_limit": 4, "memory_capacity_mib": 6144,
            "coordinator_rss_mib": 64, "dnp_estimate_mib": 2048, **limits}


def decide(tmp_path, fixed, actual, sizes, cancellation=None):
    steps = [{"id": f"snp-{i}", "inputs": {"sample": "a"}} for i in range(len(sizes))]
    with patch.dict("os.environ", {"NEWPAT_FIXED_RESOURCE_BUDGET": json.dumps(fixed)}), \
            patch.object(caller_budget, "_runtime_budget", return_value=actual) as probe, \
            patch("newpat_scientific.snp_parallel._sample_estimate", side_effect=[
                (size * 1024**2 if size is not None else None, {}) for size in sizes]):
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
    assert [dnp['memory_capacity_mib'], snp['memory_capacity_mib']] == [3752, 3751]
    assert [dnp['memory_budget_mib'], snp['memory_budget_mib']] == [3001, 3000]
    for child in children.values():
        assert child['memory_reserve_fraction'] == 0.2
        assert child['memory_allocation_per_worker_mib'] == child['memory_budget_mib'] / child['worker_ceiling']
    assert evidence['reason'] == 'admitted'
    assert evidence['snp_task_estimates_mib'] == {'snp-0': 1210, 'snp-1': 1000}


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
    (runtime(dnp_estimate_mib=2600), [], 'caller-minimum-exceeds-share'),
    (runtime(), [2200, 2400], 'snp-estimate-exceeds-share'),
    (runtime(), [None], 'snp-estimate-unavailable'),
])
def test_absent_or_oversize_workloads_retain_the_ordinary_plan(tmp_path, actual, sizes, reason):
    children, evidence, _ = decide(tmp_path, grant(), actual, sizes)
    assert children is None
    assert evidence['reason'] == reason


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
