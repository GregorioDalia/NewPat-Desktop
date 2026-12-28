import argparse
import json
import os
from pathlib import Path
import sys

import caller_comparison as compare
import field_benchmark as bench
from test_field_benchmark import __version__, check_plan, fake_cli, verify_run, write


def installed_command(argv):
    """Extend the disposable installed CLI's artifacts with actual scheduling evidence."""
    fake_cli(argv)
    def value(key):
        return argv[argv.index(key) + 1]
    samples = [(argv[i + 1], Path(argv[i + 2])) for i, flag in enumerate(argv) if flag == "--sample"]
    marker = samples[0][1].read_bytes()
    run = Path(value("--runs-dir")) / value("--run-name")
    root = run / "output/workflow"
    requested = os.environ.get("NEWPAT_EXPERIMENTAL_CALLER_OVERLAP") == "1"
    versions = "--versions" in argv
    if versions:
        assert not requested and "NEWPAT_CALLER_BENCHMARK" not in os.environ
    else:
        assert os.environ["NEWPAT_CALLER_BENCHMARK"] == "1"
    fixed = {"cpu_limit": 4, "worker_ceiling": 4, "memory_capacity_mib": 6144, "memory_budget_mib": 4915,
             "memory_reserve_fraction": .2}
    if requested and marker == b"different-budget":
        fixed.update(worker_ceiling=1, cpu_limit=1)
    admitted = requested and fixed["worker_ceiling"] > 1 and marker != b"fallback"
    grant = dict(worker_ceiling=2, cpu_limit=2, memory_capacity_mib=3072, memory_budget_mib=2457) if admitted else fixed
    state, plan = (bench.read(root / name) for name in ("workflow-state.json", "plan.json"))
    for i, (step, definition) in enumerate(zip(state["steps"], plan["steps"], strict=True)):
        kind = step["workflow"].split("-")[0]
        start = i if admitted else 3 * i
        step.update(work_dir=f"steps/{i}/work", started_utc=f"2026-11-28T12:00:{start:02}+00:00",
                    finished_utc=f"2026-11-28T12:00:{start + 3:02}+00:00")
        artifacts = step["artifacts"]
        rows = artifacts[kind+"-tables"]
        definition["inputs"].update({"samples": [s for s, _ in samples]} if kind == "dnp" else {"sample": rows[0]["sample"]})
        artifacts[kind + "-summary"] = {"genotypes": rows[0]}
        work = root / step["work_dir"]
        log = work / "parallel/worker.jsonl"
        worker = {"workers": 1, "tasks": 1, "label": "work", "pid": 42, "coordinator_pid": 42, **grant}
        # Two blocks on the same worker both use task index one.
        events = []
        for offset in (0, 1):
            events.append({"event": "plan", **worker})
            events.extend({"event": action, "observed_at_unix": start + offset + delay,
                           "task_index": 1, **worker} for action, delay in (("task-start", 0), ("task-end", 1)))
        if marker == b"incomplete-workers" or (marker == b"partial-workers" and admitted and kind == "snp"):
            events.pop()
        log.parent.mkdir(parents=True)
        log.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
        metric = "dnp-pileup.json" if kind == "dnp" else "snp-acquisition.json"
        indexes = ({"samples": [{"alignment_index": {"action": "generated"}} for _ in samples]}
                   if kind == "dnp" else {"alignment_index": {"action": "reused"}})
        if marker == b"restored-caller" and kind == "dnp":
            indexes["samples"][0]["alignment_index"]["action"] = "restored"
        if versions:
            indexes["external_indexes_used"] = False
            for n, sample in enumerate(indexes["samples"] if kind == "dnp" else [indexes]):
                idx = sample["alignment_index"]
                if value("--caller") == "snp":
                    idx["action"] = "generated"
                seq = n if kind == "dnp" else [item[0] for item in samples].index(rows[0]["sample"])
                idx.update(path=f"/private-run/index-{seq}.bai", bytes=800)
                if marker == b"unexplained":
                    idx["action"] = "reused"
        write(work / metric, {**indexes, "alignment_index_seconds": .2 if kind == "dnp" else .01,
                              "parallel": {"workers": 1, "observed_max_processes": 1},
                              "processes": [{"started_at_unix": start, "finished_at_unix": start + .75}]})
    if len(samples) > 1 and value("--caller") != "dnp":
        table = root / "merged.tsv"
        table.write_bytes(b"changed" if requested and marker == b"wrong-merged" else b"merged")
        state["snp_summary"] = [{"samples": [alias for alias, _ in samples],
                                 "genotypes": {"path": table.name, "sha256": bench.digest(table)}}]
    if admitted:
        state["caller_overlap"] = {"allocations": {kind: grant for kind in ("dnp-call", "snp-call")}}
        write(root / "parallel/caller-admission/decision.json", {
            "reason": "admitted", "admission_seconds": .2,
            "alignment_indexes": {"a": {"source": str(samples[0][1]),
                                        "action": "restored" if marker == b"restored-probe" else "generated"}},
            "snp_probes": {"1": {"index_started_seconds": .01, "index_seconds": .15, "path": str(samples[0][1])},
                           "2": {"index_started_seconds": .02, "index_seconds": .12},
                           "unrelated": {"index_seconds": .1}},
            "site_samples": {"dnp-call": 256, "snp-call": 64},
            "snp_task_estimates_mib": {"snp_a": 910, "snp_b": 812}})
    elif requested and marker == b"fallback":
        write(root / "parallel/caller-admission/decision.json", {
            "reason": "snp-estimate-exceeds-share",
            "snp_probes": {"1": {"index_started_seconds": True, "index_seconds": .1},
                           "2": {"index_started_seconds": -1, "index_seconds": "invalid"}}})
    write(root / "plan.json", plan)
    state["plan_sha256"] = bench.digest(root / "plan.json")
    write(root / "workflow-state.json", state)
    env = {"NEWPAT_FIXED_RESOURCE_BUDGET": json.dumps(fixed), "NEWPAT_CALLER_BENCHMARK": "1"}
    if versions:
        del env["NEWPAT_CALLER_BENCHMARK"]
    peak_available = admitted or marker == b"partial-workers"
    write(root / "parallel/caller-metrics.json", {"scope": "engine-cgroup-at-plan-completion",
                                                  "memory_peak_bytes": 1750 * 2**20 if peak_available else None})
    if requested:
        env["NEWPAT_EXPERIMENTAL_CALLER_OVERLAP"] = "1"
    write(run / "work/engine-compose.json", {"services": {"scientific": {"environment": env}}})
    record = bench.read(run / "run.json")
    record["execution_options"]["performance_diagnostics"] = "--performance-diagnostics" in argv
    record["runtime"]["engine"] = {"experimental_caller_overlap": "fixed-grant-caller-overlap-v1"}
    record["resource_budget"] = fixed
    record["resource_snapshot"] = {
        "host": {"memory_mib": 16384, "effective_memory_mib": 12288, "available_memory_mib": 7123},
        "runtime": {"configured": {"memory_mib": 6400}, "effective": {"memory_mib": 6144},
                    "config_path": value("--fake-app")}, "suggested": {"memory_mib": 6144}}
    if marker != b"missing-queue":
        record["concurrent_execution"] = {"participants_at_admission": 2 if marker == b"shared" else 1,
                                           "waited": requested and marker == b"waited"}
    if versions:
        manifest = bench.read(bench.manifest_path(Path(value("--fake-app"))))
        record["source"]["newpat_version"] = manifest["version"]
        record["runtime"]["image_id"] = manifest["runtime_image"]
        record["resource_snapshot"]["runtime"]["effective"]["cpus"] = 4
        if manifest["version"] == "1.0.0" and marker == b"other-settings":
            for name in ("work/effective-scientific-settings.json", "output/scientific-settings.json"):
                path = root / "steps/0" / name
                settings = bench.read(path)
                settings["parameters"]["max_depth"] = 8000
                write(path, settings)
        if manifest["version"] == "1.0.0" and marker == b"wrong-output":
            (root / state["steps"][0]["artifacts"][state["steps"][0]["workflow"].split("-")[0]+"-tables"][0]["path"]).write_bytes(b"edited")
    write(run / "run.json", record)


