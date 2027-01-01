"""Measure DNP/SNP caller timing and validate results on Linux.

Generate deterministic public test alignments on a disk filesystem. Run the
benchmark on the same host with R and the scientific runtime dependencies in PATH.
Compare two independent engine states, integrated execution in one state, or
the normal combined plan on two source revisions.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import random
import shutil
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
TIMING = ROOT / "examples/synthetic-trio/timing"
IDS = ("a", "b")
# This release predates private shared indexes. Only its unmodified engine
# may omit the associated records when comparing complete revisions.
STABLE_09100 = "9bdfcc6fa65c890a4d2673d312012220412230a2"
sys.path.insert(0, str(ROOT / "src"))
from newpat.experiments.options import ExecutionOptions
from newpat.resources import fixed_execution_budget

sys.path.insert(0, str(ROOT / "scripts" / "field_benchmark"))
from measurements import caller_schedule_evidence


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def write_json(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def disk_type(path):
    kind = subprocess.check_output(["findmnt", "-n", "-T", path, "-o", "FSTYPE"], text=True).strip()
    if not kind or kind in ("tmpfs", "ramfs"):
        raise ValueError(f"{path} requires a disk filesystem; detected {kind!r}")
    return kind


def generate_sample(output, sample, background_reads, background_length):
    # The published sample has 600 REF and 400 ALT reads per locus. For B retain
    # only its first 250 REF reads, then append a separate off-panel workload.
    wanted = [] if sample == "a" else ["-e", 'qname =~ "_0(0[0-9][0-9]|1[0-9][0-9]|2[0-4][0-9])$"']
    header = subprocess.check_output(["samtools", "view", "-H", "--no-PG", TIMING / "timing.bam"])
    output_command = ["samtools", "view", "--no-PG", "-b", "-o", output, "-"]
    with subprocess.Popen(output_command, stdin=subprocess.PIPE) as writer:
        writer.stdin.write(header + f"@SQ\tSN:chrBackground\tLN:{background_length}\n".encode())
        command = ["samtools", "view", *wanted, TIMING / "timing.bam"]
        with subprocess.Popen(command, stdout=subprocess.PIPE) as reader:
            shutil.copyfileobj(reader.stdout, writer.stdin)
            if reader.wait():
                raise RuntimeError("Could not read the public timing alignment")
        rng = random.Random(731 if sample == "a" else 733)
        qualities = bytes(40 + i % 36 for i in range(256))
        sequence = b"A" * 150
        for row in range(background_reads):
            prefix = f"{sample}_{row}\t0\tchrBackground\t{row + 1}\t60\t150M\t*\t0\t0\t".encode()
            writer.stdin.write(prefix + sequence + b"\t" + rng.randbytes(150).translate(qualities) + b"\n")
        writer.stdin.close()
        if writer.wait():
            raise RuntimeError("Could not write generated alignment")
    subprocess.run(["samtools", "index", output], check=True)
    subprocess.run(["samtools", "quickcheck", output], check=True)
    observed = int(subprocess.check_output(["samtools", "view", "-c", output]))
    expected = background_reads + (128_000 if sample == "a" else 32_000)
    if observed != expected:
        raise ValueError(f"Unexpected read count for sample {sample}: {observed} vs {expected}")
    return {"bytes": output.stat().st_size, "reads": observed, "off_panel_reads": background_reads}


def panel_bytes(kind, count):
    """Spread a smaller workload across the same contigs as the full timing panel."""
    data = (TIMING / f"{kind}.tsv").read_bytes().splitlines(keepends=True)
    header = data.pop(0) if kind == "snp" else b""
    if type(count) is not int or not 1 <= count <= len(data):
        raise ValueError(f"{kind.upper()} panel size must be between 1 and {len(data)}")
    return header + b"".join(data[i * len(data) // count] for i in range(count))


def prepare(folder, background, panel_sites=(128, 128)):
    panels = {kind: panel_bytes(kind, count) for kind, count in zip(("dnp", "snp"), panel_sites, strict=True)}
    folder.mkdir()
    disk_type(folder)
    inputs = folder / "inputs"
    inputs.mkdir()
    length = max(background) + 150
    with (inputs / "reference.fa").open("wb") as target:
        target.write((TIMING / "reference.fa").read_bytes())
        target.write(b">chrBackground\n")
        for offset in range(0, length, 64):
            target.write(b"A" * min(64, length - offset) + b"\n")
    subprocess.run(["samtools", "faidx", inputs / "reference.fa"], check=True)
    for kind, panel in panels.items():
        (inputs / f"{kind}.tsv").write_bytes(panel)
    samples = {sample: generate_sample(inputs / f"sample_{i:04d}.bam", sample, count, length)
               for i, (sample, count) in enumerate(zip(IDS, background, strict=True), 1)}
    write_json(folder / "fixture.json", {"samples": samples, "panel_sites": dict(zip(panels, panel_sites)),
               "files": {p.name: digest(p) for p in sorted(inputs.iterdir())}})


def plans(folder, target):
    inputs = folder / "inputs"
    samples = [{"id": key, "kind": "bam", "path": str(inputs / f"sample_{i:04d}.bam")}
               for i, key in enumerate(IDS, 1)]
    reference = str(inputs / "reference.fa")
    dnp = [{"id": "dnp", "workflow": "dnp-call", "inputs": {
        "reference": reference, "samples": list(IDS), "panel": str(inputs / "dnp.tsv")},
        "parameters": {"parallel": True}}]
    snp = [{"id": "snp_" + key, "workflow": "snp-call", "inputs": {
        "reference": reference, "sample": key, "panel": str(inputs / "snp.tsv")},
        "parameters": {"mode": "bam"}} for key in IDS]
    for name, steps in (("combined", dnp + snp), ("dnp", dnp), ("snp", snp)):
        write_json(target / f"{name}.json", {"schema_version": 1, "samples": samples, "steps": steps})


def launch(name, cpus, cpu_budget, memory, target, source=ROOT, *, integrated=False):
    run = target / name
    helpers = source / "src/newpat_scientific"
    env = {key: value for key, value in os.environ.items() if not key.startswith("NEWPAT_")}
    env.update(NEWPAT_EXECUTION_MODE="auto", NEWPAT_CPU_LIMIT=str(cpu_budget),
               NEWPAT_MEMORY_LIMIT_MIB=str(memory), TMPDIR=str(target / "scratch"),
               NEWPAT_SCRATCH_ROOT=str(target / "scratch"))
    if name == "combined":
        env["NEWPAT_CALLER_BENCHMARK"] = "1"
    if integrated:
        env["NEWPAT_EXPERIMENTAL_CALLER_OVERLAP"] = "1"
    options = ExecutionOptions(cpus=cpu_budget, memory_mb=memory)
    capacity = {"cpus": cpu_budget, "memory_mib": memory}
    snapshot = {"host": {"cpus": len(os.sched_getaffinity(0))}, "runtime": {"effective": capacity}}
    env["NEWPAT_FIXED_RESOURCE_BUDGET"] = json.dumps(fixed_execution_budget(snapshot, options))
    env["NEWPAT_DNP_BLOCK_BYTES"] = str(options.dnp_block_mib * 1024 * 1024)
    env["NEWPAT_DNP_BLOCK_LOCI"] = str(options.dnp_block_loci)
    env["PYTHONPATH"] = str(source / "src")
    # A containerized Rscript shim can use this to bind the matching R payload.
    env["NEWPAT_BENCHMARK_SOURCE"] = str(source)
    for library in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS",
                    "NUMEXPR_NUM_THREADS", "BLIS_NUM_THREADS", "VROOM_THREADS"):
        env[library] = "1"
    for variable, helper in {"PARALLEL": "parallel.R", "PLOTS": "plots.R", "SETTINGS": "settings.R",
                             "DNP_BLOCKS": "dnp_blocks.R", "DNP_PILEUP": "dnp_pileup.py",
                             "PROGRESS": "progress.R", "PRESENTATION": "presentation.R"}.items():
        env[f"NEWPAT_{variable}_HELPER"] = str(helpers / helper)
    env["NEWPAT_SETTINGS_REGISTRY"] = str(helpers / "settings_data.json")
    write_json(target / f"{name}-budget.json", json.loads(env["NEWPAT_FIXED_RESOURCE_BUDGET"]))
    command = ["taskset", "-c", ",".join(map(str, cpus)), sys.executable, str(source / "engine/main.py"),
               "execute-plan", "--plan", str(target / f"{name}.json"), "--run-dir", str(run)]
    with (target / f"{name}.log").open("wb") as log:
        return subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)


def schedule(folder, target, strategy, cpus, memory, source=ROOT):
    target.mkdir()
    (target / "scratch").mkdir()
    plans(folder, target)
    if strategy in ("combined", "integrated"):
        jobs = [("combined", cpus, len(cpus), memory)]
    else:
        left = cpus[:max(1, len(cpus) // 2)]
        right = cpus[len(left):] or cpus
        cpu_share = len(cpus) / 2 if len(cpus) == 1 else None
        jobs = [("dnp", left, cpu_share or len(left), memory // 2),
                ("snp", right, cpu_share or len(right), memory - memory // 2)]
    processes = []
    started = time.perf_counter()
    try:
        for name, cores, cpu_budget, mib in jobs:
            process = launch(name, cores, cpu_budget, mib, target, source, integrated=strategy == "integrated")
            processes.append((name, process))
            if strategy == "split-sequential" and process.wait():
                raise RuntimeError(f"Failed {name}; see {target / (name + '.log')}")
        for name, process in processes:
            if process.wait():
                raise RuntimeError(f"Failed {name}; see {target / (name + '.log')}")
    finally:
        for _, process in processes:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait()
    return time.perf_counter() - started, [target / job[0] for job in jobs]


def check_shared_indexes(records, inputs, *, single_plan=True, probe_actions=None):
    """Require one fresh build per input and experiment, including admission work."""
    for i, sample in enumerate(IDS, 1):
        source = inputs / f"sample_{i:04d}.bam"
        indexes = records.get(source, [])
        snp = "snp_" + sample
        steps = sorted(step for step, _ in indexes)
        actions = sorted(index["action"] for _, index in indexes)
        paths = {index["path"] for _, index in indexes}
        if single_plan:
            if (steps not in (["dnp", snp], ["admission/" + snp, "dnp", snp])
                    or actions != ["generated"] + ["reused"] * (len(steps) - 1)
                    or len(paths) != 1):
                raise ValueError(f"{sample}: expected one shared index for DNP and SNP")
            continue
        # A separate SNP plan can index its own inputs in the coverage probe,
        # before assigning samples to workers. Count that build only once.
        probe = (probe_actions or {}).get(snp)
        by_step = {step: index["action"] for step, index in indexes}
        if (steps != ["dnp", snp] or len(paths) != 2 or by_step["dnp"] != "generated"
                or (probe, by_step[snp]) not in ((None, "generated"), ("generated", "reused"))):
            raise ValueError(f"{sample}: expected independent DNP and SNP index builds")


def expected_sites(folder, kind):
    """Read each caller's own panel. Their sites need not coincide."""
    panels = {}
    with (folder / f"inputs/{kind}.tsv").open(encoding="utf-8", newline="") as panel:
        rows = csv.reader(panel, delimiter="\t")
        if kind == "snp" and next(rows, []) != ["pos", "ref", "alt"]:
            raise ValueError("Unexpected SNP timing panel header")
        for row in rows:
            if kind == "dnp":
                chrom, first, second, ref, alt = row
            else:
                location, ref, alt = row
                chrom, first = location.rsplit(":", 1)
                second = None
            if (chrom, first) in panels:
                raise ValueError(f"Duplicate {kind} timing site")
            panels[(chrom, first)] = (second, ref, alt)
    if not panels:
        raise ValueError(f"Empty {kind} timing panel")
    return panels


