"""Unattended, independent Windows comparisons using the two local field BAMs."""
import argparse
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
from statistics import median
import shutil
import subprocess
import sys
import time
import traceback
from uuid import uuid4

import caller_comparison as callers
import field_benchmark as bench
from field_benchmark import require
from field_archive import write_archive
from paired_summary import analyze
import io_probe
import suite_smoke
import version_comparison as versions


@dataclass(frozen=True)
class Case:
    name: str
    samples: tuple[int, ...]
    caller: str = "both"
    rounds: int = 2
    cpus: int | None = None
    snp_cutoff: str = "0.5"


CASES = (
    Case("primary-both", (0,), rounds=4),
    Case("secondary-both", (1,)),
    Case("joint", (0, 1)),
    Case("primary-wider", (0,), snp_cutoff="0.3"),
    Case("primary-dnp", (0,), "dnp"),
    Case("primary-snp", (0,), "snp"),
    Case("secondary-dnp", (1,), "dnp"),
    Case("secondary-snp", (1,), "snp"),
    Case("primary-limited", (0,), cpus=4),
)
PRIMARY = "ID16_11.bam"
REFERENCE = "Homo_sapiens.GRCh37.dna.primary_assembly.fa"
FOCUSED = "joint-60"
SINGLE = "single-60"
PERF22 = "perf22-60"
PERF23 = "perf23-120"
DEFAULTS = "perf23-defaults-120"
# Leave time to request a scoped stop, check the last input hashes and finish the ZIP.
COMPUTE_SECONDS = 58 * 60 + 30


def _panel(directory, catalog, marker, cutoff):
    path = (directory / "GRCh37" / f"{marker}_autosomes_{cutoff}.txt").resolve(strict=True)
    matches = [r for r in catalog if r["build"] == "grch37" and r["marker"] == marker
               and r["role"] == "autosomes" and r["cutoff"] == cutoff]
    require(len(matches) == 1 and bench.digest(path) == matches[0]["sha256"],
            f"Pannello {marker} {cutoff} diverso dal catalogo della build.")
    return path


def prepare(options, app):
    stable, _ = versions.baseline_app(options.baseline)
    require(not stable.samefile(app), "Servono installazioni separate.")
    selected = "joint" if options.suite == FOCUSED else options.suite
    names = ("primary-dnp", "primary-snp") if selected in (SINGLE, PERF22) else (selected,)
    cases = [case for case in CASES if selected == "full" or case.name in names]
    if selected in (PERF23, DEFAULTS):
        cases = [Case("primary-dnp", (0,), "dnp", rounds=4), Case("primary-snp", (0,), "snp")]
        if selected == PERF23:
            cases.append(Case("primary-both", (0,)))
    require(cases, "Scenario sconosciuto.")
    directory = app / "src/newpat/desktop/panel_data"
    catalog = bench.read(directory / "catalog.json")
    reference = (options.data_dir / REFERENCE).resolve(strict=True)
    inputs = [(options.data_dir / PRIMARY).resolve(strict=True)]
    if any(1 in case.samples for case in cases):
        others = [p for p in options.data_dir.iterdir() if p.is_file() and p.suffix.lower() == ".bam"
                  and p.name.casefold() != PRIMARY.casefold()]
        require(len(others) == 1, f"Accanto a {PRIMARY} serve esattamente un secondo BAM.")
        if options.suite == FOCUSED:
            require(others[0].name.casefold() == "id22_11.bam", "Il secondo BAM atteso è ID22_11.bam.")
        inputs.extend(others)
        callers.sample_paths(inputs)
    plan = {}
    for case in cases:
        bams = [inputs[i] for i in case.samples]
        dnp = _panel(directory, catalog, "DNP", "0.5") if case.caller != "snp" else None
        snp = _panel(directory, catalog, "SNP", case.snp_cutoff) if case.caller != "dnp" else None
        require(not (dnp and snp and bench.digest(dnp) == bench.digest(snp)), "Contenuti DNP e SNP identici.")
        rounds = 4 if selected == PERF22 and case.name == "primary-dnp" else case.rounds
        plan[case.name] = argparse.Namespace(bam=bams, reference=reference, dnp_panel=dnp, snp_panel=snp,
                                             cpus=case.cpus, memory_mb=None, baseline=options.baseline,
                                             rounds=rounds, diagnostic_warmups=True)
    return plan


def _stamps(plan):
    # Re-enumerate sidecars as well. A new, removed or replaced index changes the workload.
    stamps = {}
    for name, request in plan.items():
        samples = callers.sample_paths(request.bam)
        for bam in samples.values():
            bench.bam_indexes(bam)
        paths = callers.input_files(samples, request.reference, request.dnp_panel, request.snp_panel)
        stamps[name] = callers.input_stamps(paths)
    return stamps


