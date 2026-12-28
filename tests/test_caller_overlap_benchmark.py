from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
from unittest.mock import Mock

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "benchmark_caller_overlap.py"
spec = importlib.util.spec_from_file_location("benchmark_caller_overlap", SCRIPT)
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


def _steps(dnp, a, b):
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return {key: tuple(base + timedelta(seconds=t) for t in times)
            for key, times in (("dnp", dnp), ("snp_a", a), ("snp_b", b))}


@pytest.mark.parametrize(("a", "b", "snp", "both", "overlap", "gap"), [
    ((12, 20), (12, 15), 8, 18, 0, 2),       # nested sample
    ((16, 20), (10, 14), 8, 18, 0, 0),       # gap inside SNP
    ((1, 6), (4, 12), 11, 12, 9, None),      # three concurrent steps
    ((8, 14), (3, 5), 8, 14, 4, None),       # disjoint intersections with DNP
    ((11, 12), (11, 12), 1, 11, 0, 1),       # identical samples
])
def test_step_timing_counts_each_interval_once(a, b, snp, both, overlap, gap):
    events = _steps((0, 10), a, b)
    timing = benchmark._step_timing(events, single_plan=True)
    assert timing["snp_union_seconds"] == snp
    assert timing["step_union_seconds"] == both
    assert timing["overlap_seconds"] == overlap
    assert timing["dnp_to_snp_gap_seconds"] == gap
    assert timing["step_seconds"] == {"dnp": 10, "snp_a": a[1] - a[0], "snp_b": b[1] - b[0]}
    assert benchmark._step_timing(events, single_plan=False)["dnp_to_snp_gap_seconds"] is None


def test_step_timing_preserves_microseconds_across_offsets_and_rejects_bad_clocks():
    events = _steps((0, 10), (10.000001, 12), (14, 18))
    events["snp_a"] = tuple(t.astimezone(timezone(timedelta(hours=2))) for t in events["snp_a"])
    timing = benchmark._step_timing(events, single_plan=True)
    assert timing["dnp_to_snp_gap_seconds"] == 0.000001
    assert timing["step_union_seconds"] == 15.999999
    start, end = events["dnp"]
    for bad in [(end, start), (start.replace(tzinfo=None), end)]:
        with pytest.raises(ValueError, match="interval"):
            benchmark._step_timing({**events, "dnp": bad}, single_plan=True)


def test_index_coverage_requires_one_successful_interval_for_each_build():
    def build(sample, start, end):
        return dict(stage="alignment-index", sample_id=sample, returncode=0,
                    started_at_unix=start, finished_at_unix=end)

    def coverage(*procs):
        samples = [dict(sample_id=i, alignment_index={"action": "generated"}) for i in ("a", "b")]
        return benchmark._index_build_seconds({"samples": samples, "processes": procs})

    a, b = build("a", 1, 4), build("b", 3, 5)
    assert coverage(b, {"stage": "header"}, a) == 4
    assert coverage(a, build("b", 6, 8)) == 5
    assert coverage(a) is None
    assert coverage(a, a) is None
    assert coverage(a, b, b) is None
    assert coverage(a, None) is None
    for bad in [{"returncode": 1}, {"started_at_unix": None}, {"finished_at_unix": float("nan")},
                {"finished_at_unix": 2}, {"sample_id": "c"}, {"sample_id": []}]:
        assert coverage(a, {**b, **bad}) is None
    for item in [{}, {"alignment_index": {"action": "reused"}}]:
        assert benchmark._index_build_seconds({"samples": [item]}) is None


@pytest.mark.parametrize(("dnp", "snp"), [(128, 128), (32, 128), (128, 32), (1, 7)])
def test_independent_timing_panels_retain_expected_sites_and_alleles(tmp_path, dnp, snp):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    panels = {}
    for kind, count in (("dnp", dnp), ("snp", snp)):
        panel = inputs / f"{kind}.tsv"
        panel.write_bytes(benchmark.panel_bytes(kind, count))
        if count == 128:
            assert panel.read_bytes() == (benchmark.TIMING / panel.name).read_bytes()
        panels[kind] = benchmark.expected_sites(tmp_path, kind)
        assert len(panels[kind]) == count
        if count >= 4:
            assert len({key[0] for key in panels[kind]}) == 4
    for key in panels["snp"].keys() & panels["dnp"].keys():
        _, ref, alt = panels["dnp"][key]
        assert panels["snp"][key] == (None, ref[0], alt[0])