def _uses_external_indexes(source):
    return source == {"commit": STABLE_09100, "tracked_runtime_diff_sha256": None, "untracked_runtime_sha256": {}}


def _merge_intervals(intervals):
    """Keep gaps between tasks, counting concurrent work only once."""
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _index_build_seconds(acquisition):
    """Wall coverage of recorded DNP index builds, excluding earlier admission work."""
    generated = [s.get("sample_id") for s in acquisition["samples"]
                 if s.get("alignment_index", {}).get("action") == "generated"]
    if not generated or not all(isinstance(s, str) and s for s in generated):
        return None
    pending = set(generated)
    spans = []
    for process in acquisition.get("processes") or []:
        if not isinstance(process, dict):
            return None
        if process.get("stage") != "alignment-index":
            continue
        sample = process.get("sample_id")
        start, end = process.get("started_at_unix"), process.get("finished_at_unix")
        if (not isinstance(sample, str) or sample not in pending or process.get("returncode") != 0
                or not all(type(t) in (float, int) and math.isfinite(t) and t >= 0 for t in (start, end))
                or end <= start):
            return None
        pending.remove(sample)
        spans.append((start, end))
    if pending or len(spans) != len(generated):
        return None
    return round(sum(end - start for start, end in _merge_intervals(spans)), 6)


