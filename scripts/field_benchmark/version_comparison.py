"""Compare the published 0.9.100 with an independently installed Windows review build."""
import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
from statistics import median
import sys
import time
import traceback
from uuid import uuid4

import caller_comparison as callers
import field_benchmark as bench
from field_benchmark import require
from measurements import is_overlap_proof, read_run_metrics


STABLE = "9bdfcc6fa65c890a4d2673d312012220412230a2"
BUDGET = ("worker_ceiling", "cpu_limit", "memory_capacity_mib", "memory_budget_mib", "memory_reserve_fraction")


def baseline_app(pointer):
    path = pointer.expanduser().resolve(strict=True)
    require(path.is_file() and path.name.lower() in {"current.json", "newpat.exe"},
            "Scegli current.json della ZIP o NewPat.exe del setup 0.9.100.")
    if path.name.lower() == "current.json":
        directory = Path(bench.read(path)["app_dir"])
        require(directory.is_absolute(), "Percorso di installazione 0.9.100 non valido.")
        app = directory.resolve(strict=True)
    else:
        app = path.parent
    manifest = bench.read(bench.manifest_path(app))
    require(manifest.get("version") == "0.9.100" and manifest.get("source_commit") == STABLE,
            "Serve la 0.9.100 ufficiale, commit 9bdfcc6.")
    return app, manifest


def prepare(app, pointer, session):
    stable, manifest = baseline_app(pointer)
    require(not app.samefile(stable), "Scegli due installazioni distinte.")
    for directory in (app / "scripts/acceptance", app / "src"):
        if str(directory) not in sys.path:
            sys.path.insert(0, str(directory))
    for arm in ("candidate", "stable"):
        (session / arm).mkdir()
    candidate, verify, check_plan = bench.installation(app, session / "candidate")
    require(candidate.commit != STABLE and candidate.version.startswith("1.") and candidate.backend == "wsl",
            "Avvia il kit abbinato alla 1.0 per Windows.")
    reference = bench.windows_installation(stable, session / "stable", manifest)
    return {"stable": reference, "candidate": candidate}, (verify, check_plan)


def _check_index_screen(doc, dnp):
    """The integrated check must be attributable to this one private build."""
    samples = doc["samples"] if dnp else [doc]
    message = "Verifica delle letture durante la creazione del BAI non documentata o incoerente."
    require(len(samples) == 1 and doc.get("overlap_checked_at_index") is True
            and "overlap_proof" not in doc and isinstance(doc.get("processes"), list)
            and not any(p.get("stage") == "overlap-check" for p in doc["processes"]), message)
    index = samples[0]["alignment_index"]
    screen = index.get("pair_screen")
    require(index.get("action") == "generated" and index.get("format") == "BAI"
            and isinstance(screen, dict) and screen.get("result") == "clear"
            and is_overlap_proof(screen.get("binding"))
            and all(type(screen.get(k)) in (int, float) and math.isfinite(screen[k]) and screen[k] >= 0
                    for k in ("elapsed_seconds", "cpu_seconds")), message)
    if dnp:
        builds = [p for p in doc["processes"] if p.get("stage") == "alignment-index"]
        require(len(builds) == 1 and builds[0].get("outcome") == "succeeded"
                and type(builds[0].get("returncode")) is int and builds[0]["returncode"] == 0
                and samples[0].get("sample_id") and builds[0].get("sample_id") == samples[0]["sample_id"], message)
        threads = builds[0].get("extra_threads")
    else:
        threads = index.get("extra_threads")
    require(type(threads) is int and 2 <= threads <= 4, message)


