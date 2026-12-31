"""One shared deadline, independent DNP/SNP acquisitions, portable evidence only."""

from pathlib import Path
import subprocess
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

import field_benchmark as bench
from test_caller_comparison import installed_command
from test_field_benchmark import write
from test_windows_suite import archive, field
import windows_suite as suite


def document(dnp, index, state="clear"):
    proc = dict(stage="alignment-index", sample_id="private", returncode=0, outcome="succeeded", extra_threads=2)
    doc = dict(external_indexes_used=False, strategy="indexed-chromosomes", staged_bytes=0,
               index_access="private-alignment-index", alignment_index_seconds=.8,
               processes=[proc] if dnp else [])
    index = dict(index, format="BAI", pair_screen=dict(result=state, cpu_seconds=1.5, elapsed_seconds=.7))
    if state == "clear":
        doc["overlap_checked_at_index"] = True
        index["pair_screen"]["binding"] = "be" * 32
        if dnp:
            index["panel_proof"] = "ae" * 32
    else:
        doc["processes"].append(dict(stage="overlap-check", started_at_unix=2, finished_at_unix=3))
    if dnp:
        doc["samples"] = [dict(sample_id="private", alignment_index=index)]
    else:
        doc["alignment_index"] = dict(index, extra_threads=2)
    doc["processes"].append(dict(stage="mpileup-chromosome", started_at_unix=3, finished_at_unix=4))
    return doc


