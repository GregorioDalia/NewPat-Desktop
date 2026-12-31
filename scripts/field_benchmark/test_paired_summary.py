"""Exercise the stand-alone summary with anonymized installed-client shaped rows."""

import copy
import json

import pytest

from paired_summary import analyze


def _trial(number, arm, duration, *steps, **extra):
    return dict(stage="paired", pair=number, arm=arm, wall_seconds=duration, steps=list(steps), **extra)


def _step(kind="snp-call", ordinal=1, **fields):
    return dict(kind=kind, ordinal=ordinal, **fields)


def test_comparison_uses_observed_order_includes_outliers_and_keeps_exact_ties():
    rows = [{"stage": "first-access"}, {"stage": "warmup"},
            _trial(1, "candidate", 80), _trial(1, "stable", 100),
            _trial(2, "stable", 10), _trial(2, "candidate", 10),
            _trial(3, "stable", 20), _trial(3, "candidate", 60),
            _trial(4, "candidate", 35), _trial(4, "stable", 30)]
    saved = copy.deepcopy(rows)
    result = analyze(iter(rows))
    assert rows == saved
    assert result == analyze(rows[2:])
    assert result["stable"]["wall_seconds"] == {"n": 4, "min": 10, "median": 25, "max": 100, "mad": 10}
    assert result["candidate"]["wall_seconds"]["median"] == 47.5
    paired = result["paired"]
    assert (paired["n"], paired["candidate_faster"], paired["stable_faster"], paired["ties"]) == (4, 1, 2, 1)
    assert paired["delta_seconds"] == {"n": 4, "min": -20, "median": 2.5, "max": 40, "mad": 12.5}
    assert paired["delta_percent"]["median"] == pytest.approx(100 / 12)
    assert result["by_order"]["candidate_first"]["delta_seconds"]["median"] == -7.5
    assert result["by_order"]["stable_first"]["delta_seconds"]["median"] == 20
    assert "status" not in result


def test_steps_match_by_kind_and_ordinal_with_partial_telemetry_and_concurrent_phases():
    # The two SNP steps can run simultaneously. Their durations cannot be added.
    rows = [
        _trial(1, "stable", 10, _step("dnp-call", r_seconds=1), _step(wall_seconds=8, r_seconds=2),
               _step(ordinal=2, wall_seconds=8)),
        _trial(1, "candidate", 11, _step(ordinal=2, wall_seconds=9), _step("dnp-call", r_seconds=2),
               _step(wall_seconds=7, r_seconds=3)),
        _trial(2, "candidate", 11, _step(r_seconds=7)),
        _trial(2, "stable", 10, _step("dnp-call", r_seconds=3), _step(ordinal=2, wall_seconds=6)),
    ]
    result = analyze(rows)
    dnp, one, two = result["steps"]
    assert [(s["kind"], s["ordinal"]) for s in result["steps"]] == [
        ("dnp-call", 1), ("snp-call", 1), ("snp-call", 2)]
    assert dnp["stable"]["timings"]["r_seconds"] == {"n": 2, "median": 2}
    assert one["candidate"]["timings"]["r_seconds"] == {"n": 2, "median": 5}
    assert one["paired_delta_seconds"]["r_seconds"] == {"n": 1, "median": 1}
    assert one["paired_delta_seconds"]["wall_seconds"] == {"n": 1, "median": -1}
    assert two["paired_delta_seconds"]["wall_seconds"] == {"n": 1, "median": 1}
    assert two["paired_delta_seconds"]["r_seconds"] == {"n": 0, "median": None}
    assert (two["stable"]["n"], two["candidate"]["n"]) == (2, 1)
    assert result["candidate"]["wall_seconds"]["median"] == 11


def test_only_verified_snp_coverage_can_supply_an_unmeasured_zero():
    measured = _step(overlap_check_seconds=4, overlap_check_processes=2, overlap_covered_by_dnp=False)
    covered = _step(overlap_check_seconds=None, overlap_check_processes=0, overlap_covered_by_dnp=True)
    legacy = _step(overlap_check_seconds=None, overlap_check_processes=0)
    rows = [_trial(1, "stable", 10, measured), _trial(1, "candidate", 5, covered),
            _trial(2, "candidate", 5, measured), _trial(2, "stable", 10, legacy)]
    step, = analyze(rows)["steps"]
    assert step["stable"]["timings"]["overlap_check_seconds"] == {"n": 1, "median": 4}
    assert step["candidate"]["timings"]["overlap_check_seconds"] == {"n": 2, "median": 2}
    assert step["candidate"]["overlap_covered_by_dnp"] == {"n": 2, "yes": 1}
    assert step["candidate"]["counters"]["overlap_check_processes"] == {"n": 2, "median": 1}
    assert step["paired_delta_seconds"]["overlap_check_seconds"] == {"n": 1, "median": -4}
    for bad in (dict(kind="dnp-call"), dict(overlap_covered_by_dnp=1), dict(overlap_covered_by_dnp=False),
                dict(overlap_check_seconds=4),
                dict(overlap_check_processes=1), dict(overlap_check_processes=False), dict(overlap_check_processes=None)):
        step = analyze([rows[0], _trial(1, "candidate", 5, {**covered, **bad})])["steps"][0]
        assert step["candidate"]["timings"]["overlap_check_seconds"] == {"n": 0, "median": None}
        assert step["candidate"]["overlap_covered_by_dnp"]["yes"] == 0


