"""Publish only the suite's safe aggregates and allowlisted, typed trial measurements."""
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from measurements import DNP_COUNTERS, SNP_PHASES


_SCENARIOS = {"primary-both", "secondary-both", "joint", "primary-dnp", "secondary-dnp",
              "primary-snp", "secondary-snp", "primary-limited", "primary-wider"}
_STATUS = {"IN_CORSO", "PASS", "FAIL", "INTERROTTO", "CONFRONTO_INCOMPLETO", "BUDGET_DIFFERENTI", "TEMPO_ESAURITO"}
_BUILD = {"version": re.compile(r"[0-9]+\.[0-9]+\.[0-9]+"), "commit": re.compile("[0-9a-f]{40}"),
          "image": re.compile("sha256:[0-9a-f]{64}")}


def _numbers(names):
    return dict.fromkeys(names.split(), float)


_SETTINGS = {
    **_numbers("other_fraction_max min_base_quality min_mapping_quality max_depth "
               "mapping_quality_adjustment excluded_flags"),
    "baq": bool, "redo_baq": bool, "count_overlaps": bool, "include_orphans": bool,
}
_STEP = {
    **dict.fromkeys(DNP_COUNTERS, float),
    **_numbers("assembly_seconds assembly_bytes"),
    "compatibility_reasons": [{"legacy-unmatched-coordinate-groups", "legacy-repeated-qname-within-position"}],
    "snp_profile": {phase: _numbers("seconds calls rss_mib") for phase in SNP_PHASES},
    **_numbers("ordinal wall_seconds index_seconds index_block_scans index_stream_scans alignment_index_seconds pileup_seconds r_seconds "
               "planned_samtools assigned_samtools observed_samtools budget_workers "
               "worker_address_limit_bytes planned_r observed_r staged_bytes "
               "selection_failures selection_sigxfsz selection_min_limit_bytes selection_max_limit_bytes "
               "index_build_processes index_build_seconds index_max_extra_threads "
               "index_scan_seconds index_cpu_seconds index_main_cpu_seconds index_worker_cpu_seconds "
               "index_read_calls index_read_bytes "
               "reference_check_seconds reference_cpu_seconds reference_readers reference_read_seconds "
               "reference_reader_cpu_seconds reference_bytes_read "
               "preparation_seconds output_validation_seconds outside_dnp_acquisition_seconds "
               "target_selection_processes target_selection_seconds overlap_check_processes "
               "overlap_check_seconds mpileup_processes mpileup_seconds"),
    "kind": {"dnp-call", "snp-call"},
    "index_screen": {"clear", "review"}, "overlap_checked_at_index": bool, "reference_check_reused": bool,
    "serial_retry": bool, "overlap_covered_by_dnp": bool, "selection_fallback": bool,
    "regional_fallback": {"paired-read-overlap", "overlap-check-unavailable", "depth-budget"},
    "alignment_index_actions": _numbers("generated reused restored"),
    "depth_budget": {"limited-address-space", "single-worker", "verified-for-parallel-acquisition"},
    "strategy": {"indexed-chromosomes", "sequential-budgeted", "sequential-scan", "sequential",
                 "per-sample", "planning"},
    "index_access": {"private-alignment-index", "private-target-index", "private-target-scan",
                     "sequential-scan"},
    "pileup_time_source": {"dnp-acquisition", "samtools-process-intervals", "engine-pileup"},
    "r_time_source": {"dnp-block-processing", "snp-resources-summary", "engine-r-execution"},
    "missing_phase_timings": [{"wall_seconds", "index_seconds", "alignment_index_seconds",
                               "pileup_seconds", "r_seconds"}],
    "depth_checks": [{"indexed-panel-count", "target-counts-unavailable",
                      "target-depth-outside-budget", "indexed-target-counts", "index-counts-unavailable"}],
}
_ESTIMATE = {
    **_numbers("index_seconds index_extra_threads memory_mib charge_mib estimate_seconds"),
    "step": re.compile("snp_[0-9]{4}"), "exclusive": bool,
    "basis": {"pileup-bytes", "small-bam-uncompressed-record-bound", "configured-bam-depth",
              "indexed-window-coverage", "bam-coverage-unavailable", "sample-size-unavailable",
              "fixed-capacity-serial"},
    "probe_status": {"panel-exceeds-probe-limit", "probe-budget-exhausted", "header-timeout",
                     "header-command-failed", "unsorted-bam", "selection-timeout", "selection-failed",
                     "selection-incomplete", "coverage-timeout", "coverage-command-failed",
                     "invalid-coverage-rows", "coverage-outside-qualified-range", "measured"},
}
_USAGE = {
    **_numbers("mean_container_cpu_cores peak_container_cpu_cores memory_kernel_peak_mib "
               "memory_sampled_mib samples cpu_interval_seconds sampled_block_io_read_bytes "
               "sampled_block_io_write_bytes oom_kill_delta"),
    "telemetry_status": {"complete", "partial", "unavailable"},
}
_TRIAL = {
    "excluded_flags": float,
    "read_identity": {k: _numbers("markers excluded_markers partial_markers missing_names repeated_positions missing_only_positions")
                      for k in ("dnp", "snp")},
    **_numbers("overlap_seconds worker_overlap_seconds admission_seconds cgroup_peak_mib admission_index_seconds"),
    "decision": {"ordinary", "admitted", "fallback"}, "worker_records_complete": bool,
    "reason": {"admitted", "runtime-capacity-or-dnp-estimate-unavailable", "runtime-worker-ceiling",
               "caller-minimum-exceeds-share", "admission-input-unavailable",
               "snp-estimate-exceeds-share", "snp-estimate-unavailable"},
    "allocations": {kind: _numbers("cpu_limit worker_ceiling memory_budget_mib memory_capacity_mib")
                    for kind in ("dnp-call", "snp-call")},
    **_numbers("pair wall_seconds caller_active_seconds outside_callers_seconds host_reference_check_seconds"), "performance_diagnostics": bool,
    "caller": {"dnp", "both"},
    "stage": {"first-access", "warmup", "paired", "panel-control", "filter-control"}, "arm": {"candidate", "stable", "ordinary", "overlap"}, "status": _STATUS,
    "budget": _numbers("worker_ceiling cpu_limit memory_capacity_mib memory_budget_mib memory_reserve_fraction"),
    "vm": _numbers("cpus memory_mib"),
    "admission": {**_numbers("participants_at_admission assigned_cpus assigned_memory_mib"), "waited": bool},
    "isolated": bool, "steps": [_STEP], "snp_estimates": [_ESTIMATE], "usage": _USAGE,
}
_REPORT = {
    "comparison_scope": {"candidate-modes", "matched-filters", "user-defaults"},
    "warmup_scope": {"joint-dnp-only"},
    **_numbers("schema_version rounds requested_cpus requested_memory_mib preparation_seconds"),
    "profile": {"windows-version-pairs", "windows-caller-pairs"}, "status": _STATUS, "inputs_unchanged": bool,
    "builds": {"stable": _BUILD, "candidate": _BUILD},
    "timing_scope": {"Installed CLI through exit. First access and warmup excluded. OS cache uncontrolled."},
    "trials": [_TRIAL],
    "comparison": {
        **_numbers("median_delta_seconds median_delta_percent candidate_faster"),
        "pairs": [_numbers("pair stable_seconds candidate_seconds ordinary_seconds overlap_seconds delta_seconds delta_percent")],
    },
}