def _step_timing(events, *, single_plan):
    """Use UTC step boundaries. Overlap and gaps describe wall time, not CPU use."""
    if any(start.utcoffset() is None or end.utcoffset() is None or end < start
           for start, end in events.values()):
        raise ValueError("Invalid or unzoned caller step interval")
    dnp_start, dnp_end = events["dnp"]
    snp = _merge_intervals([events["snp_a"], events["snp_b"]])
    overlap = sum(max(0.0, (min(dnp_end, end) - max(dnp_start, start)).total_seconds())
                  for start, end in snp)
    gap = (snp[0][0] - dnp_end).total_seconds()
    return {
        "overlap_seconds": round(overlap, 6),
        "step_seconds": {key: (end - start).total_seconds() for key, (start, end) in events.items()},
        "snp_union_seconds": round(sum((end - start).total_seconds() for start, end in snp), 6),
        "step_union_seconds": round(sum((end - start).total_seconds()
                                        for start, end in _merge_intervals(events.values())), 6),
        "dnp_to_snp_gap_seconds": gap if single_plan and gap >= 0 else None,
    }


def verify_outcomes(runs, folder, *, source_state_info=None):
    external_indexes = _uses_external_indexes(source_state_info)
    expected = {}
    hashes, events, index_actions = {}, {}, {}
    indexes_by_input = {}
    probe_actions = {}
    acquisition_seconds = {}
    dnp_index_seconds = None
    for run in runs:
        state = json.loads((run / "workflow-state.json").read_bytes())
        if state["status"] != "succeeded":
            raise ValueError(f"{run}: execution did not succeed")
        estimates = run / "parallel/snp/sample-estimates.json"
        if len(runs) > 1 and not external_indexes and estimates.is_file():
            for step, estimate in json.loads(estimates.read_bytes()).items():
                if "index_action" in estimate:
                    if step in probe_actions or estimate["index_action"] != "generated":
                        raise ValueError(f"{step}: expected a fresh SNP probe index")
                    probe_actions[step] = estimate["index_action"]
                    index_actions["probe/" + step] = [estimate["index_action"]]
        decision = run / "parallel/caller-admission/decision.json"
        if decision.is_file():
            for step, index in json.loads(decision.read_bytes()).get("alignment_indexes", {}).items():
                identity = "admission/" + step
                indexes_by_input.setdefault(Path(index["source"]), []).append((identity, index))
                index_actions[identity] = [index["action"]]
        for step in state["steps"]:
            identity = step["id"]
            start, end = (datetime.fromisoformat(step[f"{key}_utc"]) for key in ("started", "finished"))
            if identity in events or step["status"] != "succeeded":
                raise ValueError(f"Invalid step in benchmark: {identity}")
            events[identity] = (start, end)
            kind = "dnp" if step["workflow"] == "dnp-call" else "snp"
            if kind not in expected:
                expected[kind] = expected_sites(folder, kind)
            panels = expected[kind]
            artifacts = step["artifacts"]
            declared = artifacts[f"{kind}-summary"]["genotypes"]
            selected = {"genotypes/" + identity: declared}
            tables = artifacts[f"{kind}-tables"]
            names = []
            for output in tables:
                sample = output["sample"]
                names.append(sample)
                ref_count, alt_count, gt = {"a": (600, 400, "0/1"), "b": (250, 0, "0/0")}[sample]
                seen = set()
                with (run / output["path"]).open() as table:
                    for row in csv.DictReader(table, delimiter="\t"):
                        key = (row["chr"], row["pos1" if kind == "dnp" else "pos"])
                        if key not in panels:
                            raise ValueError(f"Unexpected {sample} result in {identity}: {key}")
                        second, ref, alt = panels[key]
                        counts = tuple(int(row[field]) for field in ("N_REF", "N_ALT", "N_Other"))
                        if (key in seen or counts != (ref_count, alt_count, 0) or row["GT"] != gt
                                or row["REF"] != ref or row["ALT"] != alt
                                or (kind == "dnp" and row["pos2"] != second)):
                            raise ValueError(f"Unexpected {sample} result in {identity}: {key}")
                        seen.add(key)
                if seen != panels.keys():
                    raise ValueError(f"Missing sites in {identity}")
                selected[f"{kind}/{sample}"] = output
            expected_samples = list(IDS) if kind == "dnp" else [identity.removeprefix("snp_")]
            if sorted(names) != sorted(expected_samples):
                raise ValueError(f"Unexpected samples in {identity}: {names}")
            for key, artifact in selected.items():
                actual = digest(run / artifact["path"])
                if actual != artifact["sha256"] or key in hashes:
                    raise ValueError(f"Changed or duplicated result: {key}")
                hashes[key] = actual
            metadata = "dnp-pileup.json" if kind == "dnp" else "snp-acquisition.json"
            acquisition = json.loads((run / step["work_dir"] / metadata).read_bytes())
            source = acquisition["samples"] if kind == "dnp" else [acquisition]
            acquisition_seconds[identity] = acquisition.get("elapsed_seconds")
            if external_indexes:
                if any("alignment_index" in item for item in source):
                    raise ValueError(f"{identity}: unexpected private index evidence for 0.9.100")
                index_actions[identity] = ["not-recorded-0.9.100"] * len(source)
                continue
            if kind == "dnp":
                dnp_index_seconds = _index_build_seconds(acquisition)
            index_actions[identity] = [item["alignment_index"]["action"] for item in source]
            for item in source:
                index = item["alignment_index"]
                indexes_by_input.setdefault(Path(index["source"]), []).append((identity, index))
        for summary in state.get("snp_summary", []):
            artifact = summary["genotypes"]
            actual = digest(run / artifact["path"])
            if "genotypes/merged-snp" in hashes or actual != artifact["sha256"]:
                raise ValueError("Invalid joint SNP result")
            hashes["genotypes/merged-snp"] = actual
    if set(events) != {"dnp", "snp_a", "snp_b"} or len(hashes) != 8:
        raise ValueError("Incomplete set of caller results")
    if not external_indexes:
        check_shared_indexes(indexes_by_input, folder / "inputs", single_plan=len(runs) == 1,
                             probe_actions=probe_actions)
    return hashes, {**_step_timing(events, single_plan=len(runs) == 1), "index_actions": index_actions,
                    "sample_loci_checked": sum(len(panel) for panel in expected.values()) * len(IDS),
                    "dnp_index_build_seconds": dnp_index_seconds,
                    "acquisition_seconds": acquisition_seconds}