def _dnp_overlap_proofs(doc):
    """Every part of a scan must have completed successfully with zero unsafe records."""
    if "overlap_checked_at_index" in doc:
        _check_index_screen(doc, True)
        index = doc["samples"][0]["alignment_index"]
        if is_overlap_proof(index.get("panel_proof")):
            yield index["path"], index["panel_proof"]
        return
    groups = {}
    for process in doc.get("processes", []):
        path, proof = process.get("overlap_index_path"), process.get("overlap_proof")
        if process.get("stage") == "overlap-check" and isinstance(path, str) and is_overlap_proof(proof):
            groups.setdefault((path, proof), []).append(process)
    for key, checks in groups.items():
        count = len(checks)
        seen = set()
        for check in checks:
            parts = check.get("overlap_parts")
            task = check.get("task_index", 1 if count == 1 else None)
            if (type(parts) is not int or parts != count or type(task) is not int or not 1 <= task <= count
                    or task in seen or check.get("outcome") != "succeeded"
                    or any(type(check.get(k)) is not int or check[k] != 0
                           for k in ("returncode", "potential_overlap_records"))):
                break
            seen.add(task)
        else:
            yield key


def _check_regional_outputs(doc):
    """Check that the last attempt produced every expected sample/contig fragment."""
    samples = doc["samples"]
    tasks = doc.get("parallel", {}).get("tasks")
    message = "Pileup regionali dei campioni incompleti o duplicati."
    require(type(tasks) is int and tasks >= 2 * len(samples), message)
    by_sample = {}
    for number, item in enumerate(samples, 1):
        key = item.get("sample_id")
        require(isinstance(key, str) and key and key not in by_sample
                and item.get("pileup") == f"sample-{number:04d}.pileup"
                and type(item.get("pileup_bytes")) is int and item["pileup_bytes"] >= 0, message)
        by_sample[key] = set()
    final = {}
    for proc in doc["processes"]:
        if proc.get("stage") != "mpileup-chromosome":
            continue
        task = proc.get("task_index")
        require(type(task) is int and 1 <= task <= tasks, message)
        if task in final:
            first = final[task]
            require(first.get("retry_reason") and proc.get("attempt") == "serial-retry"
                    and all(first.get(k) == proc.get(k) for k in ("sample_id", "contig")), message)
        else:
            require("attempt" not in proc, message)
        final[task] = proc
    require(len(final) == tasks, message)
    for proc in final.values():
        key, contig = proc.get("sample_id"), proc.get("contig")
        require(proc.get("outcome") == "succeeded" and type(proc.get("returncode")) is int
                and proc["returncode"] == 0 and not proc.get("retry_reason")
                and isinstance(key, str) and key in by_sample and isinstance(contig, str) and contig
                and contig not in by_sample[key], message)
        by_sample[key].add(contig)
    reference = next(iter(by_sample.values()))
    require(all(group == reference for group in by_sample.values()), message)


