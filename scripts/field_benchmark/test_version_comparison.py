"""Use real subprocess boundaries and installed-result validators with two disposable local clients."""
import argparse
import json
from pathlib import Path
import sys

import pytest

import field_benchmark as bench
import version_comparison as versions
from test_field_benchmark import check_plan, verify_run, write


def install(path, version, commit, image):
    path.mkdir()
    (path / "pyproject.toml").write_text(f'version = "{version}"', encoding="utf-8")
    write(bench.manifest_path(path), {"version": version, "source_commit": commit, "runtime_image": image})
    write(path / "release.json", {"source_git": {"commit": commit}})
    cli = [sys.executable, str(Path(__file__).with_name("test_caller_comparison.py")),
           "--versions", "--fake-app", str(path), "--fake-backend", "wsl"]
    return bench.Installation(path, cli, "wsl", commit, image, [], version)


def test_reference_must_be_the_published_build(tmp_path):
    app = tmp_path / "està 0.9.100"
    install(app, "0.9.100", versions.STABLE, "sha256:" + "d" * 64)
    pointer = tmp_path / "current.json"
    pointer.write_text(json.dumps({"app_dir": str(app)}, ensure_ascii=False), encoding="utf-8-sig")
    exe = app / "NewPat.exe"
    exe.touch()
    assert versions.baseline_app(exe) == versions.baseline_app(pointer)
    with pytest.raises(ValueError, match="distinte"):
        versions.prepare(app, pointer, tmp_path)
    for version, commit in (("1.0.0", versions.STABLE), ("0.9.100", "c" * 40)):
        write(bench.manifest_path(app), {"version": version, "source_commit": commit})
        with pytest.raises(ValueError, match="ufficiale"):
            versions.baseline_app(pointer)


@pytest.mark.parametrize(("caller", "marker", "status"), [
    ("both", b"example", "PASS"), ("snp", b"example", "PASS"), ("dnp", b"example", "PASS"),
    ("both", b"other-settings", "FAIL"), ("both", b"wrong-output", "FAIL"), ("snp", b"unexplained", "FAIL"),
    ("dnp", b"restored-caller", "FAIL"), ("snp", b"missing-queue", "CONFRONTO_INCOMPLETO"),
])
def test_version_pairs(tmp_path, monkeypatch, caller, marker, status):
    candidate = install(tmp_path / "development", "1.0.0", "a" * 40, "sha256:" + "b" * 64)
    stable = install(tmp_path / "stable", "0.9.100", versions.STABLE, "sha256:" + "f" * 64)
    pointer = tmp_path / "current.json"
    write(pointer, {"app_dir": str(stable.app)})
    monkeypatch.setattr(bench, "installation", lambda *_: (candidate, verify_run, check_plan))
    monkeypatch.setattr(bench, "windows_installation", lambda *_: stable)
    for key in ("NEWPAT_CALLER_BENCHMARK", "NEWPAT_EXPERIMENTAL_CALLER_OVERLAP"):
        monkeypatch.setenv(key, "1")
    for f in ("a privata.bam", "seconda.bam", "ref.fa", "ref.fa.fai", "snp.tsv", "dnp.tsv"):
        (tmp_path / f).write_bytes(marker)
    options = argparse.Namespace(bam=[tmp_path / "a privata.bam", tmp_path / "seconda.bam"], reference=tmp_path / "ref.fa",
        dnp_panel=tmp_path / "dnp.tsv" if caller != "snp" else None,
        snp_panel=tmp_path / "snp.tsv" if caller != "dnp" else None,
        baseline=pointer, rounds=2, cpus=4, memory_mb=6144)
    code = versions.run(options, candidate.app, tmp_path / "reports")
    session, = (tmp_path / "reports").iterdir()
    data = bench.read(session / "report.json")
    assert data["status"] == status, (session / "errore-locale.log").read_text(encoding="utf-8") if code else data
    assert (code == 0) == (status == "PASS")
    assert str(tmp_path) not in json.dumps(data) and "privata" not in json.dumps(data)
    if status != "PASS":
        if marker == b"other-settings":
            assert "parametri non coincidono" in (session / "errore-locale.log").read_text(encoding="utf-8")
        assert data.get("comparison") is None
        return
    assert data["inputs_unchanged"]
    assert data["builds"]["stable"]["commit"] == versions.STABLE
    assert len(data["signatures"]["tables"]) == {"both": 8, "dnp": 3, "snp": 5}[caller]
    assert [r["arm"] for r in data["trials"]] == ["stable", "candidate"] * 2 + ["candidate", "stable"]
    assert len(data["comparison"]["pairs"]) == 2
    for arm in ("candidate", "stable"):
        assert len(list((session / arm / "runs").iterdir())) == 3


