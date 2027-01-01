"""Readable run evidence derived from recorded metadata, never scientific inference."""

from __future__ import annotations

import csv
import html
import io
from itertools import islice
import json
import math
import os
from pathlib import Path, PureWindowsPath
import stat
from urllib.parse import quote

from newpat.experiments.tracking import WORKFLOW_STEPS, read_run_metadata, read_run_status, recorded_client_version, workflow_steps


_MAX_JSON = 32 * 1024 * 1024
_MAX_PARALLEL_BYTES = 8 * 1024 * 1024
_MAX_PARALLEL_FILES = 1024
_MAX_PARALLEL_STEPS = 128
_ACQUISITION_METHODS = ("sequential-scan", "private-alignment-index", "private-target-index", "private-target-scan")
_STATUS = {"succeeded": "Completata", "failed": "Non riuscita", "interrupted": "Interrotta",
           "cancelled": "Interrotta", "planned": "Pianificata: analisi non eseguita",
           "running": "In esecuzione", "preparing": "Preparazione", "pending": "In attesa",
           "blocked": "Non avviata", "unreadable": "Non verificabile"}
_PARAMETERS = {"reference": "Genoma di riferimento", "panel": "Pannello", "snp_panel": "Pannello SNP",
               "contamination_panel": "Pannello Contamination", "parallel": "Opzione parallela del codice storico",
               "popfreq": "Frequenze di popolazione", "err_const": "Costante di errore",
               "cutoff_mode": "Selezione dei siti CPI", "cutoffs": "Pannelli CPI",
               "mother_prefix": "Prefisso materno", "father_prefix": "Prefisso paterno", "child_prefix": "Prefisso del figlio",
               "trios": "Trii CPI postnatale", "caller": "Caller selezionato", "analyses": "Analisi successive richieste",
               "analyses_by_marker": "Analisi successive per ramo attivo",
               "scientific_settings_requested": "Parametri scientifici richiesti",
               "scientific_settings_effective": "Parametri scientifici del piano",
               "pairs": "Coppie CPI", "mode": "Modalità di input", "preset": "Workflow automatico",
               "input_dir": "Cartella degli input", "bamlist": "Lista BAM"}


def _read_json(path: Path, *, max_bytes: int = _MAX_JSON) -> dict:
    if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f"Metadati non disponibili: {path.name}")
    with path.open("rb") as stream:
        content = stream.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise ValueError(f"Metadati troppo grandi: {path.name}")
    result = json.loads(content)
    if not isinstance(result, dict):
        raise ValueError(f"Metadati non validi: {path.name}")
    return result


def original_basename(path: str) -> str:
    """Preserve Windows names when inspecting their run on another platform."""
    return PureWindowsPath(path).name if "\\" in path else Path(path).name


def sample_rows(metadata: dict) -> list[dict[str, str]]:
    parameters = metadata.get("parameters")
    parameters = parameters if isinstance(parameters, dict) else {}
    mapping = parameters.get("sample_mapping")
    if not isinstance(mapping, list):
        return []
    result = []
    for item in mapping:
        if not isinstance(item, dict):
            continue
        identifier, source = item.get("sample_id"), item.get("original_path")
        if not isinstance(identifier, str) or not isinstance(source, str):
            continue
        name = item.get("display_name")
        result.append({"sample_id": identifier,
                       "original_name": name if isinstance(name, str) else original_basename(source),
                       "original_path": source,
                       "container_path": str(item.get("container_path", "")),
                       "role": str(item.get("role", ""))})
    return result


def _family_section(metadata: dict, samples: list[dict[str, str]]) -> str:
    """Keep explicit family assignments visible when the full plan is omitted.

    Roles come from the recorded plan, never from a sample's filename. Validate
    the complete plan and its sample mapping before displaying any assignment.
    """
    if metadata.get("workflow") != "analysis":
        return ""

    try:
        workflow_steps(metadata)
    except (ValueError, KeyError, TypeError):
        return "<h2>Famiglie e ruoli dichiarati</h2><p>Associazioni familiari non consultabili: il piano o la corrispondenza dei campioni non sono validi.</p>"
    sources = {sample["sample_id"]: sample for sample in samples}
    rows = []
    for step in metadata["parameters"]["plan"]["steps"]:
        workflow = step["workflow"]
        if workflow not in {"cpi", "cpin"}:
            continue
        roles = (("mother", "cfDNA materno" if workflow == "cpi" else "Madre"),
                 ("father", "Padre"), ("child", "Figlio"))
        families = step["inputs"].get("pairs", step["inputs"].get("trios", []))
        for family in families:
            for role, label in roles:
                if role not in family:
                    continue
                identifier = family[role]["sample"]
                source = sources[identifier]
                rows.append([step["id"], step["parameters"]["marker_type"], family["id"],
                             label, identifier, source["original_name"]])
    if not rows:
        return ""
    return ("<h2>Famiglie e ruoli dichiarati</h2>"
            "<p>Le associazioni sono quelle richieste nel piano. Il cfDNA materno del CPI prenatale "
            "e il campione madre del CPI postnatale sono riportati separatamente.</p>" +
            _table(["Fase", "Marcatori", "Famiglia", "Ruolo", "Identificativo", "Nome originale"], rows))