def _validate(name, report, reports):
    require(report.get("inputs_unchanged") is True, "Integrità degli input non verificata.")
    require(all(prev["builds"] == report["builds"] for prev in reports.values()),
            "Versione o immagine cambiata tra due scenari.")
    signatures = report["signatures"]
    base, _, mode = name.partition("-")
    combined = reports.get(base + "-both")
    if combined and mode == "limited":
        require(signatures == combined["signatures"], "Risultati diversi quando si limita la CPU.")
    elif combined and mode in ("dnp", "snp", "wider"):
        # Single-sample tables use the same alias. Joint genotypes intentionally differ.
        key = ("dnp" if mode == "wider" else mode) + "/Sample0001"
        require(signatures["tables"][key] == combined["signatures"]["tables"][key],
                "Tabella dello stesso campione cambiata tra profili.")
    for row in report["trials"]:
        if row["arm"] != "candidate":
            continue
        for step in row["steps"]:
            require(step.get("index_access") != "private-target-index",
                    "È stato indicizzato un BAM intermedio.")
            covered = step.get("overlap_covered_by_dnp") is True
            if step.get("overlap_checked_at_index") is True:
                require(step.get("index_screen") == "clear" and not covered
                        and step.get("overlap_check_processes") == 0
                        and step.get("alignment_index_actions") == {"generated": 1},
                        "Verifica integrata incoerente con l’indice privato.")
                continue
            if step["kind"] != "snp-call":
                continue
            if covered:
                require(step.get("overlap_check_processes") == 0,
                        "Verifica SNP duplicata o non documentata.")
            if mode in ("wider", "snp"):
                require(not covered, "La verifica DNP non copre il pannello SNP di questa prova.")
            if step.get("strategy") == "indexed-chromosomes" and not covered:
                require((step.get("overlap_check_processes") or 0) > 0,
                        "Verifica SNP indipendente assente nel percorso per cromosoma.")


def _description(name, request):
    return {"samples": len(request.bam), "rounds": request.rounds, "cpus": request.cpus,
            "dnp_cutoff": "0.5" if request.dnp_panel else None,
            "snp_cutoff": ("0.3" if name == "primary-wider" else "0.5") if request.snp_panel else None,
            "status": "NON_ESEGUITO"}


def _regional_evidence(trials):
    """Keep a valid fallback distinct from exercising the new regional path."""
    schedule = list(callers.schedule(2, "stable", other="candidate"))
    require([(r["stage"], r["pair"], r["arm"]) for r in trials] == schedule,
            "La sequenza delle due coppie non è completa e bilanciata.")
    for row in trials:
        initial = row["stage"] != "paired"
        expected = ["dnp-call"] if initial else ["dnp-call", "snp-call", "snp-call"]
        require(row.get("status") == "PASS" and row.get("performance_diagnostics") is initial
                and row.get("caller") == ("dnp" if initial else "both")
                and [s["kind"] for s in row["steps"]] == expected,
                "Piano effettivo diverso dal protocollo breve.")
    measured = [row for row in trials if row["stage"] == "paired" and row["arm"] == "candidate"]
    steps = [row["steps"][0] for row in measured]
    direct = sum(step.get("strategy") == "indexed-chromosomes"
                 and step.get("index_access") == "private-alignment-index"
                 and step.get("staged_bytes") == 0 and step.get("target_selection_processes") == 0
                 and step.get("alignment_index_actions") == {"generated": 2}
                 for step in steps)
    selections = [row["steps"][0] for row in trials if row["arm"] == "candidate"]
    errors = [0 if s.get("target_selection_processes") == 0 else s.get("selection_sigxfsz") for s in selections]
    return {"timed_candidate_runs": len(measured), "direct_regional_runs": direct,
            "both_direct": direct == len(measured),
            "selection_sigxfsz_including_diagnostics": sum(errors) if None not in errors else None}


