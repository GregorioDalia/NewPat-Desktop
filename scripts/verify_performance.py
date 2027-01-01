"""Verify opt-in telemetry against real containers and synthetic scientific data.

This correctness check compares single-BAM DNPcall results with diagnostics
disabled/enabled, qualifies the caller comparison in separate containers and
deliberately exceeds a small container memory limit to verify failure evidence.
No researcher data, machine speed threshold or host scientific sources are used.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from newpat.errors import RuntimeExecutionError
from newpat.experiments.options import ExecutionOptions
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.workflows import Workflows
from newpat.paths import ProjectLayout
from verify_dnp_engine import check_dnp_outputs, compare_dnp_tables
from verify_engine_package import docker, image_id
from verify_presentation import fixtures


PROJECT = Path(__file__).resolve().parents[1]
MAX_EVIDENCE_BYTES = 34 * 1024 * 1024


def document(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected object: {path}")
    return value


def rows(path: Path) -> list[dict]:
    if path.stat().st_size > MAX_EVIDENCE_BYTES:
        raise ValueError(f"Unbounded diagnostic evidence: {path}")
    values = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    if any(not isinstance(value, dict) for value in values):
        raise ValueError(f"Expected JSONL objects: {path}")
    return values


def finite_nonnegative(value: object) -> bool:
    return type(value) in (int, float) and 0 <= value < math.inf


def check_engine_evidence(run: Path) -> dict:
    directory = run / "performance/engine"
    summary = document(directory / "summary.json")
    samples = rows(directory / "samples.jsonl")
    phases = rows(directory / "phases.jsonl")
    if (summary.get("interface") != "performance-diagnostics-v1"
            or summary.get("status") != "complete"
            or summary.get("samples") != len(samples) or not samples
            or summary.get("phase_events") != len(phases)
            or summary.get("errors") or summary.get("truncated")):
        raise ValueError("Engine diagnostics did not complete with bounded, consistent evidence")
    # Both cgroup generations are supported. A missing optional high-water mark
    # is not a failure: older kernels do not expose memory.peak.
    memory = [sample["cgroup"].get("memory_current_bytes") for sample in samples]
    if not any(type(value) is int and value > 0 for value in memory):
        raise ValueError("No actual cgroup memory observation was retained")
    cpu = [sample["cgroup"].get("cpu", {}).get("usage_usec")
           if isinstance(sample["cgroup"].get("cpu"), dict) else None for sample in samples]
    cpu.extend(sample["cgroup"].get("cpu_usage_ns") for sample in samples)
    if not any(type(value) is int and value >= 0 for value in cpu):
        raise ValueError("No actual cgroup CPU observation was retained")
    completed = {phase.get("phase") for phase in phases if phase.get("event") == "end"}
    if not {"preparation", "r-execution", "output-validation", "presentation-finalization"} <= completed:
        raise ValueError("Engine phase evidence is incomplete")
    for phase in phases:
        if phase.get("event") == "end" and not finite_nonnegative(phase.get("duration_seconds")):
            raise ValueError("Engine phase duration is not a non-negative measured interval")
    return {"samples": len(samples), "phases": sorted(completed),
            "cgroup_versions": sorted({sample["cgroup"].get("version") for sample in samples}),
            "memory_observed": True, "cpu_observed": True}


def check_external_evidence(run: Path, *, require_samples: bool = False) -> dict:
    summary = document(run / "performance/summary.json")
    samples = rows(run / "performance/container-samples.jsonl")
    if summary.get("source") != "docker-cli-stats" or summary.get("sample_count") != len(samples):
        raise ValueError("External observer evidence is missing or inconsistent")
    if require_samples and not samples:
        raise ValueError("The long-lived synthetic container produced no external samples")
    if summary.get("status") == "collecting":
        raise ValueError("External observer was not finalized before cleanup")
    if samples:
        if summary.get("status") not in {"completed", "partial"}:
            raise ValueError("External observer status is inconsistent with retained samples")
        if not any(type(sample.get("memory_cache_adjusted_bytes")) is int
                   and sample["memory_cache_adjusted_bytes"] >= 0
                   and finite_nonnegative(sample.get("cpu_percent")) for sample in samples):
            raise ValueError("External samples lack Docker CPU and memory observations")
        if len(summary.get("container_id", "")) != 64:
            raise ValueError("External observer did not record its immutable container identity")
    # A short analysis may finish before docker stats has delivered its first
    # sample; this must remain explicit and must not be converted into zeros.
    elif summary.get("status") != "unavailable" or not summary.get("reason"):
        raise ValueError("Absent external samples were not explicitly reported")
    return {"status": summary.get("status"), "sample_count": len(samples)}


def check_cleanup(run: Path, *, status: str) -> dict:
    record = document(run / "run.json")
    if record.get("status") != status:
        raise ValueError(f"Unexpected recorded status: {record.get('status')}")
    commands = record.get("commands", [])
    if not commands or any(command.get("container_cleanup", {}).get("status") != "removed"
                           for command in commands):
        raise ValueError("Owned analysis containers were not removed")
    for command in commands:
        identifier = command.get("container_diagnostics", {}).get("container_id")
        if not isinstance(identifier, str) or len(identifier) != 64:
            raise ValueError("Run is missing verified container identity")
        if docker(["container", "ls", "--all", "--quiet", "--no-trunc", "--filter", f"id={identifier}"]).strip():
            raise ValueError("An analysis container still exists after cleanup")
    return record


def check_container_limits(limits: dict, *, cpus: int, memory: int) -> None:
    """Compare Docker's inspected container configuration with the test request."""
    nano, period, quota = (limits[key] for key in ("nano_cpus", "cpu_period", "cpu_quota"))
    if nano > 0:
        matches = nano == cpus * 10**9
    else:
        matches = period > 0 and quota == cpus * period
    if not matches or limits["memory_bytes"] != memory * 2**20:
        raise ValueError("Inspected Docker CPU or memory limit differs from the caller profile")


