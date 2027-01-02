"""Exercise the experimental mixed-caller scheduler through the native engine entry point."""

import csv
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import pytest

from newpat.resources import fixed_execution_budget
from newpat_scientific.parallel import THREAD_LIMITS

ROOT = Path(__file__).resolve().parents[1]
TRIO = ROOT / "examples/synthetic-trio"
pytestmark = pytest.mark.skipif(os.name != "posix" or not shutil.which("samtools"),
                                reason="The native engine test requires POSIX and samtools")

# Keep the real worker processes, BAM preparation and output validators. Use a
# controllable R script to force overlap and inject reproducible adverse events.
FAKE_R = '''
import json, os, signal, subprocess, sys, time
from pathlib import Path
from types import SimpleNamespace
from test_snp_parallel import FAKE_R as snp_script
from test_workflow_execution import WorkflowExecutionTests

root = Path(os.environ["CALLER_TEST_MARKERS"])
args = sys.argv[1:]
name = Path(args[0]).name
if name == "plots.R":
    out = Path(args[args.index("--out") + 1])
    (root / "summary-once").touch(exist_ok=False)
    for plot in ("Unassigned_genotypes.pdf", "SNPs_covered_UpSet_plot.pdf"):
        (out / plot).write_bytes(b"%PDF-test")
    raise SystemExit(0)
if name == "-e":
    if "newpat_dnp_acquisition_budget" in args[1]:
        parent = json.loads(os.environ["NEWPAT_FIXED_RESOURCE_BUDGET"])
        print(json.dumps({"workers": 2, "worker_ceiling": parent["worker_ceiling"],
                          "cpu_limit": parent["cpu_limit"], "memory_capacity_mib": parent["memory_capacity_mib"],
                          "coordinator_rss_mib": 100, "dnp_estimate_mib": 2048}))
        raise SystemExit(0)
    exec(snp_script)
work = Path(os.environ["NEWPAT_SCIENTIFIC_SETTINGS"]).parent
step = work.parent.name
mode = os.environ.get("CALLER_TEST_MODE", "ordinary")
record = {key: value for key, value in os.environ.items() if key.startswith("NEWPAT_") or key in THREAD_LIMITS}
(root / (step + ".json")).write_text(json.dumps(record))
if name in {"DNPcall.R", "SNPcall.R"} and mode != "ordinary" and not (mode == "failure-snp1" and step == "snp0"):
    if mode == "cancel" or mode.startswith("failure-"):
        child = subprocess.Popen([sys.executable, "-c", "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(40)"])
        (root / (step + ".pid")).write_text(str(child.pid))
        if mode == "failure-" + step:
            # Exit only when the sibling already has a live process tree.
            deadline = time.monotonic() + 10
            while len(list(root.glob("*.pid"))) < 2 and time.monotonic() < deadline:
                time.sleep(.02)
            if len(list(root.glob("*.pid"))) < 2:
                raise SystemExit(94)
            raise SystemExit(17)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        time.sleep(40)
        raise SystemExit(95)
    # Sequential execution cannot pass this rendezvous even on a slow CI host.
    deadline = time.monotonic() + 10
    while not ((root / "dnp.json").exists() and list(root.glob("snp*.json"))):
        if time.monotonic() >= deadline:
            raise SystemExit(96)
        time.sleep(.02)
if name in {"DNPcall.R", "detect_contamination.R"}:
    script = "dnp-call.R" if name == "DNPcall.R" else "contamination.R"
    code = WorkflowExecutionTests.fake_r(SimpleNamespace(calls=[]), ["Rscript", script, *args[1:]],
                                          Path.cwd(), work / "fixture.log")
    raise SystemExit(code)
if name == "SNPcall.R":
    exec(snp_script)
    raise SystemExit(0)
raise SystemExit("Unexpected scientific command: " + name)
'''


