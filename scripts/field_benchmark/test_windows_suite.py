"""Drive the entire comparison matrix through disposable clients without any field data."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

import field_benchmark as bench
from test_caller_comparison import installed_command
from test_field_benchmark import check_plan, verify_run, write
from test_version_comparison import install
import windows_suite as suite


BAMS = (suite.PRIMARY, "second.bam")


@pytest.fixture
def field(tmp_path, monkeypatch):
    stable = install(tmp_path / "stable", "0.9.100", suite.versions.STABLE, "sha256:" + "f" * 64)
    candidate = install(tmp_path / "candidata in prova", "1.0.0", "a" * 40, "sha256:" + "b" * 64)
    panels = Path("src/newpat/desktop/panel_data")
    shutil.copytree(Path(__file__).resolve().parents[2] / panels, candidate.app / panels)
    pointer = tmp_path / "current.json"
    write(pointer, {"app_dir": str(stable.app)})
    data = tmp_path / "in privato"
    data.mkdir()
    for name in (*BAMS, *(bam + ".bai" for bam in BAMS), suite.REFERENCE, suite.REFERENCE + ".fai"):
        (data / name).write_bytes(b"fixture")
    monkeypatch.setattr(bench, "installation", lambda *_: (candidate, verify_run, check_plan))
    monkeypatch.setattr(bench, "windows_installation", lambda *_: stable)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.delenv("NEWPAT_CALLER_BENCHMARK", raising=False)
    monkeypatch.delenv("NEWPAT_EXPERIMENTAL_CALLER_OVERLAP", raising=False)
    options = SimpleNamespace(suite="full", data_dir=data, baseline=pointer)
    return options, candidate.app, tmp_path / "output"


def archive(output):
    session, = output.iterdir()
    with ZipFile(session / "NewPat-Benchmark.zip") as z:
        assert z.testzip() is None
        payload = b"".join(z.read(name) for name in z.namelist())
        for secret in (*BAMS, "Sample0001", "privato", "fixture", "errore-locale", "table-digest"):
            assert secret.encode() not in payload
        summary = json.loads(z.read("summary.json"))
        assert bench.read(session / "report.json") == summary
        return summary, {Path(n).stem: json.loads(z.read(n)) for n in z.namelist() if n.startswith("reports/")}


def test_complete_field_session(field, monkeypatch):
    options, app, output = field
    launches, checks = [], []

    def launch(argv, **kwargs):
        # Exercise the real argument construction, installed-output readers and ZIP writer.
        launches.append(argv)
        installed_command(argv)
        return SimpleNamespace(wait=lambda timeout: 0)

    def smoke(selected, session):
        checks.append((selected, session.name, len(launches)))
        return {"status": "PASS", "wall_seconds": 50000}

    monkeypatch.setattr(suite.callers, "subprocess", SimpleNamespace(Popen=launch, DEVNULL=-3, CREATE_NEW_PROCESS_GROUP=1))
    monkeypatch.setattr(suite.suite_smoke, "run", smoke)
    assert suite.run(*field) == 0
    summary, reports = archive(output)
    assert summary["status"] == "PASS" and summary["completed_scenarios"] == 9
    assert len(launches) == summary["planned_comparison_runs"] == 58
    assert sum("--performance-diagnostics" in cmd for cmd in launches) == 18
    for cmd in launches:
        name = cmd[cmd.index("--run-name") + 1]
        assert ("--performance-diagnostics" in cmd) == name.startswith(("first-access-", "warmup-"))
    assert checks == [(app, "smoke", 58)] and summary["smoke"]["wall_seconds"] == 50000
    assert len({(cmd[cmd.index("--runs-dir")+1], cmd[cmd.index("--run-name")+1]) for cmd in launches}) == 58
    assert [cmd[cmd.index("--sample")+2] for cmd in launches[:10]] == [str(options.data_dir / BAMS[0])] * 10
    assert all(cmd.count("--sample") == 2 for cmd in launches[16:22])
    assert all(cmd[cmd.index("--snp-panel")+1].endswith("SNP_autosomes_0.3.txt") for cmd in launches[22:28])
    assert all("--cpus" not in cmd for cmd in launches[:-6])
    assert all(cmd[cmd.index("--cpus")+1] == "4" for cmd in launches[-6:])
    assert [cmd[cmd.index("--caller")+1] for cmd in launches[28:52:6]] == ["dnp", "snp", "dnp", "snp"]
    for name, case in summary["scenarios"].items():
        pairs = 4 if name == "primary-both" else 2
        assert reports[name]["status"] == case["status"] == "PASS"
        assert len(reports[name]["trials"]) == case["completed_runs"] == 2 + 2 * pairs
        for trial in reports[name]["trials"]:
            assert trial["performance_diagnostics"] == (trial["stage"] != "paired")
        for arm in ("stable", "candidate"):
            diagnostic = case["analysis"]["diagnostics"][arm]
            assert diagnostic["usage"]["memory_kernel_peak_mib"] == {"n": 1, "median": 10}
            assert diagnostic["usage"]["samples"] == {"n": 1, "median": 4}
        assert case["analysis"]["paired"]["n"] == pairs
        assert all(v["n"] == pairs // 2 for v in case["analysis"]["by_order"].values())


@pytest.mark.parametrize("defect", ["bam", "index", "reference", "panel", "duplicate", "extra"])
def test_check_all_material_before_first_comparison(field, defect):
    options, app, output = field
    second = options.data_dir / BAMS[1]
    if defect == "bam":
        second.unlink()
    elif defect == "extra":
        (options.data_dir / "extra.bam").touch()
    elif defect == "index":
        second.with_suffix(".bam.bai").unlink()
    elif defect == "reference":
        (options.data_dir / (suite.REFERENCE + ".fai")).write_bytes(b"")
    elif defect == "panel":
        (app / "src/newpat/desktop/panel_data/GRCh37/SNP_autosomes_0.3.txt").write_bytes(b"wrong")
    else:
        second.unlink()
        second.hardlink_to(options.data_dir / BAMS[0])
    with pytest.raises((OSError, ValueError)):
        suite.run(*field)
    assert not output.exists()


def _result():
    return {"status": "PASS", "inputs_unchanged": True, "builds": {},
            "signatures": {"tables": {"dnp/Sample0001": "table-digest", "snp/Sample0001": "table-digest"}},
            "trials": [{"stage": "paired", "arm": arm, "pair": 1, "wall_seconds": 1, "steps": []}
                       for arm in ("stable", "candidate")]}


@pytest.mark.parametrize("name", ["primary-wider", "primary-snp", "secondary-snp"])
def test_unsafe_coverage_and_missing_scan_are_never_accepted(name):
    report = _result()
    step = {"kind": "snp-call", "strategy": "indexed-chromosomes", "overlap_covered_by_dnp": True,
            "overlap_check_processes": 0}
    report["trials"][1]["steps"].append(step)
    with pytest.raises(ValueError, match="non copre"):
        suite._validate(name, report, {})
    suite._validate("primary-both", report, {})
    step["overlap_covered_by_dnp"] = False
    with pytest.raises(ValueError, match="assente"):
        suite._validate(name, report, {})
    step["overlap_check_processes"] = 1
    suite._validate(name, report, {})


@pytest.mark.parametrize("name", ["primary-limited", "primary-dnp", "primary-wider", "secondary-snp"])
def test_same_sample_different_profiles_must_agree(name):
    report = _result()
    previous = {name.split("-")[0] + "-both": deepcopy(report)}
    suite._validate(name, report, previous)
    report["signatures"]["tables"] = dict.fromkeys(report["signatures"]["tables"], "different")
    with pytest.raises(ValueError, match="Tabella|Risultati"):
        suite._validate(name, report, previous)


@pytest.mark.parametrize("event", ["budget", "interrupt", "changed-input", "changed-image", "cross-check", "family"])
def test_failed_suite_keeps_prior_results_but_no_false_pass(field, monkeypatch, event):
    options, app, output = field
    calls = []

    def drive(request, selected, session, *, on_trial):
        calls.append(session.name)
        report = _result()
        on_trial({**report, "status": "IN_CORSO"})
        with ZipFile(session.parent / "NewPat-Benchmark.zip") as z:
            assert json.loads(z.read("summary.json"))["status"] == "IN_CORSO"
            assert json.loads(z.read(f"reports/{session.name}.json"))["status"] == "IN_CORSO"
        if len(calls) == 2:
            if event == "interrupt":
                raise KeyboardInterrupt
            if event == "budget":
                return {**report, "status": "BUDGET_DIFFERENTI"}
            if event == "changed-input":
                (options.data_dir / (BAMS[0] + ".csi")).write_bytes(b"added")
            if event == "changed-image":
                report["builds"] = {"stable": {"image": "sha256:" + "d" * 64}}
        if event == "cross-check" and session.name == "primary-wider":
            report["signatures"]["tables"]["dnp/Sample0001"] = "changed"
        return report

    def fail_smoke(*args):
        raise ValueError("errore in privato")

    monkeypatch.setattr(suite.versions, "run_session", drive)
    monkeypatch.setattr(suite.suite_smoke, "run", fail_smoke)
    assert suite.run(*field) == 1
    summary, reports = archive(output)
    assert summary["status"] == {"interrupt": "INTERROTTO", "budget": "BUDGET_DIFFERENTI"}.get(event, "FAIL")
    assert summary["completed_scenarios"] == {"cross-check": 3, "family": 9}.get(event, 1)
    assert len(calls) == {"cross-check": 4, "family": 9}.get(event, 2)
    assert reports["primary-both"]["status"] == "PASS"
    if event == "family":
        assert summary["smoke"]["status"] == "FAIL"
    else:
        assert "analysis" not in summary["scenarios"][calls[-1]]
        assert summary["smoke"]["status"] == "NON_ESEGUITO"
        if event != "interrupt":
            assert reports[calls[-1]]["status"] == summary["status"]


def test_standalone_reference_needs_no_second_bam_and_can_be_repeated(field, monkeypatch):
    options, app, output = field
    options.suite = "primary-both"
    (options.data_dir / BAMS[1]).unlink()
    monkeypatch.setattr(suite.versions, "run_session", lambda *args, **kwargs: _result())
    for _ in range(2):
        assert suite.run(*field) == 0
    sessions = list(output.iterdir())
    assert len(sessions) == 2
    for session in sessions:
        summary = bench.read(session / "report.json")
        assert list(summary["scenarios"]) == ["primary-both"]
        assert summary["smoke"]["status"] == "NON_PREVISTO"


def test_integrated_panels_exercise_both_sides_of_the_coverage_check(field):
    options, app, _ = field
    plan = suite.prepare(options, app)
    matched, wider = plan["primary-both"], plan["primary-wider"]
    assert matched.dnp_panel == wider.dnp_panel
    regions = {(line[0], pos) for row in matched.dnp_panel.read_text(encoding="utf-8").splitlines()
               for line in [row.split()] for pos in line[1:3]}

    def snps(path):
        return {tuple(row.split()[:2]) for row in path.read_text(encoding="utf-8").splitlines()[1:]}

    assert len(snps(matched.snp_panel)) == 759
    assert snps(matched.snp_panel) <= regions
    assert len(snps(wider.snp_panel) - regions) == 39


@pytest.mark.parametrize("step", [
    {"kind": "snp-call", "overlap_covered_by_dnp": True, "overlap_check_processes": 1},
    {"kind": "snp-call", "overlap_covered_by_dnp": True},
    {"kind": "dnp-call", "index_access": "private-target-index"},
    {"kind": "snp-call", "index_access": "private-target-index"},
])
def test_regional_shortcuts_cannot_hide_intermediate_indexes_or_double_checks(step):
    report = _result()
    report["trials"][1]["steps"].append(step)
    with pytest.raises(ValueError, match="intermedio|duplicata"):
        suite._validate("primary-both", report, {})
