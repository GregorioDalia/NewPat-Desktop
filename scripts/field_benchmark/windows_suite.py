"""Unattended, independent Windows comparisons using the two local field BAMs."""
import argparse
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import shutil
import sys
import time
import traceback
from uuid import uuid4

import caller_comparison as callers
import field_benchmark as bench
from field_benchmark import require
from field_archive import write_archive
from paired_summary import analyze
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
    cases = [case for case in CASES if options.suite in ("full", case.name)]
    require(cases, "Scenario sconosciuto.")
    directory = app / "src/newpat/desktop/panel_data"
    catalog = bench.read(directory / "catalog.json")
    reference = (options.data_dir / REFERENCE).resolve(strict=True)
    inputs = [(options.data_dir / PRIMARY).resolve(strict=True)]
    if any(1 in case.samples for case in cases):
        others = [p for p in options.data_dir.iterdir() if p.is_file() and p.suffix.lower() == ".bam"
                  and p.name.casefold() != PRIMARY.casefold()]
        require(len(others) == 1, f"Accanto a {PRIMARY} serve esattamente un secondo BAM.")
        inputs.extend(others)
        callers.sample_paths(inputs)
    plan = {}
    for case in cases:
        bams = [inputs[i] for i in case.samples]
        dnp = _panel(directory, catalog, "DNP", "0.5") if case.caller != "snp" else None
        snp = _panel(directory, catalog, "SNP", case.snp_cutoff) if case.caller != "dnp" else None
        require(not (dnp and snp and bench.digest(dnp) == bench.digest(snp)), "Contenuti DNP e SNP identici.")
        plan[case.name] = argparse.Namespace(bam=bams, reference=reference, dnp_panel=dnp, snp_panel=snp,
                                             cpus=case.cpus, memory_mb=None, baseline=options.baseline,
                                             rounds=case.rounds, diagnostic_warmups=True)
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
            if step["kind"] != "snp-call":
                continue
            covered = step.get("overlap_covered_by_dnp") is True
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


def run(options, app, output):
    plan = prepare(options, app)
    initial = _stamps(plan)
    session = output / ("NP-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6])
    session.mkdir(parents=True)
    launches = sum(2 + 2 * r.rounds for r in plan.values())
    smoke = options.suite == "full"
    summary = {"schema_version": 1, "profile": "windows-field-suite", "status": "IN_CORSO",
               "planned_comparison_runs": launches, "completed_scenarios": 0,
               "smoke": {"status": "NON_ESEGUITO" if smoke else "NON_PREVISTO"},
               "scenarios": {k: _description(k, v) for k, v in plan.items()}}
    reports = {}
    print(f"{len(plan)} scenari · {launches} avvii di confronto · {session}", flush=True)
    started = time.monotonic()

    def checkpoint(partial=None):
        summary["elapsed_seconds"] = round(time.monotonic() - started, 2)
        bench.save(session, summary)
        return write_archive(session, summary, reports if partial is None else {**reports, name: partial})

    def on_trial(partial):
        current["completed_runs"] = len(partial["trials"])
        checkpoint(partial)
        print(f"  {name} · {current['completed_runs']}/{2 + 2 * request.rounds} avvii completati", flush=True)

    current = None
    try:
        for i, (name, request) in enumerate(plan.items(), 1):
            current = summary["scenarios"][name]
            current["status"] = "IN_CORSO"
            current["output_free_mib"] = shutil.disk_usage(session).free // 2**20
            print(f"\n[{i}/{len(plan)}] {name} · {request.rounds} coppie · "
                  f"{current['output_free_mib']} MiB liberi sul disco dei risultati", flush=True)
            checkpoint()
            require(_stamps(plan) == initial, "Input cambiati tra due scenari.")
            report = versions.run_session(request, app, session / name, on_trial=on_trial)
            if report["status"] != "PASS":
                reports[name] = report
                current["status"] = summary["status"] = report["status"]
                break
            try:
                require(_stamps(plan) == initial, "Input cambiati durante la sessione.")
                _validate(name, report, reports)
                current["analysis"] = analyze(report["trials"])
            except Exception:
                reports[name] = {**report, "status": "FAIL", "comparison": None}
                raise
            reports[name] = report
            current["status"] = "PASS"
            summary["completed_scenarios"] += 1
        else:
            if smoke:
                current = summary["smoke"]
                current["status"] = "IN_CORSO"
                checkpoint()
                print("\nControllo della 1.0 su famiglia sintetica", flush=True)
                result = suite_smoke.run(app, session / "smoke")
                require(result["status"] == "PASS", "Controllo sintetico fallito.")
                current.update(result)
            summary["status"] = "PASS"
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
    return 0 if summary["status"] == "PASS" else 1


def main(argv):
    from avvio import read_identity

    downloads = Path.home() / "Downloads"
    parser = argparse.ArgumentParser(description="Benchmark Windows con pannelli integrati GRCh37.")
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--suite", choices=["full", *(case.name for case in CASES)], required=True)
    parser.add_argument("--baseline", type=Path, default=downloads / "NewPat-0.9.100-Windows-complete/NewPat/current.json")
    parser.add_argument("--data-dir", type=Path, default=downloads / "FileSapienzaTest")
    parser.add_argument("--output", type=Path)
    options = parser.parse_args(argv)
    require(sys.platform == "win32", "La suite richiede le due installazioni Windows.")
    app = options.app.expanduser().resolve(strict=True)
    read_identity(app)
    output = options.output or Path(os.environ["LOCALAPPDATA"]) / "NewPat-Desktop" / "collaudi"
    return run(options, app, output.expanduser().resolve())