@pytest.fixture
def single(field, monkeypatch):
    opts, app, output = field
    opts.suite = "single-60"
    (opts.data_dir / "second.bam").unlink()
    events = []
    deadlines = []
    original = suite.callers.time_job

    def synthetic(selected, session, *, deadline):
        assert selected == app and session.name == "smoke"
        deadlines.append(deadline)
        return {"status": "PASS", "wall_seconds": 20.0}

    def launch(argv, **kwargs):
        events.append(argv)
        installed_command(argv)
        name = argv[argv.index("--run-name") + 1]
        run = Path(argv[argv.index("--runs-dir") + 1]) / name
        dnp = argv[argv.index("--caller") + 1] == "dnp"
        if name.endswith("candidate"):
            work = run / "output/workflow/steps/0/work"
            path = work / ("dnp-pileup.json" if dnp else "snp-acquisition.json")
            doc = bench.read(path)
            index = (doc["samples"][0] if dnp else doc)["alignment_index"]
            state = "review" if not dnp and name.startswith("paired-2") else "clear"
            write(path, {**doc, **document(dnp, index, state)})
            write(work / "input-validation.json", dict(reference_check=dict(
                reused=False, elapsed_seconds=4.5, cpu_seconds=1.2, secret="fixture")))
        return SimpleNamespace(wait=lambda timeout: 0)

    def timed(*args, deadline, **kwargs):
        deadlines.append(deadline)
        result = original(*args, deadline=deadline, **kwargs)
        assert deadline == deadlines[0]
        return result

    monkeypatch.setattr(suite.callers, "subprocess", SimpleNamespace(
        Popen=launch, DEVNULL=-3, CREATE_NEW_PROCESS_GROUP=1, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(suite.suite_smoke, "run", synthetic)
    monkeypatch.setattr(suite.callers, "time_job", timed)
    return field, events, deadlines


def test_single_session_keeps_full_diagnostics_and_measures_both_callers(single):
    args, events, deadlines = single
    opts, _, output = args
    assert suite.run(*args) == 0
    summary, reports = archive(output)
    assert summary["protocol"] == "single-60" and summary["compute_budget_seconds"] == 3510
    assert len(set(deadlines)) == 1 and len(deadlines) == 13 and deadlines[0] is not None
    assert summary["completed_scenarios"] == 2 and summary["smoke"]["status"] == "PASS"
    assert summary["planned_comparison_runs"] == len(events) == 12
    assert len({(cmd[cmd.index("--runs-dir")+1], cmd[cmd.index("--run-name")+1]) for cmd in events}) == 12
    for i, cmd in enumerate(events):
        assert cmd.count("--sample") == 1 and cmd[cmd.index("--sample")+2] == str(opts.data_dir / suite.PRIMARY)
        assert ("--performance-diagnostics" in cmd) == (i % 6 < 2)
        caller = "dnp" if i < 6 else "snp"
        assert cmd[cmd.index("--caller")+1] == caller
        assert cmd[cmd.index("--" + caller + "-panel")+1].endswith(caller.upper() + "_autosomes_0.5.txt")
    for kind, integrated in (("primary-dnp", 2), ("primary-snp", 1)):
        report = reports[kind]
        assert report["inputs_unchanged"] is True and report["status"] == "PASS"
        assert [r["arm"] for r in report["trials"]] == ["stable", "candidate", "stable", "candidate",
                                                       "candidate", "stable"]
        step = report["trials"][3]["steps"][0]
        assert step["index_screen"] == "clear" and step["overlap_checked_at_index"]
        assert step["index_cpu_seconds"] == 1.5 and step["reference_cpu_seconds"] == 1.2
        assert step["index_scan_seconds"] == .7 and step["reference_check_seconds"] == 4.5
        assert summary["scenarios"][kind]["screen_evidence"] == {
            "timed_candidate_runs": 2, "integrated_runs": integrated,
            "screened_runs": 2, "panel_check_runs": 2 - integrated}
    with ZipFile(next(output.glob("*/NewPat-Benchmark.zip"))) as z:
        public = b"".join(z.read(n) for n in z.namelist())
        assert b"/private-run/" not in public and b"be" * 32 not in public and b"ae" * 32 not in public


def test_shared_deadline_expiring_at_change_of_caller_preserves_completed_scenario(single, monkeypatch):
    args, events, _ = single
    real = suite.callers.time_job

    def expire(*a, **kw):
        if len(events) >= 6:
            raise bench.TimeBudgetExpired("stop")
        return real(*a, **kw)

    monkeypatch.setattr(suite.callers, "time_job", expire)
    assert suite.run(*args) == 1
    summary, reports = archive(args[2])
    assert len(events) == 6 and summary["status"] == "TEMPO_ESAURITO"
    assert summary["completed_scenarios"] == 1
    assert reports["primary-dnp"]["status"] == "PASS"
    assert "comparison" not in reports["primary-snp"]


@pytest.mark.parametrize("kind", ["dnp", "snp"])
@pytest.mark.parametrize("failure", ["review", "binding", "timing", "reused", "overlap", "thread", "process"])
def test_claim_of_completed_whole_file_check_requires_consistent_evidence(tmp_path, kind, failure):
    dnp = kind == "dnp"
    root = tmp_path / "steps/0/work"
    path = root / ("dnp-pileup.json" if dnp else "snp-acquisition.json")
    write(tmp_path / "workflow-state.json", {"steps": [{"id": "0", "workflow": kind + "-call"}]})
    doc = document(dnp, {"action": "generated", "path": "foo.bai", "bytes": 40})
    write(path, doc)
    suite.versions.private_indexes(tmp_path, 1)
    index = (doc["samples"][0] if dnp else doc)["alignment_index"]
    if failure == "review":
        index["pair_screen"]["result"] = "review"
    elif failure == "binding":
        del index["pair_screen"]["binding"]
    elif failure == "timing":
        index["pair_screen"]["cpu_seconds"] = False
    elif failure == "reused":
        index["action"] = "reused"
    elif failure == "overlap":
        doc["processes"].append(dict(stage="overlap-check"))
    elif failure == "thread":
        (doc["processes"][0] if dnp else index)["extra_threads"] = 0
    elif dnp:
        doc["processes"][0]["outcome"] = "cancelled"
    else:
        doc["overlap_proof"] = "f"*64
    write(path, doc)
    with pytest.raises(ValueError, match="BAI"):
        suite.versions.private_indexes(tmp_path, 1)


def test_dnp_screen_covers_snp_only_with_matching_panel_proof(tmp_path):
    write(tmp_path / "workflow-state.json", {"steps": [
        {"id": k, "workflow": k + "-call"} for k in ("dnp", "snp")]})
    index = {"action": "generated", "path": "first.bai", "bytes": 40}
    doc = document(True, index)
    dnp = tmp_path / "steps/dnp/work/dnp-pileup.json"
    snp = tmp_path / "steps/snp/work/snp-acquisition.json"
    write(dnp, doc)
    write(snp, dict(external_indexes_used=False, alignment_index=dict(index, action="reused"),
                    processes=[{"stage": "mpileup-chromosome"}], overlap_proof="ae" * 32))
    suite.versions.private_indexes(tmp_path, 1)
    del doc["samples"][0]["alignment_index"]["panel_proof"]
    write(dnp, doc)
    with pytest.raises(ValueError, match="Controllo SNP"):
        suite.versions.private_indexes(tmp_path, 1)


@pytest.mark.parametrize("change", [
    {"reference_check_reused": True}, {"alignment_index_actions": {"reused": 1}},
    {"reference_cpu_seconds": None}, {"strategy": "planning"}, {"index_cpu_seconds": None},
    {"overlap_checked_at_index": False}, {"staged_bytes": 1},
])
def test_missing_or_inconsistent_single_trial_evidence_is_never_counted_as_a_pass(change):
    trial = dict(kind="dnp-call", strategy="indexed-chromosomes", index_access="private-alignment-index",
                 staged_bytes=0, alignment_index_actions={"generated": 1}, reference_check_reused=False,
                 reference_check_seconds=.4, reference_cpu_seconds=.2, alignment_index_seconds=.8,
                 index_screen="clear", index_cpu_seconds=2.2, index_scan_seconds=.7,
                 overlap_checked_at_index=True, overlap_check_processes=0)
    rows = [dict(stage=s, pair=p, arm=a, status="PASS", performance_diagnostics=s != "paired", steps=[trial.copy()])
            for s, p, a in suite.callers.schedule(2, "stable", other="candidate")]
    assert suite._single_evidence("primary-dnp", rows)["integrated_runs"] == 2
    rows[4]["steps"][0].update(change)
    with pytest.raises(ValueError):
        suite._single_evidence("primary-dnp", rows)