if __name__ == "__main__":
    installed_command(sys.argv[1:])
    sys.exit(0)

import pytest


@pytest.mark.parametrize(("marker", "status"), [
    (b"example", "PASS"), (b"different-budget", "BUDGET_DIFFERENTI"), (b"wrong-merged", "FAIL"),
    (b"restored-caller", "FAIL"), (b"restored-probe", "FAIL"),
    (b"fallback", "CONFRONTO_INCOMPLETO"), (b"waited", "CONFRONTO_INCOMPLETO"),
    (b"shared", "CONFRONTO_INCOMPLETO"), (b"missing-queue", "CONFRONTO_INCOMPLETO"),
    (b"incomplete-workers", "PASS"), (b"partial-workers", "PASS"),
])
def test_installed_comparison_validates_real_command_records_and_output_bytes(
        tmp_path, monkeypatch, capsys, marker, status):
    app = tmp_path / "install"
    app.mkdir()
    (app / "pyproject.toml").write_text(f'version = "{__version__}"', encoding="utf-8")
    commit = "a" * 40
    write(bench.manifest_path(app), {"version": __version__, "source_commit": commit})
    write(app / "release.json", {"source_git": {"commit": commit}})
    cli = [sys.executable, str(Path(__file__).resolve()), "--fake-app", str(app), "--fake-backend", "wsl"]
    install = bench.Installation(app, cli, "wsl", commit, "sha256:" + "b" * 64, [], __version__)
    monkeypatch.setattr(bench, "installation", lambda *_: (install, verify_run, check_plan))
    # Even if the developer's shell opted in, the ordinary arm must strip the flag.
    monkeypatch.setenv("NEWPAT_EXPERIMENTAL_CALLER_OVERLAP", "1")
    for name in ("first private.bam", "second private.bam", "ref.fa", "ref.fa.fai", "dnp.tsv", "snp.tsv"):
        (tmp_path / name).write_bytes(marker if name.startswith("first") else b"input")
    options = argparse.Namespace(bam=[tmp_path / "first private.bam", tmp_path / "second private.bam"],
        reference=tmp_path / "ref.fa", dnp_panel=tmp_path / "dnp.tsv", snp_panel=tmp_path / "snp.tsv",
        first="overlap", rounds=2)
    output = tmp_path / "sessions"
    code = compare.run(options, app, output)
    console = capsys.readouterr().out
    session, = output.iterdir()
    report = bench.read(session / "report.json")
    assert str(tmp_path) not in json.dumps(report) and "first private" not in json.dumps(report)
    assert (code == 0) == (status == "PASS")
    assert report["status"] == status
    assert console.splitlines()[-1] == f"{status} · {session / 'report.json'}"
    if status == "FAIL":
        restored = marker.startswith(b"restored-")
        assert "comparison" not in report and len(report["trials"]) == (1 if restored else 2)
        assert "measurement_coverage" not in report and "misure complete" not in console
        reason = "index from another experiment" if restored else "tabelle scientifiche"
        assert reason in (session / "errore-locale.log").read_text(encoding="utf-8")
        return
    assert len(report["signatures"]["tables"]) == 8
    assert report["inputs_unchanged"] is True
    assert report["version"] == __version__ and report["commit"] == commit
    coverage = report["measurement_coverage"]
    assert coverage["trials"] == 6
    assert f"Esito del confronto · {status}" in console
    if marker == b"partial-workers":
        peak_status, peaks = "complete", 6
    elif marker in (b"fallback", b"different-budget"):
        peak_status, peaks = "unavailable", 0
    else:
        peak_status, peaks = "partial", 3
    assert report["memory_peak_status"] == ("complete" if peaks == 6 else "incomplete")
    assert coverage["memory_peak"] == {"status": peak_status, "complete": peaks, "missing": 6 - peaks}
    assert f"Picco di memoria del motore · misure complete {peaks}/6 · assenti {6 - peaks}" in console
    if marker == b"incomplete-workers":
        worker_status, exact, lower, missing = "unavailable", 0, 0, 6
    elif marker == b"partial-workers":
        worker_status, exact, lower, missing = "partial", 3, 3, 0
    else:
        worker_status, exact, lower, missing = "complete", 6, 0, 0
    assert coverage["worker_overlap"] == {"status": worker_status, "complete": exact,
                                          "lower_bounds": lower, "missing": missing}
    assert (f"Simultaneità dei processi · misure complete {exact}/6"
            f" · solo limite inferiore {lower} · assenti {missing}") in console
    assert report["preparation_seconds"] >= 0
    for trial in report["trials"]:
        assert trial["host_limits"]["effective_memory_mib"] == 12288
        assert trial["vm_configured"]["memory_mib"] == 6400
        assert trial["vm_suggested"]["memory_mib"] == trial["vm"]["memory_mib"] == 6144
        admitted = trial["decision"] == "admitted"
        complete = marker != b"incomplete-workers" and not (marker == b"partial-workers" and admitted)
        assert trial["worker_records_complete"] == complete
        assert trial["phases"]["0"]["alignment_index_actions"] == {"generated": 2}
        assert trial["phases"]["0"]["alignment_index_seconds"] == .2
        assert trial["phases"]["1"]["alignment_index_actions"] == {"reused": 1}
        assert trial["phases"]["1"]["alignment_index_seconds"] == .01
        assert trial["phases"]["0"]["r_tasks_observed_max"] == 1
        assert trial["phases"]["0"]["r_task_records_complete"] == (marker != b"incomplete-workers")
        assert trial["worker_overlap_seconds"] == (None if marker == b"incomplete-workers" else int(admitted))
        assert trial["cgroup_peak_mib"] == (1750 if admitted or marker == b"partial-workers" else None)
        timings = trial["admission_index_timings"]
        if trial["decision"] == "ordinary" or trial["budget"]["worker_ceiling"] == 1:
            assert timings == {}
        elif trial["decision"] == "fallback":
            assert timings == {"1": {"index_started_seconds": None, "index_seconds": .1},
                               "2": {"index_started_seconds": None, "index_seconds": None}}
        if admitted:
            assert timings == {"1": {"index_started_seconds": .01, "index_seconds": .15},
                               "2": {"index_started_seconds": .02, "index_seconds": .12}}
            assert trial["workload"]["largest_snp_task_mib"] == 910
            assert trial["workload"]["site_samples"]["dnp-call"] == 256
            assert trial["admission_seconds"] == .2
    assert [(t["stage"], t["pair"], t["mode"]) for t in report["trials"]] == [
        ("first-access", 0, "overlap"), ("warmup", 0, "ordinary"), ("paired", 1, "overlap"),
        ("paired", 1, "ordinary"), ("paired", 2, "ordinary"), ("paired", 2, "overlap")]
    assert len(report["comparison"]["pairs"]) == 2
    if status in {"BUDGET_DIFFERENTI", "CONFRONTO_INCOMPLETO"}:
        assert all(pair["change_percent"] is None for pair in report["comparison"]["pairs"])
        assert report["comparison"]["median_paired_change_percent"] is None
        contended = marker in (b"waited", b"shared", b"missing-queue")
        assert report["comparison"]["all_pairs_isolated"] == (not contended)
        assert all(t["decision"] == ("admitted" if contended else "fallback")
                   for t in report["trials"] if t["mode"] == "overlap")
    else:
        assert all(t["decision"] == "admitted" and t["overlap_seconds"] == 2
                   for t in report["trials"] if t["mode"] == "overlap")
        assert all(not t["overlap_seconds"] for t in report["trials"] if t["mode"] == "ordinary")
        assert isinstance(report["comparison"]["median_paired_change_percent"], float)


