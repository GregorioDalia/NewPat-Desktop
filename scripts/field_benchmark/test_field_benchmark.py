"""Exercise the field runner and its actual installed-output checker on a disposable command client."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import field_benchmark as bench
from measurements import read_run_metrics

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts/acceptance")]
from installed_workflows import check_plan
from installed_suite import verify_run
from newpat.experiments.tracking import project_evidence


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


def sample(i):
    timestamp = f"2026-11-28T12:00:0{i}+00:00"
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
    plan = {"samples": [{"id": alias, "path": "/inputs/" + alias} for alias, _ in aliases], "steps": []}
    state = {"status": "succeeded", "exit_code": 0, "steps": []}
    for ix, kind in enumerate(("dnp-call", "contamination")):
        step = root / "steps" / str(ix)
        out = step / "output"
        settings = {"workflow": kind, "parameters": {"max_depth": 2147483647} if ix == 0 else {}}
        write(step / "work/effective-scientific-settings.json", settings)
        write(out / "scientific-settings.json", settings)
        plan["steps"].append({"id": str(ix), "workflow": kind})
        arts = {}
        label = kind.split("-")[0]
        rows = []
        for alias, bam in aliases:
            path = out / (alias + ".txt")
            data = b"different" if mode == "auto" and bam.read_bytes() == b"mismatch" else b"chr1\t2\tA\n"
            path.write_bytes(data)
            rows.append(dict(path=path.relative_to(root).as_posix(), sample=alias, sha256=bench.digest(path)))
        arts[label+"-tables"] = rows
        if kind == "contamination":
            arts["summary"] = rows[0]
        else:
            write(step / "work/dnp-pileup.json", {"elapsed_seconds": 1.2, "parallel": {"workers": 2, "observed_max_processes": 2}})
        state["steps"].append(dict(id=str(ix), workflow=kind, status="succeeded", exit_code=0,
                                   finished_utc="2026-11-28T12:00:03+00:00", artifacts=arts))
    write(root / "plan.json", plan)
    state["plan_sha256"] = bench.digest(root / "plan.json")
    write(root / "workflow-state.json", state)
    image = "sha256:" + "b"*64
    app = Path(value("--fake-app"))
    backend = value("--fake-backend")
    source = project_evidence(app)
    write(run / "run.json", dict(status="succeeded", runtime={"image_id": image, "backend": backend},
          source=source, execution_options={"execution_mode": mode, "performance_diagnostics": True},
          engine_verification="verified", input_mounts=[{"host_path": str(bam), "container_path": "/inputs/"+alias,
          "read_only": True} for alias, bam in aliases], commands=[{"status": "succeeded", "argv": ["execute-plan"]}]))
    perf = run / "performance/engine"
    write(perf / "summary.json", {"status": "complete", "interval_seconds": 1, "observed_kernel_memory_peak_bytes": 10*2**20})
    (perf / "samples.jsonl").write_text("".join(json.dumps(sample(i))+"\n" for i in range(4)), encoding="utf-8")


class FieldRunnerTests(unittest.TestCase):
    def test_profile_order_and_datasets(self):
        waves = list(bench.schedule("extended", 2))
        self.assertEqual(waves[:3], [(1, "id16", mode) for mode in ("serial", "auto", "cap2")])
        self.assertEqual(waves[10:13], [(2, "id16", mode) for mode in ("auto", "cap2", "serial")])
        self.assertEqual(waves[-1], (2, "pair", "dual"))
        install = bench.Installation(Path("."), ["newpat"], "lima", "a"*40, "b"*64, [])
        samples = {s: Path("bam/" + s + ".bam") for s in ("ID16", "ID22", "SYN01", "SYN02")}
        cmd = bench.command(install, Path("session"), "trial", "cap2", samples, Path("ref"), Path("dnp"), Path("snp"), "mixed")
        self.assertEqual([cmd[n+1] for n, v in enumerate(cmd) if v == "--sample"], list(samples))
        self.assertIn("--performance-diagnostics", cmd)
        self.assertEqual(cmd[cmd.index("--max-workers")+1], "2")

    def test_missing_samples_have_no_invented_measurements(self):
        with tempfile.TemporaryDirectory() as d:
            out = read_run_metrics(Path(d))
        self.assertIsNone(out["oom_kill_delta"])
        self.assertIsNone(out["sampled_block_io_read_bytes"])
        self.assertEqual(out["telemetry_status"], "unavailable")

    def perform(self, work, bam_bytes, backend="wsl", invalid_identity=False):
        app = work / "install"
        app.mkdir()
        (app / "pyproject.toml").write_text('version = "0.9.100"', encoding="utf-8")
        commit = "a" * 40
        hashes = project_evidence(app)["file_sha256"]
        write(bench.manifest_path(app), {"version": bench.VERSION, "source_commit": commit, "source_sha256": hashes})
        if backend == "wsl":
            write(app / "release.json", {"source_git": {"commit": "b"*40 if invalid_identity else commit}})
        elif invalid_identity:
            (app / "pyproject.toml").write_text("unexpected change", encoding="utf-8")
        inputs = work / "inputs"
        inputs.mkdir()
        for name, data in (("private-real-name.bam", bam_bytes), ("private-real-name.bai", b"index"), ("reference", b"AC"),
                           ("reference.fai", b"fai"), ("panel", b"panel")):
            (inputs/name).write_bytes(data)
        cli = [sys.executable, str(Path(__file__).resolve()), "--fake", "--fake-app", str(app), "--fake-backend", backend]
        install = bench.Installation(app, cli, backend, commit,
                                     "sha256:"+"b"*64, [])
        with patch.object(bench, "installation", return_value=(install, verify_run, check_plan)):
            code = bench.main(["--app", str(app), "--output", str(work/"sessions"), "--id16", str(inputs/"private-real-name.bam"),
                               "--reference", str(inputs/"reference"), "--dnp-panel", str(inputs/"panel"), "--profile", "quick"])
        session, = (work/"sessions").iterdir()
        report = bench.read(session/"report.json")
        self.assertNotIn(str(work), json.dumps(report))
        self.assertNotIn("private-real-name", json.dumps(report))
        self.assertEqual((inputs/"private-real-name.bam").read_bytes(), bam_bytes)
        return code, report, session

    def test_quick_executes_and_measures_exact_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report, session = self.perform(Path(tmp), b"input")
            self.assertEqual((code, report["status"], report["inputs_unchanged"]), (0, "PASS", True))
            self.assertTrue((session/"confronto.csv").is_file())
            self.assertEqual(len(report["summary"]), 2)
            for row in report["runs"]:
                self.assertEqual(row["parity"], "MATCH")
                self.assertEqual(row["metrics"]["memory_kernel_peak_mib"], 10)
                self.assertEqual(row["metrics"]["sampled_block_io_read_bytes"], 300)
                self.assertEqual(row["metrics"]["mean_container_cpu_cores"], 1)

    def test_mac_packaged_client_without_release_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report, _ = self.perform(Path(tmp), b"input", backend="lima")
        self.assertEqual((code, report["status"]), (0, "PASS"))
        self.assertEqual([row["parity"] for row in report["runs"]], ["MATCH", "MATCH"])

    def test_mismatched_client_identity_rejected_on_each_platform(self):
        for backend in ("lima", "wsl"):
            with self.subTest(backend=backend), tempfile.TemporaryDirectory() as tmp:
                code, report, _ = self.perform(Path(tmp), b"input", backend=backend, invalid_identity=True)
                self.assertEqual((code, report["status"], report["runs"][0]["parity"]), (1, "FAIL", "UNVERIFIED"))

    def test_command_success_is_not_scientific_parity(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report, _ = self.perform(Path(tmp), b"mismatch")
        self.assertEqual((code, report["status"], report["runs"][-1]["parity"]), (1, "FAIL", "DIFFERENT"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fake"]:
        fake_cli(sys.argv[2:])
    else:
        unittest.main()