def _single_evidence(name, trials, *, rounds=2, compare_screen=False, check_reader=False):
    """An ordinary panel check is valid but must never count as an integrated check."""
    kind = name.removeprefix("primary-") + "-call"
    require([(r["stage"], r["pair"], r["arm"]) for r in trials]
            == list(versions.schedule(rounds, compare_screen)),
            "Ordine o numero di avvii diverso dal piano su singolo BAM.")
    measured = []
    for row in trials:
        initial = row["stage"] in ("first-access", "warmup")
        require(row.get("status") == "PASS" and row.get("performance_diagnostics") is initial
                and [s["kind"] for s in row["steps"]] == [kind], "Scenario a singolo BAM incompleto.")
        if row["arm"] != "candidate":
            continue
        step = row["steps"][0]
        require(step.get("alignment_index_actions") == {"generated": 1}
                and step.get("reference_check_reused") is False
                and all(step.get(k) is not None for k in ("reference_check_seconds", "reference_cpu_seconds",
                                                          "alignment_index_seconds")),
                "Indice privato o verifica completa del riferimento assenti.")
        if check_reader and kind == "dnp-call":
            readers = step.get("index_block_scans"), step.get("index_stream_scans", 0)
            require(readers in ((0, 0), (1, 0), (0, 1)) and step.get("index_seconds") is not None,
                    "Lettore o tempo di indicizzazione del pileup non documentati.")
        if step.get("index_screen") is not None:
            require(step.get("index_scan_seconds") is not None and step.get("index_cpu_seconds") is not None,
                    "Durata o tempo CPU della creazione del BAI assenti.")
        require(step.get("strategy") in ("indexed-chromosomes", "sequential-budgeted", "sequential-scan", "sequential"),
                "Strategia di acquisizione non documentata.")
        if step.get("strategy") == "indexed-chromosomes":
            require(step.get("index_access") == "private-alignment-index" and step.get("staged_bytes") == 0
                    and (step.get("overlap_checked_at_index") is True or (step.get("overlap_check_processes") or 0) > 0),
                    "Acquisizione regionale priva di una verifica delle letture appaiate.")
        if row["stage"] == "panel-control":
            require(not step.get("overlap_checked_at_index"), "Controllo sul pannello non applicato.")
        if row["stage"] == "paired":
            measured.append(step)
    reader = {}
    if check_reader and kind == "dnp-call":
        reader["block_index_runs"] = sum(step["index_block_scans"] for step in measured)
        reader["stream_index_runs"] = sum(step.get("index_stream_scans", 0) for step in measured)
    return {**reader, "timed_candidate_runs": len(measured),
            "screened_runs": sum(s.get("index_screen") in ("clear", "review") for s in measured),
            "integrated_runs": sum(s.get("overlap_checked_at_index") is True for s in measured),
            "panel_check_runs": sum((s.get("overlap_check_processes") or 0) > 0 for s in measured)}


def _panel_comparison(trials):
    """Only attribute a delta when the same eligible screen led to both paths."""
    comparisons = []
    for pair in (1, 2):
        rows = [r for r in trials if r["pair"] == pair and r["arm"] == "candidate"]
        normal = next(r for r in rows if r["stage"] == "paired")
        control = next(r for r in rows if r["stage"] == "panel-control")
        a, b = normal["steps"][0], control["steps"][0]
        if (a.get("overlap_checked_at_index") is not True or b.get("index_screen") != "clear"
                or a.get("strategy") != "indexed-chromosomes" or a["strategy"] != b.get("strategy")
                or (b.get("overlap_check_processes") or 0) <= 0
                or a.get("index_max_extra_threads") not in (2, 3, 4)
                or a.get("reference_readers") not in (1, 2)
                or a.get("index_max_extra_threads") != b.get("index_max_extra_threads")
                or a.get("reference_readers") != b.get("reference_readers")):
            return {"status": "NON_CONCLUSIVO"}
        comparisons.append({"pair": pair, "panel_first": rows[0] is control,
                            "integrated_seconds": normal["wall_seconds"], "panel_seconds": control["wall_seconds"],
                            "delta_seconds": normal["wall_seconds"] - control["wall_seconds"]})
    return {"status": "PASS", "pairs": comparisons,
            "median_delta_seconds": median(p["delta_seconds"] for p in comparisons)}