@pytest.fixture
def experiment(tmp_path, monkeypatch):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    markers = tmp_path / "markers"
    markers.mkdir()
    shim = bin_dir / "Rscript"
    shim.write_text(f"#!{sys.executable}\nimport sys\nsys.path[:0] = {[str(ROOT / 'tests'), str(ROOT / 'src')]!r}\n"
                    "from newpat_scientific.parallel import THREAD_LIMITS\n" + FAKE_R, encoding="utf-8")
    shim.chmod(0o755)
    for key in list(os.environ):
        if key.startswith("NEWPAT_") or key.startswith("SNP_FIXTURE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("CALLER_TEST_MARKERS", str(markers))
    monkeypatch.setenv("NEWPAT_EXPERIMENTAL_CALLER_OVERLAP", "1")
    monkeypatch.setenv("NEWPAT_EXECUTION_MODE", "auto")
    samples = []
    for i, sample in enumerate(("mother", "child"), 1):
        target = inputs / f"sample_{i:04d}.bam"
        shutil.copyfile(TRIO / "alignments" / (sample + ".bam"), target)
        samples.append({"id": sample, "kind": "bam", "path": str(target)})
    dnp = inputs / "dnp.tsv"
    snp = inputs / "snp.tsv"
    dnp.write_text("chr1\t10\t11\tAA\tGG\n")
    snp.write_text("chr\tpos\tref\talt\nchr1\t10\tA\tG\n")
    ref = str(TRIO / "reference/synthetic.fa")
    plan = {"schema_version": 1, "samples": samples, "steps": [
        {"id": "dnp", "workflow": "dnp-call", "inputs": {"reference": ref, "panel": str(dnp),
            "samples": [s["id"] for s in samples]}, "parameters": {"parallel": True}},
        *({"id": f"snp{i}", "workflow": "snp-call", "inputs": {"sample": s["id"],
            "reference": ref, "panel": str(snp)}, "parameters": {"mode": "bam"}} for i, s in enumerate(samples)),
        {"id": "dnp_contamination", "workflow": "contamination", "inputs": {"panel": str(dnp), "samples": [
            {"sample": "child", "step": "dnp", "output": "dnp-tables"},
            {"sample": "mother", "step": "dnp", "output": "dnp-tables"}]}, "parameters": {}},
    ]}
    run = tmp_path / "run"
    def start(*, cpus=4, memory=8192, mode="ordinary", overrides=None):
        document = tmp_path / "plan.json"
        document.write_text(json.dumps(plan))
        grant = fixed_execution_budget({"runtime": {"effective": {"cpus": cpus, "memory_mib": memory}}})
        env = {**os.environ, "NEWPAT_FIXED_RESOURCE_BUDGET": json.dumps(grant),
               "CALLER_TEST_MODE": mode, **(overrides or {})}
        with (tmp_path / "engine.log").open("w") as log:
            return subprocess.Popen([sys.executable, str(ROOT / "engine/main.py"), "execute-plan",
                                    "--plan", str(document), "--run-dir", str(run)], env=env, stdout=log, stderr=log)
    yield plan, run, markers, start
    for path in markers.glob("*.pid"):
        try:
            os.kill(int(path.read_text()), signal.SIGKILL)
        except ProcessLookupError:
            pass


def result(process, run):
    try:
        process.wait(timeout=25)
    except subprocess.TimeoutExpired:
        process.terminate()
        process.wait(timeout=12)
        pytest.fail("Engine did not finish in time")
    path = run / "workflow-state.json"
    assert path.is_file(), (run.parent / "engine.log").read_text()
    state = json.loads(path.read_text())
    assert state["exit_code"] == process.returncode, state
    return state


@pytest.mark.parametrize("dnp_parallel", [True, False])
def test_shared_budget_join_and_consumer_identity(experiment, dnp_parallel):
    plan, run, markers, start = experiment
    plan["steps"][0]["parameters"]["parallel"] = dnp_parallel
    state = result(start(cpus=3, mode="rendezvous", overrides={"NEWPAT_CALLER_BENCHMARK": "1"}), run)
    metrics = json.loads((run / "parallel/caller-metrics.json").read_bytes())
    assert metrics["scope"] == "engine-cgroup-at-plan-completion"
    assert metrics["memory_peak_bytes"] is None or metrics["memory_peak_bytes"] > 0
    assert state["status"] == "succeeded", state
    assert [s["status"] for s in state["steps"]] == ["succeeded"] * 4
    observed = {p.stem: json.loads(p.read_text()) for p in markers.glob("*.json")}
    assert set(observed) == {s["id"] for s in state["steps"]}
    assert len({item["NEWPAT_INPUT_INDEX_DIR"] for item in observed.values()}) == 1
    allocations = state["caller_overlap"]["allocations"]
    assert set(allocations) == {"dnp-call", "snp-call"}
    parent = json.loads(observed["dnp_contamination"]["NEWPAT_FIXED_RESOURCE_BUDGET"])
    for key in ("worker_ceiling", "cpu_limit", "memory_capacity_mib", "memory_budget_mib"):
        assert all(g[key] > 0 for g in allocations.values())
        assert sum(g[key] for g in allocations.values()) <= parent[key]
    callers = [s for s in state["steps"] if s["workflow"] in ("snp-call", "dnp-call")]
    assert state["execution_order"] == ["dnp", "dnp_contamination", "snp0", "snp1"]
    for step in callers:
        env = observed[step["id"]]
        grant = json.loads(env["NEWPAT_FIXED_RESOURCE_BUDGET"])
        assert grant == allocations[step["workflow"]]
        assert all(env[key] == "1" for key in THREAD_LIMITS)
    steps = {s["id"]: s for s in state["steps"]}
    downstream_start = datetime.fromisoformat(steps["dnp_contamination"]["started_utc"])
    assert all(datetime.fromisoformat(s["finished_utc"]) <= downstream_start for s in callers)
    request = json.loads((run / steps["dnp_contamination"]["request"]).read_text())
    artifacts = {a["sample"]: a["path"] for a in steps["dnp"]["artifacts"]["dnp-tables"]}
    assert [Path(s["path"]) for s in request["samples"]] == [run / artifacts[s] for s in ("child", "mother")]
    assert json.loads((run / steps["dnp"]["request"]).read_text())["parallel"] is dnp_parallel
    assert len(state["snp_summary"]) == 1 and (markers / "summary-once").is_file()
    with (run / state["snp_summary"][0]["genotypes"]["path"]).open() as table:
        assert next(csv.DictReader(table, delimiter="\t")) == {
            "chr": "chr1", "pos": "10", "REF": "A", "ALT": "G", "GT_mother": "0/1", "GT_child": "0/1"}


@pytest.mark.parametrize(("cpus", "overrides"), [
    (4, {"NEWPAT_EXPERIMENTAL_CALLER_OVERLAP": "0"}),
    (1, {}),
    (4, {"NEWPAT_EXECUTION_MODE": "serial"}),
    (4, {"NEWPAT_DNP_PILEUP_WORKERS": "2"}),
    (4, {"NEWPAT_MAX_WORKERS": "2"}),
    (4, {"NEWPAT_FIXED_RESOURCE_BUDGET": "{}"}),
])
def test_fallback_keeps_the_ordinary_plan(experiment, cpus, overrides):
    plan, run, _, start = experiment
    del plan["steps"][2:]
    state = result(start(cpus=cpus, overrides=overrides), run)
    assert state["status"] == "succeeded", state
    assert "caller_overlap" not in state
    dnp, snp = state["steps"]
    assert datetime.fromisoformat(dnp["finished_utc"]) <= datetime.fromisoformat(snp["started_utc"])


def test_default_mixed_plan_uses_one_grant_and_records_both_callers(experiment, monkeypatch):
    plan, run, _, start = experiment
    del plan["steps"][2:]
    monkeypatch.delenv("NEWPAT_EXPERIMENTAL_CALLER_OVERLAP")
    state = result(start(), run)
    assert state["status"] == "succeeded", state
    assert "caller_overlap" not in state
    dnp, snp = state["steps"]
    assert datetime.fromisoformat(dnp["finished_utc"]) <= datetime.fromisoformat(snp["started_utc"])
    grant = fixed_execution_budget({"runtime": {"effective": {"cpus": 4, "memory_mib": 8192}}})
    for step in (dnp, snp):
        report = json.loads((run / step["work_dir"] / "caller-coordination.json").read_bytes())
        assert report["interface"] == "caller-coordination-v1"
        assert report["workflow"] == step["workflow"] and report["step_id"] == step["id"]
        assert report["status"] == "succeeded" and report["exit_code"] == 0
        assert report["threads"] == THREAD_LIMITS
        assert json.loads(report["resources"]["NEWPAT_FIXED_RESOURCE_BUDGET"]) == grant
        assert report["commands"][-1] == {"stage": "r-execution", "exit_code": 0}


def test_extended_diagnostics_preserve_dnp_and_snp_phase_timings(experiment):
    plan, run, _, start = experiment
    del plan["steps"][2:]
    diagnostics = (run.parent / "telemetry").resolve()
    state = result(start(overrides={"NEWPAT_PERFORMANCE_DIR": str(diagnostics)}), run)
    assert state["status"] == "succeeded", state
    assert "caller_overlap" not in state
    phases = [json.loads(row) for row in (diagnostics / "phases.jsonl").read_text().splitlines()]
    completed = {event.get("workflow") for event in phases
                 if event.get("phase") == "output-validation" and event.get("event") == "end"}
    assert completed == {"dnp-call", "snp-call"}


def descendant_running(pid):
    status = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return bool(status.stdout.strip()) and not status.stdout.strip().startswith("Z")


@pytest.mark.parametrize("mode", ["failure-dnp", "failure-snp0", "cancel"])
def test_a_failed_or_cancelled_caller_stops_its_sibling_and_blocks_consumers(experiment, mode):
    _, run, markers, start = experiment
    process = start(cpus=2, mode=mode)
    if mode == "cancel":
        deadline = time.monotonic() + 12
        while len(list(markers.glob("*.pid"))) < 2 and process.poll() is None and time.monotonic() < deadline:
            time.sleep(.03)
        process.send_signal(signal.SIGTERM)
    state = result(process, run)
    assert "caller_overlap" in state, state
    records = {s["id"]: s for s in state["steps"]}
    if mode == "cancel":
        assert state["status"] == "cancelled" and state["exit_code"] == 143
        assert records["dnp"]["status"] == records["snp0"]["status"] == "cancelled"
    else:
        assert state["status"] == "failed" and state["exit_code"] == 17, state
        assert state["error"]["code"] == "execution.process"
        failed = mode.removeprefix("failure-")
        assert records[failed]["status"] == "failed"
        assert records["snp0" if failed == "dnp" else "dnp"]["status"] == "cancelled"
    assert records["snp1"]["status"] == records["dnp_contamination"]["status"] == "blocked"
    assert not (run / "steps/dnp_contamination").exists() and not (run / "snp_summary").exists()
    assert not any(s["artifacts"] for s in state["steps"])
    pids = [int(p.read_text()) for p in markers.glob("*.pid")]
    assert len(pids) == 2, state
    deadline = time.monotonic() + 3
    while any(map(descendant_running, pids)) and time.monotonic() < deadline:
        time.sleep(.05)
    assert not any(map(descendant_running, pids))


def test_failed_second_snp_retains_previously_validated_sample(experiment):
    _, run, markers, start = experiment
    state = result(start(cpus=2, mode="failure-snp1"), run)
    assert state["status"] == "failed" and state["exit_code"] == 17, state
    records = {s["id"]: s for s in state["steps"]}
    assert {name: s["status"] for name, s in records.items()} == {
        "dnp": "cancelled", "snp0": "succeeded", "snp1": "failed", "dnp_contamination": "blocked"}
    entry, = records["snp0"]["artifacts"]["snp-tables"]
    assert entry["sample"] == "mother"
    with (run / entry["path"]).open() as table:
        row, = csv.DictReader(table, delimiter="\t")
        assert (row["GT"], row["N_REF"], row["N_ALT"]) == ("0/1", "1", "1")
    assert not (markers / "summary-once").exists()
    assert not (run / "steps/dnp_contamination").exists()
