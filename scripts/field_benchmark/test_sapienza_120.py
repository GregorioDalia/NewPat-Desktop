"""PERF-23. Real kit, installed-output validation and ZIP, disposable clients and clock."""
import csv
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zipfile import ZipFile

import pytest

import field_benchmark as bench
import sapienza_120 as kit
from test_caller_comparison import installed_command
from test_field_benchmark import write
from test_single_60 import document
from test_windows_suite import field, archive
from newpat.scientific_options import effective_config, load_scientific_config


def _write_table(root, path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return dict(path=path.relative_to(root).as_posix(), sha256=bench.digest(path))


def _results(root, step, argv, fixture):
    kind = step["workflow"].split("-")[0]
    dnp = kind == "dnp"
    stable = Path(argv[argv.index("--fake-app") + 1]).name == "stable"
    overrides = [argv[i + 1] for i, flag in enumerate(argv) if flag == "--set"]
    settings = load_scientific_config(None, overrides)
    params = effective_config(settings, [step["workflow"]])[step["workflow"]]
    if stable and step["workflow"] not in settings:
        params["excluded_flags"] = 1796
    mask = params["excluded_flags"]
    base = root / "steps" / step["id"]
    out = base / "output"
    diagnostic = "--performance-diagnostics" in argv
    defect = fixture.defect if kind == fixture.kind and not stable else None
    if defect == "wrong-mask":
        params["excluded_flags"] = 1796
    if defect == "wrong-quality":
        params["min_base_quality"] += 1
    for target in (out / "scientific-settings.json", base / "work/effective-scientific-settings.json"):
        write(target, dict(workflow=step["workflow"], parameters=params))
    artifacts = step["artifacts"]
    alias = artifacts[kind + "-tables"][0]["sample"]
    rows, summaries, events = [], [], []
    action = fixture.action_qname if not stable and fixture.kind in (kind, "both") else None
    for i, start in enumerate((220021, 220046, 220058)):
        ref, alt = ("AA", "GG") if dnp else ("A", "G")
        locus = dict(chr="chr1", REF=ref, ALT=alt)
        locus.update(dict(pos1=start, pos2=start+1) if dnp else dict(pos=start))
        empty = dict(N_REF=0, N_ALT=0, N_Other=0, total_count="NA" if dnp else 0, GT="NA",
                     GL0=0 if dnp else "NA", GL1=0 if dnp else "NA", GL2=0 if dnp else "NA",
                     combined_bases="NA", combined_counts="NA", reads_discarded_for_indels="NA",
                     ratio_reads_discarded_for_indels="NA")
        if not dnp:
            empty["ratio"] = "NA"
        depth = 1 + int(i == 0 and mask == 1796 and fixture.supplementary)
        if i == 0 and (defect == "other-locus" or (defect == "late" and not diagnostic)
                       or (defect == "wrong-control" and mask == 1796)):
            depth += 1
        row = dict(locus, **dict(empty, N_REF=depth, total_count=depth, GT="0/0", combined_bases=ref,
                                 combined_counts=depth, GL0=-.01, GL1=-.71, GL2=-1.38))
        if not dnp:
            row["ratio"] = 1
        if dnp and fixture.placeholder and i == 2:
            row.update(empty)
            if stable:
                row.update(reads_discarded_for_indels=1, ratio_reads_discarded_for_indels=1)
            elif diagnostic:
                _write_table(root, base / "work/dnp-zero-depth.tsv", [
                    dict(chr="chr1", position=p) for p in range(start-1, start + (2 if defect == "gap" else 3))])
        if action and i == 1:
            reason = fixture.reason
            events.append(dict(sample="sample_0001", chr="chr1", pos1=start, pos2=start + dnp,
                               position=start-1, reason=reason, action=action))
            if action == "exclude_marker":
                row.update(empty)
            if defect == "residual":
                row["GL1"] = 1
            if defect == "group-change":
                row["N_REF"] += 1
            row["read_identity"] = f"{start-1}:{reason}:{action}"
            if defect == "wrong-event":
                events[-1]["position"] += 1
        elif action:
            row["read_identity"] = "NA"
        rows.append(row)
        summaries.append(dict(locus, GT_sample_0001="1/1" if defect == "summary" else row["GT"]))
    item = _write_table(root, out / "counts.tsv", rows)
    if dnp:
        item["native_name"] = "sample_0001"
    artifacts[kind + "-tables"] = [dict(item, sample=alias)]
    artifacts[kind + "-summary"]["genotypes"] = _write_table(root, out / "genotypes.tsv", summaries)
    artifacts["quality_warnings"] = []
    if not stable and defect != "unchecked":
        artifacts["read-identity-check"] = dict(schema_version=1, events=len(events))
    if events:
        artifacts["read-identity"] = _write_table(root, out / "read_identity.tsv", events)
        artifacts["quality_warnings"].append(dict(code="output.read_identity", sample=alias, marker=kind.upper(),
            excluded_markers=int(action == "exclude_marker"), partial_markers=int(action == "exclude_group"),
            missing_names=int(fixture.reason == "missing_qname"), message="privato"))
        if defect == "wrong-warning":
            artifacts["quality_warnings"][0]["partial_markers"] += 1


def emit(argv, env, fixture):
    def value(key):
        return argv[argv.index(key) + 1]

    both = value("--caller") == "both"
    experimental = env.get("NEWPAT_EXPERIMENTAL_CALLER_OVERLAP") == "1"
    if both:
        assert "--performance-diagnostics" not in argv and env["NEWPAT_CALLER_BENCHMARK"] == "1"
        argv = [arg for arg in argv if arg != "--versions"]
    with patch.dict(os.environ, env, clear=True):
        installed_command(argv)
    run = Path(value("--runs-dir")) / value("--run-name")
    record = bench.read(run / "run.json")
    record["resource_snapshot"]["runtime"]["effective"]["cpus"] = 4
    if fixture.oom:
        record["commands"][0]["container_diagnostics"] = {"owned": True, "state": {"oom_killed": True}}
    write(run / "run.json", record)
    root = run / "output/workflow"
    state = bench.read(root / "workflow-state.json")
    plan = bench.read(root / "plan.json")
    admitted = experimental and "caller_overlap" in state
    index = dict(path="/private-index.bai", bytes=800, action="generated")
    if experimental:
        item = {**index, "action": fixture.action}
        write(root / "parallel/caller-admission/decision.json", {
            "interface": "caller-overlap-admission-v1",
            "reason": "admitted" if admitted else "snp-estimate-exceeds-share",
            "alignment_indexes": {"snp_0001": item}, "snp_probes": {"snp_0001": {"index_seconds": .2}}})
    for step, definition in zip(state["steps"], plan["steps"], strict=True):
        dnp = step["workflow"] == "dnp-call"
        identifier = "dnp" if dnp else "snp_0001"
        old = f"steps/{step['id']}"
        target = "steps/" + identifier
        (root / old).rename(root / target)
        step["id"] = definition["id"] = identifier
        step["work_dir"] = target + "/work"
        step["artifacts"] = json.loads(json.dumps(step["artifacts"]).replace(old + "/", target + "/"))
        _results(root, step, argv, fixture)
        work = root / target / "work"
        acquisition = work / ("dnp-pileup.json" if dnp else "snp-acquisition.json")
        doc = bench.read(acquisition)
        if both:
            doc["external_indexes_used"] = False
            (doc["samples"][0] if dnp else doc)["alignment_index"] = {
                **index, "action": "reused" if experimental or not dnp else "generated"}
        else:
            doc.update(document(dnp, index))
        write(acquisition, {**doc, "assembly_bytes": 68, "assembly_seconds": .1})
        write(work / "input-validation.json", dict(reference_check=dict(reused=False, elapsed_seconds=4.5,
                                                                        cpu_seconds=1.2, readers=2)))
        if dnp:
            write(work / "dnp-blocks.json", dict(status="succeeded", index_seconds=.2, processing_seconds=.7,
                  index_block_scans=1, index_bytes=68, block_logical_bytes_read=80, block_read_seconds=.1,
                  repeated_qname_rows=fixture.repeated, qname_rows_by_sample={"privato": 1},
                  compatibility_reasons=["legacy-repeated-qname-within-position"] if fixture.repeated else []))
        elif "--performance-diagnostics" in argv and fixture.profile:
            fields = {p: dict(seconds=.25, rss_mib=100, calls=1, extra="privato") for p in kit.SNP_PHASES}
            write(work / "snp-profile.json", dict(schema_version=1, phases=fields))
    write(root / "plan.json", plan)
    state["plan_sha256"] = bench.digest(root / "plan.json")
    write(root / "workflow-state.json", state)


@pytest.fixture
def session(field, monkeypatch):
    opts, app, output = field
    opts.suite, opts.started = kit.suite.PERF23, 100
    (opts.data_dir / "second.bam").unlink()
    folder = output / "test"
    folder.mkdir(parents=True)
    state = SimpleNamespace(now=100, events=[], action="generated", repeated=0, oom=False, profile=True,
                            kind="snp", defect=None, action_qname=None, reason="repeated_qname",
                            supplementary=False, placeholder=False, probe="PASS", advance=0, timeout=None, interrupt=None, changed=None, hashes=0,
                            final_delay=0, probe_calls=0, cancelled=[], output=output, options=opts)
    timer = SimpleNamespace(monotonic=lambda: state.now)
    monkeypatch.setattr(kit, "time", timer)
    monkeypatch.setattr(bench, "time", timer)
    monkeypatch.setattr(kit.callers, "time", SimpleNamespace(perf_counter=lambda: state.now))
    monkeypatch.setattr(bench, "windows_runtime", lambda app, manifest: (None, manifest["runtime_image"]))
    original = bench.snapshot

    def snapshot(*a, **kwargs):
        state.hashes += 1
        if state.hashes == 2:
            state.now += state.final_delay
        return original(*a, **kwargs)

    def start(argv, **kwargs):
        _, reports = archive(output)
        assert all("comparison" not in report for report in reports.values())
        state.events.append(argv)
        n = len(state.events)
        if n == state.changed:
            (opts.data_dir / kit.suite.REFERENCE).write_bytes(b"changed")
        emit(argv, kwargs["env"], state)

        def wait(timeout):
            assert 0 < timeout <= 30
            if n == state.interrupt:
                raise KeyboardInterrupt
            if n == state.timeout:
                state.now = opts.started + kit.COMPUTE
                raise subprocess.TimeoutExpired(argv, timeout)
            state.now += (min(state.advance, 270) if n <= 16 else state.advance) or 1
            return 0
        return SimpleNamespace(wait=wait)

    def smoke(app, directory, *, deadline):
        assert deadline == opts.started + 6900
        return {"status": "PASS"}

    def probe(app, request, report, deadline):
        state.probe_calls += 1
        return {"status": state.probe, "delta_seconds": [1, 2]}

    monkeypatch.setattr(bench, "snapshot", snapshot)
    monkeypatch.setattr(kit.callers, "subprocess", SimpleNamespace(
        Popen=start, DEVNULL=-3, CREATE_NEW_PROCESS_GROUP=1, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(bench, "cancel_wave", lambda install, directory, jobs: state.cancelled.extend(jobs))
    monkeypatch.setattr(kit.suite_smoke, "run", smoke)
    monkeypatch.setattr(kit.io_probe, "compare_preparation", probe)
    state.run = kit.Session(opts, app, folder)
    return state


def test_complete_with_extension(session):
    status = session.run.execute()
    local = session.run.directory / "errore-locale.log"
    assert status == 0, local.read_text() if local.exists() else session.run.summary
    summary, reports = archive(session.output)
    assert session.probe_calls == 1 and session.hashes == 2 and summary["final_verification"]
    assert summary["planned_comparison_runs"] == len(session.events) == 26
    for cmd in session.events:
        record = bench.read(Path(cmd[cmd.index("--runs-dir") + 1]).parent / "report.json")
        assert record["signatures"]["tables"] and record["signatures"]["settings"]
    assert len({cmd[cmd.index("--runs-dir") + 1] for cmd in session.events}) == 26
    assert sum("--performance-diagnostics" in cmd for cmd in session.events) == 4
    assert summary["completed_scenarios"] == 3 and summary["extension"] == "ESEGUITO"
    for name in (kit.DNP, kit.SNP, kit.BOTH):
        trials = reports[name]["trials"]
        assert [(r["stage"], r["pair"], r["arm"]) for r in trials] == kit.schedule(name, 2 if name == kit.BOTH else 4)
    dnp = reports[kit.DNP]["trials"][1]["steps"][0]
    assert dnp["assembly_bytes"] == dnp["index_bytes"] == 68 and dnp["block_logical_bytes_read"] == 80
    snp = reports[kit.SNP]["trials"]
    assert snp[1]["steps"][0]["snp_profile"]["counts"]["calls"] == 1
    assert "snp_profile" not in snp[2]["steps"][0]
    modes = reports[kit.BOTH]
    assert set(modes["builds"]) == {"candidate"}
    assert all(r["worker_overlap_seconds"] > 0 and r["admission_index_seconds"] == .2
               for r in modes["trials"] if r["arm"] == "overlap")
    assert set(modes["comparison"]["pairs"][0]) == {
        "pair", "ordinary_seconds", "overlap_seconds", "delta_seconds", "delta_percent"}


@pytest.mark.parametrize("advance,probe", [(270, 1), (400, 0)])
def test_drops_only_whole_optional_blocks(session, advance, probe):
    session.advance = advance
    assert session.run.execute() == 0
    summary, reports = archive(session.output)
    assert session.probe_calls == probe and len(session.events) == summary["planned_comparison_runs"] == 22
    assert summary["extension"] == "TEMPO_INSUFFICIENTE" and reports[kit.SNP]["rounds"] == 2


@pytest.mark.parametrize("defect", ["oom", "restored", "reused", "changed", "different", "final", "interrupt"])
def test_failed_checks_never_leave_comparisons(session, defect):
    if defect == "oom":
        session.oom = True
    elif defect == "changed":
        session.changed = 3
    elif defect == "different":
        session.probe = "DATI_DIVERSI"
    elif defect == "final":
        session.final_delay = 7200
    elif defect == "interrupt":
        session.interrupt = 3
    else:
        session.action = defect
    assert session.run.execute() == 1
    summary, reports = archive(session.output)
    assert not summary["final_verification"]
    assert summary["status"] == {"interrupt": "INTERROTTO", "final": "TEMPO_ESAURITO"}.get(defect, "FAIL")
    assert all("comparison" not in report and report["status"] != "PASS" for report in reports.values())
    if defect == "oom":
        assert summary["reason"] == "MEMORIA_INSUFFICIENTE"
    if defect == "interrupt":
        assert session.cancelled == ["paired-1-stable"]


@pytest.mark.parametrize("index", [1, 12, 21, 24])
def test_deadline_stops_only_active_job_no_partial_pairs(session, index):
    session.timeout = index
    assert session.run.execute() == 1
    summary, reports = archive(session.output)
    assert summary["status"] == "TEMPO_ESAURITO" and len(session.events) == index
    assert len(session.cancelled) == 1 and session.hashes == 2
    assert all("comparison" not in report for report in reports.values() if report["status"] != "PASS")
    if index == 24:
        assert reports[kit.SNP]["status"] != "PASS"


@pytest.mark.parametrize("defect", ["ambiguous", "fallback", "profile"])
def test_diagnostics_do_not_qualify_unproven_comparisons(session, defect):
    if defect == "ambiguous":
        session.repeated = 1
    if defect == "fallback":
        (session.options.data_dir / kit.suite.PRIMARY).write_bytes(b"fallback")
    if defect == "profile":
        session.profile = False
    assert session.run.execute() == 1
    summary, reports = archive(session.output)
    assert summary["status"] == "CONFRONTO_INCOMPLETO"
    invalid = {"ambiguous": [kit.DNP, kit.BOTH], "fallback": [kit.BOTH], "profile": [kit.SNP]}[defect]
    for key in invalid:
        assert "comparison" not in reports[key] and summary["scenarios"][key]["reason"]


def test_supervisor_bounds_an_unresponsive_worker(monkeypatch):
    monkeypatch.setattr(kit, "time", SimpleNamespace(monotonic=lambda: 50))
    process = Mock()
    process.wait.side_effect = [subprocess.TimeoutExpired("worker", 10), 1]
    assert kit.wait_worker(process, 60) == 1
    process.kill.assert_called_once_with()
    assert process.wait.call_args_list[0].kwargs["timeout"] == 10


def test_mode_requires_actual_worker_overlap_and_complete_settings():
    rows = [dict(stage=s, pair=p, arm=a, status="PASS", wall_seconds=4, performance_diagnostics=False,
                 decision="ordinary" if a == "ordinary" else "admitted", overlap_seconds=int(a == "overlap"),
                 worker_overlap_seconds=0) for s, p, a in kit.schedule(kit.BOTH, 2)]
    assert kit._mode_summary(rows) is None
    dnp = {"signatures": {"tables": {"dnp": "a"}, "settings": {"dnp": {"depth": 42}}}}
    snp = {"signatures": {"tables": {"snp": "b"}, "settings": {"snp": {"depth": 42}}}}
    with pytest.raises(ValueError, match="parametri"):
        kit._check_combined({"tables": {"dnp": "a", "snp": "b"}, "settings": {"dnp": {"depth": 42}}},
                            {kit.DNP: dnp, kit.SNP: snp})


def test_real_supervisor_retains_checkpoint_on_stalled_child(session):
    checkpoint = session.run.checkpoint()
    previous = checkpoint.read_bytes()
    with subprocess.Popen([kit.sys.executable, "-I", "-c", "import time; time.sleep(20)"]) as child:
        assert kit.wait_worker(child, session.now + .15) == 1
        assert child.poll() is not None
    assert checkpoint.read_bytes() == previous
    summary, reports = archive(session.output)
    assert summary["status"] == "IN_CORSO" and not reports


def test_supervised_isolated_worker_publishes_invalid_preflight(session):
    # This subprocess runs the actual -I entry point without a patched clock.
    import time
    options = session.options
    options.started = time.monotonic()
    options.baseline = options.data_dir / "missing.json"
    assert kit.supervise(options, session.run.app, session.output / "invalid") == 1
    summary, reports = archive(session.output / "invalid")
    assert summary["status"] == "FAIL" and not reports and not summary["final_verification"]


def test_admission_is_symmetric_and_uses_conservative_observed_pair_time():
    rows = [dict(stage="paired", pair=1, arm=a, status="PASS", wall_seconds=t)
            for a, t in (("stable", 320), ("candidate", 180))]
    assert kit.estimate(kit.SNP, 4, rows) == 1050
    rows[0]["wall_seconds"], rows[1]["wall_seconds"] = 180, 320
    assert kit.estimate(kit.SNP, 4, rows) == 1050


def test_no_admission_for_unaffordable_block(session):
    session.now = session.options.started + kit.COMPUTE - 900
    assert session.run.execute() == 1
    summary, reports = archive(session.output)
    assert summary["status"] == "TEMPO_ESAURITO" and not reports and not session.events


def _defaults(session):
    session.options.suite = kit.suite.DEFAULTS
    session.run = kit.Session(session.options, session.run.app, session.run.directory)


def test_defaults_cross_check_both_masks_without_timing_the_controls(session):
    _defaults(session)
    session.supplementary = True
    session.kind = "both"
    session.action_qname = "exclude_marker"
    session.repeated = 1
    session.placeholder = True
    assert session.run.execute() == 0
    summary, reports = archive(session.output)
    assert summary["protocol"] == kit.suite.DEFAULTS
    assert summary["completed_scenarios"] == 2 and session.probe_calls == 0
    assert summary["planned_comparison_runs"] == len(session.events) == 24
    assert set(reports) == {kit.DNP, kit.SNP}
    for cmd in session.events:
        control = cmd[cmd.index("--run-name") + 1].startswith("filter-control-")
        assert ("--set" in cmd) is control
    for name, report in reports.items():
        scenario = summary["scenarios"][name]
        checks = scenario["scientific_checks"]
        assert checks["markers"] == 3 and checks["filter_changes"] == 1
        assert checks["identity_changes"] == checks["legacy_identity_changes"] == 1
        assert checks["zero_depth_changes"] == checks["legacy_zero_depth_changes"] == int(name == kit.DNP)
        assert checks["changed_markers"] == 2 + (name == kit.DNP)
        assert report["comparison_scope"] == "user-defaults"
        assert "analysis" not in scenario and "candidate_faster" not in report["comparison"]
        assert len(report["comparison"]["pairs"]) == 4
        trials = report["trials"]
        assert [(r["stage"], r["pair"], r["arm"]) for r in trials] == kit.schedule(name, 4, defaults=True)
        assert [r["excluded_flags"] for r in trials[:4]] == [1796, 3844, 3844, 1796]
        for trial in trials[4:]:
            assert trial["excluded_flags"] == (1796 if trial["arm"] == "stable" else 3844)
    with ZipFile(session.run.directory / "NewPat-Benchmark.zip") as z:
        assert "Tempo percepito" in z.read("LEGGIMI.txt").decode()
        data = b"".join(z.read(name) for name in z.namelist())
        assert all(secret not in data for secret in (b"sample_0001", b"220046", b"read_identity.tsv", b"chr1"))


@pytest.mark.parametrize("kind", ["dnp", "snp"])
@pytest.mark.parametrize("action,reason", [("exclude_group", "repeated_qname"),
                                            ("exclude_marker", "missing_qname"),
                                            ("exclude_marker", "repeated_qname")])
def test_matched_comparison_requires_equivalent_results(session, kind, action, reason):
    session.kind, session.action_qname, session.reason = kind, action, reason
    session.repeated = int(kind == "dnp" and reason == "repeated_qname")
    assert session.run.execute() == int(action == "exclude_marker")
    summary, reports = archive(session.output)
    name = "primary-" + kind
    assert all(r["excluded_flags"] == 3844 for report in reports.values() for r in report["trials"])
    assert all(cmd.count("--set") == (2 if "both" in cmd else 1) for cmd in session.events)
    assert reports[name]["comparison_scope"] == "matched-filters"
    scenario = summary["scenarios"][name]
    checks = scenario["scientific_checks"]
    assert checks["excluded_markers"] == checks["identity_changes"] == int(action == "exclude_marker")
    assert checks["partial_markers"] == int(action == "exclude_group")
    assert checks["missing_names"] == int(reason == "missing_qname")
    for row in reports[kit.BOTH]["trials"]:
        assert row["read_identity"][kind]["excluded_markers"] == checks["excluded_markers"]
    if action == "exclude_marker":
        assert scenario["reason"] == "RISULTATI_NON_EQUIVALENTI"
        assert "analysis" not in scenario and "comparison" not in reports[name]
    else:
        assert scenario["status"] == "PASS" and reports[name]["comparison"]["pairs"]


@pytest.mark.parametrize("defect", ["wrong-mask", "wrong-quality", "unchecked", "summary", "residual",
                                    "wrong-control", "wrong-warning", "wrong-event", "other-locus", "late",
                                    "group-change", "gap"])
def test_scientific_discrepancy_invalidates_even_previous_pairs(session, defect):
    if defect == "wrong-control":
        _defaults(session)
    if defect == "gap":
        session.kind = "dnp"
        session.placeholder = True
    session.defect = defect
    if defect not in ("unchecked", "gap"):
        session.action_qname = "exclude_group" if defect == "group-change" else "exclude_marker"
    assert session.run.execute() == 1
    summary, reports = archive(session.output)
    assert summary["status"] == "FAIL" and not summary["final_verification"]
    assert not any("comparison" in report for report in reports.values())
    assert all("analysis" not in s for s in summary["scenarios"].values())


def test_complete_zero_depth_window_is_a_scientific_change_not_equivalent_work(session):
    session.placeholder = True
    assert session.run.execute() == 1
    summary, reports = archive(session.output)
    dnp = summary["scenarios"][kit.DNP]
    assert dnp["scientific_checks"]["zero_depth_changes"] == 1
    assert dnp["reason"] == "RISULTATI_NON_EQUIVALENTI" and "comparison" not in reports[kit.DNP]
    assert reports[kit.SNP]["status"] == "PASS"


@pytest.mark.parametrize("filename", ["output/counts.tsv", "work/effective-scientific-settings.json",
                                      "output/read_identity.tsv"])
def test_rechecks_private_results_after_last_pair(session, monkeypatch, filename):
    finish = session.run.verify

    def change():
        step = next(session.run.directory.glob("primary-dnp/warmup-*/runs/*/output/workflow/steps/dnp"))
        (step / filename).write_bytes(b"edited")
        finish()

    monkeypatch.setattr(session.run, "verify", change)
    assert session.run.execute() == 1
    summary, reports = archive(session.output)
    assert summary["status"] == "FAIL" and not any("comparison" in report for report in reports.values())


@pytest.mark.parametrize("when", [0, 3])
def test_check_free_space_before_start_and_every_launch(session, monkeypatch, when):
    def usage(path):
        return SimpleNamespace(free=kit.CHECKPOINT_RESERVE - 1 if len(session.events) >= when else 2**30)

    monkeypatch.setattr(kit.shutil, "disk_usage", usage)
    assert session.run.execute() == 1 and len(session.events) == when
    summary, reports = archive(session.output)
    assert summary["reason"] == "SPAZIO_INSUFFICIENTE" and summary["status"] == "FAIL"
    assert not any("comparison" in r for r in reports.values())


def test_disk_fills_during_last_zip_retains_last_verified_checkpoint(session, monkeypatch):
    save = kit.write_archive
    previous = []

    def interrupted(directory, summary, reports):
        if summary["status"] == "PASS":
            previous.append((directory / "NewPat-Benchmark.zip").read_bytes())
            raise OSError(kit.errno.ENOSPC, "disk full")
        return save(directory, summary, reports)

    monkeypatch.setattr(kit, "write_archive", interrupted)
    assert session.run.execute() == 1
    assert session.run.summary["reason"] == "SPAZIO_INSUFFICIENTE"
    assert previous == [(session.run.directory / "NewPat-Benchmark.zip").read_bytes()]
    summary, reports = archive(session.output)
    assert summary["status"] == "IN_CORSO" and not summary["final_verification"]
    assert not any("comparison" in r for r in reports.values())


def test_timeout_during_filter_control_never_qualifies_defaults(session):
    _defaults(session)
    session.timeout = 4
    assert session.run.execute() == 1
    summary, reports = archive(session.output)
    assert session.cancelled == ["filter-control-0-candidate"]
    assert summary["status"] == "TEMPO_ESAURITO" and summary["completed_scenarios"] == 0
    assert "comparison" not in reports[kit.DNP]