def test_positive_lower_bound_is_partial_evidence_even_without_complete_measurements():
    rows = [{"worker_records_complete": False, "worker_overlap_seconds": seconds, "cgroup_peak_mib": None}
            for seconds in (.25, None)]
    assert compare.measurement_coverage(rows)["worker_overlap"] == {
        "status": "partial", "complete": 0, "lower_bounds": 1, "missing": 1}


def test_pairs_compare_elapsed_time_and_never_combine_unequal_grants():
    def row(mode, pair, seconds, budget):
        return {"stage": "paired", "mode": mode, "pair": pair, "wall_seconds": seconds,
                "admitted_alone_without_wait": True, "budget": {"worker_ceiling": budget},
                "decision": "ordinary" if mode == "ordinary" else "admitted"}
    rows = [row("ordinary", 1, 100, 4), row("overlap", 1, 80, 4),
            row("overlap", 2, 60, 4), row("ordinary", 2, 100, 4)]
    assert compare.summarize(rows)["median_paired_change_percent"] == pytest.approx(-30)
    rows[1]["decision"] = "fallback"
    assert compare.summarize(rows)["pairs_with_overlap"] == 1
    assert compare.summarize(rows)["median_paired_change_percent"] is None
    rows[1]["decision"] = "admitted"
    rows[-1]["budget"]["worker_ceiling"] = 2
    result = compare.summarize(rows)
    assert not result["comparable"] and result["median_paired_change_percent"] is None
    assert result["pairs"][1]["change_percent"] is None
    rows[-2]["budget"]["worker_ceiling"] = 2
    result = compare.summarize(rows)
    assert all(pair["same_budget"] for pair in result["pairs"])
    assert result["median_paired_change_percent"] is None