def _project(value, schema):
    """Retain only known fields. Missing observations stay missing, invalid values become null."""
    if isinstance(schema, dict) and isinstance(value, dict):
        return {key: _project(value[key], rule) for key, rule in schema.items() if key in value}
    if isinstance(schema, list) and isinstance(value, list):
        return [_project(item, schema[0]) for item in value]
    if schema is float and (type(value) is int or (type(value) is float and math.isfinite(value))):
        return value
    if schema is bool and type(value) is bool:
        return value
    if isinstance(value, str):
        if isinstance(schema, set) and value in schema:
            return value
        if isinstance(schema, re.Pattern) and schema.fullmatch(value):
            return value
    return None


def _public_report(report):
    result = _project(report, _REPORT) or {}
    # Only generated step positions can be exported, never table names or result digests.
    signatures = report.get("signatures") if isinstance(report, dict) else None
    settings = signatures.get("settings") if isinstance(signatures, dict) else None
    if isinstance(settings, dict):
        result["signatures"] = {"settings": {
            key: _project(value, _SETTINGS) for key, value in settings.items()
            if isinstance(key, str) and re.fullmatch("dnp|snp_[0-9]{4}", key)
        }}
    if result.get("status") != "PASS":
        result.pop("comparison", None)
    return result


def _readme(summary, reports):
    status = _project(summary.get("status"), _STATUS)
    lines = ["NewPat | Confronto delle versioni installate", "",
             "Stato della suite  " + (status or "non disponibile")]
    if summary.get("protocol") in ("perf23-120", "perf23-defaults-120"):
        lines += ["PERF-23 R · 120 minuti inclusa la chiusura. IN_CORSO indica uno ZIP provvisorio.",
                  "Per DNP e SNP, excluded_markers conta i marker esclusi e partial_markers gli altri marker",
                  "con gruppi incompleti omessi. missing_names è un sottoinsieme dei marker esclusi.",
                  "Il numero di posizioni con nomi ripetuti può differire dal numero dei marker interessati.",
                  "zero_depth_changes conta le correzioni DNP dovute ai segnaposto a profondità zero.",
                  "Usare solo scenari completi con verifica finale. La diagnostica è esclusa dalle coppie."]
        if summary["protocol"] == "perf23-defaults-120":
            lines += ["Tempo percepito con i valori predefiniti, 1796 nella 0.9.100 e 3844 nella 1.0.",
                      "Questi tempi includono il cambio di filtro e non isolano la velocità del codice.",
                      "I controlli incrociati filter-control sono esclusi dalle coppie.",
                      "filter_changes misura l’effetto della maschera nella 0.9.100. identity_changes misura",
                      "le differenze per identità a 3844. I due insiemi possono sovrapporsi.",
                      "changed_markers riporta il totale dei marker con valori diversi fra i due profili.",
                      "I parametri della 1.0 sono in signatures. La maschera effettiva è in ogni prova."]
        else:
            lines += ["DNP e SNP separati confrontano le versioni con gli stessi filtri (3844).",
                      "Il combinato confronta la stessa 1.0, simultanea meno ordinaria.",
                      "Un ripiego non dimostra simultaneità. I contatori logici non misurano il traffico fisico."]
    if summary.get("protocol") in ("single-60", "perf22-60"):
        perf22 = summary["protocol"] == "perf22-60"
        lines += ["Un BAM intero, quattro coppie DNP e due SNP a ordine invertito." if perf22 else
                  "Un BAM intero, prove DNP e SNP separate con due coppie a ordine invertito per scenario.",
                  "PASS riguarda correttezza e comparabilità. Verificare anche i percorsi effettivamente usati.",
                  "I tempi CPU sono secondi di calcolo. L’indice può impiegare più core insieme.",
                  "Il tempo della verifica integrata è compreso in quello dell’indice."]
        for name in ("primary-dnp", "primary-snp"):
            scenario = summary.get("scenarios", {}).get(name, {})
            comparison = scenario.get("panel_comparison")
            if comparison and comparison["status"] == "PASS":
                lines.append(f"{name}    1.0 integrata meno 1.0 con controllo separato, "
                             f"mediana {comparison['median_delta_seconds']:+.2f} s.")
            elif comparison:
                lines.append(f"{name}    Effetto del controllo integrato non determinabile.")
            evidence = scenario.get("screen_evidence", {})
            count = evidence.get("integrated_runs")
            rounds = 4 if perf22 and name == "primary-dnp" else 2
            scans = evidence.get("block_index_runs")
            if perf22 and type(scans) is int and 0 <= scans <= rounds:
                lines.append(f"{name}    Lettore a blocchi in {scans}/{rounds} prove cronometrate della 1.0.")
            streamed = evidence.get("stream_index_runs")
            if perf22 and type(streamed) is int and 0 <= streamed <= rounds:
                lines.append(f"{name}    Mappa durante la scrittura in {streamed}/{rounds} prove cronometrate della 1.0.")
            if type(count) is int and 0 <= count <= rounds:
                lines.append(f"{name}    Verifica integrata in {count}/{rounds} prove cronometrate della 1.0.")
                if count < rounds:
                    lines.append("Esaminare il controllo separato o il percorso sequenziale.")
    if "preparation_probe" in summary:
        check = summary["preparation_probe"]
        lines += ["Prova separata BAM e FASTA    " + check["status"],
                  "Ordine seriale, parallelo, parallelo, seriale. Tempi esclusi dalle coppie tra versioni."]
        if check["status"] == "PASS":
            lines.append("Differenze parallelo meno seriale    "
                         + " / ".join(f"{n:+.2f} s" for n in check["delta_seconds"]))
    if "io_probe" in summary:
        lines += ["Diagnostica di lettura PERF-21    " + summary["io_probe"]["status"],
                  "Letture dopo le prove, entro il tempo residuo. I tempi escludono avvio e calcolo SHA-256.",
                  "I tempi del client e del motore sono separati. La CPU del validatore esclude i lettori."]
    if summary.get("protocol") == "joint-60":
        lines += ["Profilo mirato su due BAM. Il piano esteso comprende anche altri otto scenari.",
                  "Diagnostica iniziale solo DNP. Le due coppie DNP + SNP invertono l’ordine.",
                  "Le prove SNP non hanno un riscaldamento dedicato.",
                  "PASS riguarda la correttezza e la comparabilità, senza soglia di velocità."]
        if status != "PASS":
            lines.append("Sessione incompleta. Non ricavare una stima dalle sole prove finite.")
        evidence = summary.get("scenarios", {}).get("joint", {}).get("regional_evidence", {})
        count = evidence.get("direct_regional_runs")
        if type(count) is int and 0 <= count <= 2:
            lines.append(f"Percorso regionale diretto della candidata in {count}/2 prove cronometrate.")
            if count != 2:
                lines.append("La verifica del percorso PERF-19 è incompleta. Controllare i ripieghi.")
            errors = evidence.get("selection_sigxfsz_including_diagnostics")
            lines.append("Uscite -25 della 1.0 in fase di selezione DNP, diagnostica inclusa    "
                         + (str(errors) if type(errors) is int else "dato incompleto"))
    smoke = summary.get("smoke")
    if isinstance(smoke, dict) and "status" in smoke:
        status = _project(smoke["status"], _STATUS | {"NON_PREVISTO", "NON_ESEGUITO"})
        lines.append("Controllo sintetico  " + (status or "non disponibile"))
    lines += ["", "summary.json contiene il riepilogo della sessione.",
             "La cartella reports contiene le misure disponibili per scenario, anche parziali.",
             "Solo gli scenari PASS consentono il confronto delle durate.",
             "Tra versioni la differenza mediana è calcolata per coppie, candidata meno 0.9.100.",
             "Un valore negativo indica un tempo inferiore per la seconda configurazione.",
             "Primo accesso e riscaldamento sono esclusi. La cache del sistema non è controllata.",
             "La diagnostica estesa è separata dai tempi delle coppie. I dati mancanti restano ignoti.",
             "selection_sigxfsz conta le selezioni fermate dal limite del file in Linux (codice -25).",
             "Gli intervalli delle fasi possono sovrapporsi e non vanno sommati.", ""]
    for name, report in reports.items():
        line = name + "  " + (report.get("status") or "stato non disponibile")
        delta = (report.get("comparison") or {}).get("median_delta_seconds")
        if delta is not None:
            line += f"  {delta:+.2f} s".replace(".", ",")
        if summary.get("protocol") in ("perf23-120", "perf23-defaults-120"):
            reason = summary["scenarios"][name].get("reason")
            if reason:
                line += "    " + reason
        lines.append(line)
        if summary.get("protocol") in ("joint-60", "single-60", "perf22-60", "perf23-120", "perf23-defaults-120") and report.get("status") == "PASS":
            for pair in (report.get("comparison") or {}).get("pairs", []):
                if report.get("profile") == "windows-caller-pairs":
                    keys = ("pair", "ordinary_seconds", "overlap_seconds", "delta_seconds", "delta_percent")
                    if isinstance(pair, dict) and all(pair.get(k) is not None for k in keys):
                        lines.append(("  Coppia {pair}    ordinaria {ordinary_seconds:.2f} s    simultanea "
                                      "{overlap_seconds:.2f} s    differenza {delta_seconds:+.2f} s "
                                      "({delta_percent:+.2f}%)").format(**pair))
                    continue
                keys = ("pair", "stable_seconds", "candidate_seconds", "delta_seconds", "delta_percent")
                if isinstance(pair, dict) and all(pair.get(k) is not None for k in keys):
                    lines.append(("  Coppia {pair}    0.9.100 {stable_seconds:.2f} s    1.0 {candidate_seconds:.2f} s"
                                  "    differenza {delta_seconds:+.2f} s ({delta_percent:+.2f}%)").format(**pair))
    if not reports:
        lines.append("Nessuna misura ancora disponibile.")
    return "\r\n".join(lines) + "\r\n"