def source_state(source):
    head = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
    changes = subprocess.check_output(["git", "-C", source, "diff", "--binary", "HEAD", "--",
                                       "src", "engine", "scientific"])
    untracked = subprocess.check_output(["git", "-C", source, "ls-files", "-z", "--others", "--exclude-standard",
                                         "--", "src", "engine", "scientific"], text=True)
    return {"commit": head, "tracked_runtime_diff_sha256": hashlib.sha256(changes).hexdigest() if changes else None,
            "untracked_runtime_sha256": {name: digest(source / name) for name in untracked.split("\0") if name}}


def run_evidence(runs):
    budgets, probes, pools = {}, {}, {}
    for run in runs:
        budget = json.loads((run.parent / f"{run.name}-budget.json").read_bytes())
        budgets[run.name] = {key: budget[key] for key in ("cpu_limit", "worker_ceiling", "memory_capacity_mib",
                                                          "memory_budget_mib")}
        estimates = run / "parallel/snp/sample-estimates.json"
        if estimates.exists():
            phase = json.loads((estimates.parent / "budget.json").read_bytes())
            pools[run.name] = {key: phase.get(key) for key in ("workers", "worker_ceiling", "memory_budget_mib")}
            for step, evidence in json.loads(estimates.read_bytes()).items():
                probes[step] = {key: evidence[key] for key in ("probe_status", "basis", "index_access",
                                "observations", "peak_depth_bound", "estimate_seconds", "exclusive") if key in evidence}
    return {"fixed_budgets": budgets, "snp_probes": probes, "snp_pools": pools}


