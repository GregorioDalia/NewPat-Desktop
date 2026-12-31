"""Use real subprocess boundaries and installed-result validators with two disposable local clients."""
import argparse
import json
from pathlib import Path
import sys

import pytest

import field_benchmark as bench
import version_comparison as versions
from test_caller_comparison import installed_command
from test_field_benchmark import check_plan, verify_run, write


def install(path, version, commit, image):
    path.mkdir()
    (path / "pyproject.toml").write_text(f'version = "{version}"', encoding="utf-8")
    write(bench.manifest_path(path), {"version": version, "source_commit": commit, "runtime_image": image})
    write(path / "release.json", {"source_git": {"commit": commit}})
    cli = [sys.executable, str(Path(__file__).with_name("test_caller_comparison.py")),
           "--versions", "--fake-app", str(path), "--fake-backend", "wsl"]
    return bench.Installation(path, cli, "wsl", commit, image, [], version)


@pytest.mark.parametrize("run", [versions.run, versions.callers.run])
def test_same_panel_is_rejected_before_launch_or_session_creation(tmp_path, run):
    bam, reference, panel = (tmp_path / name for name in ("sample.bam", "ref.fa", "DNP list.tsv"))
    for path in (bam, reference, panel):
        path.write_bytes(b"fixture")
    options = argparse.Namespace(rounds=2, cpus=None, memory_mb=None, bam=[bam], reference=reference,
                                 dnp_panel=panel, snp_panel=panel)
    output = tmp_path / "out"
    with pytest.raises(ValueError, match="due file diversi.*DNP e SNP"):
        run(options, tmp_path, output)
    assert not output.exists()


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
    for regression in ({"index_access": "private-target-index"}, {"staged_bytes": 100}, {"staged_bytes": False},
                       {"processes": [{"stage": "scan-targets"}]}):
        write(path, {**doc, **regression})
        with pytest.raises(ValueError, match="BAM originale"):
            versions.private_indexes(tmp_path, 1)


def regional_doc(indexes):
    samples = [dict(sample_id=str(number), pileup=f"sample-{number:04d}.pileup", pileup_bytes=0,
                    alignment_index=item) for number, item in enumerate(indexes, 1)]
    tasks = [dict(stage="mpileup-chromosome", sample_id=s["sample_id"], contig=c,
                  outcome="succeeded", returncode=0) for c in ("chr2", "chr1") for s in samples]
    return dict(strategy="indexed-chromosomes", index_access="private-alignment-index", staged_bytes=0,
                external_indexes_used=False, parallel=dict(tasks=len(tasks)), samples=samples,
                processes=[dict(t, task_index=i) for i, t in enumerate(tasks, 1)])


