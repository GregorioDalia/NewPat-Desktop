"""Exercise the field runner and its actual installed-output checker on a disposable command client."""
import argparse
import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import field_benchmark as bench
from measurements import _acquisition_costs, read_run_metrics

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts/acceptance")]
from installed_workflows import check_plan
from installed_suite import verify_run
from newpat import __version__
from newpat.experiments.tracking import project_evidence


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


def sample(i):
    timestamp = f"2026-11-28T12:00:{i:02d}+00:00"
    proc = {"pid": 2, "start_time_ticks": 1, "name": "samtools", "user_cpu_ticks": i, "system_cpu_ticks": 0}
    cgroup = {"cpu": {"usage_usec": 1000000*i}, "memory_events": {"oom_kill": 0},
              "io_devices": [{"device": "8:0", "rbytes": 100*i, "wbytes": 10*i}]}
    return {"observed_utc": timestamp, "elapsed_seconds": i, "proc": {"available": True, "processes": [proc]},
            "cgroup": cgroup}


def fake_cli(argv):
    """Produce genuine-format manifests, scientific artifacts and optionally a deliberate discrepancy."""
    def value(flag):
        return argv[argv.index(flag)+1]

    name = value("--run-name")
    mode = value("--execution-mode")
    run = Path(value("--runs-dir")) / name
    root = run / "output/workflow"
    aliases = [(argv[i+1], Path(argv[i+2])) for i, arg in enumerate(argv) if arg == "--sample"]
    mounts = [{"host_path": str(bam), "container_path": "/inputs/"+alias, "read_only": True} for alias, bam in aliases]
    for option in ("--reference", "--dnp-panel", "--snp-panel"):
        if option in argv:
            host = value(option)
            if option == "--reference" and aliases[0][1].read_bytes() == b"wrong-reference":
                host = value("--dnp-panel")
            mounts.append({"host_path": host, "container_path": "/inputs/" + option[2:], "read_only": True})
    plan = {"samples": [{"id": alias, "path": "/inputs/" + alias} for alias, _ in aliases], "steps": []}
    state = {"status": "succeeded", "exit_code": 0, "steps": []}
    kinds = ["dnp-call"] if value("--caller") in {"dnp", "both"} else []
    if "--dnp-analyses" in argv:
        kinds.append("contamination")
    if value("--caller") in {"snp", "both"}:
        kinds.extend(["snp-call"] * len(aliases))
    phases = []
    for ix, kind in enumerate(kinds):
        step = root / "steps" / str(ix)
        out = step / "output"
        settings = {"workflow": kind, "parameters": {"max_depth": 2147483647} if kind in {"dnp-call", "snp-call"} else {}}
        write(step / "work/effective-scientific-settings.json", settings)
        write(out / "scientific-settings.json", settings)
        plan["steps"].append({"id": str(ix), "workflow": kind,
                              "inputs": {"reference": "/inputs/reference", "panel": "/inputs/"+kind.split("-")[0]+"-panel"}})
        arts = {}
        label = kind.split("-")[0]
        rows = []
        step_samples = [aliases[ix - kinds.index(kind)]] if kind == "snp-call" else aliases
        for alias, bam in step_samples:
            path = out / (alias + ".txt")
            data = b"different" if mode == "auto" and bam.read_bytes() == b"mismatch" else b"chr1\t2\tA\n"
            path.write_bytes(data)
            rows.append(dict(path=path.relative_to(root).as_posix(), sample=alias, sha256=bench.digest(path)))
        arts[label+"-tables"] = rows
        if kind == "contamination":
            arts["summary"] = rows[0]
        elif kind == "dnp-call":
            if aliases[0][1].read_bytes() != b"missing-phase":
                write(step / "work/dnp-blocks.json", {"index_seconds": .2, "processing_seconds": .7})
            restored = mode == "auto" and aliases[0][1].read_bytes() == b"restored"
            write(step / "work/dnp-pileup.json", {
                "elapsed_seconds": 1.2, "alignment_index_seconds": .8,
                "samples": [{"alignment_index": {"action": "restored" if restored else "generated"}} for _ in aliases],
                "parallel": {"workers": 2, "observed_max_processes": 2}})
        elif kind == "snp-call":
            write(step / "work/snp-acquisition.json", {"alignment_index_seconds": .01 * ix,
                                                       "alignment_index": {"action": "reused"}})
            phases.extend({"workflow": kind, "step": str(ix), "phase": name, "event": "end",
                           "outcome": "returned", "duration_seconds": value}
                          for name, value in (("r-execution", 1.75), ("pileup", .35)))
        state["steps"].append(dict(id=str(ix), workflow=kind, status="succeeded", exit_code=0,
                                   started_utc="2026-11-28T12:00:00+00:00",
                                   finished_utc="2026-11-28T12:00:03+00:00", artifacts=arts))
    if mode == "auto" and aliases[0][1].read_bytes() == b"restored-snp":
        write(root / "parallel/snp/sample-estimates.json", {"snp_0001": {"index_action": "restored"}})
    write(root / "plan.json", plan)
    state["plan_sha256"] = bench.digest(root / "plan.json")
    write(root / "workflow-state.json", state)
    image = "sha256:" + "b"*64
    app = Path(value("--fake-app"))
    backend = value("--fake-backend")
    source = project_evidence(app)
    write(run / "run.json", dict(status="succeeded", runtime={"image_id": image, "backend": backend},
          source=source, execution_options={"execution_mode": mode, "performance_diagnostics": True,
          "max_workers": int(value("--max-workers")) if "--max-workers" in argv else None},
          engine_verification="verified", input_mounts=mounts, commands=[{"status": "succeeded", "argv": ["execute-plan"]}]))
    perf = run / "performance/engine"
    write(perf / "summary.json", {"status": "complete", "samples": 4, "interval_seconds": 1, "observed_kernel_memory_peak_bytes": 10*2**20,
                                  "started_utc": "2026-11-28T12:00:00+00:00", "finished_utc": "2026-11-28T12:00:03+00:00"})
    if aliases[0][1].read_bytes() == b"incomplete-telemetry":
        evidence = bench.read(perf / "summary.json")
        del evidence["finished_utc"]
        write(perf / "summary.json", evidence)
    (perf / "phases.jsonl").write_text("".join(json.dumps(event)+"\n" for event in phases), encoding="utf-8")
    (perf / "samples.jsonl").write_text("".join(json.dumps(sample(i))+"\n" for i in range(4)), encoding="utf-8")