def _text(value: object) -> str:
    if value is None:
        return "Non registrato"
    if isinstance(value, bool):
        return "Sì" if value else "No"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, indent=2)
    return str(value)


def _table(headers: list[str], rows: list[list[object]]) -> str:
    esc = lambda value: html.escape(_text(value))
    return ("<table><thead><tr>" + "".join(f"<th>{esc(value)}</th>" for value in headers)
            + "</tr></thead><tbody>" + "".join("<tr>" + "".join(
                f"<td><pre>{esc(value)}</pre></td>" for value in row) + "</tr>" for row in rows)
            + "</tbody></table>")


def _status(value: object) -> str:
    return _STATUS.get(value, value) if isinstance(value, str) else "Non registrato"


def _spreadsheet_cell(value: str) -> str:
    # A filename is data, including when opened in a spreadsheet. The exact
    # original remains in run.json and in the escaped HTML report.
    if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def _write_exclusive(path: Path, content: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _performance_file(run_dir: Path, relative: str) -> Path:
    # Only fixed caller-owned paths enter this helper. Reject linked ancestors,
    # including Windows junctions, before reading or offering a download link.
    path = run_dir
    for part in relative.split("/"):
        path = path / part
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("Linked performance evidence")
    return path


def _mib(value: object) -> str:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        return "Non disponibile"
    return f"{value / (1024 * 1024):.2f} MiB"


def _positive_integer(value: object) -> bool:
    return type(value) is int and value > 0


def _dnp_access(acquisition: dict) -> dict | None:
    method = acquisition.get("index_access")
    if method not in _ACQUISITION_METHODS:
        return None
    parallel = acquisition.get("parallel")
    if not isinstance(parallel, dict):
        return {"method": method}
    planned, applied = parallel.get("planned_workers"), parallel.get("workers")
    if not (_positive_integer(planned) and _positive_integer(applied) and applied <= planned):
        return None
    reason = parallel.get("reason")
    return {"method": method, "planned_workers": planned, "workers": applied,
            "reason": reason if isinstance(reason, str) and len(reason) <= 80 else None}


def read_dnp_access(run_dir: Path, step_id: str | None) -> dict | None:
    """Read the recorded DNP dispatch for a validated workflow step or a standalone run."""
    work = f"output/workflow/steps/{step_id}/work" if step_id is not None else "work"
    try:
        acquisition = read_run_metadata(run_dir, work + "/dnp-pileup.json", max_bytes=4 * 1024 * 1024)
    except (OSError, ValueError):
        return None
    decision = _dnp_access(acquisition)
    if decision is not None and step_id is not None:
        decision["step_id"] = step_id
    return decision


def _caller_admission_note(run_dir: Path) -> str:
    path = "output/workflow/parallel/caller-admission/decision.json"
    try:
        decision = _read_json(_performance_file(run_dir, path), max_bytes=1024 * 1024)
    except FileNotFoundError:
        return ""
    except (OSError, ValueError, RecursionError):
        return "Decisione sulla concorrenza dei caller non consultabile."
    if decision.get("interface") != "caller-overlap-admission-v1":
        return ""
    reason = decision.get("reason")
    if reason == "admitted":
        return "Il motore ha ammesso DNPcall e SNPcall in parallelo."
    if reason in ("caller-minimum-exceeds-share", "snp-estimate-exceeds-share"):
        return "DNPcall e SNPcall seguono il piano ordinario perché la memoria stimata supera la quota assegnata a un caller."
    if reason == "runtime-worker-ceiling":
        return "DNPcall e SNPcall seguono il piano ordinario perché la capacità effettiva consente un solo worker."
    if reason in ("runtime-capacity-or-dnp-estimate-unavailable", "snp-estimate-unavailable",
                  "admission-input-unavailable"):
        return "DNPcall e SNPcall seguono il piano ordinario perché il motore non ha potuto confermare risorse sufficienti per entrambi."
    return "Decisione sulla concorrenza dei caller non consultabile."


def _record_phase_plan(group, event):
    """Combine blocks of one phase without attributing the last block's limits to all of them."""
    tasks, reason = event.get("tasks"), event.get("reason")
    if reason == "fixed-capacity-task-budget" and _positive_integer(tasks) and tasks == event.get("workers"):
        reason = "task-count"
    values = {key: event.get(key) for key in ("worker_ceiling", "memory_budget_mib", "cpu_limit")}
    values["reason"] = reason
    for key, value in values.items():
        group[key] = value if key not in group or group[key] == value else None
    previous = group.get("task_count", 0)
    group["task_count"] = previous + tasks if previous is not None and _positive_integer(tasks) else None


def _phase_peak(group):
    """Each worker writes its own ordered stream. Task indices restart in each R block."""
    events = []
    partial = False
    for trace in group["tasks"].values():
        start = last_end = None
        for action, timestamp in trace:
            if action == "task-start":
                if start is not None or (last_end is not None and timestamp < last_end):
                    partial = True
                start = timestamp if last_end is None or timestamp >= last_end else None
            else:
                if start is None or timestamp <= start:
                    partial = True
                else:
                    events.extend(((start, 1), (timestamp, -1)))
                    last_end = timestamp
                start = None
        if start is not None:
            partial = True
    expected = group.get("task_count")
    if expected is not None and len(events) != 2 * expected:
        partial = True
    active = maximum = 0
    for _, delta in sorted(events):
        active += delta
        maximum = max(maximum, active)
    return maximum if events else None, partial


def _parallel_records(run_dir: Path) -> tuple:
    """Show bounded, run-owned execution evidence, including without telemetry.

    Worker limits are plans, not observations. Complete task intervals can prove
    concurrent work; missing or truncated events only provide a lower bound.
    No RSS counters are added together and no input files are read.
    """
    work_dirs = [("Analisi", "work", "work/parallel"),
                 ("Campioni SNP", "output/workflow", "output/workflow/parallel/snp"),
                 ("DNPcall e SNPcall", None, "output/workflow/parallel/callers")]
    incomplete = False
    try:
        steps = _performance_file(run_dir, "output/workflow/steps")
        if steps.is_dir():
            entries = list(islice(steps.iterdir(), _MAX_PARALLEL_STEPS + 1))
            incomplete = len(entries) > _MAX_PARALLEL_STEPS
            for entry in sorted(entries[:_MAX_PARALLEL_STEPS], key=lambda path: path.name):
                relative = f"output/workflow/steps/{entry.name}/work"
                if _performance_file(run_dir, relative).is_dir():
                    work_dirs.append((entry.name, relative, relative + "/parallel"))
    except (OSError, ValueError):
        incomplete = True

    remaining = _MAX_PARALLEL_BYTES
    file_count = 0
    groups = {}
    acquisition_rows = []
    unreadable_acquisitions = []
    acquisitions = (("DNPcall", "dnp-pileup.json"), ("SNPcall", "snp-acquisition.json"))
    for step, relative, parallel_directory in work_dirs:
        for module, filename in (acquisitions if relative is not None else ()):
            try:
                acquisition = _read_json(_performance_file(run_dir, relative + "/" + filename),
                                         max_bytes=1024 * 1024)
            except FileNotFoundError:
                continue  # Acquisition records are optional, including in older runs.
            except (OSError, ValueError, RecursionError):
                unreadable_acquisitions.append(f"{step} ({module})")
                continue
            parallel = acquisition.get("parallel")
            method = acquisition.get("index_access")
            if not isinstance(parallel, dict) and method is None and not isinstance(acquisition.get("strategy"), str):
                unreadable_acquisitions.append(f"{step} ({module})")
                continue
            parallel = parallel if isinstance(parallel, dict) else {}
            applied = parallel.get("workers")
            planned = parallel.get("planned_workers")
            observed = parallel.get("observed_max_processes")
            budget = parallel.get("budget")
            if not isinstance(budget, dict) or budget.get("interface") != "newpat-parallel-v1":
                budget = {}
            acquisition_rows.append({
                "step": step, "phase": module, "kind": "samtools",
                "workers": applied if _positive_integer(applied) else None,
                "observed": observed if type(observed) is int and observed >= 0 else None,
                "planned": planned if _positive_integer(planned) else None,
                "reason": parallel.get("reason"), "ceiling": budget.get("worker_ceiling"),
                "cpu": budget.get("cpu_limit"), "memory_mib": budget.get("memory_budget_mib"),
                "status": acquisition.get("status"), "strategy": acquisition.get("strategy"),
                "access": method if method in _ACQUISITION_METHODS else None})
        try:
            directory = _performance_file(run_dir, parallel_directory)
            if not directory.is_dir():
                continue
            paths = islice(directory.glob("worker-*.jsonl"), _MAX_PARALLEL_FILES + 1)
            for path in paths:
                file_count += 1
                if file_count > _MAX_PARALLEL_FILES or remaining <= 0:
                    incomplete = True
                    break
                path = _performance_file(run_dir, path.relative_to(run_dir).as_posix())
                with path.open("rb") as handle:
                    data = handle.read(remaining + 1)
                if len(data) > remaining:
                    incomplete = True
                    break
                remaining -= len(data)
                for line in data.splitlines():
                    try:
                        event = json.loads(line)
                    except (ValueError, RecursionError):
                        incomplete = True
                        continue
                    if (not isinstance(event, dict) or event.get("schema_version") != 1
                            or event.get("interface") != "newpat-parallel-v1"):
                        incomplete = True
                        continue
                    label, coordinator = event.get("label"), event.get("coordinator_pid")
                    if not isinstance(label, str) or not _positive_integer(coordinator):
                        incomplete = True
                        continue
                    # Acquisition has its own measured samtools records; an R
                    # budget announcement alone is not evidence of R tasks.
                    if label == "dnp-pileup":
                        continue
                    group = groups.setdefault((step, label, coordinator),
                                              {"workers": None, "tasks": {}})
                    if event.get("event") == "plan":
                        _record_phase_plan(group, event)
                    workers = event.get("workers")
                    if _positive_integer(workers):
                        group["workers"] = max(group["workers"] or 0, workers)
                    if event.get("event") not in {"task-start", "task-end"}:
                        continue
                    timestamp, pid, index = (event.get("observed_at_unix"),
                                             event.get("pid"), event.get("task_index"))
                    if (type(timestamp) not in (int, float) or not 0 <= timestamp < 2**53
                            or not _positive_integer(pid) or not _positive_integer(index)):
                        incomplete = True
                        continue
                    group["tasks"].setdefault((pid, index), []).append((event["event"], timestamp))
        except (OSError, ValueError, RecursionError):
            incomplete = True

    rows = []
    missing = False
    for (step, label, _), group in sorted(groups.items()):
        peak, partial = _phase_peak(group)
        # A one-worker SNP sample plan delegates directly to the ordinary
        # workflow. There is no outer task pool to observe in that case.
        if partial and peak is None and not (
                label == "snp-samples" and group["workers"] == 1 and not group["tasks"]):
            missing = True
        rows.append({"step": step, "phase": label, "workers": group["workers"],
                     "observed": peak, "lower_bound": (incomplete or partial) and peak is not None,
                     "ceiling": group.get("worker_ceiling"), "memory_mib": group.get("memory_budget_mib"),
                     "cpu": group.get("cpu_limit"), "reason": group.get("reason"), "kind": "tasks"})
    return rows, acquisition_rows, unreadable_acquisitions, incomplete or missing or any(row["lower_bound"] for row in rows)


def phase_resource_summary(run_dir: Path, metadata: dict) -> dict:
    """Return bounded measurements on request, without loading inputs or full traces into the UI."""
    rows, acquisitions, unreadable, incomplete = _parallel_records(run_dir)
    fields = ("step", "phase", "workers", "observed", "planned", "reason", "kind", "ceiling", "cpu", "memory_mib", "access")
    phases = [{key: row[key] for key in fields} for row in acquisitions]
    phases.extend(rows)
    if len(phases) > _MAX_PARALLEL_FILES:
        incomplete = True
        phases = phases[:_MAX_PARALLEL_FILES]

    def number(value):
        return value if type(value) in (float, int) and 0 <= value < 2**53 else None

    for row in phases:
        for field in ("step", "phase", "reason"):
            value = row.get(field)
            row[field] = value[:120] if isinstance(value, str) else None
        for field in ("workers", "planned", "observed", "ceiling", "cpu", "memory_mib"):
            row[field] = number(row.get(field))
    budget = metadata.get("resource_budget")
    keys = ("cpu_limit", "worker_ceiling", "memory_capacity_mib", "memory_budget_mib")
    return {"phases": phases, "incomplete": bool(unreadable) or incomplete,
            "budget": {key: number(budget.get(key)) for key in keys} if isinstance(budget, dict) else {}}


def _parallel_section(run_dir: Path, metadata: dict) -> str:
    options = metadata.get("execution_options")
    requested = isinstance(options, dict) and "execution_mode" in options
    records, acquisition_rows, unreadable_acquisitions, incomplete = _parallel_records(run_dir)
    rows = [[row["step"], row["phase"], row["workers"],
             f"Almeno {row['observed']} (eventi incompleti)" if row["lower_bound"] else row["observed"]]
            for row in records]
    caller_note = _caller_admission_note(run_dir)
    if not requested and not rows and not acquisition_rows and not unreadable_acquisitions and not caller_note:
        return ""
    body = ["<h2>Parallelismo effettivamente registrato</h2>"]
    if caller_note:
        body.append(f"<p>{caller_note}</p>")
    if rows:
        body.append(_table(["Passaggio", "Fase", "Processi pianificati", "Task simultanei osservati"], rows))
    if acquisition_rows:
        fields = ("step", "phase", "strategy", "workers", "observed", "status", "reason", "access", "planned")
        body.append(_table(["Passaggio", "Modulo", "Preparazione pileup", "Processi assegnati",
                            "Massimo di processi samtools osservati", "Stato", "Motivo", "Accesso ai BAM",
                            "Processi previsti prima della verifica"],
                           [[row[key] for key in fields] for row in acquisition_rows]))
    if not rows and not acquisition_rows:
        body.append("<p>Decisioni e attività dei processi non disponibili per questa esecuzione.</p>")
    if unreadable_acquisitions:
        body.append("<p>Diagnostica di acquisizione non consultabile per " +
                    html.escape(", ".join(unreadable_acquisitions)) + ".</p>")
    if incomplete:
        body.append("<p>Parte della diagnostica è assente, non leggibile o supera i limiti del resoconto; "
                    "le osservazioni mostrate possono essere incomplete.</p>")
    body.append("<p>Il picco di attività simultanee deriva dagli intervalli registrati. "
                "Questi intervalli non misurano il numero di core occupati. I batch SNP possono eseguire "
                "campioni indipendenti in parallelo. Ogni analisi che usa una tabella di calling "
                "attende che sia disponibile. I valori di fasi diverse non vanno sommati.</p>")
    return "\n".join(body)


def _performance_section(run_dir: Path, metadata: dict) -> str:
    options = metadata.get("execution_options")
    if not isinstance(options, dict) or options.get("performance_diagnostics") is not True:
        return ""
    body = ["<h2>Diagnostica delle prestazioni</h2>",
            "<p>Raccolta richiesta per questa analisi. Il monitoraggio aggiunge lavoro: "
            "confrontare separatamente esecuzioni con e senza diagnostica. "
            "Le misure non identificano automaticamente la causa di un rallentamento.</p>"]
    summaries = {}
    for label, relative in (("Container (osservatore esterno)", "performance/summary.json"),
                            ("Motore scientifico", "performance/engine/summary.json")):
        try:
            summaries[label] = _read_json(_performance_file(run_dir, relative))
        except (OSError, ValueError, RecursionError):
            body.append(f"<p>{html.escape(label)}: resoconto non disponibile; "
                        "i campioni parziali possono essere presenti nei file diagnostici.</p>")
    host = summaries.get("Container (osservatore esterno)", {})
    engine = summaries.get("Motore scientifico", {})
    maxima = host.get("sampled_maxima")
    maxima = maxima if isinstance(maxima, dict) else {}
    body.append(_table(["Osservazione", "Valore"], [
        ["Stato raccolta esterna / campioni", [host.get("status"), host.get("sample_count")]],
        ["Stato raccolta nel motore / campioni", [engine.get("status"), engine.get("samples")]],
        ["Massimo osservato Docker, cache inattiva sottratta (valore arrotondato)",
         _mib(maxima.get("memory_cache_adjusted_bytes"))],
        ["Massimo osservato cgroup, cache inclusa", _mib(engine.get("sampled_memory_max_bytes"))],
        ["Picco registrato dal kernel e letto dal monitor, se disponibile",
         _mib(engine.get("observed_kernel_memory_peak_bytes"))],
    ]))
    body.append("<p>I tre valori di memoria hanno definizioni diverse. I massimi dei campioni "
                "possono perdere picchi fra due letture; il picco del kernel copre il periodo "
                "fino alla sua ultima lettura. Nessuno di questi valori coincide necessariamente "
                "con la memoria del solo processo R o dell'intera macchina virtuale.</p>")
    try:
        path = _performance_file(run_dir, "performance/engine/phases.jsonl")
        with path.open("rb") as handle:
            data = handle.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024:
            raise ValueError("Phase evidence too large")
        phases = []
        for line in data.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue  # A killed writer can leave an incomplete final line.
            if not isinstance(event, dict) or event.get("event") != "end":
                continue
            duration = event.get("duration_seconds")
            if type(duration) not in (float, int) or not math.isfinite(duration) or duration < 0:
                continue
            phases.append([event.get("step") or event.get("workflow"), event.get("phase"),
                           round(duration, 3), {"returned": "Controllo restituito al motore",
                                                "raised": "Interruzione o eccezione"}.get(
                                                    event.get("outcome"), "Non registrata")])
        if phases:
            body.extend(["<h3>Fasi concluse e misurate</h3>",
                         _table(["Analisi / passaggio", "Fase", "Secondi", "Chiusura della fase"], phases),
                         "<p>Le fasi possono essere annidate: le durate non vanno sommate. "
                         "L'esecuzione R comprende le operazioni interne e la produzione dei grafici; "
                         "non separa esattamente lettura del pileup, calcolo e grafici di DNPcall. "
                         "La restituzione del controllo non implica un codice di uscita zero: "
                         "consultare lo stato dell'analisi e i log. "
                         "Una fase interrotta può avere solo l'evento di avvio.</p>"])
    except (OSError, ValueError, RecursionError):
        body.append("<p>Tempi delle fasi non disponibili nel resoconto.</p>")
    body.append("<ul>")
    for relative, label in (
        ("performance/summary.json", "Riepilogo osservatore esterno (JSON)"),
        ("performance/container-samples.jsonl", "Campioni del container (JSONL)"),
        ("performance/engine/summary.json", "Riepilogo motore (JSON)"),
        ("performance/engine/samples.jsonl", "Risorse e processi nel motore (JSONL)"),
        ("performance/engine/phases.jsonl", "Eventi delle fasi (JSONL)"),
    ):
        try:
            if _performance_file(run_dir, relative).is_file():
                body.append(f"<li><a href='{relative}'>{html.escape(label)}</a></li>")
        except (OSError, ValueError):
            continue
    body.append("</ul>")
    return "\n".join(body)


def _scientific_settings_section(run_dir: Path) -> str:
    """Expose actual run parameters and readable constants from fixed owned files."""
    paths = [("Analisi", "work/effective-scientific-settings.json")]
    try:
        steps = _performance_file(run_dir, "output/workflow/steps")
        if steps.is_dir():
            for entry in sorted(islice(steps.iterdir(), _MAX_PARALLEL_STEPS), key=lambda item: item.name):
                if entry.is_dir():
                    paths.append((entry.name, f"output/workflow/steps/{entry.name}/work/effective-scientific-settings.json"))
    except (OSError, ValueError):
        pass
    sections = []
    for label, relative in paths:
        try:
            path = _performance_file(run_dir, relative)
            if not path.is_file():
                continue
            document = _read_json(path)
            if document.get("schema_version") != 1 or not isinstance(document.get("parameters"), dict) or not isinstance(document.get("constants"), dict):
                continue
            rows = [[key, value] for key, value in document["parameters"].items()]
            constants = [[key, value] for key, value in document["constants"].items()]
            sections.append(f"<h3>{html.escape(label)} — {html.escape(str(document.get('workflow', '')))}</h3>" +
                            _table(["Parametro effettivo", "Valore"], rows) +
                            (_table(["Costante del modello", "Definizione"], constants) if constants else "") +
                            f"<p><a href='{quote(relative)}'>Parametri e costanti registrati (JSON)</a></p>")
        except (OSError, ValueError, RecursionError):
            continue
    return "<h2>Parametri scientifici e costanti</h2>" + "".join(sections) if sections else ""


def write_run_report(run_dir: Path) -> dict:
    """Write a local HTML report and TSV map after final run metadata is saved.

    Reads only run-owned records; input paths are displayed, never opened.
    Existing files are never replaced, including symlinks. A failed analysis
    still receives a report; no completion or scientific validity is inferred.
    """
    run_dir = Path(run_dir).resolve()
    metadata = read_run_metadata(run_dir)
    rows = sample_rows(metadata)
    summary = run_dir / "run-report.html"
    mapping = run_dir / "sample-map.tsv"
    for destination in (summary, mapping):
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f"Resoconto già presente: {destination.name}")

    tsv = io.StringIO(newline="")
    writer = csv.writer(tsv, delimiter="\t", lineterminator="\n")
    keys = ["sample_id", "original_name", "original_path", "container_path", "role"]
    writer.writerow(keys)
    writer.writerows([_spreadsheet_cell(row[key]) for key in keys] for row in rows)

    status = _status(read_run_status(run_dir, metadata))
    body = [f"<h1>NewPat — {html.escape(_text(metadata.get('run_name', run_dir.name)))}</h1>",
            _table(["Voce", "Valore"], [
                ["Analisi", metadata.get("workflow")], ["Stato", status],
                ["Inizio (UTC)", metadata.get("started_at")], ["Fine (UTC)", metadata.get("finished_at")],
            ]),
            "<p>Questo resoconto descrive l'esecuzione registrata. Il completamento tecnico non costituisce una validazione scientifica.</p>"]
    if metadata.get("error"):
        body.append("<h2>Interruzione</h2><pre>" + html.escape(_text(metadata["error"])) + "</pre>")
    body.append("<h2>Campioni</h2>")
    if rows:
        body.append(_table(["Identificativo interno", "Nome originale", "File originale", "Ruolo"],
                           [[row["sample_id"], row["original_name"], row["original_path"], row["role"]]
                            for row in rows]))
        body.append("<p>Gli identificativi interni collegano le fasi; i file originali non sono rinominati. "
                    "<a href='sample-map.tsv'>Scarica la corrispondenza dei campioni (TSV)</a>. "
                    "Nel TSV i valori che potrebbero essere formule sono preceduti da un apostrofo; "
                    "i nomi esatti sono riportati qui e in run.json.</p>")
    else:
        body.append("<p>Questa esecuzione non registra una corrispondenza dei campioni. Consultare gli input in run.json.</p>")
    body.append(_family_section(metadata, rows))

    parameters = metadata.get("parameters")
    options = metadata.get("execution_options")
    modern_parallel = isinstance(options, dict) and "execution_mode" in options
    if isinstance(parameters, dict):
        values = [[_PARAMETERS.get(key, key), value] for key, value in parameters.items()
                  if key not in {"sample_mapping", "bams", "inputs", "expected_steps", "plan", "gui_snapshot"}
                  and not (key == "parallel" and modern_parallel)]
        if values:
            body.extend(["<h2>Impostazioni registrate</h2>", _table(["Impostazione", "Valore"], values)])

    state_path = run_dir / "output" / "workflow" / "workflow-state.json"
    if state_path.is_file() and not any(path.is_symlink() for path in
                                       (run_dir / "output", state_path.parent, state_path)):
        state = _read_json(state_path)
        steps = state.get("steps")
        if isinstance(steps, list):
            body.extend(["<h2>Fasi dell'analisi</h2>", _table(["Fase", "Analisi", "Stato", "Errore"],
                [[item.get("id"), item.get("workflow"), _status(item.get("status")),
                  item.get("error") or ""] for item in steps if isinstance(item, dict)])])

    snapshot = metadata.get("resource_snapshot")
    if isinstance(snapshot, dict):
        from newpat.resource_ui import resource_lines
        body.append("<h2>Risorse rilevate prima dell'analisi</h2><ul>" + "".join(
            f"<li>{html.escape(line)}</li>" for line in resource_lines(snapshot)) + "</ul>")
    if isinstance(options, dict):
        body.extend(["<h2>Limiti richiesti per l'analisi</h2>", _table(["Impostazione", "Valore"], [
            ["Quota CPU", options.get("cpus") or "Nessun limite aggiuntivo"],
            ["RAM (MiB)", options.get("memory_mb") or "Nessun limite aggiuntivo"],
            ["Limite di processi/thread del container", options.get("pids_limit") or "Nessun limite aggiuntivo"],
            ["Checksum degli input", options.get("input_hashes")],
        ])])
        if modern_parallel:
            workflow = metadata.get("workflow")
            has_dnp = workflow == "dnp-call" or (
                isinstance(workflow, str) and "dnp-call" in WORKFLOW_STEPS.get(workflow, {}).values()
            ) or (workflow == "analysis" and isinstance(parameters, dict)
                  and parameters.get("caller") in ("dnp", "both"))
            limits = [
                ["Modalità di esecuzione", {"auto": "Automatica", "serial": "Seriale"}.get(
                    options.get("execution_mode"), options.get("execution_mode"))],
                ["Massimo di processi di calcolo", options.get("max_workers") or "Scelta automatica entro le risorse disponibili"],
            ]
            if has_dnp:
                for key, label in (("dnp_pileup_workers", "Massimo processi per il pileup DNP"),
                                   ("dnp_r_workers", "Massimo processi per il calcolo R dei DNP")):
                    if key in options:
                        limits.append([label, options[key] if options[key] is not None else "Scelta automatica"])
                limits.extend([
                    ["Dimensione obiettivo dei blocchi DNP (MiB)", options.get("dnp_block_mib")],
                    ["Massimo di loci per blocco DNP", options.get("dnp_block_loci")],
                ])
            body.extend(["<h3>Modalità di calcolo richiesta</h3>", _table(["Impostazione", "Valore"], limits)])
            if has_dnp:
                body.append("<p>I MiB del blocco descrivono l'input grezzo, non la RAM occupata dal processo.</p>")
            body.append("<p>La modalità seriale usa un processo di calcolo alla volta, anche se il massimo richiesto è maggiore.</p>")
    body.append(_scientific_settings_section(run_dir))
    body.append(_parallel_section(run_dir, metadata))
    commands = metadata.get("commands")
    if isinstance(commands, list):
        diagnostics = []
        for number, command in enumerate(commands, 1):
            evidence = command.get("container_diagnostics") if isinstance(command, dict) else None
            diagnosis = evidence.get("diagnosis") if isinstance(evidence, dict) else None
            if isinstance(diagnosis, dict) and diagnosis.get("message"):
                diagnostics.append([number, diagnosis.get("message")])
        if diagnostics:
            body.extend(["<h2>Diagnostica registrata</h2>", _table(["Comando", "Esito del controllo"], diagnostics)])

    body.append(_performance_section(run_dir, metadata))

    source = metadata.get("source")
    runtime = metadata.get("runtime")
    if isinstance(source, dict):
        body.extend(["<h2>Versioni e provenienza</h2>", _table(["Componente", "Versione registrata"], [
            ["NewPat", recorded_client_version(source)], ["Sorgente", source.get("git") or source.get("release")],
            ["Motore scientifico", runtime],
        ])])
    body.append("<h2>Consultazione</h2><ul>")
    for relative, label in (
        ("output/presentation/index.html", "Risultati con i nomi originali dei campioni"),
        ("output/workflow/presentation/index.html", "Risultati del workflow con i nomi originali"),
        ("execution.log", "Registro dell'esecuzione"), ("run.json", "Metadati completi"),
    ):
        path = run_dir / relative
        if path.is_file() and not any(part.is_symlink() for part in [path, *path.parents] if part != run_dir.parent):
            body.append(f"<li><a href='{quote(relative)}'>{html.escape(label)}</a></li>")
    body.append("</ul><p>I risultati nativi del motore restano nella cartella output. "
                "Le copie di presentazione mantengono i valori scientifici e rendono riconoscibili i nomi.</p>")
    page = ("<!doctype html><html lang='it'><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            "<title>Resoconto NewPat</title><style>body{font:16px/1.5 system-ui,sans-serif;max-width:1100px;"
            "margin:2em auto;padding:0 1em;color:#172c3c}h1,h2{color:#165c75}table{border-collapse:collapse;"
            "width:100%;margin:1em 0}td,th{border:1px solid #ccd7dd;padding:.6em;text-align:left;vertical-align:top}"
            "th{background:#eef5f8}pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:0;font:inherit}"
            "a{color:#125b83}</style><body>" + "\n".join(body) + "</body></html>\n")
    _write_exclusive(mapping, tsv.getvalue())
    try:
        _write_exclusive(summary, page)
    except BaseException:
        # This call created the map exclusively. Leave both exports retryable.
        mapping.unlink(missing_ok=True)
        raise
    return {"schema_version": 1, "summary": summary.name, "sample_map": mapping.name,
            "files": [summary.name, mapping.name]}