def test_separate_regional_outputs_require_a_complete_successful_grid(tmp_path):
    write(tmp_path / "workflow-state.json", {"steps": [{"id": "dnp", "workflow": "dnp-call"}]})
    path = tmp_path / "steps/dnp/work/dnp-pileup.json"
    doc = regional_doc([dict(action="generated", path=f"{i}.bai", bytes=800) for i in range(2)])
    tasks = doc["processes"]
    failed = dict(tasks[0], retry_reason="limited-worker-failed", outcome="failed", returncode=1)
    retry = dict(tasks[0], attempt="serial-retry")
    write(path, dict(doc, processes=[failed, *tasks[1:], retry]))
    versions.private_indexes(tmp_path, 2)
    for records in [tasks[:-1], [*tasks, tasks[-1]], [failed, *tasks[1:]], [retry, *tasks[1:]],
                    [failed, *tasks[1:], dict(retry, sample_id="2")],
                    [dict(tasks[0], contig="chr1"), *tasks[1:]], [dict(tasks[0], returncode=False), *tasks[1:]]]:
        write(path, dict(doc, processes=records))
        with pytest.raises(ValueError, match="Pileup regionali"):
            versions.private_indexes(tmp_path, 2)
    doc["samples"][1]["pileup"] = doc["samples"][0]["pileup"]
    write(path, doc)
    with pytest.raises(ValueError, match="Pileup regionali"):
        versions.private_indexes(tmp_path, 2)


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
                 overlap_index_path=index["path"], overlap_proof=proof, overlap_parts=parts)
    checks = ([check] if parts == 1 else
              [dict(check, overlap_parts=parts, task_index=i) for i in range(parts, 0, -1)])
    producer = regional_doc([index, other])
    tasks = producer["processes"]
    producer["processes"] = [*tasks, *checks]
    consumer = dict(common, alignment_index=dict(index, action="reused"), overlap_proof=proof,
                    processes=[{"stage": "mpileup-chromosome"}])
    write(dnp, producer)
    write(snp, consumer)
    versions.private_indexes(tmp_path, 2)

    # A previous invocation must never satisfy a subsequent claim, even with identical paths.
    # One surviving part with its total removed must not look like a scalar check.
    incomplete = {key: value for key, value in checks[-1].items() if key != "overlap_parts"}
    for bad in [checks[:-1], checks + [checks[0]], [incomplete]]:
        write(dnp, dict(producer, processes=[*tasks, *bad]))
        with pytest.raises(ValueError, match="Controllo SNP"):
            versions.private_indexes(tmp_path, 2)
    for mismatch in (dict(outcome="cancelled"), dict(returncode=1), dict(potential_overlap_records=1),
                     dict(potential_overlap_records=False), dict(overlap_parts=parts + 1), dict(task_index=0),
                     dict(task_index=parts + 1), dict(overlap_index_path=other["path"]), dict(overlap_proof="b" * 64)):
        write(dnp, dict(producer, processes=[*tasks, *checks[:-1], dict(checks[-1], **mismatch)]))
        with pytest.raises(ValueError, match="Controllo SNP"):
            versions.private_indexes(tmp_path, 2)
    if parts > 1:
        write(dnp, dict(producer, processes=[*tasks, *checks[:-1], checks[0]]))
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
    rows = [{"stage": "paired", "arm": arm, "pair": index, "wall_seconds": value, "status": "PASS",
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


def test_balanced_pairs_keep_outliers_but_exclude_first_access_and_warmup():
    # Median of the per-pair differences is not the difference of the two medians.
    durations = {"stable": [2000, 338, 327, 336, 603], "candidate": [1, 514, 471, 425, 489]}
    rows = [{"stage": stage, "arm": arm, "pair": i, "wall_seconds": durations[arm][i],
             "budget": dict(zip(versions.BUDGET, [32, 32, 15858, 12686, .2], strict=True)),
             "vm": {"cpus": 32, "memory_mib": 15858}, "isolated": True, "status": "PASS"}
            for stage, i, arm in versions.callers.schedule(4, "stable", other="candidate")]
    status, summary = versions.summarize(rows, 4, None, None)
    assert status == "PASS"
    assert summary["candidate_faster"] == 1
    assert [pair["delta_seconds"] for pair in summary["pairs"]] == [176, 144, 89, -114]
    assert summary["median_delta_seconds"] == 116.5
    assert summary["median_delta_percent"] == pytest.approx(50 * (144 / 327 + 89 / 336))
    for bad in ({"wall_seconds": float("inf")}, {"wall_seconds": -1}, {"wall_seconds": True}, {"status": "FAIL"},
                {"pair": 3}, {"arm": "candidate"}):
        with pytest.raises(ValueError):
            versions.summarize([*rows[:-1], {**rows[-1], **bad}], 4, None, None)
    with pytest.raises(ValueError):
        versions.summarize([{**row, "pair": True} if row["pair"] == 1 else row for row in rows], 4, None, None)
    with pytest.raises(ValueError):
        versions.summarize([{k: v for k, v in row.items() if k != "status"} for row in rows], 4, None, None)
    for field in ("budget", "vm"):
        assert versions.summarize([{**row, field: {}} for row in rows], 4, None, None) == (
            "BUDGET_DIFFERENTI", None)


@pytest.fixture
def version_run(tmp_path, monkeypatch):
    """Keep the installed-output validators and on-disk files, without paying for a whole timing session."""
    tmp_path = tmp_path.resolve()
    app = install(tmp_path / "development", "1.0.0", "a" * 40, "sha256:" + "b" * 64)
    samples = {"Sample0001": tmp_path / "privato.bam", "Sample0002": tmp_path / "secondo.bam"}
    ref, dnp, snp = (tmp_path / name for name in ("ref.fa", "dnp.tsv", "snp.tsv"))
    for path in (*samples.values(), ref, dnp, snp):
        path.write_bytes(b"example")
    for key in ("NEWPAT_EXPERIMENTAL_CALLER_OVERLAP", "NEWPAT_CALLER_BENCHMARK"):
        monkeypatch.delenv(key, raising=False)
    command = bench.command(app, tmp_path, "trial", "auto", samples, ref, dnp, snp, "synthetic")
    command.remove("--performance-diagnostics")
    installed_command(command)
    run = tmp_path / "runs/trial"
    return run, app, (verify_run, check_plan), samples, ref, dnp, snp


def test_actual_diagnostic_mode_must_match_the_planned_stage(version_run):
    with pytest.raises(ValueError, match="Profilo effettivo"):
        versions.callers.signatures(*version_run, diagnostics=True)
    path = version_run[0] / "run.json"
    record = bench.read(path)
    record["execution_options"]["performance_diagnostics"] = True
    write(path, record)
    with pytest.raises(ValueError, match="Profilo effettivo"):
        versions.callers.signatures(*version_run)
    assert versions.callers.signatures(*version_run, diagnostics=True)["tables"]


@pytest.mark.parametrize("kind", ["dnp-tables", "dnp-summary", "snp-tables", "snp-summary"])
def test_only_signatures_of_verified_files_can_enter_the_report(version_run, kind):
    run = version_run[0]
    assert len(versions.callers.signatures(*version_run)["tables"]) == 8
    state_file = run / "output/workflow/workflow-state.json"
    state = bench.read(state_file)
    artifacts = state["steps"][int(kind.startswith("snp"))]["artifacts"][kind]
    item = artifacts[0] if kind.endswith("tables") else artifacts["genotypes"]
    # check_plan verifies objects with *both* path and sha256. A digest alone has no proof.
    del item["path"]
    write(state_file, state)
    with pytest.raises(ValueError, match="artefatto"):
        versions.callers.signatures(*version_run)


@pytest.mark.parametrize("diagnostic", [
    {"owned": True, "state": {"oom_killed": True}},
    {"cgroup_oom_kill": {"source": "engine", "before": 1, "after": 2}},
    {"cgroup_oom_kill": {"source": "engine_samples", "before": 2, "after": 3}},
])
def test_successful_command_does_not_hide_an_oom_in_the_engine(version_run, diagnostic):
    run, _, _, samples, *_ = version_run
    record = bench.read(run / "run.json")
    record["commands"][0]["container_diagnostics"] = diagnostic
    write(run / "run.json", record)
    assert versions.callers.signatures(*version_run)
    with pytest.raises(ValueError, match="memoria"):
        versions.observe(run, True, samples)
    compose = run / "work/engine-compose.json"
    services = bench.read(compose)
    services["services"]["scientific"]["environment"]["NEWPAT_CALLER_BENCHMARK"] = "1"
    write(compose, services)
    with pytest.raises(ValueError, match="memoria"):
        versions.callers.observe(run, False)


def test_index_count_cannot_hide_a_duplicate_or_a_second_build(version_run):
    root = version_run[0] / "output/workflow"
    versions.private_indexes(root, 2)
    path = root / "steps/2/work/snp-acquisition.json"
    doc = bench.read(path)
    first = bench.read(root / "steps/1/work/snp-acquisition.json")["alignment_index"]
    index = doc["alignment_index"]
    for bad in (first, dict(index, action="generated"), dict(index, bytes=True), dict(index, bytes=999)):
        write(path, dict(doc, alignment_index=bad))
        with pytest.raises(ValueError, match="Indice"):
            versions.private_indexes(root, 2)
    # A second SNP build must not disguise a duplicated DNP index.
    write(path, dict(doc, alignment_index=dict(index, action="generated")))
    dnp = root / "steps/0/work/dnp-pileup.json"
    producer = bench.read(dnp)
    producer["samples"][1]["alignment_index"] = dict(first, action="reused")
    write(dnp, producer)
    with pytest.raises(ValueError, match="Indice DNP"):
        versions.private_indexes(root, 2)


def test_snp_only_estimator_builds_before_acquisition_or_defers_to_it(tmp_path):
    write(tmp_path / "workflow-state.json", {"steps": [{"id": f"snp_{i}", "workflow": "snp-call"}
                                                       for i in (1, 2)]})
    estimates = tmp_path / "parallel/snp/sample-estimates.json"
    write(estimates, {"snp_1": {"index_action": "generated"}, "snp_2": {"basis": "configured-bam-depth"}})
    for i, action in enumerate(("reused", "generated"), 1):
        write(tmp_path / f"steps/snp_{i}/work/snp-acquisition.json",
              {"external_indexes_used": False, "alignment_index": {
                  "action": action, "path": f"/private/index-{i}.bai", "bytes": 100}})
    versions.private_indexes(tmp_path, 2)
    for invalid in ({}, {"snp_1": {"index_action": "restored"}}, {"snp_1": {"index_action": "reused"}},
                    {f"snp_{i}": {"index_action": "generated"} for i in (1, 2)}):
        write(estimates, invalid)
        with pytest.raises(ValueError, match="[Ii]ndice"):
            versions.private_indexes(tmp_path, 2)


def test_mixed_coverage_reports_actual_work_without_exporting_private_evidence(version_run):
    run, _, _, samples, *_ = version_run
    root = run / "output/workflow"
    dnp = root / "steps/0/work/dnp-pileup.json"
    first = root / "steps/1/work/snp-acquisition.json"
    second = root / "steps/2/work/snp-acquisition.json"
    proof = "1" * 64
    index = bench.read(first)["alignment_index"]["path"]
    check = dict(stage="overlap-check", potential_overlap_records=0, returncode=0, outcome="succeeded")
    checks = [dict(check, overlap_index_path=index, overlap_proof=proof, overlap_parts=2, task_index=i,
                   started_at_unix=i, finished_at_unix=i + 2) for i in (1, 2)]
    write(dnp, dict(bench.read(dnp), processes=checks))
    pileup = dict(stage="mpileup", started_at_unix=5, finished_at_unix=6)
    write(first, dict(bench.read(first), overlap_proof=proof, processes=[pileup]))
    write(second, dict(bench.read(second), processes=[dict(check, started_at_unix=4, finished_at_unix=5), pileup]))
    observed = versions.observe(run, True, samples)
    assert observed["vm"] == {"cpus": 4, "memory_mib": 6144}
    assert [(s["overlap_check_processes"], s["overlap_check_seconds"], s["overlap_covered_by_dnp"])
            for s in observed["steps"]] == [(2, 3, False), (0, None, True), (1, 1, False)]
    assert all(value not in json.dumps(observed) for value in (proof, index, "private-run", "privato.bam"))


@pytest.mark.parametrize("event", ["interrupted", "changed-index", "new-sidecar", "invalid-time"])
def test_interrupted_or_mutated_session_is_retained_without_a_comparison(tmp_path, monkeypatch, event):
    old = install(tmp_path / "stable", "0.9.100", versions.STABLE, "sha256:" + "f" * 64)
    candidate = install(tmp_path / "dev", "1.0.0", "a" * 40, "sha256:" + "b" * 64)
    monkeypatch.setattr(versions, "prepare", lambda *_: ({"stable": old, "candidate": candidate}, ()))
    bam = tmp_path / "privato.bam"
    reference = tmp_path / "genoma.fa.bgz"
    gzi, csi = Path(str(reference) + ".gzi"), Path(str(bam) + ".csi")
    for path in (bam, bam.with_suffix(".bai"), reference, Path(str(reference) + ".fai"), tmp_path / "DNP.tsv"):
        path.write_bytes(b"original")
    options = argparse.Namespace(rounds=2, cpus=None, memory_mb=None, bam=[bam], reference=reference,
                                 dnp_panel=tmp_path / "DNP.tsv", snp_panel=None, baseline=old.app)

    def job(*args, **kwargs):
        if event == "interrupted":
            raise KeyboardInterrupt
        if event == "invalid-time":
            return 0, float("inf")
        if event == "changed-index":
            gzi.write_bytes(b"new")
        else:
            csi.write_bytes(b"new")
        return 0, 1

    monkeypatch.setattr(versions.callers, "time_job", job)
    monkeypatch.setattr(versions.callers, "signatures", lambda *_, **kw: {})
    monkeypatch.setattr(versions, "observe", lambda *_: {})
    output = tmp_path / "results"
    for _ in range(2):
        gzi.write_bytes(b"original")
        csi.unlink(missing_ok=True)
        assert versions.run(options, candidate.app, output) == 1
    sessions = list(output.iterdir())
    assert len(sessions) == 2
    for session in sessions:
        report = bench.read(session / "report.json")
        expected = "INTERROTTO" if event == "interrupted" else "FAIL"
        assert report["status"] == expected
        assert [row["status"] for row in report["trials"]] == [expected]
        assert "comparison" not in report and not report.get("inputs_unchanged")
        json.dumps(report, allow_nan=False)
        assert str(tmp_path) not in json.dumps(report) and "privato" not in json.dumps(report)