class FieldRunnerTests(unittest.TestCase):
    def test_compact_schedule_and_worker_cap(self):
        self.assertEqual(bench.schedule(), (("id16", "serial"), ("id16", "auto"), ("synthetic", "serial"),
                                            ("synthetic", "auto"), ("synthetic", "cap2"), ("synthetic", "dual")))
        install = bench.Installation(Path("."), ["newpat"], "lima", "a"*40, "b"*64, [], __version__)
        samples = {s: Path("bam/" + s + ".bam") for s in ("SYN01", "SYN02")}
        cmd = bench.command(install, Path("session"), "trial", "cap2", samples, Path("ref"), Path("dnp"), Path("snp"), "synthetic")
        self.assertEqual([cmd[n+1] for n, v in enumerate(cmd) if v == "--sample"], list(samples))
        self.assertEqual(cmd[cmd.index("--caller")+1], "both")
        self.assertIn("--performance-diagnostics", cmd)
        self.assertEqual(cmd[cmd.index("--max-workers")+1], "2")

    def test_missing_samples_have_no_invented_measurements(self):
        with tempfile.TemporaryDirectory() as d:
            out = read_run_metrics(Path(d))
        self.assertIsNone(out["oom_kill_delta"])
        self.assertIsNone(out["sampled_block_io_read_bytes"])
        self.assertEqual(out["telemetry_status"], "unavailable")

    def test_caller_intervals_and_nested_diagnostic_phases_remain_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "output/workflow"
            phases = Path(tmp) / "performance/engine/phases.jsonl"
            phases.parent.mkdir(parents=True)
            steps = [dict(id=str(n), workflow=kind, started_utc=sample(start)["observed_utc"],
                          finished_utc=sample(end)["observed_utc"])
                     for n, (kind, start, end) in enumerate([("dnp-call", 0, 8), ("snp-call", 6, 9),
                                                           ("snp-call", 12, 14)])]
            write(root / "workflow-state.json", dict(steps=steps))
            pileup = root / "steps/0/work/dnp-pileup.json"
            write(pileup, dict(elapsed_seconds=5))
            events = [dict(workflow="dnp-call", step="0", phase=phase, event="end", outcome="returned",
                           duration_seconds=seconds) for phase, seconds in (("preparation", 1), ("output-validation", .2))]
            phases.write_text("".join(json.dumps(event) + "\n" for event in events))
            result = read_run_metrics(tmp)
            self.assertEqual(result["caller_active_seconds"], 11)
            dnp = result["steps"][0]
            self.assertEqual(dnp["outside_dnp_acquisition_seconds"], 3)
            self.assertEqual(dnp["preparation_seconds"], 1)
            self.assertEqual(dnp["output_validation_seconds"], .2)
            self.assertIsNone(result["steps"][1]["outside_dnp_acquisition_seconds"])
            steps[-1].pop("started_utc")
            write(root / "workflow-state.json", dict(steps=steps))
            write(pileup, dict(elapsed_seconds=9))
            phases.write_text(phases.read_text() * 2)
            partial = read_run_metrics(tmp)
            self.assertIsNone(partial["caller_active_seconds"])
            self.assertIsNone(partial["steps"][0]["outside_dnp_acquisition_seconds"])
            self.assertIsNone(partial["steps"][0]["preparation_seconds"])

    def test_partial_samples_are_identified_even_if_summary_declares_success(self):
        for declared, samples, last, reason in (
                (10, [0, 1], 1, "declared-count"), (2, [0, 1], 6, "missing-tail"),
                (2, [4, 5], 5, "missing-head"), (3, [0, 1, 5], 5, "interior-gap")):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                run = Path(tmp)
                folder = run / "performance" / "engine"
                write(folder / "summary.json", {
                    "status": "complete", "samples": declared, "interval_seconds": 1,
                    "started_utc": sample(0)["observed_utc"], "finished_utc": sample(last)["observed_utc"],
                })
                (folder / "samples.jsonl").write_text("".join(json.dumps(sample(i))+"\n" for i in samples))
                metrics = read_run_metrics(run)
                self.assertEqual(metrics["telemetry_status"], "partial")
                self.assertEqual(metrics["declared_samples"], declared)
                self.assertEqual(metrics["samples"], len(samples))
                self.assertEqual(metrics["cpu_interval_seconds"], 1)
                self.assertEqual(metrics["covers_run_boundaries"], reason not in ("missing-tail", "missing-head"))

    @staticmethod
    def prepare_fixture(data, *, docker_prefix, runtime_image):
        synthetic = data / "generated"
        synthetic.mkdir()
        for name in ("ref.fa", "ref.fa.fai", "dnp.tsv", "snp.tsv", "SYN01.bam", "SYN02.bam", "SYN01.bam.bai", "SYN02.bam.bai"):
            (synthetic / name).write_text(name)
        return (synthetic / "ref.fa", synthetic / "dnp.tsv", synthetic / "snp.tsv",
                {a: synthetic / (a + ".bam") for a in ("SYN01", "SYN02")})

    def perform(self, work, bam_bytes, backend="wsl", invalid_identity=False, oracle_error=None):
        app = work / "install"
        app.mkdir()
        (app / "pyproject.toml").write_text(f'version = "{__version__}"', encoding="utf-8")
        commit = "a" * 40
        hashes = project_evidence(app)["file_sha256"]
        write(bench.manifest_path(app), {"version": __version__, "source_commit": commit, "source_sha256": hashes})
        if backend == "wsl":
            write(app / "release.json", {"source_git": {"commit": "b"*40 if invalid_identity else commit}})
        elif invalid_identity:
            (app / "pyproject.toml").write_text("unexpected change", encoding="utf-8")
        inputs = work / "inputs"
        inputs.mkdir()
        for name, data in (("ID16_11.bam", bam_bytes), ("ID16_11.bai", b"index"), ("reference", b"AC"),
                           ("reference.fai", b"fai"), ("panel", b"panel")):
            (inputs/name).write_bytes(data)
        cli = [sys.executable, str(Path(__file__).resolve()), "--fake", "--fake-app", str(app), "--fake-backend", backend]
        install = bench.Installation(app, cli, backend, commit,
                                     "sha256:" + "b" * 64, [], __version__)
        with (patch.object(bench, "installation", return_value=(install, verify_run, check_plan)),
              patch.object(bench, "run_downstream", return_value={"status": "PASS"}) as family,
              patch.object(bench, "prepare_synthetic", side_effect=self.prepare_fixture) as generator,
              patch.object(bench, "check_synthetic_calls", side_effect=oracle_error) as oracle):
            code = bench.main(["--app", str(app), "--output", str(work/"sessions"), "--id16", str(inputs/"ID16_11.bam"),
                               "--reference", str(inputs/"reference"), "--dnp-panel", str(inputs/"panel")])
        session, = (work/"sessions").iterdir()
        report = bench.read(session/"report.json")
        self.assertNotIn(str(work), json.dumps(report))
        self.assertNotIn("ID16_11.bam", json.dumps(report))
        generator.assert_called_once_with(session / "data", docker_prefix=[], runtime_image=install.image)
        family.assert_called_once_with(install, session, execute_wave=bench.execute_wave, check_client_identity=bench.check_client_identity)
        self.assertTrue(all(call.args[0] in {"SYN01", "SYN02"} for call in oracle.call_args_list))
        if code == 0:
            self.assertEqual(oracle.call_count, 5 * 2 * 2)
        self.assertEqual((inputs/"ID16_11.bam").read_bytes(), bam_bytes)
        return code, report, session

    def test_acquisition_costs_count_parallel_work_once_and_preserve_missing_evidence(self):
        def process(stage, start, end):
            return dict(stage=stage, started_at_unix=start, finished_at_unix=end, sample_id="private-name")

        costs = _acquisition_costs(dict(index_access="private-alignment-index", staged_bytes=0, processes=[
            process("overlap-check", 1, 3), process("mpileup-chromosome", 5, 10),
            process("mpileup-chromosome", 3, 7), process("mpileup-chromosome", 12, 13)]))
        self.assertEqual(costs["mpileup_seconds"], 8)
        self.assertEqual(costs["mpileup_processes"], 3)
        self.assertEqual(costs["overlap_check_seconds"], 2)
        self.assertEqual(costs["target_selection_processes"], 0)
        self.assertEqual(costs["staged_bytes"], 0)
        self.assertEqual(costs["index_access"], "private-alignment-index")
        self.assertNotIn("private-name", str(costs))
        missing = _acquisition_costs({})
        self.assertIs(missing.pop("overlap_covered_by_dnp"), False)
        self.assertTrue(all(v is None for v in missing.values()))
        partial = _acquisition_costs(dict(index_access="private-name", staged_bytes=800, processes=[
            process("scan-targets", 1, 5), process("scan-targets", 6, None)]))
        self.assertIsNone(partial["index_access"])
        self.assertEqual(partial["target_selection_processes"], 2)
        self.assertIsNone(partial["target_selection_seconds"])
        self.assertEqual(partial["staged_bytes"], 800)

    def test_overlap_costs_separate_parallel_checks_from_coverage_without_exporting_proofs(self):
        proof = "bc" * 32
        path = "/private/sample.bai"
        checks = [dict(stage="overlap-check", overlap_proof=proof, overlap_index_path=path,
                       started_at_unix=start, finished_at_unix=end) for start, end in [(1, 4), (2, 6)]]
        dnp = _acquisition_costs({"processes": checks})
        self.assertEqual(dnp["overlap_check_processes"], 2)
        self.assertEqual(dnp["overlap_check_seconds"], 5)
        self.assertIs(dnp["overlap_covered_by_dnp"], False)
        snp = _acquisition_costs({"overlap_proof": proof, "processes": [{"stage": "mpileup-chromosome"}]})
        self.assertIs(snp["overlap_covered_by_dnp"], True)
        self.assertEqual(snp["overlap_check_processes"], 0)
        self.assertIsNone(snp["overlap_check_seconds"])
        self.assertNotIn(proof, str([dnp, snp]))
        self.assertNotIn(path, str([dnp, snp]))

    def test_full_plan_isolated_inputs_dual_throughput_and_exact_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report, session = self.perform(Path(tmp), b"input")
            self.assertEqual((code, report["status"], report["inputs_unchanged"]), (0, "PASS", True))
            self.assertTrue((session/"confronto.csv").is_file())
            self.assertEqual(len(report["summary"]), 6)
            self.assertEqual(len(report["runs"]), 7)
            for row in report["runs"]:
                self.assertEqual(row["samples"], ["ID16"] if row["case"] == "id16" else ["SYN01", "SYN02"])
            auto = next(r for r in report["runs"] if r["case"] == "synthetic" and r["mode"] == "auto")
            dual = report["waves"][-1]
            throughput = round(2*auto["wall_seconds"]/dual["wall_seconds"], 3)
            with (session/"confronto.csv").open(encoding="utf-8-sig") as stream:
                rows = list(csv.DictReader(stream))
                batch_csv = rows[-1]
            single = next(row for row in rows if row["case"] == "synthetic" and row["mode"] == "auto")
            self.assertEqual(single["dnp_alignment_index_seconds"], "0.8")
            self.assertEqual(single["dnp_index_seconds"], "0.2")
            self.assertEqual(single["snp_max_alignment_index_seconds"], "0.02")
            self.assertEqual(batch_csv["dnp_alignment_index_seconds"], "")
            self.assertEqual(batch_csv["snp_max_alignment_index_seconds"], "")
            self.assertEqual((dual["throughput_vs_isolated_auto"], batch_csv["throughput_vs_isolated_auto"]),
                             (throughput, str(throughput)))
            self.assertEqual(batch_csv["single_run_wall_seconds"], "")
            self.assertEqual(batch_csv["speedup_vs_serial"], "")
            self.assertEqual(float(batch_csv["batch_wall_seconds"]), dual["wall_seconds"])
            self.assertEqual(batch_csv["telemetry_status"], "complete")
            self.assertEqual(batch_csv["phase_timing_status"], "complete")
            snp = next(r for r in auto["metrics"]["steps"] if r["kind"] == "snp-call")
            self.assertEqual((snp["pileup_seconds"], snp["r_seconds"]), (.35, 1.75))
            self.assertEqual(snp["pileup_time_source"], "engine-pileup")
            self.assertEqual(snp["alignment_index_seconds"], .01)
            self.assertEqual(snp["alignment_index_actions"], {"reused": 1})
            self.assertEqual(auto["metrics"]["steps"][0]["alignment_index_actions"], {"generated": 2})
            self.assertIsNone(snp["observed_samtools"])
            for row in report["runs"]:
                self.assertEqual(row["parity"], "MATCH")
                self.assertEqual(row["metrics"]["memory_kernel_peak_mib"], 10)
                self.assertEqual(row["metrics"]["sampled_block_io_read_bytes"], 300)
                self.assertEqual(row["metrics"]["mean_container_cpu_cores"], 1)

    def test_compact_rejects_an_index_restored_during_snp_estimation(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report, session = self.perform(Path(tmp), b"restored-snp")
            self.assertEqual((code, report["status"]), (1, "FAIL"))
            self.assertTrue(report["runs"][-1]["metrics"]["restored_snp_probe"])
            self.assertIn("altro esperimento", (session / "errore-locale.log").read_text(encoding="utf-8"))

    def test_compact_rejects_restored_index_even_when_the_tables_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report, session = self.perform(Path(tmp), b"restored")
            self.assertEqual((code, report["status"]), (1, "FAIL"))
            self.assertEqual(len(report["runs"]), 2)
            failed = report["runs"][-1]
            self.assertEqual(failed["metrics"]["steps"][0]["alignment_index_actions"], {"restored": 1})
            self.assertEqual((failed["execution"], failed["parity"]), ("FAIL", "UNVERIFIED"))
            self.assertIn("altro esperimento", (session / "errore-locale.log").read_text(encoding="utf-8"))
            with (session / "confronto.csv").open(encoding="utf-8-sig") as stream:
                auto = list(csv.DictReader(stream))[-1]
            self.assertEqual(auto["mode"], "auto")
            self.assertEqual(auto["speedup_vs_serial"], "")
            self.assertEqual(auto["scientific_outputs_verified"], "False")

    def test_missing_one_snp_time_leaves_the_maximum_blank(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, report, session = self.perform(Path(tmp), b"input")
            run = next(r for r in report["runs"] if r["case"] == "synthetic" and r["mode"] == "auto")
            steps = [s for s in run["metrics"]["steps"] if s["kind"] == "snp-call"]
            steps[0]["alignment_index_seconds"] = None
            self.assertGreater(steps[1]["alignment_index_seconds"], 0)
            bench.summary(session, report)
            with (session/"confronto.csv").open(encoding="utf-8-sig") as stream:
                row = next(r for r in csv.DictReader(stream) if r["case"] == "synthetic" and r["mode"] == "auto")
            self.assertEqual(row["snp_max_alignment_index_seconds"], "")

    def test_index_time_is_not_inferred_from_pileup_or_an_unrelated_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "output/workflow"
            step = dict(id="snp_1", workflow="snp-call", started_utc="2026-11-28T12:00:00Z",
                        finished_utc="2026-11-28T12:00:03Z")
            write(root / "workflow-state.json", {"steps": [step]})
            write(root / "parallel/snp/sample-estimates.json", {"snp_1": {"index_seconds": 2.0}})
            folder = root / "steps/snp_1"
            (folder / "output/summary").mkdir(parents=True)
            (folder / "output/summary/resources.tsv").write_text("seconds\n0.5\n")
            path = folder / "work/snp-acquisition.json"
            record = {"processes": [{"started_at_unix": 1, "finished_at_unix": 2}],
                      "alignment_index": {"action": "restored", "source": "private.bam"}}
            for invalid in (None, True, -1, "1.25", float("inf")):
                with self.subTest(value=invalid):
                    if invalid is not None:
                        record["alignment_index_seconds"] = invalid
                    write(path, record)
                    observed = read_run_metrics(tmp)
                    self.assertEqual(observed["phase_timing_status"], "partial")
                    self.assertEqual(observed["steps"][0]["missing_phase_timings"], ["alignment_index_seconds"])
            record["alignment_index_seconds"] = 0.0
            write(path, record)
            observed = read_run_metrics(tmp)
            self.assertEqual(observed["phase_timing_status"], "complete")
            self.assertEqual(observed["steps"][0]["alignment_index_actions"], {"restored": 1})
            self.assertEqual(observed["snp_sample_estimates"][0]["index_seconds"], 2.0)
            self.assertEqual(observed["steps"][0]["alignment_index_seconds"], 0.0)
            self.assertNotIn("private.bam", json.dumps(observed))

    def test_complete_scientific_output_and_process_trace_cannot_hide_missing_phase_timers(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report, _ = self.perform(Path(tmp), b"missing-phase")
        self.assertEqual((code, report["status"]), (1, "TELEMETRIA_INCOMPLETA"))
        self.assertTrue(report["waves"][0]["verified"])
        self.assertEqual(report["waves"][0]["telemetry_status"], "complete")
        self.assertEqual(report["waves"][0]["phase_timing_status"], "partial")
        dnp = report["runs"][0]["metrics"]["steps"][0]
        self.assertEqual(dnp["missing_phase_timings"], ["r_seconds", "index_seconds"])

    def test_mac_packaged_client_without_release_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report, _ = self.perform(Path(tmp), b"input", backend="lima")
        self.assertEqual((code, report["status"]), (0, "PASS"))
        self.assertEqual([row["parity"] for row in report["runs"]], ["MATCH"] * 7)

    def test_mismatched_client_identity_rejected_on_each_platform(self):
        for backend in ("lima", "wsl"):
            with self.subTest(backend=backend), tempfile.TemporaryDirectory() as tmp:
                code, report, _ = self.perform(Path(tmp), b"input", backend=backend, invalid_identity=True)
                self.assertEqual((code, report["status"], report["runs"][0]["parity"]), (1, "FAIL", "UNVERIFIED"))

    def test_command_success_is_not_scientific_parity(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report, _ = self.perform(Path(tmp), b"mismatch")
        self.assertEqual((code, report["status"], report["runs"][-1]["parity"]), (1, "FAIL", "DIFFERENT"))

    def test_wrong_panel_or_reference_rejected_even_if_outputs_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report, _ = self.perform(Path(tmp), b"wrong-reference")
            self.assertEqual((code, report["status"], report["runs"][0]["parity"]), (1, "FAIL", "UNVERIFIED"))

    def test_missing_timestamps_keep_scientific_evidence_and_mark_telemetry_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report, _ = self.perform(Path(tmp), b"incomplete-telemetry")
            self.assertEqual((code, report["status"]), (1, "TELEMETRIA_INCOMPLETA"))
            self.assertTrue(all(row["parity"] == "MATCH" for row in report["runs"]))
            self.assertEqual(report["summary"][0]["telemetry_status"], "partial")

    def test_synthetic_oracle_rejects_consistent_but_wrong_serial_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report, _ = self.perform(Path(tmp), b"input", oracle_error=ValueError("bad synthetic depth"))
            self.assertEqual((code, report["status"], report["runs"][-1]["case"], report["runs"][-1]["parity"]),
                             (1, "FAIL", "synthetic", "UNVERIFIED"))
            self.assertFalse(report["summary"][-1]["scientific_outputs_verified"])

    def test_wrong_real_bam_rejected_before_any_workflow_or_runtime_preparation(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            other = folder / "different.bam"
            other.touch()
            args = argparse.Namespace(app=folder, id16=other)
            with patch.object(bench, "installation") as setup, self.assertRaisesRegex(ValueError, "ID16_11.bam"):
                bench.run(args, folder, {})
            setup.assert_not_called()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fake"]:
        fake_cli(sys.argv[2:])
    else:
        unittest.main()