def test_snapshot_detects_same_size_input_replacement_before_the_next_read(tmp_path):
    bam = tmp_path / "a.bam"
    bam.write_bytes(b"first")
    before = compare.input_stamps({"sample": bam})
    other = tmp_path / "replacement"
    other.write_bytes(b"other")
    other.replace(bam)
    assert compare.input_stamps({"sample": bam}) != before


def test_kit_dispatches_installed_comparison_and_delegates_the_default(tmp_path, monkeypatch):
    import importlib.util
    kit = Path(__file__).resolve().parents[1] / "field_kit/avvia_kit.py"
    spec = importlib.util.spec_from_file_location("kit_dispatch", kit)
    dispatcher = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    spec.loader.exec_module(dispatcher)
    monkeypatch.setattr(dispatcher.avvio, "run", lambda opts: 23)
    assert dispatcher.main(["--app", str(tmp_path)]) == 23
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(dispatcher.avvio, "read_identity", lambda app: None)
    calls = []
    monkeypatch.setattr(compare, "run", lambda *args: calls.append(args) or 7)
    args = ["--app", str(tmp_path), "--bam", "a.bam", "--bam=b.bam", "--reference", "ref.fa",
            "--dnp-panel", "dnp", "--snp-panel", "snp", "--output", str(tmp_path)]
    assert dispatcher.main(args) == 7
    options, app, output = calls[0]
    assert (options.bam, options.rounds, options.first) == ([Path("a.bam"), Path("b.bam")], 3, "ordinary")
    assert app == output == tmp_path.resolve()