def check_caller_profile(root: Path, trial: dict, *, experimental: bool, memory: int) -> None:
    """A missing kernel counter is valid. An absent or inconsistent report is not."""
    record = document(root / "parallel/caller-metrics.json")
    peak = record["memory_peak_bytes"]
    if (record.get("scope") != "engine-cgroup-at-plan-completion"
            or (peak is not None and (type(peak) is not int or peak <= 0))
            or trial["cgroup_peak_mib"] != (peak / 2**20 if peak is not None else None)):
        raise ValueError("Invalid caller cgroup peak evidence")
    budget = trial["budget"]
    if (budget["worker_ceiling"] > 2 or (budget["cpu_limit"] or 0) > 2
            or (budget["memory_capacity_mib"] or 0) > memory):
        raise ValueError("The caller profile exceeds its requested limits")
    if not experimental:
        if trial["decision"] != "ordinary":
            raise ValueError("The ordinary caller control changed its schedule")
        return
    if budget["worker_ceiling"] < 2:
        if trial["decision"] != "fallback":
            raise ValueError("A single worker cannot admit both callers")
        return
    if memory == 3072:
        decision = document(root / "parallel/caller-admission/decision.json")
        if (trial["decision"] != "fallback" or decision["reason"] != "caller-minimum-exceeds-share"
                or decision["snp_task_estimates_mib"] or decision["snp_probes"] or decision["alignment_indexes"]):
            raise ValueError("An impossible caller allocation should skip optional SNP probes")
    elif budget["memory_capacity_mib"] == memory and trial["decision"] != "admitted":
        raise ValueError("The timing fixture should fit the full caller profile")