@pytest.mark.parametrize("bad_count", [0, -1, 129])
def test_invalid_panel_size_stops_before_creating_a_fixture(tmp_path, bad_count):
    with pytest.raises(ValueError, match="SNP panel size"):
        benchmark.prepare(tmp_path / "fixture", [0, 0], [128, bad_count])
    assert not (tmp_path / "fixture").exists()


def test_oracle_rejects_rehashed_table_with_wrong_allele_counts(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "dnp.tsv").write_text("chr1\t10\t12\tAC\tGT\n", encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    table = run / "calls.tsv"
    # Keep the correct total depth and genotype but misattribute one observation.
    table.write_text("chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\tGT\n"
                     "chr1\t10\t12\tAC\tGT\t601\t399\t0\t0/1\n", encoding="utf-8")
    artifact = {"path": table.name, "sample": "a",
                "sha256": hashlib.sha256(table.read_bytes()).hexdigest()}
    state = {"status": "succeeded", "steps": [{
        "id": "dnp", "workflow": "dnp-call", "status": "succeeded",
        "started_utc": "2026-01-01T10:00:00+00:00", "finished_utc": "2026-01-01T10:01:00+00:00",
        "artifacts": {"dnp-tables": [artifact], "dnp-summary": {"genotypes": artifact}},
    }]}
    (run / "workflow-state.json").write_text(json.dumps(state), encoding="utf-8")

    with pytest.raises(ValueError, match="Unexpected a result in dnp"):
        benchmark.verify_outcomes([run], tmp_path)


@pytest.mark.parametrize(("cpus", "expected"), [
    ([7], [("dnp", [7], 0.5), ("snp", [7], 0.5)]),
    ([2, 7], [("dnp", [2], 1), ("snp", [7], 1)]),
    ([2, 3, 5, 7], [("dnp", [2, 3], 2), ("snp", [5, 7], 2)]),
])
def test_split_callers_share_the_assigned_cpu_and_memory_budget(tmp_path, monkeypatch, cpus, expected):
    launch = Mock(return_value=Mock(wait=Mock(return_value=0), poll=Mock(return_value=0)))
    monkeypatch.setattr(benchmark, "launch", launch)

    benchmark.schedule(tmp_path, tmp_path / "trial", "split-concurrent", cpus, 2049)

    allocations = [call.args[:4] for call in launch.call_args_list]
    assert [allocation[:3] for allocation in allocations] == expected
    assert [allocation[3] for allocation in allocations] == [1024, 1025]


@pytest.mark.parametrize(("strategy", "experimental"), [("combined", False), ("integrated", True)])
def test_integrated_comparison_launches_one_identical_plan_and_full_grant(tmp_path, monkeypatch, strategy, experimental):
    launch = Mock(return_value=Mock(wait=Mock(return_value=0), poll=Mock(return_value=0)))
    monkeypatch.setattr(benchmark, "launch", launch)
    target = tmp_path / "trial"

    _, runs = benchmark.schedule(tmp_path, target, strategy, [2, 4], 2048)

    assert runs == [target / "combined"]
    launch.assert_called_once_with("combined", [2, 4], 2, 2048, target, benchmark.ROOT, integrated=experimental)


def test_shared_index_oracle_accepts_both_creation_orders_and_rejects_duplicate_indexes(tmp_path):
    def item(action, path):
        return {"action": action, "path": path}

    a = tmp_path / "sample_0001.bam"
    b = tmp_path / "sample_0002.bam"
    records = {a: [("dnp", item("generated", "first.bai")), ("snp_a", item("reused", "first.bai"))],
               b: [("dnp", item("reused", "second.bai")), ("snp_b", item("generated", "second.bai"))]}
    benchmark.check_shared_indexes(records, tmp_path)
    records[a].insert(0, ("admission/snp_a", item("generated", "first.bai")))
    with pytest.raises(ValueError, match="expected one shared index"):
        benchmark.check_shared_indexes(records, tmp_path)
    records[a][1][1]["action"] = "reused"
    benchmark.check_shared_indexes(records, tmp_path)
    records[b][0][1]["path"] = "other.bai"
    with pytest.raises(ValueError, match="expected one shared index"):
        benchmark.check_shared_indexes(records, tmp_path)


@pytest.mark.parametrize("stage", ["dnp", "snp_a", "admission/snp_a"])
@pytest.mark.parametrize("extra", [{}, {"cache": "hit"}, {"cache": "miss"}])
def test_shared_index_oracle_rejects_restores_at_every_stage(tmp_path, stage, extra):
    a = tmp_path / "sample_0001.bam"
    b = tmp_path / "sample_0002.bam"
    steps = ["dnp", "snp_a"]
    if stage.startswith("admission/"):
        steps.insert(0, stage)
    records = {
        a: [(step, dict(action="reused", path="a.bai")) for step in steps],
        b: [("dnp", dict(action="generated", path="b.bai")), ("snp_b", dict(action="reused", path="b.bai"))],
    }
    records[a][steps.index(stage)][1].update(action="restored", **extra)
    with pytest.raises(ValueError, match="expected one shared index"):
        benchmark.check_shared_indexes(records, tmp_path)


def test_separate_plans_require_two_private_builds_per_input(tmp_path):
    records = {
        tmp_path / f"sample_{i:04d}.bam": [
            ("dnp", dict(action="generated", path=f"dnp/{sample}.bai")),
            (f"snp_{sample}", dict(action="generated", path=f"snp/{sample}.bai")),
        ] for i, sample in enumerate(benchmark.IDS, 1)
    }
    benchmark.check_shared_indexes(records, tmp_path, single_plan=False)
    snp = records[tmp_path / "sample_0001.bam"][1][1]
    for action in ("restored", "reused"):
        snp["action"] = action
        with pytest.raises(ValueError, match="independent DNP and SNP"):
            benchmark.check_shared_indexes(records, tmp_path, single_plan=False)
    snp["action"] = "reused"
    benchmark.check_shared_indexes(records, tmp_path, single_plan=False, probe_actions={"snp_a": "generated"})
    for wrong_probe in [{"snp_b": "generated"}, {"snp_a": "restored"}, {"snp_a": "reused"}]:
        with pytest.raises(ValueError, match="independent DNP and SNP"):
            benchmark.check_shared_indexes(records, tmp_path, single_plan=False, probe_actions=wrong_probe)
    snp["action"] = "generated"
    with pytest.raises(ValueError, match="independent DNP and SNP"):
        benchmark.check_shared_indexes(records, tmp_path, single_plan=False, probe_actions={"snp_a": "generated"})
    snp.update(action="generated", path="dnp/a.bai")
    with pytest.raises(ValueError, match="independent DNP and SNP"):
        benchmark.check_shared_indexes(records, tmp_path, single_plan=False)


def test_integrated_evidence_rejects_silent_serialization_and_oversubscription(tmp_path):
    run = tmp_path / "combined"
    run.mkdir()
    fixed = {"worker_ceiling": 2, "cpu_limit": 2, "memory_budget_mib": 1000, "memory_capacity_mib": 1200}
    (tmp_path / "combined-budget.json").write_text(json.dumps(fixed))
    child = dict(worker_ceiling=1, cpu_limit=1, memory_budget_mib=501, memory_capacity_mib=600)
    state = {"steps": [], "caller_overlap": {"allocations": {"dnp-call": child, "snp-call": child}}}
    (run / "workflow-state.json").write_text(json.dumps(state))
    with pytest.raises(ValueError, match="observed step overlap"):
        benchmark.integrated_evidence(run, 0, "integrated")
    with pytest.raises(ValueError, match="memory_budget_mib"):
        benchmark.integrated_evidence(run, 1, "integrated")


def test_only_the_pristine_stable_engine_predates_shared_indexes():
    stable = {"commit": benchmark.STABLE_09100, "tracked_runtime_diff_sha256": None, "untracked_runtime_sha256": {}}
    assert benchmark._uses_external_indexes(stable)
    assert not benchmark._uses_external_indexes({**stable, "commit": "f" * 40})
    assert not benchmark._uses_external_indexes({**stable, "tracked_runtime_diff_sha256": "1" * 64})
    assert not benchmark._uses_external_indexes({**stable, "untracked_runtime_sha256": {"engine/new.py": "a" * 64}})
    assert not benchmark._uses_external_indexes(None)
