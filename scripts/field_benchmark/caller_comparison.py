"""Paired timings for one installed DNPcall + SNPcall job on supplied BAMs."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
import time
import traceback
from uuid import uuid4

import field_benchmark as bench
from measurements import caller_schedule_evidence, read_run_metrics


def schedule(rounds, first, *, other=None):
    """Keep the first access separate and warm both modes before timed pairs."""
    modes = (first, other or ("overlap" if first == "ordinary" else "ordinary"))
    yield "first-access", 0, modes[0]
    yield "warmup", 0, modes[1]
    for pair in range(1, rounds + 1):
        for mode in modes if pair % 2 else reversed(modes):
            yield "paired", pair, mode


def input_stamps(files):
    stamps = {}
    for label, path in files.items():
        stat = path.stat()
        bench.require(path.is_file() and stat.st_size > 0, f"File vuoto o mancante: {path}")
        stamps[label] = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return stamps


def input_files(samples, reference, dnp, snp):
    files = {"FASTA": reference, "FAI": Path(str(reference) + ".fai")}
    if dnp:
        files["DNP-panel"] = dnp
    if snp:
        files["SNP-panel"] = snp
    if reference.suffix.lower() in (".gz", ".bgz", ".bgzf"):
        files["GZI"] = Path(str(reference) + ".gzi")
    for alias, bam in samples.items():
        files[alias] = bam
        for suffix in (".bai", ".csi"):
            for label, path in ((alias + ".bam" + suffix, Path(str(bam) + suffix)), (alias + suffix, bam.with_suffix(suffix))):
                if path.is_file():
                    files[label] = path
    return files


def time_job(install, session, name, experimental, samples, reference, dnp, snp, *,
             limits=(), ordinary_cli=False, diagnostics=False, deadline=None, panel_control=False):
    # Extended diagnostics suppress concurrent callers. Never enable them on a timed pair.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("NEWPAT_", "NIPAT_", "PYTHON"))}
    cli = list(install.cli)
    if install.backend == "lima":
        # NewPat.command clears all inherited NEWPAT_* variables.
        cli.extend(["--field-callers", "overlap" if experimental else "ordinary"])
    elif not ordinary_cli:
        env["NEWPAT_CALLER_BENCHMARK"] = "1"
        if experimental:
            env["NEWPAT_EXPERIMENTAL_CALLER_OVERLAP"] = "1"
    if panel_control:
        bench.require(ordinary_cli and not experimental and not diagnostics and install.backend == "wsl",
                      "Il controllo separato richiede una prova ordinaria su Windows.")
        env["NEWPAT_BENCHMARK_PANEL_CHECK"] = "1"
    if diagnostics:
        bench.require(ordinary_cli and not experimental, "Diagnostica incompatibile con il confronto dei caller.")
        cli.append("--performance-diagnostics")
    caller = "both" if dnp and snp else "dnp" if dnp else "snp"
    command = [*cli, "--data-dir", str(session / "data"), "--runs-dir", str(session / "runs"),
               "--execution-mode", "auto", *limits, "workflow", "analyze", "--caller", caller,
               "--reference", str(reference)]
    if dnp:
        command.extend(["--dnp-panel", str(dnp)])
    if snp:
        command.extend(["--snp-panel", str(snp)])
    command.extend(["--run-name", name])
    for alias, path in samples.items():
        command.extend(["--sample", alias, str(path)])
    group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    bench.bounded_wait(deadline, 0)
    with (session / (name + ".log")).open("xb") as log:
        started = time.perf_counter()
        proc = subprocess.Popen(command, cwd=session, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **group)
        try:
            while True:
                try:
                    return proc.wait(timeout=bench.bounded_wait(deadline, 30)), time.perf_counter() - started
                except subprocess.TimeoutExpired:
                    print(f"  {name} · {time.perf_counter() - started:.0f} s", flush=True)
        except BaseException:
            bench.cancel_wave(install, session, {name: proc})
            raise


def signatures(run, install, helpers, samples, reference, dnp, snp, *, diagnostics=False):
    verify, check_plan = helpers
    verify(run, install.image)
    record = bench.read(run / "run.json")
    bench.check_client_identity(record, install)
    opts = record["execution_options"]
    bench.require(opts.get("execution_mode") == "auto" and opts.get("performance_diagnostics") is diagnostics
                  and opts.get("max_workers") is None, "Profilo effettivo diverso da quello richiesto.")
    workflows = (["dnp-call"] if dnp else []) + (["snp-call"] * len(samples) if snp else [])
    root, plan, state = check_plan(run, workflows)
    mounts = {m["container_path"]: Path(m["host_path"]).resolve() for m in record["input_mounts"] if m["read_only"]}
    bench.require([(s["id"], mounts.get(s["path"])) for s in plan["samples"]] == list(samples.items()),
                  "BAM o campioni del piano diversi dalla richiesta.")
    expected_samples = {}
    for step in plan["steps"]:
        is_dnp = step["workflow"] == "dnp-call"
        inputs = step["inputs"]
        bench.require(mounts.get(inputs["reference"]) == reference and mounts.get(inputs["panel"]) == (dnp if is_dnp else snp),
                      "Riferimento o pannello diverso da quello richiesto.")
        expected_samples[step["id"]] = list(samples) if is_dnp else [inputs["sample"]]
        if is_dnp:
            bench.require(inputs["samples"] == list(samples), "Campioni del calling DNP diversi dalla richiesta.")
    tables, settings = {}, {}
    for step in state["steps"]:
        kind = step["workflow"].split("-")[0]
        identity = step["id"]
        artifacts = step["artifacts"]
        items = artifacts[kind + "-tables"]
        bench.require([item["sample"] for item in items] == expected_samples[identity], "Campioni delle tabelle inattesi.")
        for item in items:
            key = kind + "/" + item["sample"]
            bench.require(key not in tables, "Tabella di calling duplicata.")
            tables[key] = bench.artifact_digest(item)
        tables["genotypes/" + identity] = bench.artifact_digest(artifacts[kind + "-summary"]["genotypes"])
        settings[identity] = bench.read(root / "steps" / identity / "output/scientific-settings.json")["parameters"]
    kinds = [kind for kind, panel in (("dnp", dnp), ("snp", snp)) if panel]
    bench.require(all(kind + "/" + alias in tables for alias in samples for kind in kinds), "Tabelle mancanti.")
    groups = state.get("snp_summary", [])
    bench.require(len(groups) == int(bool(snp) and len(samples) > 1), "Riepilogo SNP multi-campione mancante o inatteso.")
    if groups:
        group, = groups
        bench.require(group["samples"] == list(samples), "Campioni del riepilogo SNP diversi dal piano.")
        joint = group["genotypes"]
        path = (root / joint["path"]).resolve()
        bench.require(not Path(joint["path"]).is_absolute() and path.is_relative_to(root.resolve()) and path.is_file()
                      and bench.digest(path) == joint["sha256"], "Impronta del riepilogo SNP non verificata.")
        tables["genotypes/joint-snp"] = joint["sha256"]
    return {"tables": tables, "settings": settings}


def observe(run, experimental, *, metrics=None):
    record = bench.read(run / "run.json")
    env = bench.read(run / "work/engine-compose.json")["services"]["scientific"]["environment"]
    bench.require(record["runtime"]["engine"].get("experimental_caller_overlap") == "fixed-grant-caller-overlap-v1",
                  "Il motore installato non supporta il confronto dei caller.")
    bench.require(env.get("NEWPAT_EXPERIMENTAL_CALLER_OVERLAP") == ("1" if experimental else None),
                  "Il client non ha trasmesso la modalità di confronto richiesta.")
    bench.require(env.get("NEWPAT_CALLER_BENCHMARK") == "1",
                  "Il client non ha richiesto la misura del picco di memoria.")
    fixed = record["resource_budget"]
    bench.require(json.loads(env["NEWPAT_FIXED_RESOURCE_BUDGET"]) == fixed,
                  "Il budget registrato non corrisponde a quello del motore.")
    root = run / "output/workflow"
    if metrics is None:
        metrics = read_run_metrics(run)
    bench.require_no_oom(metrics)
    overlap = metrics["dnp_snp_step_overlap_seconds"]
    evidence = caller_schedule_evidence(root, bench.read(root / "workflow-state.json"), fixed, overlap,
                                        experimental=experimental)
    admission = evidence.get("admission", {})
    # A rejected probe can leave a partial set of estimates.
    workload = {key: admission.get(key) for key in ("site_samples", "minimum_capacity_mib",
                                                   "dnp_task_estimate_mib", "coordinator_rss_mib")}
    estimates = list(admission.get("snp_task_estimates_mib", {}).values())
    expected = sum(step["kind"] == "snp-call" for step in metrics["steps"])
    workload["largest_snp_task_mib"] = (max(estimates) if estimates and len(estimates) == expected
                                        and all(type(n) is int and n > 0 for n in estimates) else None)
    queue = metrics["admission"]
    alone = (type(queue["participants_at_admission"]) is int and queue["participants_at_admission"] == 1
             and queue["waited"] is False)
    return {"budget": {key: fixed[key] for key in ("worker_ceiling", "cpu_limit", "memory_capacity_mib",
                                                   "memory_budget_mib", "memory_reserve_fraction")},
            **{k: metrics[k] for k in ("host", "host_limits", "vm", "vm_configured", "vm_suggested")},
            "queue": queue, "admitted_alone_without_wait": alone, "workload": workload,
            "overlap_seconds": overlap, "worker_overlap_seconds": evidence["worker_overlap_seconds"],
            "worker_records_complete": evidence["worker_records_complete"],
            "steps": [{"kind": row["kind"], "ordinal": row["ordinal"], "seconds": row["wall_seconds"]}
                      for row in metrics["steps"]],
            "decision": evidence["decision"], "allocations": evidence["allocations"], "phases": evidence["phases"],
            "reason": admission.get("reason"),
            "admission_seconds": admission.get("admission_seconds"),
            "admission_index_timings": evidence["admission_index_timings"],
            "cgroup_peak_mib": evidence["cgroup_peak_mib"]}


def summarize(trials):
    pairs = {}
    for row in trials:
        if row["stage"] == "paired":
            pairs.setdefault(row["pair"], {})[row["mode"]] = row
    results = []
    for number, pair in pairs.items():
        ordinary, overlap = pair["ordinary"], pair["overlap"]
        same = ordinary["budget"] == overlap["budget"]
        isolated = all(trial.get("admitted_alone_without_wait") is True for trial in (ordinary, overlap))
        results.append({"pair": number, "same_budget": same, "isolated": isolated,
                        "ordinary_seconds": ordinary["wall_seconds"],
                        "overlap_requested_seconds": overlap["wall_seconds"], "decision": overlap["decision"],
                        "change_percent": (100 * (overlap["wall_seconds"] / ordinary["wall_seconds"] - 1)
                                           if same and isolated and overlap["decision"] == "admitted" else None)})
    budgets = [pair["ordinary"]["budget"] for pair in pairs.values()]
    comparable = bool(results) and all(row["same_budget"] for row in results) and all(b == budgets[0] for b in budgets)
    admitted = sum(row["decision"] == "admitted" for row in results)
    observed = bool(results) and admitted == len(results)
    isolated = bool(results) and all(row["isolated"] for row in results)
    return {"pairs": results, "comparable": comparable, "pairs_with_overlap": admitted,
            "all_pairs_overlapped": observed, "all_pairs_isolated": isolated,
            "median_paired_change_percent": (median(row["change_percent"] for row in results)
                                             if comparable and observed and isolated else None)}


def measurement_coverage(trials):
    """Count all trials, including first access and warmup, independently of timing eligibility."""
    total = len(trials)

    def counts(complete, lower_bounds=0):
        missing = total - complete - lower_bounds
        status = ("unavailable" if missing == total else "complete" if complete == total else "partial")
        return {"status": status, "complete": complete, "missing": missing}

    peaks = sum(row["cgroup_peak_mib"] is not None for row in trials)
    exact = lower_bounds = 0
    for row in trials:
        seconds = row["worker_overlap_seconds"]
        if seconds is not None:
            if row["worker_records_complete"]:
                exact += 1
            elif seconds > 0:
                lower_bounds += 1
    return {"trials": total, "memory_peak": counts(peaks),
            "worker_overlap": {**counts(exact, lower_bounds), "lower_bounds": lower_bounds}}


def print_coverage(coverage):
    total = coverage["trials"]
    memory = coverage["memory_peak"]
    workers = coverage["worker_overlap"]
    print(f"Picco di memoria del motore · misure complete {memory['complete']}/{total}"
          f" · assenti {memory['missing']}")
    print(f"Simultaneità dei processi · misure complete {workers['complete']}/{total}"
          f" · solo limite inferiore {workers['lower_bounds']} · assenti {workers['missing']}")


def sample_paths(paths):
    samples = {}
    for number, value in enumerate(paths, 1):
        path = value.expanduser().resolve(strict=True)
        bench.require(path.is_file() and path.suffix.lower() == ".bam", "Seleziona un file BAM per ciascun campione.")
        bench.require(not any(path.samefile(previous) for previous in samples.values()),
                      "Ogni campione del confronto richiede un BAM distinto.")
        samples[f"Sample{number:04d}"] = path
    return samples


def resolve_panels(options):
    dnp = options.dnp_panel.expanduser().resolve(strict=True) if options.dnp_panel else None
    snp = options.snp_panel.expanduser().resolve(strict=True) if options.snp_panel else None
    bench.require(dnp or snp, "Indica almeno un pannello.")
    bench.require(not (dnp and snp and dnp.samefile(snp)),
                  "Seleziona due file diversi per i pannelli DNP e SNP.")
    return dnp, snp


def run(options, app, output):
    bench.require(options.rounds >= 2, "Servono almeno due coppie per alternare l’ordine delle modalità.")
    bench.require(options.reference and options.dnp_panel and options.snp_panel,
                  "Con --bam indica --reference, --dnp-panel e --snp-panel.")
    reference = options.reference.expanduser().resolve(strict=True)
    dnp, snp = resolve_panels(options)
    samples = sample_paths(options.bam)

    def inputs():
        return input_files(samples, reference, dnp, snp)

    session = output / ("NewPat-callers-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8])
    session.mkdir(parents=True)
    print(f"Sessione locale: {session}", flush=True)
    report = {"schema_version": 1, "profile": "installed-paired-callers", "status": "IN_CORSO",
              "started_utc": datetime.now(timezone.utc).isoformat(), "platform": sys.platform,
              "os_release": platform.release(), "architecture": platform.machine(), "trials": [],
              "cache": "First access is timed before the kit hashes the inputs. Prior OS/VM cache state is unverified. "
                       "Timed pairs follow both initial runs and a full input read.",
              "timing_scope": "One installed CLI invocation through exit, including any per-launch runtime checks. "
                              "Initial installation and runtime checks, kit validation and PDF export are outside the timer."}
    bench.save(session, report)
    try:
        sys.path[:0] = [str(app / "src"), str(app / "scripts/acceptance")]
        preparing = time.perf_counter()
        install, verify, check_plan = bench.installation(app, session)
        report["preparation_seconds"] = time.perf_counter() - preparing
        report.update(version=install.version, commit=install.commit, image=install.image, backend=install.backend)
        initial = input_stamps(inputs())
        baseline = None
        for stage, pair, mode in schedule(options.rounds, options.first):
            name = f"{stage}-{pair}-{mode}"
            row = {"stage": stage, "pair": pair, "mode": mode, "status": "IN_CORSO"}
            report["trials"].append(row)
            bench.save(session, report)
            bench.require(input_stamps(inputs()) == initial, "Gli input sono cambiati tra due esecuzioni.")
            print(f"{stage} {pair} · {mode}", flush=True)
            code, seconds = time_job(install, session, name, mode == "overlap", samples, reference, dnp, snp)
            row["wall_seconds"] = seconds
            bench.require(code == 0 and seconds > 0, f"Il job {name} non è riuscito. Consulta il log locale.")
            folder = session / "runs" / name
            signature = signatures(folder, install, (verify, check_plan), samples, reference, dnp, snp)
            if baseline is None:
                report["signatures"] = baseline = signature
            bench.require(signature == baseline, "Le tabelle scientifiche o i parametri differiscono dal primo job.")
            row.update(observe(folder, mode == "overlap"))
            bench.require(input_stamps(inputs()) == initial, "Gli input sono cambiati durante il job.")
            if stage == "first-access":
                report["inputs"] = bench.snapshot(inputs())
            row["status"] = "PASS"
            bench.save(session, report)
        bench.require(bench.snapshot(inputs()) == report["inputs"] and input_stamps(inputs()) == initial,
                      "Le impronte finali degli input non corrispondono.")
        bench.verify_installation(install)
        report["inputs_unchanged"] = True
        report["comparison"] = summarize(report["trials"])
        comparison = report["comparison"]
        report["status"] = ("BUDGET_DIFFERENTI" if not comparison["comparable"]
                            else "CONFRONTO_INCOMPLETO" if comparison["median_paired_change_percent"] is None
                            else "PASS")
        coverage = report["measurement_coverage"] = measurement_coverage(report["trials"])
        report["memory_peak_status"] = ("complete" if coverage["memory_peak"]["status"] == "complete"
                                        else "incomplete")
    except KeyboardInterrupt:
        report["status"] = "INTERROTTO"
    except Exception as exc:
        report["status"] = "FAIL"
        (session / "errore-locale.log").write_text(traceback.format_exc(), encoding="utf-8")
        print(str(exc), file=sys.stderr)
    finally:
        if report["trials"] and report["trials"][-1]["status"] == "IN_CORSO":
            report["trials"][-1]["status"] = report["status"]
        bench.save(session, report)
        if "measurement_coverage" in report:
            print(f"Esito del confronto · {report['status']}")
            print_coverage(report["measurement_coverage"])
        print(f"{report['status']} · {session / 'report.json'}", flush=True)
    return 0 if report["status"] == "PASS" else 1