def verify_caller_profiles(layout: ProjectLayout, timing: Path) -> list:
    """Run the actual field reader against each freshly created engine container."""
    from acceptance.installed_workflows import check_plan

    with patch.object(sys, "path", [str(PROJECT / "scripts/field_benchmark"), *sys.path]):
        from caller_comparison import observe
    expected = document(PROJECT / "docs/validation/0.9.10-apple-silicon-timing.json")["table_sha256"]
    trials, containers = [], set()
    baseline = None
    for mode, memory, experimental in (("ordinary", 6144, False), ("overlap", 6144, True), ("limited", 3072, True)):
        with patch.dict(os.environ, {"NEWPAT_CALLER_BENCHMARK": "1",
                                     "NEWPAT_EXPERIMENTAL_CALLER_OVERLAP": "1" if experimental else "0"}):
            runner = DockerComposeRunner(layout, options=ExecutionOptions(cpus=2, memory_mb=memory))
            run = Workflows(layout, runner).analyze(
                caller="both", analyses=[], run_name="callers-" + mode, samples=[("sample1", timing / "timing.bam")],
                reference=timing / "reference.fa", dnp_panel=timing / "dnp.tsv", snp_panel=timing / "snp.tsv")
        record = check_cleanup(run, status="succeeded")
        root, _, state = check_plan(run, ["dnp-call", "snp-call"])
        diagnostics = record["commands"][0]["container_diagnostics"]
        check_container_limits(diagnostics["limits"], cpus=2, memory=memory)
        container = diagnostics["container_id"]
        if container in containers:
            raise ValueError("Caller profiles must use separate containers")
        containers.add(container)
        signature = {}
        for step in state["steps"]:
            kind = step["workflow"].split("-")[0]
            artifacts = step["artifacts"]
            table, = artifacts[kind + "-tables"]
            if table["sample"] != "sample1" or table["sha256"] != expected[kind]:
                raise ValueError(f"{mode}: unexpected {kind} timing table")
            settings = document(root / "steps" / step["id"] / "output/scientific-settings.json")
            signature[kind] = {"table_sha256": table["sha256"],
                               "genotypes_sha256": artifacts[kind + "-summary"]["genotypes"]["sha256"],
                               "parameters": settings["parameters"]}
            if kind == "snp":
                pileup, = (item for item in artifacts["preparation"] if item["kind"] == "pileup")
                signature[kind]["pileup_sha256"] = pileup["sha256"]
        if baseline is not None and signature != baseline:
            raise ValueError("Caller outputs or scientific settings changed across profiles")
        baseline = signature
        trial = observe(run, experimental)
        check_caller_profile(root, trial, experimental=experimental, memory=memory)
        trials.append({"profile": mode, "requested_memory_mib": memory,
                       "container_limits": diagnostics["limits"], "verified_outputs": signature, **trial})
        budget = trial["budget"]
        print(f"Caller profile {mode}: {trial['decision']}, {budget['cpu_limit']} CPUs, "
              f"{budget['memory_capacity_mib']} MiB, cgroup peak MiB = {trial['cgroup_peak_mib']}", flush=True)
    return trials


def caller_evidence(layout: ProjectLayout, timing: Path) -> list:
    """Keep verified signatures and metrics in the bounded qualification report."""
    # Each synthetic SNP pileup exceeds the per-file limit of the evidence archive.
    # Run the full artifact and cross-profile checks before releasing this workspace.
    with tempfile.TemporaryDirectory(prefix="caller-runs-", dir=layout.workspace_dir) as runs:
        return verify_caller_profiles(replace(layout, runs_dir=Path(runs)), timing)


def verify_admission(identifier: str) -> dict:
    """Compare polling and local notifications under the same queue and workload."""
    script = "scripts/benchmark_admission.py"
    result = json.loads(docker([
        "run", "--rm", "--pull", "never", "--network", "none", "--read-only",
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m", "--env", "HOME=/tmp",
        "--cpus", "4", "--memory", "3905m", "--mount", f"type=bind,src={PROJECT},dst=/repo,readonly",
        identifier, "python3", "-B", f"/repo/{script}",
    ]))
    result["benchmark_sha256"] = hashlib.sha256((PROJECT / script).read_bytes()).hexdigest()
    print("Queue benchmark settings:", json.dumps({k: v for k, v in result.items() if k != "cases"}), flush=True)
    for case, series in result["cases"].items():
        for number, pair in enumerate(series["trials"], 1):
            print("Queue comparison:", json.dumps({"case": case, "round": number, **pair}), flush=True)
    return result