def _json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n"


def write_archive(session: Path, summary: dict, reports: dict[str, dict]) -> Path:
    """Atomically replace a checkpoint. Only summary is trusted, pre-aggregated by the suite."""
    if not reports.keys() <= _SCENARIOS:
        raise ValueError("Nome di scenario non riconosciuto.")
    public = {key: _public_report(report) for key, report in reports.items()}
    destination = session / "NewPat-Benchmark.zip"
    members = {"summary.json": _json(summary), "LEGGIMI.txt": _readme(summary, public)}
    members.update({f"reports/{name}.json": _json(report) for name, report in public.items()})
    with TemporaryDirectory(dir=session) as staging:
        path = Path(staging) / destination.name
        with ZipFile(path, "x") as archive:
            # ZipInfo avoids copying any filesystem metadata or local timestamps.
            for name, content in members.items():
                archive.writestr(ZipInfo(name), content, compress_type=ZIP_DEFLATED)
        with ZipFile(path) as archive:
            # A truncated set of members or stale but valid JSON can also pass CRC.
            if (archive.namelist() != list(members) or archive.testzip() is not None
                    or any(archive.read(k) != v.encode("utf-8") for k, v in members.items())):
                raise ValueError("Verifica dello ZIP non riuscita.")
        path.replace(destination)
    return destination
