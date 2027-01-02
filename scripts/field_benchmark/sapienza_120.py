"""PERF-23 R. One monotonic budget, independent runs and verified ZIP checkpoints."""
import argparse
from datetime import datetime
import errno
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import time
import traceback
from uuid import uuid4

if __name__ == "__main__":  # Embedded Windows interpreter in isolated mode.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import caller_comparison as callers
from caller_evidence import CONTROL, Evidence, filters
import field_benchmark as bench
from field_benchmark import require
from field_archive import write_archive
import io_probe
from measurements import SNP_PHASES, read_run_metrics
from paired_summary import analyze
import suite_smoke
import version_comparison as versions
import windows_suite as suite


COMPUTE = 115 * 60
TOTAL = 120 * 60
DNP, SNP, BOTH = "primary-dnp", "primary-snp", "primary-both"
# Seconds per launch for admission only. Historical reports #127 and #124.
FORECAST = {DNP: 151.4, SNP: 207.0, BOTH: 390.56}
PROBE = 240
# Headroom for the staged ZIP and local JSON, not an estimate of BAM processing space.
CHECKPOINT_RESERVE = 4 * 2**20


def _check_space(directory):
    if shutil.disk_usage(directory).free < CHECKPOINT_RESERVE:
        raise OSError(errno.ENOSPC, "Spazio insufficiente per preservare la chiusura del collaudo.")


def _disk_full(exc):
    return isinstance(exc, OSError) and (exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in (39, 112))


def schedule(name, rounds, *, defaults=False):
    if name == BOTH:
        return list(callers.schedule(rounds, "ordinary"))
    plan = list(versions.schedule(rounds, False))
    if defaults:
        plan[2:2] = [(CONTROL, 0, "stable"), (CONTROL, 0, "candidate")]
    return plan


def estimate(name, count, rows):
    """Use complete paired durations, equally weighting each arm regardless of order."""
    pairs = {}
    for trial in rows:
        if trial["stage"] == "paired" and trial["status"] == "PASS":
            pairs.setdefault(trial["pair"], []).append(trial["wall_seconds"])
    observed = [sum(pair) / 2 for pair in pairs.values() if len(pair) == 2]
    if not observed:
        for stages in (("first-access", "warmup"), (CONTROL,)):
            initial = [r["wall_seconds"] for r in rows if r["stage"] in stages and r["status"] == "PASS"]
            if len(initial) == 2:
                observed.append(sum(initial) / 2)
    # Keep a 5% margin for orchestration. Do not select by direction of the difference.
    return round(count * max([FORECAST[name], *observed]) * 1.05, 2)


def _combined(job, experimental, samples):
    versions.private_indexes(job / "output/workflow", len(samples))
    metrics = read_run_metrics(job)
    details = callers.observe(job, experimental, metrics=metrics)
    data = versions.trial_metrics(bench.read(job / "run.json"), metrics)
    data.update({k: details[k] for k in ("decision", "allocations", "reason", "admission_seconds",
                                        "worker_overlap_seconds", "worker_records_complete",
                                        "overlap_seconds", "cgroup_peak_mib")})
    data["admission_index_seconds"] = details["admission_index_timings"].get("snp_0001", {}).get("index_seconds")
    return data


def _check_combined(signature, reports):
    for group in ("tables", "settings"):
        expected = {}
        for name in (DNP, SNP):
            subset = reports[name]["signatures"][group]
            require(subset and not expected.keys() & subset.keys(), "Identità di risultato ambigua.")
            expected.update(subset)
        require(signature[group] == expected, "Il combinato cambia tabelle, genotipi o parametri.")


def _mode_summary(rows):
    require([(r["stage"], r["pair"], r["arm"]) for r in rows] == schedule(BOTH, 2)
            and all(r["status"] == "PASS" and not r["performance_diagnostics"] for r in rows),
            "Confronto delle modalità incompleto.")
    for row in rows:
        if row["stage"] != "paired":
            continue
        if row["arm"] == "ordinary":
            require(row["decision"] == "ordinary" and row["overlap_seconds"] == 0,
                    "Controllo ordinario non sequenziale.")
        elif (row["decision"] != "admitted" or not versions._positive_number(row["overlap_seconds"])
              or not versions._positive_number(row["worker_overlap_seconds"])):
            return None
    pairs = []
    for pair in (1, 2):
        times = {r["arm"]: r["wall_seconds"] for r in rows if r["pair"] == pair}
        a, b = times["ordinary"], times["overlap"]
        pairs.append(dict(pair=pair, ordinary_seconds=a, overlap_seconds=b,
                          delta_seconds=b - a, delta_percent=100 * (b / a - 1)))
    return {"pairs": pairs, "median_delta_seconds": median(p["delta_seconds"] for p in pairs),
            "median_delta_percent": median(p["delta_percent"] for p in pairs)}