def integrated_evidence(run, overlap, strategy):
    states = list(run.rglob("workflow-state.json"))
    if states != [run / "workflow-state.json"]:
        raise ValueError(f"{run}: expected a single experiment state")
    state = json.loads(states[0].read_bytes())
    fixed = json.loads((run.parent / f"{run.name}-budget.json").read_bytes())
    return caller_schedule_evidence(run, state, fixed, overlap, experimental=strategy == "integrated")


def run_matrix(folder, results, budgets, memory, rounds, candidate=None, baseline=ROOT, *, integrated=False):
    import resource
    if rounds < 2 or len(set(budgets)) != len(budgets):
        raise ValueError("At least two rounds and unique CPU budgets are required")
    if integrated and candidate:
        raise ValueError("Integrated scheduling must be compared on the same runtime revision")
    ExecutionOptions(memory_mb=memory)
    split_plans = candidate is None and not integrated
    if split_plans:
        ExecutionOptions(memory_mb=memory // 2)
    available = sorted(os.sched_getaffinity(0))
    if not budgets or any(c < 1 or c > len(available) for c in budgets):
        raise ValueError(f"CPU budgets must be within the process affinity: {available}")
    fixture = json.loads((folder / "fixture.json").read_bytes())
    counts = fixture.get("panel_sites", {"dnp": 128, "snp": 128})
    for kind in ("dnp", "snp"):
        if (folder / f"inputs/{kind}.tsv").read_bytes() != panel_bytes(kind, counts[kind]):
            raise ValueError(f"Input differs from the requested {kind} timing panel")
    for name, expected in fixture["files"].items():
        if digest(folder / "inputs" / name) != expected:
            raise ValueError("Input no longer matches the generated fixture")
    results.mkdir()
    sources = {"combined": source_state(baseline)}
    if candidate:
        sources["candidate"] = source_state(candidate)
    report = {"schema": 1, "source_commit": sources["combined"]["commit"], "sources": sources,
        "budget_builder": {**source_state(ROOT), "module_sha256": {
            name: digest(ROOT / name) for name in ("src/newpat/resources.py", "src/newpat/experiments/options.py")}},
        "filesystem": {"inputs": disk_type(folder), "outputs_and_temporary_files": disk_type(results)},
        "host": {"platform": platform.platform(), "os": platform.system(), "architecture": platform.machine(),
                 "python": platform.python_version()},
        "memory_allowance_mib": memory, "process_affinity": available, "fixture": fixture,
        "samtools": subprocess.check_output(["samtools", "--version-only"], text=True).strip(),
        "r": subprocess.check_output(["Rscript", "--version"], text=True, stderr=subprocess.STDOUT).strip(),
        "cache": "warm; full input hashes checked before measurements; no OS cache flush",
        "runs": []}
    expected = None

    def timed(round_number, cpu, strategy):
        nonlocal expected
        target = results / f"round-{round_number}-{cpu}-{strategy}"
        implementation = candidate if strategy == "candidate" else baseline
        layout = "combined" if strategy == "candidate" else strategy
        r0 = resource.getrusage(resource.RUSAGE_CHILDREN)
        seconds, runs = schedule(folder, target, layout, available[:cpu], memory, implementation)
        r1 = resource.getrusage(resource.RUSAGE_CHILDREN)
        try:
            revision = sources["candidate" if strategy == "candidate" else "combined"]
            hashes, metrics = verify_outcomes(runs, folder, source_state_info=revision)
        except (ValueError, KeyError, OSError) as exc:
            raise RuntimeError(f"Scientific validation failed in {target}: {exc}") from exc
        if expected is not None and hashes != expected:
            raise RuntimeError(f"Scientific outputs differ: {target}")
        expected = report["scientific_table_sha256"] = hashes
        metrics.update(run_evidence(runs))
        if integrated:
            metrics["caller_execution"] = integrated_evidence(runs[0], metrics["overlap_seconds"], strategy)
        metrics.update(round=round_number, cpu=cpu, strategy=strategy, wall_seconds=round(seconds, 6),
                       process_cpu_seconds=round(r1.ru_utime + r1.ru_stime - r0.ru_utime - r0.ru_stime, 6),
                       inblock=r1.ru_inblock - r0.ru_inblock, oublock=r1.ru_oublock - r0.ru_oublock)
        report["runs"].append(metrics)
        write_json(results / "report.json", report)
        print(f"round={round_number} cpu={cpu} {strategy} seconds={seconds:.3f} overlap={metrics['overlap_seconds']:.3f}", flush=True)

    alternative = "split-concurrent" if split_plans else "integrated" if integrated else "candidate"
    strategies = ("combined", alternative)
    for strategy in strategies:
        timed(0, max(budgets), strategy)
    for round_index in range(rounds):
        # Rotate both CPU budgets and strategy order to spread cache/time effects.
        pivot = round_index % len(budgets)
        for cpu in budgets[pivot:] + budgets[:pivot]:
            order = list(strategies)
            if round_index % 2:
                order.reverse()
            if split_plans and cpu == max(budgets):
                order.insert((2 - round_index) % 3, "split-sequential")
            for strategy in order:
                timed(round_index + 1, cpu, strategy)
    for name, expected in fixture["files"].items():
        if digest(folder / "inputs" / name) != expected:
            raise ValueError("The benchmark modified an input")
    if source_state(baseline) != sources["combined"] or (candidate and source_state(candidate) != sources["candidate"]):
        raise ValueError("The engine sources changed during the benchmark")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("prepare")
    make.add_argument("folder", type=Path, help="New directory on a disk filesystem")
    make.add_argument("--background-reads", type=int, nargs=2, default=(1_000_000, 400_000))
    make.add_argument("--panel-sites", type=int, nargs=2, default=(128, 128), metavar=("DNP", "SNP"),
                      help="Select 1–128 sites per caller from the timing fixture (default: 128 128)")
    run = commands.add_parser("run")
    run.add_argument("folder", type=Path)
    run.add_argument("results", type=Path, help="New output directory on disk")
    run.add_argument("--cpus", type=int, nargs="+", default=[1, 2, 4])
    run.add_argument("--memory-mib", type=int, required=True, help="Total engine planning allowance")
    run.add_argument("--rounds", type=int, default=3)
    run.add_argument("--baseline-revision", type=Path, default=ROOT, help="Checkout used for the baseline plans")
    comparison = run.add_mutually_exclusive_group()
    comparison.add_argument("--integrated", action="store_true", help=(
        "Compare ordinary and experimental caller scheduling in one combined plan on the same revision."))
    comparison.add_argument("--compare-revision", type=Path, help=(
        "Instead of splitting callers, compare combined plans from the baseline checkout and the supplied "
        "checkout. An Rscript container wrapper must mount the checkout in NEWPAT_BENCHMARK_SOURCE."))
    args = parser.parse_args()
    if args.command == "prepare":
        if min(args.background_reads) < 0:
            parser.error("background-reads must be nonnegative")
        prepare(args.folder.resolve(), args.background_reads, args.panel_sites)
    else:
        def terminate(signum, frame):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, terminate)
        candidate = args.compare_revision.resolve() if args.compare_revision else None
        run_matrix(args.folder.resolve(), args.results.resolve(), args.cpus, args.memory_mib, args.rounds, candidate,
                   args.baseline_revision.resolve(), integrated=args.integrated)


if __name__ == "__main__":
    main()
