"""Integration boundaries of the time-limited two-BAM Windows comparison."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import subprocess
from zipfile import ZipFile

import pytest

import field_benchmark as bench
from test_caller_comparison import installed_command
from test_field_benchmark import write
from test_version_comparison import regional_doc
from test_windows_suite import archive, field
import windows_suite as suite


@pytest.fixture
def short(field, monkeypatch):
    opts, app, output = field
    opts.suite = "joint-60"
    for suffix in ("", ".bai"):
        (opts.data_dir / ("second.bam" + suffix)).rename(opts.data_dir / ("ID22_11.bam" + suffix))
    events = []

    def synthetic(selected, session, *, deadline):
        assert selected == app and session.name == "smoke"
        events.append(deadline)
        return {"status": "PASS", "wall_seconds": 20.0}

    def launch(argv, **kwargs):
        # Real receipt readers, per-step identities, outputs, plans, budgets, and ZIP.
        events.append(argv)
        installed_command(argv)
        if argv[argv.index("--run-name") + 1].endswith("candidate"):
            run = Path(argv[argv.index("--runs-dir") + 1]) / argv[argv.index("--run-name") + 1]
            path = run / "output/workflow/steps/0/work/dnp-pileup.json"
            doc = bench.read(path)
            indexes = [sample["alignment_index"] for sample in doc["samples"]]
            write(path, {**doc, **regional_doc(indexes)})
        return SimpleNamespace(wait=lambda timeout: 0)

    monkeypatch.setattr(suite.callers, "subprocess", SimpleNamespace(
        Popen=launch, DEVNULL=-3, CREATE_NEW_PROCESS_GROUP=1, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(suite.suite_smoke, "run", synthetic)
    return field, events


def test_six_fresh_launches_check_whole_bams_and_preserve_both_orders(short, monkeypatch):
    args, events = short
    opts, _, output = args
    real = suite.callers.time_job
    elapsed = iter([258., 406., 556., 707., 715., 585.])

    def replay(*a, deadline, **kw):
        assert deadline == events[0]
        code, _ = real(*a, deadline=deadline, **kw)
        return code, next(elapsed)

    monkeypatch.setattr(suite.callers, "time_job", replay)
    assert suite.run(*args) == 0
    summary, reports = archive(output)
    report = reports["joint"]
    assert summary["protocol"] == "joint-60" and summary["compute_budget_seconds"] == 3510
    assert summary["completed_scenarios"] == 1 and summary["smoke"]["status"] == "PASS"
    assert summary["planned_comparison_runs"] == len(events) - 1 == 6
    assert report["inputs_unchanged"] is True and report["status"] == "PASS"
    assert report["warmup_scope"] == "joint-dnp-only"
    assert report["comparison"]["median_delta_seconds"] == 140.5
    assert [r["caller"] for r in report["trials"]] == ["dnp"] * 2 + ["both"] * 4
    ids = set()
    for i, cmd in enumerate(events[1:]):
        assert [cmd[j+2] for j, v in enumerate(cmd) if v == "--sample"] == [
            str(opts.data_dir / f) for f in (suite.PRIMARY, "ID22_11.bam")]
        ids.add((cmd[cmd.index("--runs-dir")+1], cmd[cmd.index("--run-name")+1]))
        assert ("--performance-diagnostics" in cmd) == (i < 2)
        assert cmd[cmd.index("--caller")+1] == ("dnp" if i < 2 else "both")
        assert cmd[cmd.index("--dnp-panel")+1].endswith("DNP_autosomes_0.5.txt")
        assert ("--snp-panel" in cmd) == (i >= 2)
        if i >= 2:
            assert cmd[cmd.index("--snp-panel")+1].endswith("SNP_autosomes_0.5.txt")
        assert "--cpus" not in cmd and "--max-workers" not in cmd
    assert len(ids) == 6
    assert [r["arm"] for r in report["trials"]] == ["stable", "candidate", "stable", "candidate", "candidate", "stable"]
    case = summary["scenarios"]["joint"]
    assert case["regional_evidence"] == {"timed_candidate_runs": 2, "direct_regional_runs": 2, "both_direct": True,
                                         "selection_sigxfsz_including_diagnostics": 0}
    assert case["analysis"]["paired"]["n"] == 2
    assert [o["n"] for o in case["analysis"]["by_order"].values()] == [1, 1]
    assert all(r["telemetry_status"]["complete"] == 1 for r in case["analysis"]["diagnostics"].values())
    with ZipFile(next(output.glob("*/NewPat-Benchmark.zip"))) as z:
        page = z.read("LEGGIMI.txt").decode()
        assert "Coppia 1" in page and "Coppia 2" in page and "2/2" in page
        for bad in (b"ID22_11", b"diagnostic_signatures", b"private-run", b"sha256digest"):
            assert all(bad not in z.read(n) for n in z.namelist())


def test_unexpected_second_bam_rejected_before_launch(field):
    opts, _, output = field
    opts.suite = "joint-60"
    with pytest.raises(ValueError, match="ID22_11"):
        suite.run(*field)
    assert not output.exists()


@pytest.mark.parametrize("event", ["settings", "table", "genotypes", "snp", "queue", "budget", "input", "timeout",
                                   "family-timeout", "interrupted"])
def test_failed_short_run_has_no_publishable_comparison(short, monkeypatch, event):
    args, events = short
    opts, _, output = args
    signatures = suite.callers.signatures
    observe = suite.versions.observe
    time_job = suite.callers.time_job

    def change(*a, **kw):
        signature = signatures(*a, **kw)
        if len(events) == 4:
            if event == "settings":
                next(iter(signature["settings"].values()))["max_depth"] = 8000
            elif event in ("table", "genotypes"):
                k = next(k for k in signature["tables"] if k.startswith("genotypes/" if event == "genotypes" else "dnp/"))
                signature["tables"][k] = "altered"
        if event == "snp" and len(events) == 5:
            signature["tables"]["snp/Sample0002"] = "altered"
        return signature

    def measure(*a):
        metrics = observe(*a)
        if event == "queue":
            metrics["isolated"] = False
        if event == "budget" and len(events) == 3:
            metrics["budget"]["cpu_limit"] = 1
        if event == "input" and len(events) == 3:
            (opts.data_dir / "ID22_11.bam.csi").write_bytes(b"added")
        return metrics

    def job(*a, **kw):
        if len(events) == 6:
            if event == "timeout":
                raise bench.TimeBudgetExpired()
            if event == "interrupted":
                raise KeyboardInterrupt
        return time_job(*a, **kw)

    def expire(*a, **kw):
        raise bench.TimeBudgetExpired()

    monkeypatch.setattr(suite.callers, "signatures", change)
    monkeypatch.setattr(suite.versions, "observe", measure)
    monkeypatch.setattr(suite.callers, "time_job", job)
    if event == "family-timeout":
        monkeypatch.setattr(suite.suite_smoke, "run", expire)
    assert suite.run(*args) == 1
    summary, reports = archive(output)
    expected = {"timeout": "TEMPO_ESAURITO", "family-timeout": "TEMPO_ESAURITO", "queue": "CONFRONTO_INCOMPLETO",
                "budget": "BUDGET_DIFFERENTI", "interrupted": "INTERROTTO"}.get(event, "FAIL")
    assert summary["status"] == expected
    assert summary["completed_scenarios"] == 0 and "analysis" not in summary["scenarios"]["joint"]
    if event == "family-timeout":
        assert not reports and not events and summary["smoke"]["status"] == expected
    else:
        assert reports["joint"]["status"] == expected and "comparison" not in reports["joint"]
    if event in ("queue", "budget", "timeout"):
        assert len(events) == {"queue": 2, "budget": 3, "timeout": 6}[event]
    if event == "timeout":
        assert [r["status"] for r in reports["joint"]["trials"]] == ["PASS"] * 5 + [expected]


def test_fallback_is_not_proof_of_regional_execution():
    step = {"kind": "dnp-call", "strategy": "indexed-chromosomes", "index_access": "private-alignment-index",
            "staged_bytes": 0, "target_selection_processes": 0, "alignment_index_actions": {"generated": 2}}
    rows = [{"stage": stage, "arm": arm, "pair": pair, "status": "PASS",
             "performance_diagnostics": pair == 0, "caller": "both" if pair else "dnp",
             "steps": [deepcopy(step)] + ([{"kind": "snp-call"}] * 2 if pair else [])}
            for stage, pair, arm in suite.callers.schedule(2, "stable", other="candidate")]
    for changed in ({"strategy": "per-sample"}, {"target_selection_processes": 2, "selection_sigxfsz": 2},
                    {"staged_bytes": None}, {"index_access": "sequential-scan"}, {"alignment_index_actions": {}}):
        other = deepcopy(rows)
        other[4]["steps"][0].update(changed)
        evidence = suite._regional_evidence(other)
        assert evidence["direct_regional_runs"] == 1 and not evidence["both_direct"]
        assert evidence["selection_sigxfsz_including_diagnostics"] == changed.get("selection_sigxfsz", 0)
    rows[4]["steps"][0]["target_selection_processes"] = None
    assert suite._regional_evidence(rows)["selection_sigxfsz_including_diagnostics"] is None
    with pytest.raises(ValueError, match="bilanciata"):
        suite._regional_evidence(rows[::-1])
    rows[3]["performance_diagnostics"] = True
    with pytest.raises(ValueError, match="protocollo"):
        suite._regional_evidence(rows)


def test_compute_expiry_cancels_only_the_active_submission(tmp_path, monkeypatch):
    install = SimpleNamespace(backend="wsl", cli=["local"])
    clock, stopped, waits = [100.], [], []
    def wait(timeout):
        waits.append(timeout)
        clock[0] += timeout
        raise subprocess.TimeoutExpired("local", timeout)
    handle = SimpleNamespace(wait=wait)
    monkeypatch.setattr(bench, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(suite.callers.subprocess, "Popen", lambda *a, **k: handle)
    monkeypatch.setattr(bench, "cancel_wave", lambda *args: stopped.append(args))
    def launch(name):
        suite.callers.time_job(install, tmp_path, name, False, {}, "ref", "dnp", "snp", deadline=136.)
    with pytest.raises(bench.TimeBudgetExpired):
        launch("last-run")
    assert waits == [30, 6.] and stopped == [(install, tmp_path, {"last-run": handle})]
    with pytest.raises(bench.TimeBudgetExpired):
        launch("not-started")
    assert len(stopped) == 1 and not (tmp_path / "not-started.log").exists()


@pytest.mark.parametrize(("scale", "expected"), [(1.0, "PASS"), (1.05, "PASS"), (1.10, "TEMPO_ESAURITO")])
def test_one_clock_includes_synthetic_and_diagnostics(short, monkeypatch, scale, expected):
    # Approximate rehearsal. These are elapsed-time inputs to the scheduler,
    # never measurements of the engine under test.
    args, events = short
    clock = [1000.0]
    elapsed = iter([258., 406., 556., 707., 715., 585.])
    job, family = suite.callers.time_job, suite.suite_smoke.run

    def smoke(*a, **k):
        clock[0] += 29
        return family(*a, **k)

    def simulate(*a, **k):
        seconds = next(elapsed) * scale
        remaining = bench.bounded_wait(k["deadline"], seconds)
        if remaining < seconds:
            clock[0] += remaining
            bench.bounded_wait(k["deadline"], 0)
        code, _ = job(*a, **k)
        clock[0] += seconds
        return code, seconds

    fake = SimpleNamespace(monotonic=lambda: clock[0])
    monkeypatch.setattr(suite, "time", fake)
    monkeypatch.setattr(bench, "time", fake)
    monkeypatch.setattr(suite.suite_smoke, "run", smoke)
    monkeypatch.setattr(suite.callers, "time_job", simulate)
    assert suite.run(*args) == int(expected != "PASS")
    summary, reports = archive(args[2])
    assert summary["status"] == expected
    assert summary["elapsed_seconds"] == pytest.approx(min(3510, 29 + 3227 * scale))
    assert ("comparison" in reports["joint"]) == (expected == "PASS")
    if expected != "PASS":
        assert reports["joint"]["trials"][-1]["status"] == expected
        assert len(events) == 6


def test_compute_cancellation_with_real_child_group(tmp_path):
    import sys
    install = SimpleNamespace(backend="wsl", cli=[sys.executable, "-c", "import time; time.sleep(20)"])
    start = bench.time.monotonic()
    with pytest.raises(bench.TimeBudgetExpired):
        suite.callers.time_job(install, tmp_path, "slow-child", False, {}, "ref", "dnp", "snp",
                               deadline=start + .45)
    assert (tmp_path / "slow-child.log").is_file()
    assert bench.time.monotonic() - start < 15