def private_indexes(root, sample_count):
    """Prove a fresh build for each sample, including indexes prepared by SNP estimation."""
    estimates = root / "parallel/snp/sample-estimates.json"
    probes = bench.read(estimates) if estimates.exists() else {}
    generated = {}
    # Experimental caller admission may prepare the index before either caller.
    # This evidence is scoped to the current workflow, never to the installation.
    decision = root / "parallel/caller-admission/decision.json"
    prepared = {}
    if decision.exists():
        admission = bench.read(decision)
        prepared = admission.get("alignment_indexes")
        require(admission.get("interface") == "caller-overlap-admission-v1" and isinstance(prepared, dict),
                "Provenienza degli indici in ammissione non documentata.")
        for item in prepared.values():
            path = item.get("path")
            require(item.get("action") == "generated" and isinstance(path, str) and path
                    and path not in generated and type(item.get("bytes")) is int and item["bytes"] > 0,
                    "Indice privato in ammissione non verificato.")
            generated[path] = item["bytes"]
    snp_indexes = set()
    proofs = set()
    for step in bench.read(root / "workflow-state.json")["steps"]:
        dnp = step["workflow"] == "dnp-call"
        work = root / "steps" / step["id"] / "work"
        doc = bench.read(work / ("dnp-pileup.json" if dnp else "snp-acquisition.json"))
        require(doc.get("external_indexes_used") is False, "Accesso agli indici esterni non escluso.")
        if doc.get("strategy") == "indexed-chromosomes" or doc.get("index_access") == "private-alignment-index":
            require(doc.get("index_access") == "private-alignment-index"
                    and type(doc.get("staged_bytes")) is int and doc["staged_bytes"] == 0
                    and not any(p.get("stage") == "scan-targets" for p in doc["processes"]),
                    "Il pileup per cromosoma deve leggere il BAM originale senza copie indicizzate.")
        samples = doc["samples"] if dnp else [doc]
        require(len(samples) == (sample_count if dnp else 1), "Registrazione degli indici incompleta.")
        if not dnp and "overlap_checked_at_index" in doc:
            _check_index_screen(doc, False)
        if dnp:
            if sample_count > 1 and doc.get("strategy") == "indexed-chromosomes":
                _check_regional_outputs(doc)
            paths = {sample["alignment_index"]["path"] for sample in samples}
            require(len(paths) == sample_count, "Indice DNP attribuito a più campioni.")
            proofs.update((path, proof) for path, proof in _dnp_overlap_proofs(doc) if path in paths)
        for sample in samples:
            index = sample["alignment_index"]
            # The BAM stem used internally by DNP can differ from the SNP sample alias.
            # The private index path identifies the same input within one invocation.
            key = index["path"]
            require(isinstance(key, str) and key and type(index.get("bytes")) is int and index["bytes"] > 0,
                    "Indice privato non verificato.")
            probe = None if dnp else probes.get(step["id"], {}).get("index_action")
            require(probe in (None, "generated", "reused"), "Origine dell’indice SNP non verificata.")
            if not dnp:
                if step["id"] in prepared:
                    require(prepared.pop(step["id"])["path"] == key, "Indice SNP diverso dall’ammissione.")
                require(key not in snp_indexes, "Indice SNP attribuito a più campioni.")
                snp_indexes.add(key)
            if not dnp and "overlap_proof" in doc:
                proof = doc["overlap_proof"]
                require(index["action"] == "reused" and probe != "generated"
                        and is_overlap_proof(proof) and (key, proof) in proofs
                        and isinstance(doc.get("processes"), list)
                        and not any(p.get("stage") == "overlap-check" for p in doc["processes"]),
                        "Controllo SNP non giustificato dalla verifica DNP dello stesso esperimento.")
            # The estimate can build the index before SNPcall. Every later use
            # of that path must be a reuse, including within the same step.
            actions = (index["action"],) if probe is None else (probe, index["action"])
            for action in actions:
                require(action == ("reused" if key in generated else "generated"),
                        "Indice privato mancante o generato più volte nello stesso esperimento.")
                require(generated.setdefault(key, index["bytes"]) == index["bytes"],
                        "Indice privato di dimensioni diverse tra passaggi dello stesso esperimento.")
    require(not prepared and len(generated) == sample_count, "Indici privati mancanti.")


def observe(run, candidate, samples, *, panel_control=False):
    record = bench.read(run / "run.json")
    env = bench.read(run / "work/engine-compose.json")["services"]["scientific"]["environment"]
    require(env.get("NEWPAT_BENCHMARK_PANEL_CHECK") == ("1" if panel_control else None),
            "Controllo sul pannello diverso da quello richiesto.")
    fixed = record["resource_budget"]
    require(json.loads(env["NEWPAT_FIXED_RESOURCE_BUDGET"]) == fixed and
            not env.get("NEWPAT_EXPERIMENTAL_CALLER_OVERLAP") and not env.get("NEWPAT_CALLER_BENCHMARK"),
            "Budget o modalità del motore inattesi.")
    if candidate:
        private_indexes(run / "output/workflow", len(samples))
    return trial_metrics(record, read_run_metrics(run))