def test_resource_limits_are_not_consumption_and_only_allowlisted_measurements_are_exported():
    private = "PRIVATE-NAME"
    proof = "a" * 64
    one = _step(alignment_index_actions={"generated": 2, private: 7}, serial_retry=False, staged_bytes=0,
                overlap_proof=proof, overlap_index_path=private, strategy=private, observed_samtools=5)
    two = _step(alignment_index_actions={}, serial_retry=True, observed_samtools=False, wall_seconds=float("inf"))
    rows = [
        _trial(1, "candidate", 6, one, _step(private),
               usage={"mean_container_cpu_cores": 2, "telemetry_status": "partial", private: 10},
               vm={"cpus": 32, "memory_mib": 15000}, budget={"memory_budget_mib": 12000},
               admission={"assigned_cpus": 31}, samples=[private]),
        _trial(1, "stable", 8, snp_estimates=[{"step": private}]),
        _trial(2, "stable", 9, vm={"cpus": 32}),
        _trial(2, "candidate", 7, two, vm={"cpus": True, "memory_mib": -1},
               usage=dict(mean_container_cpu_cores=4, memory_kernel_peak_mib=100,
                          telemetry_status="complete", memory_sampled_mib=float("nan"))),
    ]
    result = analyze(rows)
    encoded = json.dumps(result, allow_nan=False)
    assert private not in encoded and proof not in encoded
    assert result["stable"]["usage"]["mean_container_cpu_cores"] == {"n": 0, "median": None}
    arm = result["candidate"]
    assert arm["usage"]["mean_container_cpu_cores"] == {"n": 2, "median": 3}
    assert arm["usage"]["memory_kernel_peak_mib"] == {"n": 1, "median": 100}
    assert arm["usage"]["memory_sampled_mib"] == {"n": 0, "median": None}
    assert arm["telemetry_status"] == {"complete": 1, "partial": 1, "unavailable": 0}
    assert arm["vm"]["memory_mib"] == {"n": 1, "median": 15000}
    assert arm["budget"]["memory_budget_mib"]["median"] == 12000
    assert arm["admission"]["assigned_cpus"]["median"] == 31
    step, = result["steps"]
    assert step["candidate"]["alignment_index_actions"]["generated"] == {"n": 1, "median": 2}
    assert step["candidate"]["alignment_index_actions"]["reused"] == {"n": 1, "median": 0}
    assert step["candidate"]["serial_retry"] == {"n": 2, "yes": 1}
    assert step["candidate"]["counters"]["observed_samtools"] == {"n": 1, "median": 5}


def test_incomplete_pairs_and_ambiguous_measurements_are_never_silently_discarded():
    a, b = _trial(1, "stable", 5), _trial(1, "candidate", 7)
    for bad in ([a], [a, b, b], [a, dict(b, pair=True)], [a, dict(b, arm="other")],
                [a, dict(b, steps=[_step(), _step()])], [a, dict(b, wall_seconds=float("nan"))],
                [dict(a, wall_seconds=0), b], [dict(a, wall_seconds=True), b]):
        with pytest.raises(ValueError):
            analyze(bad)
    assert analyze([a, b])["by_order"]["candidate_first"]["delta_seconds"] == {
        "n": 0, "median": None, "min": None, "max": None, "mad": None}


def test_diagnostics_cannot_enter_the_timed_comparison():
    from version_comparison import summarize

    rows = [_trial(1, "stable", 100, status="PASS"), _trial(1, "candidate", 90, status="PASS")]
    initial = dict(stage="warmup", arm="candidate", performance_diagnostics=True, wall_seconds=3000,
                   usage=dict(memory_kernel_peak_mib=999, telemetry_status="partial"))
    result = analyze([initial, *rows])
    assert result["diagnostics"]["candidate"]["usage"]["memory_kernel_peak_mib"]["median"] == 999
    assert result["candidate"]["usage"]["memory_kernel_peak_mib"]["n"] == 0
    assert result["candidate"]["wall_seconds"]["median"] == 90
    rows[1]["performance_diagnostics"] = True
    with pytest.raises(ValueError, match="Diagnostica"):
        analyze(rows)
    with pytest.raises(ValueError, match="Diagnostica"):
        summarize(rows, 1, None, None)