def verify(root: Path, identifier: str) -> dict:
    project = root / "client"
    project.mkdir()
    shutil.copyfile(PROJECT / "compose.yaml", project / "compose.yaml")
    layout = ProjectLayout(project, root, root / "data", root / "runs", project / "compose.yaml")
    inputs = fixtures(identifier, root)
    timing = shutil.copytree(PROJECT / "examples/synthetic-trio/timing", root / "caller-fixture")
    original = {path: hashlib.sha256(path.read_bytes()).hexdigest()
                for folder in (inputs, timing) for path in folder.rglob("*") if path.is_file()}
    runs = []
    with patch.dict(os.environ, {"NEWPAT_RUNTIME_IMAGE": identifier, "NEWPAT_BACKEND": "native"}):
        for enabled in (False, True):
            runner = DockerComposeRunner(layout, options=ExecutionOptions(performance_diagnostics=enabled))
            run = Workflows(layout, runner).dnp_call(
                bam=inputs / "bams/sample_0001.bam", reference=inputs / "reference.fa",
                panel=inputs / "DNP_list.txt", run_name="dnp-measured" if enabled else "dnp-baseline",
            )
            check_dnp_outputs(run, ("A",))
            check_cleanup(run, status="succeeded")
            runs.append(run)
        if (runs[0] / "performance").exists():
            raise ValueError("Diagnostics were collected without an opt-in")
        compare_dnp_tables(*runs)
        measured = {"engine": check_engine_evidence(runs[1]), "external": check_external_evidence(runs[1])}
        print("PASS: one synthetic BAM, independent DNP counts, unchanged canonical tables, "
              "opt-in cgroup/process/phase evidence and owned-container cleanup.", flush=True)
        profiles = caller_evidence(layout, timing)
        admission = verify_admission(identifier)

        # Separate from the scientific equivalence check. The observer runs on
        # the host, while only this disposable container is allowed 128 MiB.
        # This synthetic process waits a bounded time for the external observer
        # to flush its first sample before triggering the intentional OOM.
        runner = DockerComposeRunner(layout, options=ExecutionOptions(
            memory_mb=128, performance_diagnostics=True,
        ))
        failed = layout.new_run_dir("diagnostic-check", "intentional-container-oom")
        try:
            with runner.record_run(failed, workflow="diagnostic-check", inputs=[], parameters={},
                                   bundled_workflow="dnp-call"):
                runner.run([
                    "python3", "-c",
                    "import pathlib,sys,time\n"
                    "path=pathlib.Path(sys.argv[1]); deadline=time.monotonic()+30\n"
                    "while time.monotonic()<deadline:\n"
                    "    if path.is_file() and path.stat().st_size: break\n"
                    "    time.sleep(0.1)\n"
                    "else: sys.exit(23)\n"
                    "block=bytearray(512*1024*1024)\n"
                    "block[::4096]=b'x'*(len(block)//4096)\n",
                    layout.container_path(failed / "performance/container-samples.jsonl"),
                ])
        except RuntimeExecutionError:
            pass
        else:
            raise ValueError("The controlled container memory limit did not produce an OOM")
        record = check_cleanup(failed, status="failed")
        stage = record["commands"][-1]
        observation = stage["container_diagnostics"]
        state = observation.get("state") or {}
        diagnosis = (observation.get("diagnosis") or {}).get("kind")
        if stage.get("returncode") != 137 or state.get("exit_code") != 137:
            raise ValueError("The memory probe did not return an owned Docker exit 137")
        oom = check_external_evidence(failed, require_samples=True)
        if state.get("oom_killed") is True and diagnosis == "oom_confirmed":
            oom["confirmation"] = "docker-confirmed"
        elif state.get("oom_killed") is False and diagnosis == "sigkill_unconfirmed":
            # Exit 137 is preserved with the observer and Docker status. It
            # does not establish OOM when the runner omits Docker's OOM event.
            oom["confirmation"] = "unconfirmed"
        else:
            raise ValueError(f"Inconsistent diagnosis of the controlled memory probe: {diagnosis!r}")
        print(f"Memory probe: {oom['confirmation']}; external samples retained and owned container removed.",
              flush=True)
    if any(hashlib.sha256(path.read_bytes()).hexdigest() != wanted for path, wanted in original.items()):
        raise ValueError("Performance diagnostics modified original scientific inputs")
    if {path.name for path in project.iterdir()} != {"compose.yaml"}:
        raise ValueError("Host scientific files were unexpectedly required")
    return {"schema_version": 1, "image_id": identifier, "status": "passed",
            "scope": "Synthetic correctness, admission timing and bounded failure evidence",
            "dnp": measured, "caller_profiles": profiles, "intentional_oom": oom,
            "queue_comparison": admission}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args(argv)
    if args.output_dir is None:
        root = Path(tempfile.mkdtemp(prefix="newpat-performance-check-")).resolve()
    else:
        root = args.output_dir.resolve()
        root.mkdir(parents=True, exist_ok=False)
    print(f"Performance correctness artifacts: {root}", flush=True)
    report = verify(root, image_id(args.image))
    (root / "verification.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("PASS: opt-in performance instrumentation; no speed-up claim inferred.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