@pytest.mark.parametrize("workflow", ["dnp-call", "snp-call"])
def test_regional_bam_comparison_rejects_projection_even_if_timings_improve(tmp_path, workflow):
    write(tmp_path / "workflow-state.json", {"steps": [{"id": "a", "workflow": workflow}]})
    dnp = workflow == "dnp-call"
    path = tmp_path / "steps/a/work" / ("dnp-pileup.json" if dnp else "snp-acquisition.json")
    index = {"alignment_index": {"action": "generated", "path": "/private/index.bai", "bytes": 80}}
    doc = {"strategy": "indexed-chromosomes", "external_indexes_used": False,
           "index_access": "private-alignment-index", "staged_bytes": 0,
           "processes": [{"stage": "mpileup-chromosome"}], **({"samples": [index]} if dnp else index)}
    write(path, doc)
    versions.private_indexes(tmp_path, 1)
    for regression in ({"index_access": "private-target-index"}, {"staged_bytes": 100},
                       {"processes": [{"stage": "scan-targets"}]}):
        write(path, {**doc, **regression})
        with pytest.raises(ValueError, match="BAM originale"):
            versions.private_indexes(tmp_path, 1)


@pytest.mark.parametrize("parts", [1, 3])
def test_snp_coverage_requires_a_complete_dnp_scan_in_the_same_experiment(tmp_path, parts):
    root = tmp_path / "steps"
    dnp = root / "dnp/work/dnp-pileup.json"
    snp = root / "snp/work/snp-acquisition.json"
    write(tmp_path / "workflow-state.json", {"steps": [{"id": name, "workflow": name + "-call"}
                                                        for name in ("dnp", "snp")]})
    proof = "a" * 64
    index = {"action": "generated", "path": "/private/first.bai", "bytes": 80}
    other = {**index, "path": "/private/second.bai"}
    common = dict(strategy="indexed-chromosomes", external_indexes_used=False,
                  index_access="private-alignment-index", staged_bytes=0)
    check = dict(stage="overlap-check", potential_overlap_records=0, returncode=0, outcome="succeeded",
                 overlap_index_path=index["path"], overlap_proof=proof)
    checks = ([check] if parts == 1 else
              [dict(check, overlap_parts=parts, task_index=i) for i in range(parts, 0, -1)])
    producer = dict(common, samples=[{"alignment_index": item} for item in (index, other)], processes=checks)
    consumer = dict(common, alignment_index=dict(index, action="reused"), overlap_proof=proof,
                    processes=[{"stage": "mpileup-chromosome"}])
    write(dnp, producer)
    write(snp, consumer)
    versions.private_indexes(tmp_path, 2)

    # A previous invocation must never satisfy a subsequent claim, even with identical paths.
    for bad in [checks[:-1], checks + [checks[0]]]:
        write(dnp, dict(producer, processes=bad))
        with pytest.raises(ValueError, match="Controllo SNP"):
            versions.private_indexes(tmp_path, 2)
    for mismatch in (dict(outcome="cancelled"), dict(returncode=1), dict(potential_overlap_records=1),
                     dict(potential_overlap_records=False), dict(overlap_parts=parts + 1), dict(task_index=0),
                     dict(task_index=parts + 1), dict(overlap_index_path=other["path"]), dict(overlap_proof="b" * 64)):
        write(dnp, dict(producer, processes=[*checks[:-1], dict(checks[-1], **mismatch)]))
        with pytest.raises(ValueError, match="Controllo SNP"):
            versions.private_indexes(tmp_path, 2)
    if parts > 1:
        write(dnp, dict(producer, processes=[*checks[:-1], checks[0]]))
        with pytest.raises(ValueError, match="Controllo SNP"):
            versions.private_indexes(tmp_path, 2)

    write(dnp, producer)
    for mismatch in (dict(overlap_proof="malformed"), dict(processes=[{"stage": "overlap-check"}]),
                     dict(alignment_index=dict(other, action="reused")), dict(alignment_index=index)):
        write(snp, dict(consumer, **mismatch))
        with pytest.raises(ValueError, match="Controllo SNP"):
            versions.private_indexes(tmp_path, 2)
    # Ordinary independent SNP checks (including older metadata) require no proof.
    del consumer["overlap_proof"]
    write(snp, dict(consumer, processes=[{"stage": "overlap-check"}]))
    versions.private_indexes(tmp_path, 2)


def test_paired_differences_and_budget_eligibility():
    rows = [{"stage": "paired", "arm": arm, "pair": index, "wall_seconds": value,
             "budget": dict(zip(versions.BUDGET, [4, 4, 6144, 4915, .2], strict=True)),
             "vm": {"cpus": 6, "memory_mib": 7200}, "isolated": True}
            for index, (a, b) in enumerate([(10, 9), (20, 17)], 1)
            for arm, value in [("stable", a), ("candidate", b)]]
    status, summary = versions.summarize(rows, 2, 4, 6144)
    assert status == "PASS" and summary["median_delta_seconds"] == -2
    assert summary["median_delta_percent"] == pytest.approx(-12.5)
    assert versions.summarize(rows, 2, 6, 6144) == ("BUDGET_DIFFERENTI", None)
    for field in ("budget", "vm"):
        before = rows[-1][field]
        rows[-1][field] = {}
        assert versions.summarize(rows, 2, None, None) == ("BUDGET_DIFFERENTI", None)
        rows[-1][field] = before
    rows[-1]["isolated"] = False
    assert versions.summarize(rows, 2, None, None) == ("CONFRONTO_INCOMPLETO", None)