def run(options, app, output):
    started = time.monotonic()
    joint = options.suite == FOCUSED
    perf22 = options.suite == PERF22
    focused = joint or perf22 or options.suite == SINGLE
    deadline = started + COMPUTE_SECONDS if focused else None
    probe = getattr(options, "probe_io", False)
    compare_screen = getattr(options, "compare_screen", False)
    require(not (probe or compare_screen) or options.suite == SINGLE,
            "Le misure aggiuntive richiedono --suite single-60.")
    if options.suite in (PERF23, DEFAULTS):
        from sapienza_120 import supervise
        return supervise(options, app, output)
    plan = prepare(options, app)
    initial = _stamps(plan)
    session = output / ("NP-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6])
    session.mkdir(parents=True)
    for request in plan.values():
        request.compare_screen = compare_screen

    def planned(request):
        return len(list(versions.schedule(request.rounds, compare_screen)))

    launches = sum(planned(r) for r in plan.values())
    smoke = options.suite == "full" or focused
    summary = {"schema_version": 1, "profile": "windows-field-suite", "status": "IN_CORSO",
               "planned_comparison_runs": launches, "completed_scenarios": 0,
               "smoke": {"status": "NON_ESEGUITO" if smoke else "NON_PREVISTO"},
               "scenarios": {k: _description(k, v) for k, v in plan.items()}}
    if focused:
        summary.update(protocol=options.suite, compute_budget_seconds=COMPUTE_SECONDS,
                       warmup_scope="joint-dnp-only" if joint else "per-scenario")
        if perf22:
            summary["planned_timed_order_by_scenario"] = {
                name: [arm for stage, _, arm in versions.schedule(req.rounds, False) if stage == "paired"]
                for name, req in plan.items()}
            print("Un BAM intero · quattro coppie DNP e due coppie SNP a ordine invertito.")
        else:
            summary["planned_timed_order"] = ["stable", "candidate", "candidate", "stable"]
            print("Due BAM interi · diagnostica DNP · due coppie DNP + SNP a ordine invertito." if joint else
                  "Un BAM intero · DNP e SNP separati · diagnostica e due coppie a ordine invertito per scenario.")
        if compare_screen:
            summary["planned_timed_order"] = ["stable", "candidate", "panel-control",
                                               "panel-control", "candidate", "stable"]
            print("Due prove aggiuntive per scenario ripetono il controllo separato sulla stessa 1.0.")
        print("Limite di calcolo 58 min 30 s. La verifica finale e la chiusura possono richiedere altro tempo.",
              flush=True)
    reports = {}
    print(f"Scenari previsti {len(plan)} · {launches} avvii di confronto · {session}", flush=True)

    def checkpoint(partial=None):
        summary["elapsed_seconds"] = round(time.monotonic() - started, 2)
        bench.save(session, summary)
        return write_archive(session, summary, reports if partial is None else {**reports, name: partial})

    def on_trial(partial):
        current["completed_runs"] = len(partial["trials"])
        checkpoint(partial)
        remaining = "" if deadline is None else f" · restano {max(0, deadline - time.monotonic()) / 60:.1f} min"
        print(f"  {name} · {current['completed_runs']}/{planned(request)} avvii completati{remaining}", flush=True)

    def check_family():
        nonlocal current
        current = summary["smoke"]
        current["status"] = "IN_CORSO"
        checkpoint()
        print("\nControllo della 1.0 su famiglia sintetica", flush=True)
        kwargs = {"deadline": deadline} if focused else {}
        result = suite_smoke.run(app, session / "smoke", **kwargs)
        require(result["status"] == "PASS", "Controllo sintetico fallito.")
        current.update(result)

    current = None
    try:
        if focused:
            check_family()
        for i, (name, request) in enumerate(plan.items(), 1):
            current = summary["scenarios"][name]
            current["status"] = "IN_CORSO"
            current["output_free_mib"] = shutil.disk_usage(session).free // 2**20
            print(f"\n[{i}/{len(plan)}] {name} · {request.rounds} coppie · "
                  f"{current['output_free_mib']} MiB liberi sul disco dei risultati", flush=True)
            checkpoint()
            require(_stamps(plan) == initial, "Input cambiati tra due scenari.")
            extra = {"deadline": deadline, "dnp_warmups": joint} if focused else {}
            report = versions.run_session(request, app, session / name, on_trial=on_trial, **extra)
            if report["status"] != "PASS":
                reports[name] = report
                current["status"] = summary["status"] = report["status"]
                break
            try:
                require(_stamps(plan) == initial, "Input cambiati durante la sessione.")
                _validate(name, report, reports)
                if joint:
                    evidence = _regional_evidence(report["trials"])
                    current["regional_evidence"] = evidence
                    print(f"Acquisizione regionale diretta in {evidence['direct_regional_runs']}/2 "
                          "prove cronometrate della 1.0.", flush=True)
                    if not evidence["both_direct"]:
                        print("Attenzione. Il percorso PERF-19 non è confermato in entrambe le prove.", flush=True)
                elif focused:
                    evidence = _single_evidence(name, report["trials"], rounds=request.rounds,
                                                compare_screen=compare_screen, check_reader=perf22)
                    if "block_index_runs" in evidence:
                        print(f"Lettore DNP a blocchi in {evidence['block_index_runs']}/{request.rounds} prove. "
                              f"Mappa durante la scrittura in {evidence['stream_index_runs']}/{request.rounds} prove.",
                              flush=True)
                    if compare_screen:
                        current["panel_comparison"] = _panel_comparison(report["trials"])
                    current["screen_evidence"] = evidence
                    print(f"Verifica integrata nell’indice in {evidence['integrated_runs']}/{request.rounds} "
                          "prove della 1.0.", flush=True)
                current["analysis"] = analyze(report["trials"])
            except Exception:
                reports[name] = {**report, "status": "FAIL", "comparison": None}
                raise
            reports[name] = report
            current["status"] = "PASS"
            summary["completed_scenarios"] += 1
        else:
            if smoke and not focused:
                check_family()
            if probe or perf22:
                print("Prova isolata di preparazione BAM e FASTA, in serie e in parallelo." if perf22 else
                      "Diagnostica di lettura locale su Windows, WSL e container.", flush=True)
                checkpoint()
                dnp = reports["primary-dnp"]
                if perf22:
                    check = io_probe.compare_preparation(app, plan["primary-dnp"], dnp, deadline)
                    summary["preparation_probe"] = check
                else:
                    check = io_probe.run(app, plan["primary-dnp"], dnp["builds"]["candidate"], deadline)
                    summary["io_probe"] = check
                print(f"Diagnostica I/O · {check['status']}", flush=True)
                try:
                    require(check["status"] != "DATI_DIVERSI" and _stamps(plan) == initial,
                            "Dati diversi nella diagnostica finale. Confronto sospeso.")
                except Exception:
                    if perf22:
                        summary["preparation_probe"] = {"status": "DATI_DIVERSI"}
                    summary["completed_scenarios"] = 0
                    for key, report in reports.items():
                        report.update(status="FAIL", inputs_unchanged=False, comparison=None)
                        scenario = summary["scenarios"][key]
                        scenario.update(status="FAIL")
                        scenario.pop("analysis", None)
                        scenario.pop("panel_comparison", None)
                    raise
            summary["status"] = "PASS"
    except bench.TimeBudgetExpired as exc:
        summary["status"] = "TEMPO_ESAURITO"
        print(str(exc), flush=True)
    except KeyboardInterrupt:
        summary["status"] = "INTERROTTO"
    except Exception as exc:
        summary["status"] = "FAIL"
        (session / "errore-locale.log").write_text(traceback.format_exc(), encoding="utf-8")
        print(str(exc), file=sys.stderr)
    finally:
        if current and current["status"] == "IN_CORSO":
            current["status"] = summary["status"]
        archive = checkpoint()
        print(f"\n{summary['status']} · {summary['completed_scenarios']}/{len(plan)} scenari validi"
              f"\nZIP da condividere: {archive}", flush=True)
    if focused and getattr(options, "show_archive", False):
        try:
            subprocess.Popen([str(Path(os.environ["SystemRoot"]) / "explorer.exe"), "/select,", str(archive)])
        except (KeyError, OSError):
            print("Apri la cartella indicata sopra per recuperare lo ZIP.", flush=True)
    return 0 if summary["status"] == "PASS" else 1


def main(argv):
    from avvio import read_identity
    started = time.monotonic()
    # Windows Stopwatch uses the system performance counter across processes.
    stamp = os.environ.get("NEWPAT_KIT_STARTED")
    if stamp and sys.platform == "win32":
        started -= max(0, time.perf_counter() - float(stamp))

    downloads = Path.home() / "Downloads"
    parser = argparse.ArgumentParser(description="Benchmark Windows con pannelli integrati GRCh37.")
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--suite", choices=["full", FOCUSED, SINGLE, PERF22, PERF23, DEFAULTS, *(case.name for case in CASES)], required=True)
    parser.add_argument("--probe-io", action="store_true")
    parser.add_argument("--compare-screen", action="store_true")
    parser.add_argument("--baseline", type=Path, default=downloads / "NewPat-0.9.100-Windows-complete/NewPat/current.json")
    parser.add_argument("--data-dir", type=Path, default=downloads / "FileSapienzaTest")
    parser.add_argument("--output", type=Path)
    options = parser.parse_args(argv)
    options.started = started
    options.show_archive = options.suite in (FOCUSED, SINGLE, PERF22, PERF23, DEFAULTS)
    require(sys.platform == "win32", "La suite richiede le due installazioni Windows.")
    app = options.app.expanduser().resolve(strict=True)
    read_identity(app)
    output = options.output or Path(os.environ["LOCALAPPDATA"]) / "NewPat-Desktop" / "collaudi"
    return run(options, app, output.expanduser().resolve())