class Session:
    def __init__(self, options, app, directory):
        self.options, self.app, self.directory = options, app, directory
        self.deadline = options.started + COMPUTE
        self.finish = options.started + TOTAL - 10
        self.reports = {}
        self.finished = set()
        self.resources = None
        self.evidence = Evidence()
        self.defaults = options.suite == suite.DEFAULTS
        self.names = (DNP, SNP) if self.defaults else (DNP, SNP, BOTH)
        self.planned = sum(len(schedule(name, 4 if name == DNP else 2, defaults=self.defaults))
                           for name in self.names)
        self.summary = dict(schema_version=1, protocol=options.suite, profile="windows-field-suite",
                            status="IN_CORSO", planned_comparison_runs=self.planned, completed_scenarios=0,
                            compute_budget_seconds=COMPUTE, total_budget_seconds=TOTAL,
                            smoke={"status": "NON_ESEGUITO"}, preparation_probe={"status": "NON_ESEGUITO"},
                            extension="NON_ESEGUITO", scenarios={}, final_verification=False)

    def checkpoint(self):
        self.summary["elapsed_seconds"] = round(time.monotonic() - self.options.started, 3)
        archive = write_archive(self.directory, self.summary, self.reports)
        try:
            bench.save(self.directory, self.summary)
        except OSError:
            # The verified ZIP is authoritative if only the redundant local copy fails.
            print("Copia locale del riepilogo non aggiornata. Usa lo ZIP verificato.", file=sys.stderr)
        return archive

    def _unchanged(self):
        require(suite._stamps(self.plan) == self.initial, "Input o indici cambiati durante la sessione.")

    def prepare(self):
        _check_space(self.directory)
        self.plan = suite.prepare(self.options, self.app)
        self.initial = suite._stamps(self.plan)
        self.summary["scenarios"] = {k: suite._description(k, v) for k, v in self.plan.items()}
        inputs = self.plan[DNP]
        self.samples = callers.sample_paths(inputs.bam)
        self.files = callers.input_files(self.samples, inputs.reference, inputs.dnp_panel, self.plan[SNP].snp_panel)
        self.installs, self.helpers = versions.prepare(self.app, self.options.baseline, self.directory)
        self.builds = {arm: dict(version=v.version, commit=v.commit, image=v.image) for arm, v in self.installs.items()}
        self.hashes = bench.snapshot(self.files, deadline=self.deadline)
        self._unchanged()
        _check_space(self.directory)
        self.summary["smoke"]["status"] = "IN_CORSO"
        self.checkpoint()
        print("Controllo sintetico dei quattro moduli a valle.", flush=True)
        self.summary["smoke"] = suite_smoke.run(self.app, self.directory / "smoke", deadline=self.deadline)
        require(self.summary["smoke"]["status"] == "PASS", "Controllo sintetico fallito.")
        self.checkpoint()

    def _check_resources(self, row):
        budget, vm = row["budget"], row["vm"]
        require(row["isolated"] is True, "Altra analisi o attesa in coda durante il collaudo.")
        require(all(versions._positive_number(budget.get(k)) for k in versions.BUDGET)
                and all(versions._positive_number(vm.get(k)) for k in ("cpus", "memory_mib")),
                "Risorse effettive non documentate.")
        if self.resources is None:
            self.resources = budget, vm
        require(self.resources == (budget, vm), "Risorse diverse durante la sessione.")

    def launch(self, name, report, stage, pair, arm):
        self._unchanged()
        bench.bounded_wait(self.deadline, 0)
        _check_space(self.directory)
        both = name == BOTH
        install = self.installs["candidate" if both else arm]
        bench.verify_installation(install)
        diagnostic = not both and stage in ("first-access", "warmup", CONTROL)
        request = self.plan[name]
        inputs = (self.samples, request.reference, request.dnp_panel, request.snp_panel)
        mask, overrides = filters(self.defaults, stage, arm, request)
        # A separate data and runs directory for every launch, including warmups.
        label = f"{stage}-{pair}-{arm}"
        folder = self.directory / name / label
        folder.mkdir(parents=True)
        row = dict(stage=stage, pair=pair, arm=arm, status="IN_CORSO", performance_diagnostics=diagnostic)
        report["trials"].append(row)
        print(f"{name} · {label} · {(self.deadline - time.monotonic()) / 60:.1f} min disponibili", flush=True)
        self.checkpoint()
        code, seconds = callers.time_job(install, folder, label, arm == "overlap", *inputs,
                                         limits=overrides, ordinary_cli=not both, diagnostics=diagnostic, deadline=self.deadline)
        require(versions._positive_number(seconds), "Durata non valida.")
        row["wall_seconds"] = seconds
        job = folder / "runs" / label
        if code:
            if (job / "run.json").is_file():
                bench.require_no_oom(read_run_metrics(job))
            raise ValueError(f"Analisi {label} fallita. Consulta il log locale.")
        bench.bounded_wait(self.deadline, 0)
        signature = callers.signatures(job, install, self.helpers, *inputs, diagnostics=diagnostic)
        # Machine-local provenance only. No table hashes, identifiers or raw output in the ZIP.
        bench.save(folder, {"build": self.builds["candidate" if both else arm],
                            "stage": stage, "arm": arm, "pair": pair, "signatures": signature})
        counts = self.evidence.record(job, signature, arm != "stable", mask, diagnostic)
        row["excluded_flags"] = mask
        if counts:
            row["read_identity"] = counts
        if both or (arm == "candidate" and stage != CONTROL):
            versions._check_signatures(report, signature, dnp_only_warmup=False)
        if both:
            _check_combined(signature, self.reports)
            row.update(_combined(job, arm == "overlap", self.samples))
        else:
            row.update(versions.observe(job, arm == "candidate", self.samples))
        active = row.get("caller_active_seconds")
        row["outside_callers_seconds"] = seconds - active if active is not None and active <= seconds else None
        self._check_resources(row)
        self._unchanged()
        row["status"] = "PASS"
        self.summary["scenarios"][name]["completed_runs"] = len(report["trials"])
        self.checkpoint()

    def block(self, name, *, extension=False):
        rounds = 4 if extension else self.plan[name].rounds
        current = self.summary["scenarios"][name]
        plan = schedule(name, rounds, defaults=self.defaults)
        before = self.reports.get(name, {}).get("trials", [])
        remaining = plan[len(before):]
        cost = estimate(name, len(remaining), before)
        if time.monotonic() + cost > self.deadline:
            if extension:
                self.summary["extension"] = "TEMPO_INSUFFICIENTE"
                return
            raise bench.TimeBudgetExpired(f"Tempo insufficiente per il blocco completo {name}.")
        if extension:
            require(len(remaining) == 4 and name in self.finished, "Estensione SNP non bilanciata.")
            self.finished.remove(name)
            self.summary.update(extension="IN_CORSO", planned_comparison_runs=self.planned + 4)
        both = name == BOTH
        report = self.reports.setdefault(name, dict(
            schema_version=1, profile="windows-caller-pairs" if both else "windows-version-pairs",
            comparison_scope="candidate-modes" if both else "user-defaults" if self.defaults else "matched-filters",
            builds={"candidate": self.builds["candidate"]} if both else self.builds, trials=[]))
        report.update(rounds=rounds, status="IN_CORSO")
        current.update(status="IN_CORSO", rounds=rounds, estimated_block_seconds=cost,
                       output_free_mib=shutil.disk_usage(self.directory).free // 2**20)
        print(f"{current['output_free_mib']} MiB liberi sul disco dei risultati.", flush=True)
        for stage, pair, arm in remaining:
            self.launch(name, report, stage, pair, arm)
            if stage == "warmup" or (stage == CONTROL and arm == "candidate"):
                cost = estimate(name, len(plan) - len(report["trials"]), report["trials"])
                current["estimated_timed_seconds"] = cost
                if time.monotonic() + cost > self.deadline:
                    raise bench.TimeBudgetExpired(f"Tempo insufficiente per le coppie complete di {name}.")
        self.finished.add(name)
        if extension:
            self.summary["extension"] = "ESEGUITO"

    def run_blocks(self):
        for name in self.names:
            self.block(name)
        if self.defaults:
            self.summary["preparation_probe"] = {"status": "NON_PREVISTO"}
        elif time.monotonic() + PROBE <= self.deadline:
            self._unchanged()
            _check_space(self.directory)
            self.summary["preparation_probe"] = io_probe.compare_preparation(
                self.app, self.plan[DNP], self.reports[DNP], self.deadline)
            require(self.summary["preparation_probe"]["status"] != "DATI_DIVERSI",
                    "Input diversi nella prova separata di preparazione.")
            self._unchanged()
            self.checkpoint()
        else:
            self.summary["preparation_probe"] = {"status": "TEMPO_INSUFFICIENTE"}
        self.block(SNP, extension=True)

    def qualify(self, name, report):
        rows = report["trials"]
        scenario = self.summary["scenarios"][name]
        require([(r["stage"], r["pair"], r["arm"]) for r in rows]
                == schedule(name, report["rounds"], defaults=self.defaults)
                and all(r["status"] == "PASS" for r in rows), "Piano di confronto incompleto.")
        # Distinguish raw DNP rows from decisions on individual windows. A raw
        # repeat without a corresponding decision is still inconclusive.
        if name != SNP:
            for row in rows:
                if row["arm"] == "stable":
                    continue
                step, = [s for s in row["steps"] if s["kind"] == "dnp-call"]
                count = step.get("repeated_qname_rows")
                checks = row["read_identity"]["dnp"]
                if type(count) is not int or count < checks["repeated_positions"]:
                    scenario["reason"] = "QNAME_NON_VERIFICATO"
                    return
                if count > checks["repeated_positions"] + checks["missing_only_positions"]:
                    scenario["reason"] = "QNAME_NON_SPIEGATO"
                    return
        if name == BOTH:
            comparison = _mode_summary(rows)
            if comparison is None:
                scenario["reason"] = "SIMULTANEITA_NON_DIMOSTRATA"
                return
        else:
            suite._validate(name, report, {})
            kind = name.removeprefix("primary-")
            decisions = self.evidence.compare(kind, self.defaults)
            scenario["scientific_checks"] = decisions
            if not self.defaults and (decisions["identity_changes"] or decisions["zero_depth_changes"]):
                scenario["reason"] = "RISULTATI_NON_EQUIVALENTI"
                return
            rows = [r for r in rows if r["stage"] != CONTROL]
            scenario["screen_evidence"] = suite._single_evidence(name, rows, rounds=report["rounds"], check_reader=True)
            if name == SNP:
                profile = rows[1]["steps"][0].get("snp_profile") or {}
                if not all(profile.get(k, {}).get("seconds") is not None and
                           versions._positive_number(profile[k].get("calls")) for k in SNP_PHASES):
                    scenario["reason"] = "PROFILO_SNP_INCOMPLETO"
                    return
            status, comparison = versions.summarize(rows, report["rounds"], None, None)
            require(status == "PASS", "Confronto fra versioni incompleto.")
            if self.defaults:
                comparison.pop("candidate_faster")
            else:
                scenario["analysis"] = analyze(rows)
        report.update(status="PASS", comparison=comparison)
        scenario["status"] = "PASS"

    def verify(self):
        self._unchanged()
        require(bench.snapshot(self.files, deadline=self.finish) == self.hashes, "Impronte finali diverse.")
        self._unchanged()
        for install in self.installs.values():
            bench.verify_installation(install)
            _, image = bench.windows_runtime(install.app, bench.read(bench.manifest_path(install.app)))
            require(image == install.image, "Immagine del motore cambiata.")
        require(versions.baseline_app(self.options.baseline)[0] == self.installs["stable"].app,
                "Installazione di riferimento cambiata.")
        self.evidence.verify(self.finish)
        self._unchanged()
        for name, report in self.reports.items():
            report.update(inputs_unchanged=True, status="CONFRONTO_INCOMPLETO")
            self.summary["scenarios"][name]["status"] = "CONFRONTO_INCOMPLETO"
            if name in self.finished:
                self.qualify(name, report)
        bench.bounded_wait(self.finish, 0)
        self.summary["final_verification"] = True
        self.summary["completed_scenarios"] = sum(r["status"] == "PASS" for r in self.reports.values())

    def close(self, status):
        # No provisional PASS may survive a failed input check or a partial finalization.
        if not self.summary["final_verification"]:
            for name, report in self.reports.items():
                report.update(status=status, inputs_unchanged=False)
                report.pop("comparison", None)
                scenario = self.summary["scenarios"][name]
                scenario.pop("analysis", None)
                scenario.pop("scientific_checks", None)
                scenario["status"] = status
        for report in self.reports.values():
            for trial in report["trials"]:
                if trial["status"] == "IN_CORSO":
                    trial["status"] = status
        for scenario in self.summary["scenarios"].values():
            if scenario["status"] == "IN_CORSO":
                scenario["status"] = status
        if self.summary["smoke"]["status"] == "IN_CORSO":
            self.summary["smoke"]["status"] = status
        if self.summary["extension"] == "IN_CORSO":
            self.summary["extension"] = status
        self.summary["status"] = status
        try:
            archive = self.checkpoint()
        except (Exception, KeyboardInterrupt) as exc:
            reason = "SPAZIO_INSUFFICIENTE" if _disk_full(exc) else "ZIP_NON_VERIFICATO"
            self.summary.update(status="FAIL", reason=reason)
            previous = self.directory / "NewPat-Benchmark.zip"
            if previous.is_file():
                print(f"Chiusura non riuscita. Resta lo ZIP provvisorio verificato in {previous}", file=sys.stderr)
            else:
                print("Chiusura non riuscita. Nessuno ZIP verificato disponibile.", file=sys.stderr)
            return 1
        print(f"{status} · {self.summary['completed_scenarios']}/{len(self.names)} scenari validi\nZIP da condividere: {archive}", flush=True)
        return 0 if status == "PASS" else 1

    def execute(self):
        status = "FAIL"
        try:
            self.checkpoint()
            self.prepare()
            try:
                self.run_blocks()
            except bench.TimeBudgetExpired as exc:
                print(str(exc), flush=True)
                status = "TEMPO_ESAURITO"
            self.verify()
            if status != "TEMPO_ESAURITO":
                status = "PASS" if self.summary["completed_scenarios"] == len(self.names) else "CONFRONTO_INCOMPLETO"
        except bench.TimeBudgetExpired:
            status = "TEMPO_ESAURITO"
        except KeyboardInterrupt:
            status = "INTERROTTO"
        except bench.MemoryLimitExceeded as exc:
            status = "FAIL"
            self.summary["reason"] = "MEMORIA_INSUFFICIENTE"
            print(str(exc), file=sys.stderr)
        except Exception as exc:
            status = "FAIL"
            if _disk_full(exc):
                self.summary["reason"] = "SPAZIO_INSUFFICIENTE"
            try:
                (self.directory / "errore-locale.log").write_text(traceback.format_exc(), encoding="utf-8")
            except OSError:
                print("Scrittura del log locale impossibile.", file=sys.stderr)
            print(str(exc), file=sys.stderr)
        return self.close(status)


def wait_worker(worker, stop):
    """Independent backstop for blocking filesystem or WSL calls during shutdown."""
    while True:
        try:
            return worker.wait(timeout=max(0, stop - time.monotonic()))
        except KeyboardInterrupt:
            # Ctrl+C also reaches the Python child. Let it cancel only its own run and publish the checkpoint.
            stop = min(stop, time.monotonic() + 90)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait(timeout=3)
            print("Limite della sessione raggiunto. Usa l’ultimo ZIP provvisorio verificato.", flush=True)
            return 1


def supervise(options, app, output):
    started = options.started
    directory = output / ("NP-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6])
    directory.mkdir(parents=True)
    session = Session(options, app, directory)
    scope = "valori predefiniti" if session.defaults else "filtri uguali"
    print(f"PERF-23 R · {scope} · massimo 120 minuti · {session.planned} avvii e 4 facoltativi\n{directory}", flush=True)
    archive = session.checkpoint()
    command = [sys.executable, "-I", "-B", "-X", "utf8", "-u", str(Path(__file__).resolve()),
               "--app", str(app), "--baseline", str(options.baseline), "--data-dir", str(options.data_dir),
               "--directory", str(directory), "--started", str(started), "--suite", options.suite]
    worker = subprocess.Popen(command)
    status = wait_worker(worker, started + TOTAL - 5)
    if getattr(options, "show_archive", False):
        try:
            subprocess.Popen([str(Path(os.environ["SystemRoot"]) / "explorer.exe"), "/select,", str(archive)])
        except (KeyError, OSError):
            print(archive, flush=True)
    return status


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for flag in ("app", "baseline", "data-dir", "directory"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--started", type=float, required=True)
    parser.add_argument("--suite", choices=(suite.PERF23, suite.DEFAULTS), required=True)
    args = parser.parse_args()
    sys.exit(Session(args, args.app, args.directory).execute())
