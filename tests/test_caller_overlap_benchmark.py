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
