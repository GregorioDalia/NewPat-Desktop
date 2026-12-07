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