def trial_metrics(record, metrics):
    fixed = record["resource_budget"]
    bench.require_no_oom(metrics)
    queue = metrics["admission"]
    alone = (type(queue["participants_at_admission"]) is int and queue["participants_at_admission"] == 1
             and queue["waited"] is False)
    usage = {k: metrics.get(k) for k in ("telemetry_status", "mean_container_cpu_cores", "peak_container_cpu_cores",
                                         "memory_kernel_peak_mib", "memory_sampled_mib", "samples",
                                         "cpu_interval_seconds", "sampled_block_io_read_bytes",
                                         "sampled_block_io_write_bytes", "oom_kill_delta")}
    host_check = record.get("host_reference_check_seconds")
    return {"host_reference_check_seconds": host_check if _positive_number(host_check) else None,
            "usage": usage, "budget": {k: fixed.get(k) for k in BUDGET}, "vm": metrics["vm"], "admission": queue,
            "isolated": alone, "caller_active_seconds": metrics["caller_active_seconds"],
            "steps": metrics["steps"], "snp_estimates": metrics["snp_sample_estimates"]}


def _positive_number(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def summarize(trials, rounds, cpus, memory):
    pairs = [row for row in trials if row["stage"] == "paired"]
    expected = {(i, arm) for i in range(1, rounds + 1) for arm in ("stable", "candidate")}
    require(pairs and len(pairs) == rounds * 2 and all(type(r.get("pair")) is int for r in pairs)
            and {(r["pair"], r["arm"]) for r in pairs} == expected,
            "Coppie incomplete o duplicate.")
    require(all(row.get("status") == "PASS" and _positive_number(row.get("wall_seconds")) for row in pairs),
            "Esecuzione o durata non valida.")
    require(all(row.get("performance_diagnostics", False) is False for row in pairs),
            "Diagnostica estesa attiva in una coppia cronometrata.")
    if not all(row.get("isolated") is True for row in pairs):
        return "CONFRONTO_INCOMPLETO", None
    budget, vm = pairs[0]["budget"], pairs[0]["vm"]
    if (not set(BUDGET) <= budget.keys() or not {"cpus", "memory_mib"} <= vm.keys()
            or not all(_positive_number(n) for row in pairs for n in [*row["budget"].values(), *row["vm"].values()])
            or (cpus and cpus != budget["cpu_limit"]) or (memory and memory != budget["memory_capacity_mib"])
            or any(row["budget"] != budget or row["vm"] != vm for row in pairs)):
        return "BUDGET_DIFFERENTI", None
    changes = []
    for i in range(1, rounds + 1):
        times = {row["arm"]: row["wall_seconds"] for row in pairs if row["pair"] == i}
        a, b = times["stable"], times["candidate"]
        changes.append({"pair": i, "stable_seconds": a, "candidate_seconds": b,
                        "delta_seconds": b - a, "delta_percent": 100 * (b / a - 1)})
    return "PASS", {"pairs": changes, "median_delta_seconds": median(c["delta_seconds"] for c in changes),
                    "median_delta_percent": median(c["delta_percent"] for c in changes),
                    "candidate_faster": sum(c["delta_seconds"] < 0 for c in changes)}


def _check_signatures(report, signature, *, dnp_only_warmup):
    # Diagnostics can omit SNP. Match all DNP artifacts (including the joint
    # genotype table) and settings again on every ordinary two-caller launch.
    key = "diagnostic_signatures" if dnp_only_warmup else "signatures"
    require(signature == report.setdefault(key, signature),
            "Le tabelle, i genotipi o i parametri non coincidono.")
    if not dnp_only_warmup and "diagnostic_signatures" in report:
        for group in ("tables", "settings"):
            diagnostic = report["diagnostic_signatures"][group]
            require(diagnostic and diagnostic.items() <= signature[group].items(),
                    "Risultati o parametri DNP diversi tra diagnostica e piano DNP + SNP.")


def schedule(rounds, compare_screen):
    """Keep the original pairs intact. Bracket the extra check in opposite orders."""
    for stage, pair, arm in callers.schedule(rounds, "stable", other="candidate"):
        control = compare_screen and stage == "paired" and arm == "candidate"
        if control and pair % 2 == 0:
            yield "panel-control", pair, arm
        yield stage, pair, arm
        if control and pair % 2:
            yield "panel-control", pair, arm


def run_session(options, app, session, *, on_trial=None, deadline=None, dnp_warmups=False):
    require(options.rounds >= 2 and options.rounds % 2 == 0, "Scegli un numero pari di coppie, almeno due.")
    limits = []
    for flag, value in (("--cpus", options.cpus), ("--memory-mb", options.memory_mb)):
        if value is not None:
            require(value > 0, f"Limite non valido per {flag}.")
            limits.extend([flag, str(value)])
    samples = callers.sample_paths(options.bam)
    reference = options.reference.expanduser().resolve(strict=True)
    dnp, snp = callers.resolve_panels(options)
    if dnp_warmups:
        require(dnp and snp and len(samples) == 2 and getattr(options, "diagnostic_warmups", False),
                "La diagnostica DNP ridotta richiede due BAM e il piano DNP + SNP.")

    def files():
        return callers.input_files(samples, reference, dnp, snp)

    session.mkdir(parents=True)
    print(f"Sessione locale: {session}", flush=True)
    report = {"schema_version": 1, "profile": "windows-version-pairs", "status": "IN_CORSO",
              "started_utc": datetime.now(timezone.utc).isoformat(), "trials": [], "rounds": options.rounds,
              "requested_cpus": options.cpus, "requested_memory_mib": options.memory_mb,
              "timing_scope": "Installed CLI through exit. First access and warmup excluded. OS cache uncontrolled."}
    if dnp_warmups:
        report["warmup_scope"] = "joint-dnp-only"
    bench.save(session, report)
    try:
        bench.bounded_wait(deadline, 0)
        started = time.perf_counter()
        installs, helpers = prepare(app, options.baseline, session)
        report["preparation_seconds"] = time.perf_counter() - started
        report["builds"] = {key: {"version": v.version, "commit": v.commit, "image": v.image}
                            for key, v in installs.items()}
        initial = callers.input_stamps(files())
        bounded = dnp_warmups or deadline is not None
        if bounded:
            report["inputs"] = bench.snapshot(files())
        for stage, pair, arm in schedule(options.rounds, getattr(options, "compare_screen", False)):
            control = {"panel_control": True} if stage == "panel-control" else {}
            bench.bounded_wait(deadline, 0)
            install = installs[arm]
            name = f"{stage}-{pair}-{arm}"
            diagnostics = stage in ("first-access", "warmup") and getattr(options, "diagnostic_warmups", False)
            trial_snp = None if dnp_warmups and diagnostics else snp
            row = {"stage": stage, "pair": pair, "arm": arm, "status": "IN_CORSO",
                   "performance_diagnostics": diagnostics}
            if dnp_warmups:
                row["caller"] = "dnp" if diagnostics else "both"
            report["trials"].append(row)
            bench.save(session, report)
            require(callers.input_stamps(files()) == initial, "Input cambiati tra due prove.")
            bench.verify_installation(install)
            label = f"{stage} {pair} · {install.version}"
            if dnp_warmups:
                label += " · DNP con diagnostica" if diagnostics else " · DNP + SNP cronometrati"
            print(label, flush=True)
            folder = session / arm
            code, seconds = callers.time_job(install, folder, name, False, samples, reference, dnp, trial_snp,
                                             limits=limits, ordinary_cli=True, diagnostics=diagnostics,
                                             deadline=deadline, **control)
            require(_positive_number(seconds), f"Durata non valida per {name}.")
            row["wall_seconds"] = seconds
            require(code == 0, f"Analisi {name} fallita. Consulta il log locale.")
            job = folder / "runs" / name
            signature = callers.signatures(job, install, helpers, samples, reference, dnp, trial_snp,
                                           diagnostics=diagnostics)
            _check_signatures(report, signature, dnp_only_warmup=dnp_warmups and diagnostics)
            row.update(observe(job, arm == "candidate", samples, **control))
            active = row.get("caller_active_seconds")
            row["outside_callers_seconds"] = round(seconds - active, 6) if active is not None and active <= seconds else None
            require(callers.input_stamps(files()) == initial, "Input cambiati durante la prova.")
            if stage == "first-access" and not bounded:
                report["inputs"] = bench.snapshot(files())
            row["status"] = "PASS"
            bench.save(session, report)
            if on_trial:
                on_trial(report)
            if bounded:
                # Do not spend the remaining window collecting an invalid comparison.
                if not row["isolated"]:
                    report["status"] = "CONFRONTO_INCOMPLETO"
                    break
                first = report["trials"][0]
                if row["budget"] != first["budget"] or row["vm"] != first["vm"]:
                    report["status"] = "BUDGET_DIFFERENTI"
                    break
        if report["status"] != "IN_CORSO":
            return report
        require(bench.snapshot(files()) == report["inputs"] and callers.input_stamps(files()) == initial,
                "Impronte finali degli input diverse.")
        for install in installs.values():
            bench.verify_installation(install)
        require(baseline_app(options.baseline)[0] == installs["stable"].app, "Installazione 0.9.100 cambiata.")
        report["inputs_unchanged"] = True
        report["status"], report["comparison"] = summarize(report["trials"], options.rounds,
                                                           options.cpus, options.memory_mb)
    except bench.TimeBudgetExpired as exc:
        report["status"] = "TEMPO_ESAURITO"
        print(str(exc), flush=True)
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
        print(f"{report['status']} · {session / 'report.json'}", flush=True)
    if report["status"] == "PASS":
        delta = report["comparison"]["median_delta_seconds"]
        print(f"Differenza mediana 1.0 meno 0.9.100 · {delta:+.2f} s")
    return report


def run(options, app, output):
    session = output / ("NewPat-versioni-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8])
    return 0 if run_session(options, app, session)["status"] == "PASS" else 1


def choose_inputs(options):
    from avvio import select_file

    home = Path.home()
    options.baseline = select_file("Apri current.json o NewPat.exe della 0.9.100", home,
                                   "NewPat 0.9.100|current.json;NewPat.exe")
    baseline_app(options.baseline)
    bam = select_file("Scegli un BAM per DNPcall e SNPcall", home / "Downloads", "BAM|*.bam")
    options.bam = [bam]
    options.reference = select_file("Scegli il FASTA indicizzato del BAM", bam.parent,
                                    "FASTA|*.fa;*.fasta;*.fna;*.gz;*.bgz;*.bgzf|Tutti i file|*.*")
    for marker in ("dnp", "snp"):
        path = select_file(f"Scegli il pannello {marker.upper()}", bam.parent,
                           "Pannelli|*.txt;*.tsv;*.tab;*.bed|Tutti i file|*.*")
        setattr(options, marker + "_panel", path)


def main(argv):
    from avvio import read_identity
    parser = argparse.ArgumentParser(description="Confronto Windows tra la 0.9.100 e la candidata installata.")
    parser.add_argument("--app", type=Path, required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--baseline", type=Path)
    source.add_argument("--choose-versions", action="store_true")
    parser.add_argument("--bam", type=Path, action="append")
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--dnp-panel", type=Path)
    parser.add_argument("--snp-panel", type=Path)
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--cpus", type=int)
    parser.add_argument("--memory-mb", type=int)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args(argv)
    require(sys.platform == "win32", "Il confronto tra installazioni richiede Windows.")
    app = options.app.expanduser().resolve(strict=True)
    read_identity(app)
    if options.choose_versions:
        require(not any((options.bam, options.reference, options.dnp_panel, options.snp_panel)),
                "Scegli i file nelle finestre oppure usa --baseline con i percorsi.")
        choose_inputs(options)
    require(options.bam and options.reference, "Indica --bam e --reference.")
    output = options.output or Path(os.environ["LOCALAPPDATA"]) / "NewPat-Desktop" / "collaudi"
    return run(options, app, output.expanduser().resolve())
