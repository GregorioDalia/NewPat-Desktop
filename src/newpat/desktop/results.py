"""Read experiment records and scientific results for the desktop interface.

Scientific cells remain strings exactly as written by the engine.  Display metadata
adds units and labels; it never fills missing cells, recalculates genotypes, or
turns a successful process into a clinical conclusion. File capabilities are
restricted to regular, non-linked files within the selected experiment.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from newpat.desktop.calling_review import draft_digest
from newpat.desktop.marker_panels import historical_calling_build
from newpat.desktop.result_fields import (
    MISSING, MODULE_LABELS, column_description, marker_types, read_count, translation,
)
from newpat.desktop.result_files import (
    CPI_CURVE_NAME, PRIVATE_OUTPUT_DIRECTORIES, family_label, family_lookup, index_artifacts, is_link, is_prenatal_curve, read_result_json,
    public_label, sample_aliases, scoped_path,
)
from newpat.desktop.result_summaries import build_overview
from newpat.desktop.result_tables import PageIndexCache, _TableChanged, open_table, read_table_page, stat_signature, table_version
from newpat.errors import DesktopMessageError, ValidationError
from newpat.experiments.tracking import (
    WORKFLOW_STEPS, read_run_metadata, read_run_status, read_workflow_state, recorded_client_version,
    verify_dnp_tables, workflow_steps,
)
from newpat.paths import ARCHIVE_INTERNAL_DIRECTORIES, IMPORTED_RUN_PREFIX
from newpat.preferences import settings_file_lock
from newpat.experiments.result_receipts import check_receipt, receipt_database
from newpat.run_report import original_basename, phase_resource_summary, read_dnp_access, sample_rows

_MAX_PAGE = 1000
_MAX_SUMMARY = 10000
_MAX_CURVE_ROWS = 20000
_MAX_CURVE_BYTES = 16 * 1024 * 1024


def _signature(path):
    return stat_signature(path.stat())


def _file_kind(path):
    return {".pdf": "pdf", ".csv": "table", ".tsv": "table", ".txt": "table",
            ".json": "json", ".log": "text", ".html": "html"}.get(path.suffix.lower(), "binary")


def _file_label_it(name):
    if name.startswith("full_output_") or name == "SNPcall_output.txt":
        return "Conteggi e genotipi"
    if name in {"output_AllGenotypes.txt", "SNPcall_AllGenotypes.txt", "merged_genotypes.tsv"}:
        return "Matrice dei genotipi"
    fixed = {"Fetal_sex_summary.txt": "Riepilogo del sesso fetale",
             "read_identity.tsv": "Identità delle letture per marcatore",
             "CPI_frequency_numeric_limits.tsv": "Frequenze sotto il limite numerico",
             "Autosomal_informative_sites.txt": "Siti autosomici informativi",
             "X_informative_sites.txt": "Siti X informativi", "Y_sites.txt": "Siti del cromosoma Y",
             "contamination_summary.txt": "Riepilogo della contaminazione", "Summary_FetalFraction_CPI.csv": "Frazione fetale e CPI",
             "Summary_Postnatal_CPI.txt": "Riepilogo CPI postnatale", "scientific-settings.json": "Impostazioni scientifiche",
             "resources.tsv": "Tempo e memoria", "Unassigned_genotypes.pdf": "Genotipi non assegnati",
             "All_CPIplots.pdf": "Tutti i grafici di paternità", "run.json": "Provenienza dell’esperimento",
             "execution.log": "Registro dell’esecuzione", "gui.json": "Configurazione dell’interfaccia",
             "sample-map.tsv": "Corrispondenza dei campioni", "run-report.html": "Rapporto dell’esperimento",
             "scientific-validation.json": "Controlli dei risultati scientifici"}
    if name in fixed:
        return fixed[name]
    for fragment, label in (("N_genotypes", "Distribuzione dei genotipi"), ("Alt_read_count", "Distribuzione delle letture ALT"),
                            ("Ref_read_count", "Distribuzione delle letture REF"), ("Other_read_count", "Distribuzione delle altre letture"),
                            ("UpSet", "Loci con genotipo assegnato in comune fra campioni")):
        if fragment in name:
            return label
    if name.startswith("contamination_"):
        return "Contaminazione per sito"
    if name == "CPI_excluded_non_autosomal.tsv":
        return "Siti non autosomici esclusi dal CPI"
    if name == "CPI_excluded_X.tsv":
        return "Siti del cromosoma X esclusi dal CPI"
    if name.endswith("_numeric_exclusions.tsv"):
        return "Contributi al CPI esclusi per limite numerico"
    if name.endswith("_DNP_frequency_usage.tsv"):
        return "Loci DNP usati con frequenze REF + ALT ≠ 1"
    if name.endswith("_HET_child_sites.txt"):
        return "Siti con feto presunto eterozigote"
    if name.endswith("_HOM_child_sites.txt"):
        return "Siti con feto presunto omozigote"
    if name.endswith("_CPI_iterations.csv"):
        return "Contributi al CPI per soglia"
    if name.endswith(("_sites.tsv", "_sites.txt")):
        return "Siti inclusi ed esclusi"
    if CPI_CURVE_NAME.search(name):
        return "Valori della curva"
    if name.endswith("_CPIplot.pdf"):
        return "Grafico di paternità"
    return name


def _file_label(name, language="it"):
    label = _file_label_it(name)
    english = {
        "Riepilogo del sesso fetale": "Fetal sex summary", "Siti autosomici informativi": "Informative autosomal sites",
        "Siti X informativi": "Informative X sites", "Siti del cromosoma Y": "Chromosome Y sites",
        "Conteggi e genotipi": "Counts and genotypes", "Matrice dei genotipi": "Genotype matrix",
        "Riepilogo della contaminazione": "Contamination summary", "Frazione fetale e CPI": "Fetal fraction and CPI",
        "Riepilogo CPI postnatale": "Postnatal CPI summary", "Impostazioni scientifiche": "Scientific settings",
        "Tempo e memoria": "Time and memory", "Genotipi non assegnati": "Unassigned genotypes",
        "Siti non autosomici esclusi dal CPI": "Non-autosomal sites excluded from CPI",
        "Siti del cromosoma X esclusi dal CPI": "Chromosome X sites excluded from CPI",
        "Siti con feto presunto eterozigote": "Presumed heterozygous fetal sites",
        "Siti con feto presunto omozigote": "Presumed homozygous fetal sites",
        "Contributi al CPI per soglia": "CPI contributions by threshold",
        "Tutti i grafici di paternità": "All paternity plots", "Provenienza dell’esperimento": "Experiment provenance",
        "Registro dell’esecuzione": "Execution log", "Configurazione dell’interfaccia": "Interface configuration",
        "Corrispondenza dei campioni": "Sample mapping", "Rapporto dell’esperimento": "Experiment report",
        "Controlli dei risultati scientifici": "Scientific result checks",
        "Identità delle letture per marcatore": "Read identity by marker",
        "Distribuzione dei genotipi": "Genotype distribution", "Distribuzione delle letture ALT": "ALT read distribution",
        "Distribuzione delle letture REF": "REF read distribution", "Distribuzione delle altre letture": "Other-read distribution",
        "Loci con genotipo assegnato in comune fra campioni": "Shared loci with assigned genotypes", "Contaminazione per sito": "Per-site contamination",
        "Siti inclusi ed esclusi": "Included and excluded sites", "Valori della curva": "Curve values",
        "Frequenze sotto il limite numerico": "Frequencies below the numeric range",
        "Contributi al CPI esclusi per limite numerico": "CPI contributions excluded due to a numeric limit",
        "Loci DNP usati con frequenze REF + ALT ≠ 1": "DNP loci used with REF + ALT frequencies ≠ 1",
        "Grafico di paternità": "Paternity plot",
    }
    return english.get(label, label) if language == "en" else label


def _matches_local_date(started: str, query: str) -> bool:
    """Match the local short date/time rendered by the desktop (it-IT or en-GB)."""
    try:
        stamp = datetime.fromisoformat(started)
        if len(started) == 10:  # JavaScript treats a date without a time as UTC midnight.
            stamp = stamp.replace(tzinfo=timezone.utc)
        local = stamp.astimezone()
    except (ValueError, OverflowError, OSError):
        return False
    clock = f"{local.hour:02}:{local.minute:02}"
    if query == clock:
        return True
    day = f"{local.day:02}/{local.month:02}/"
    for year in (f"{local.year:04}", f"{local.year % 100:02}"):
        if query in (day + year, day + year + " " + clock):
            return True
    return False


@dataclass
class _ArchiveEntry:
    # Keep searchable metadata, never the workflow state, validation reports or BAM inputs.
    stamp: tuple
    started: str
    searchable: str
    is_workflow: bool
    recorded_active: bool
    filters: tuple | None = None
    workflow_stamp: tuple | None = None


def _import_metadata_missing(path: Path) -> bool:
    """Only offer to forget a missing record when its absence can be confirmed."""
    try:
        (path / "run.json").lstat()
    except FileNotFoundError:
        return True
    except OSError:
        # A temporarily inaccessible drive must not break the rest of the archive.
        return False
    return False


def _file_stamp(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino


def _run_name(gui, metadata, run_id):
    name = _snapshot_binding(metadata).get("name") or gui.get("name") or metadata.get("run_name") or run_id
    return name if isinstance(name, str) else run_id


def _archived_error(metadata):
    """Recover a missing message key only from the matching terminal command of older runs."""
    error = metadata.get("error")
    if not isinstance(error, dict) or "code" in error:
        return error
    status = metadata.get("status")
    if status == "interrupted" and error.get("type") == "KeyboardInterrupt":
        return {**error, "code": "interrupted"}
    commands = metadata.get("commands")
    if not isinstance(commands, list) or not commands or not isinstance(commands[-1], dict):
        return error
    last = commands[-1]
    diagnostics = last.get("container_diagnostics")
    diagnosis = diagnostics.get("diagnosis") if isinstance(diagnostics, dict) else None
    if (not isinstance(diagnosis, dict) or last.get("status") != status
            or type(last.get("returncode")) is not int or not last["returncode"]):
        return error
    kind = diagnosis.get("kind")
    if (status == "interrupted" and error.get("type") == "RuntimeInterruptedError" and kind == "lima_vm_stopped"
            or status == "failed" and error.get("type") == "RuntimeExecutionError"
            and kind in ("oom_confirmed", "cgroup_oom_kill", "sigkill_unconfirmed", "lima_execution_unverified", "failed")):
        return {**error, "code": kind}
    return error


def _snapshot_binding(metadata):
    parameters = metadata.get("parameters")
    binding = parameters.get("gui_snapshot") if isinstance(parameters, dict) else None
    return binding if isinstance(binding, dict) else {}


def _gui_metadata(run, metadata, *, warnings=None, language="it"):
    """Read the same object we check. An unrelated sidecar is never a fallback for a sealed run."""
    binding = _snapshot_binding(metadata)
    snapshot = {}
    try:
        path = scoped_path(run, "gui.json")
        if not path.is_file():
            return {}
        snapshot = read_result_json(path, max_bytes=4 * 1024 * 1024)
        if snapshot.get("schema_version") == 1:
            if binding:
                if draft_digest(snapshot) == binding.get("sha256"):
                    return snapshot
            elif metadata.get("result_receipt") != 1:
                return snapshot  # Historical, unsealed experiments.
    except (OSError, ValueError, RecursionError):
        pass
    if warnings is not None:
        # Keep the existing assembly conflict check even when the draft is
        # otherwise discarded. Never take a build from a foreign snapshot.
        draft = snapshot.get("draft")
        try:
            if isinstance(draft, dict):
                historical_calling_build(draft, language, metadata.get("parameters"))
        except ValidationError as exc:
            warnings.append({"code": "archive.assembly", "message": str(exc)})
        warnings.append({"code": "archive.configuration", "message": translation((
            "Configurazione dell’interfaccia non verificata e ignorata. Controlla i parametri registrati prima di ripetere l’analisi.",
            "The interface configuration could not be verified and was ignored. Check the recorded settings before rerunning the analysis.",
        ), language)})
    return {}


def _fetal_marker_label(regions):
    if regions is None:
        return "DNP+SNP"  # Historical runs used autosomal/X DNPs and Y SNPs.
    if (not isinstance(regions, dict) or set(regions) != {"autosomes", "x", "y"}
            or any(marker not in ("DNP", "SNP") for marker in regions.values())):
        raise ValueError("Tipi di marcatori regionali del sesso fetale non validi")
    return "+".join(sorted(set(regions.values())))


def _observed_steps(run, metadata):
    workflow = metadata.get("workflow")
    declared = workflow_steps(metadata, include_markers=True)
    state = read_workflow_state(run, workflow, metadata)
    observed = {step["id"]: step for step in state["steps"]}
    steps = []
    for step in declared:
        marker = step.get("marker")
        if step["workflow"] in {"dnp-call", "snp-call"}:
            marker = "DNP" if step["workflow"] == "dnp-call" else "SNP"
        if step["workflow"] == "fetal-sex":
            marker = _fetal_marker_label(step.get("region_markers"))
        elif marker not in {"DNP", "SNP"}:
            marker = "DNP"  # Legacy preset workflows only consume DNP tables.
        steps.append({"id": step["id"], "module": step["workflow"], "marker": marker,
                      "status": observed[step["id"]].get("status"), "sample_id": step.get("sample"),
                      "output_prefix": f"output/workflow/steps/{step['id']}/output/"})
    return steps, state


def _standalone_marker(metadata):
    parameters = metadata.get("parameters")
    if metadata.get("workflow") == "fetal-sex":
        fetal = parameters.get("fetal_sex") if isinstance(parameters, dict) else None
        return _fetal_marker_label(fetal.get("region_markers") if isinstance(fetal, dict) else None)
    default = "SNP" if metadata.get("workflow") == "snp-call" else "DNP"
    return parameters.get("marker_type", default) if isinstance(parameters, dict) else default


def _dnp_worker_reductions(run, step_id, requested, acquisition):
    """Compare explicit phase overrides with recorded assignments for this step."""
    if not isinstance(requested, dict):
        return []
    work = f"output/workflow/steps/{step_id}/work" if step_id else "work"
    reductions = []
    for phase, option in (("pileup", "dnp_pileup_workers"), ("r", "dnp_r_workers")):
        limit = requested.get(option)
        if type(limit) is not int or limit < 2:
            continue
        if phase == "pileup":
            if not acquisition or "workers" not in acquisition:
                continue
            assigned = acquisition["workers"]
            if assigned >= limit:
                continue
            planned = acquisition["planned_workers"]
            fallback = assigned < planned
            reason = acquisition.get("reason") if fallback else None
            try:
                budget = read_run_metadata(run, work + "/dnp-acquisition-budget.json", max_bytes=65536)
            except (OSError, ValueError):
                budget = {}
            if not fallback and budget.get("interface") == "newpat-parallel-v1" and budget.get("workers") == assigned:
                reason = "task-count" if budget.get("tasks") == assigned else budget.get("reason")
            entry = {"phase": phase, "requested": limit, "assigned": assigned, "planned": planned}
        else:
            try:
                blocks = read_run_metadata(run, work + "/dnp-blocks.json")
            except (OSError, ValueError):
                continue
            assigned, tasks = blocks.get("workers"), blocks.get("task_count")
            if (blocks.get("schema_version") != 1 or blocks.get("status") != "succeeded"
                    or blocks.get("scheduling_strategy") != "global-sample-blocks"
                    or type(assigned) is not int or not 1 <= assigned < limit
                    or type(tasks) is not int or assigned > tasks):
                continue
            reason = "task-count" if assigned == tasks else None
            entry = {"phase": phase, "requested": limit, "assigned": assigned}
        if not reason and requested.get("execution_mode") == "serial" and assigned == 1:
            reason = "requested-serial"
        if not reason and requested.get("max_workers") == assigned:
            reason = "global-cap"
        entry["reason"] = reason if isinstance(reason, str) and len(reason) <= 80 else None
        if step_id:
            entry["step_id"] = step_id
        reductions.append(entry)
    return reductions


class ResultsStore:
    """Scope every read to a configured local archive, never a frontend path."""

    def __init__(self, results_root: Path | str, *, language="it", registry_path: Path | str | None = None,
                 status_observer=None, data_dir: Path | None = None):
        self.root = Path(results_root).expanduser().resolve()
        self.language = "en" if language == "en" else "it"
        self.registry_path = Path(registry_path).expanduser().absolute() if registry_path else self.root / "gui-imports.json"
        self._stats_cache: dict[tuple, dict] = {}
        self._table_indexes = PageIndexCache()
        self._archive_cache: dict[str, _ArchiveEntry] = {}
        self._archive_lock = threading.Lock()
        self.status_observer = status_observer
        self.receipts = receipt_database(data_dir) if data_dir is not None else None
        self._lock = threading.RLock()

    def _run(self, run_id: str, imports=None) -> Path:
        if isinstance(run_id, str) and run_id.startswith(IMPORTED_RUN_PREFIX):
            records = self._imports() if imports is None else imports
            if run_id not in records:
                raise ValueError(translation((
                    "Esperimento importato non registrato.", "The imported experiment is not registered."
                ), self.language))
            path = Path(records[run_id])
            try:
                valid = path.is_absolute() and not is_link(path) and path.resolve() == path
            except RuntimeError:
                # Python 3.12 reports a symlink loop in an ancestor as RuntimeError.
                valid = False
            if not valid:
                raise ValueError(translation((
                    "Cartella importata non valida.", "Invalid imported folder."
                ), self.language))
        else:
            path = scoped_path(self.root, run_id)
        if not path.is_dir():
            raise ValueError(translation((
                "L’esperimento non è disponibile nell’archivio selezionato.", "This experiment is unavailable in the selected archive."
            ), self.language))
        scoped_path(path, "run.json", file=True)
        return path

    @staticmethod
    def _selection_token(run, metadata):
        # A local archive ID is relative to the configured root. Keep the
        # resolved directory and the immutable identity of this run together.
        # run.json itself is replaced repeatedly while an analysis runs.
        info = run.stat()
        identity = [str(run), info.st_dev, info.st_ino, metadata.get("run_id"),
                    metadata.get("workflow"), metadata.get("started_at"), metadata.get("run_name")]
        return hashlib.sha256(json.dumps(identity).encode("ascii")).hexdigest()

    def selection_token(self, run_id):
        return self._selection_token(*self._metadata(run_id))

    def verify_selection(self, run_id, token):
        try:
            if isinstance(token, str) and token == self.selection_token(run_id):
                return
        except (OSError, ValueError):
            pass
        raise self.archive_changed()

    def archive_changed(self):
        return DesktopMessageError("archive_changed", translation((
            "L’archivio o l’esperimento è cambiato. Seleziona di nuovo l’esperimento dall’archivio.",
            "The archive or experiment has changed. Select the experiment again from the archive.",
        ), self.language))

    # Existing indented archives may exceed the writer limit but fit compactly.
    _REGISTRY_BYTES = 4 * 1024 * 1024

    def _registry(self) -> dict:
        if not self.registry_path.is_file():
            return {"schema_version": 1, "imports": {}, "hidden": []}
        if is_link(self.registry_path):
            raise ValueError(translation((
                "Il registro degli esperimenti non può essere un collegamento.", "The experiment registry cannot be a link."
            ), self.language))
        value = read_result_json(self.registry_path, max_bytes=2 * self._REGISTRY_BYTES)
        entries = value.get("imports")
        if value.get("schema_version") != 1 or not isinstance(entries, dict) or any(
            not isinstance(k, str) or not re.fullmatch(r"imported-[a-f0-9]{32}", k) or not isinstance(v, str)
            for k, v in entries.items()
        ):
            raise ValueError(translation((
                "Registro degli esperimenti importati non valido.", "Invalid registry for imported experiments."
            ), self.language))
        hidden = value.get("hidden", [])
        identities = value.get("hidden_ids", {})
        if (not isinstance(hidden, list) or any(not isinstance(p, str) or not Path(p).is_absolute() for p in hidden)
                or not isinstance(identities, dict) or not identities.keys() <= set(hidden)
                or any(not isinstance(ids, list) or not ids or any(not isinstance(i, str) or not i for i in ids)
                       for ids in identities.values())):
            raise ValueError(translation((
                "Registro degli esperimenti nascosti non valido.", "Invalid registry for hidden experiments."
            ), self.language))
        registry = {"schema_version": 1, "imports": entries, "hidden": hidden}
        if identities:
            registry["hidden_ids"] = identities
        return registry

    def _imports(self) -> dict[str, str]:
        return self._registry()["imports"]

    def registered_roots(self) -> frozenset[Path]:
        """Registered paths are already absolute. Never probe every external drive."""
        return frozenset(Path(path) for path in self._imports().values())

    def _write_registry(self, value):
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        if is_link(self.registry_path):
            raise ValueError(translation((
                "Il registro degli esperimenti non può essere un collegamento.", "The experiment registry cannot be a link."
            ), self.language))
        fd, temporary = tempfile.mkstemp(prefix=".gui-imports-", suffix=".json", dir=self.registry_path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
                stream.write("\n")
            if Path(temporary).stat().st_size > self._REGISTRY_BYTES:
                raise ValueError(translation((
                    "Il registro degli esperimenti supera la dimensione consentita. La versione precedente è stata conservata.",
                    "The experiment registry exceeds the size limit. The previous version has been kept."
                ), self.language))
            os.replace(temporary, self.registry_path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def remove_run(self, run_id, *, run_token=None):
        """Hide only the archive entry. The service checks activity first."""
        path, metadata = self._metadata(run_id)
        if run_token is not None and run_token != self._selection_token(path, metadata):
            raise self.archive_changed()
        self.hide_path(path, metadata)
        return {"removed": True, "run_id": run_id, "outputs_preserved": True}

    def _visibility_id(self, path, metadata):
        identity = metadata.get("run_id")
        if isinstance(identity, str) and identity:
            return identity
        return "legacy-" + self._selection_token(path, metadata)

    def hide_path(self, path: Path, metadata=None):
        """Bind dismissal to the checked record, even if its path is reused later."""
        if metadata is None and (path / "run.json").is_file():
            metadata = self.session_metadata(path)
        with settings_file_lock(self.registry_path):
            value = self._registry()
            value["hidden"] = sorted(set(value["hidden"]) | {str(path)})
            if metadata is not None:
                ids = value.setdefault("hidden_ids", {}).setdefault(str(path), [])
                identity = self._visibility_id(path, metadata)
                if identity not in ids:
                    ids.append(identity)
            self._write_registry(value)

    def forget_missing_import(self, run_id):
        """Allow dismissal of a registered location after its data was moved."""
        if not isinstance(run_id, str) or not run_id.startswith(IMPORTED_RUN_PREFIX):
            return False
        with settings_file_lock(self.registry_path):
            registry = self._registry()
            registered = registry["imports"].get(run_id)
            if registered is None or not _import_metadata_missing(Path(registered)):
                return False
            del registry["imports"][run_id]
            self._write_registry(registry)
            return True

    def _local_identifier(self, path: Path) -> str:
        relative = path.relative_to(self.root).as_posix()
        # The leading ./ keeps even a folder named after an actual registry
        # token unambiguously local when it is resolved by _run.
        return "./" + relative if relative.startswith(IMPORTED_RUN_PREFIX) else relative

    def identifier_for_path(self, path: Path) -> str:
        if path.is_relative_to(self.root):
            # Explicitly selected runs behind a traversal boundary need a
            # registry entry too: the regular archive walk cannot find them.
            parent = self.root
            for name in path.relative_to(self.root).parts:
                if name in ARCHIVE_INTERNAL_DIRECTORIES or (parent / "run.json").is_file():
                    break
                parent /= name
            else:
                return self._local_identifier(path)
        return IMPORTED_RUN_PREFIX + hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:32]

    def session_metadata(self, path: Path) -> dict:
        if not path.is_absolute() or is_link(path) or path.resolve() != path:
            raise ValueError(translation((
                "Cartella dell’esperimento non valida.", "Invalid experiment folder."
            ), self.language))
        scoped_path(path, "run.json", file=True)
        return read_run_metadata(path)

    def session_run_id(self, path: Path) -> str:
        return self.session_selection(path)["run_id"]

    def session_selection(self, path: Path, *, expected_uuid=None) -> dict:
        """Use one snapshot for the job identity, registration and archive token."""
        metadata = self.session_metadata(path)
        if expected_uuid is not None and metadata.get("run_id") != expected_uuid:
            raise self.archive_changed()
        token = self._selection_token(path, metadata)
        identifier = self.identifier_for_path(path)
        if identifier.startswith(IMPORTED_RUN_PREFIX):
            with settings_file_lock(self.registry_path):
                registry = self._registry()
                if registry["imports"].get(identifier) != str(path):
                    registry["imports"][identifier] = str(path)
                    self._write_registry(registry)
        return {"run_id": identifier, "run_token": token}

    def register_run(self, path: Path | str) -> dict:
        """Register a user-selected run/archive in place; copy no input/output data.

        The host must call this only for an explicitly selected native directory.
        Registration grants read access solely to run-owned files discovered here.
        """
        selected = Path(path).expanduser()
        if is_link(selected) or not selected.is_dir():
            raise ValueError(translation((
                "Seleziona una cartella di esperimenti esistente, non un collegamento.", "Select an existing experiment folder instead of a link."
            ), self.language))
        selected = selected.resolve()
        imported = {}
        identities = {}
        first_run_token = None
        for directory, directories, files in os.walk(selected, followlinks=False):
            current = Path(directory)
            directories[:] = [name for name in sorted(directories) if not is_link(current / name)
                              and name not in ARCHIVE_INTERNAL_DIRECTORIES]
            if "run.json" not in files:
                continue
            directories[:] = []
            scoped_path(current, "run.json", file=True)
            metadata = read_run_metadata(current)
            if first_run_token is None:
                first_run_token = self._selection_token(current, metadata)
            imported[self.identifier_for_path(current)] = str(current)
            identities[str(current)] = self._visibility_id(current, metadata)
        if not imported:
            raise ValueError(translation((
                "La cartella non contiene esperimenti NewPat con run.json.", "The folder contains no NewPat experiments with a run.json file."
            ), self.language))
        # Other application windows may import or dismiss cards sharing this
        # registry. Hold the sidecar lock only for the read/merge/write.
        with settings_file_lock(self.registry_path):
            registry = self._registry()
            registry["imports"].update({key: value for key, value in imported.items()
                                        if key.startswith(IMPORTED_RUN_PREFIX)})
            hidden = set(registry["hidden"])
            hidden_ids = registry.get("hidden_ids", {})
            for path, identity in identities.items():
                ids = hidden_ids.get(path, [])
                if identity in ids:
                    ids.remove(identity)
                if not ids:
                    hidden_ids.pop(path, None)
                    hidden.discard(path)
            registry["hidden"] = sorted(hidden)
            self._write_registry(registry)
        return {"imported": list(imported), "count": len(imported), "first_run_token": first_run_token}

    @staticmethod
    def _page(offset, limit):
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("Posizione della pagina non valida.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_PAGE:
            raise ValueError("La pagina deve contenere da 1 a 1000 righe.")
        return offset, limit

    def _metadata(self, run_id):
        run = self._run(run_id)
        return run, read_run_metadata(run)

    def _archive_locations(self, registry):
        hidden = set(registry["hidden"])

        def dismissed(identifier, path):
            if str(path) not in hidden:
                return False
            try:
                run = self._run(identifier, registry["imports"])
                metadata = read_run_metadata(run)
                ids = registry.get("hidden_ids", {}).get(str(path))
                if ids is None:
                    # A previous path-only dismissal cannot identify a UUID.
                    return not metadata.get("run_id")
                return self._visibility_id(run, metadata) in ids
            except (OSError, ValueError):
                # Do not bring back missing or inaccessible dismissed imports.
                return True

        imports = {Path(path): identifier for identifier, path in registry["imports"].items()}
        for directory, directories, files in os.walk(self.root, followlinks=False):
            path = Path(directory)
            if "run.json" in files:
                directories[:] = []
                imports.pop(path, None)  # An imported directory may now belong to this archive.
                identifier = self._local_identifier(path)
                if not is_link(path / "run.json") and not dismissed(identifier, path):
                    yield identifier, path, False
            else:
                directories[:] = [name for name in directories
                                  if name not in ARCHIVE_INTERNAL_DIRECTORIES and not is_link(path / name)]
        for path, identifier in imports.items():
            if not dismissed(identifier, path):
                yield identifier, path, True

    def _archive_entry(self, run_id, run):
        stamp = (run, _file_stamp(run / "run.json"), _file_stamp(run / "gui.json"))
        cached = self._archive_cache.get(run_id)
        if cached and cached.stamp == stamp:
            return cached
        metadata = read_run_metadata(run)
        samples = sample_rows(metadata)
        name = _run_name(_gui_metadata(run, metadata), metadata, run_id)
        started = metadata.get("started_at")
        started = started if isinstance(started, str) else ""
        searchable = " ".join([name, run_id, *(s["original_name"] for s in samples),
                               *(s["sample_id"] for s in samples)]).casefold()
        workflow = metadata.get("workflow") in WORKFLOW_STEPS
        active = metadata.get("status") in ("running", "preparing")
        entry = _ArchiveEntry(stamp, started, searchable, workflow, active)
        if not workflow and not active:
            entry.filters = (read_run_status(run, metadata), marker_types(_standalone_marker(metadata)), None)
        return entry

    def _archive_filters(self, run, entry):
        # Only filtered views inspect off-page workflow state. A running record
        # must consult the observer again even if no files have changed.
        state_stamp = None
        if entry.is_workflow:
            try:
                state_stamp = _file_stamp(scoped_path(run, "output/workflow/workflow-state.json"))
            except (OSError, ValueError):
                state_stamp = None
        if entry.filters is not None and entry.workflow_stamp == state_stamp and not entry.recorded_active:
            return entry.filters
        metadata = read_run_metadata(run)
        if entry.is_workflow:
            try:
                steps, _ = _observed_steps(run, metadata)
                markers = tuple({m for s in steps for m in marker_types(s["marker"])})
            except (OSError, ValueError, KeyError, TypeError):
                markers = ()
        else:
            markers = marker_types(_standalone_marker(metadata))
        observed = self.status_observer(run, metadata) if self.status_observer else None
        status = observed["status"] if observed else read_run_status(run, metadata)
        filters = (status, markers, observed if entry.recorded_active else None)
        if not entry.recorded_active:
            entry.filters, entry.workflow_stamp = filters, state_stamp
        return filters

    def _unreadable_card(self, identifier, path, imported, exc):
        name = (translation(("Esperimento importato non disponibile", "Imported experiment unavailable"),
                             self.language) if imported else path.name)
        row = {"id": identifier, "name": name, "status": "unreadable", "workflow": None,
               "started_at": None, "finished_at": None, "version": None, "samples": [],
               "modules": [], "markers": [], "warning": str(exc)}
        if imported:
            row["can_remove"] = _import_metadata_missing(path)
        return row

    def list_runs(self, query="", status=None, offset=0, limit=100, marker=None, run_id=None) -> dict:
        self._page(offset, limit)
        if not isinstance(query, str) or len(query) > 1000:
            raise ValueError(translation((
                "Ricerca dell’archivio non valida.", "Invalid archive search."
            ), self.language))
        if marker not in (None, "DNP", "SNP"):
            raise ValueError(translation((
                "Marcatore non valido.", "Invalid marker."
            ), self.language))
        if run_id is not None and (not isinstance(run_id, str) or not run_id):
            raise ValueError(translation((
                "Identificativo del risultato non valido.", "Invalid result ID."
            ), self.language))
        query = query.casefold()
        # A bare clock refers to the displayed time. Keep raw ISO searches available
        # without parsing every timestamp on Home or when looking up a sample.
        local_query = " ".join(query.replace(",", " ").split())
        local_clock = bool(re.fullmatch(r"[0-9]{2}:[0-9]{2}", local_query))
        local_date = local_clock or "/" in local_query
        registry = self._registry()
        found, updated = [], {}
        archive_total, checking = 0, False
        with self._archive_lock:
            for identifier, path, imported in self._archive_locations(registry):
                archive_total += 1
                if run_id is not None and identifier != run_id:
                    if identifier in self._archive_cache:
                        updated[identifier] = self._archive_cache[identifier]
                    continue
                error_row, observation = None, None
                try:
                    run = self._run(identifier, registry["imports"])
                    entry = self._archive_entry(identifier, run)
                    updated[identifier] = entry
                    if (query not in entry.searchable
                            and (local_clock or query not in entry.started.casefold())
                            and not (local_date and _matches_local_date(entry.started, local_query))):
                        continue
                    if marker or status:
                        actual, markers, observation = self._archive_filters(run, entry)
                        if marker and marker not in markers:
                            continue
                        checking |= bool(status and observation and observation.get("status_reason") == "checking")
                        if status and status != actual:
                            continue
                    started = entry.started
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    error_row = self._unreadable_card(identifier, path, imported, exc)
                    if (marker or status and status != "unreadable"
                            or query not in f"{error_row['name']} {identifier}".casefold()):
                        continue
                    started = ""
                found.append((started, identifier, path, imported, error_row, observation))
            self._archive_cache = updated

        found.sort(key=lambda row: (row[0], row[1]), reverse=True)
        runs = []
        for _, identifier, path, imported, row, observation in found[offset:offset + limit]:
            if row is None:
                try:
                    context = self._context(identifier, imports=registry["imports"], observation=observation)
                    row = self._run_record(identifier, context)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    row = self._unreadable_card(identifier, path, imported, exc)
            runs.append(row)
        return {"runs": runs, "total": len(found), "archive_total": archive_total,
                "checking_status": checking, "offset": offset, "limit": limit,
                "has_more": offset + limit < len(found)}

    def _context(self, run_id, *, imports=None, observation=None) -> dict:
        run = self._run(run_id, imports)
        return self._read_context(run, read_run_metadata(run), observation)

    def _read_context(self, run, metadata, observation=None):
        parameters = metadata.get("parameters")
        parameters = parameters if isinstance(parameters, dict) else {}
        samples = [{"id": s["sample_id"], "label": public_label(s["original_name"]), "filename": original_basename(s["original_path"]),
                    "path": s["original_path"], "role": s["role"]} for s in sample_rows(metadata)]
        mapping = parameters.get("sample_mapping")
        biological_ids = {item["sample_id"]: item["biological_id"] for item in mapping
                          if isinstance(item, dict) and isinstance(item.get("sample_id"), str)
                          and isinstance(item.get("biological_id"), str) and item["biological_id"]} if isinstance(mapping, list) else {}
        repeated = Counter(s["label"] for s in samples)
        for sample in samples:
            sample["biological_id"] = biological_ids.get(sample["id"], sample["id"])
            if repeated[sample["label"]] > 1:
                sample["label"] = public_label(sample["id"]) + " · " + sample["label"]
        warnings, steps, documents = [], [], []
        gui = _gui_metadata(run, metadata, warnings=warnings, language=self.language)
        workflow = metadata.get("workflow")
        if workflow in WORKFLOW_STEPS:
            try:
                steps, state = _observed_steps(run, metadata)
                documents.append((state, "output/workflow/", None))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                warnings.append({"code": "archive.workflow", "message": str(exc)})
        else:
            marker = _standalone_marker(metadata)
            steps = [{"id": "standalone", "module": workflow, "marker": marker,
                      "status": read_run_status(run, metadata), "sample_id": samples[0]["id"] if len(samples) == 1 else None,
                      "output_prefix": "output/"}]
            try:
                validation = scoped_path(run, "work/scientific-validation.json")
                if validation.is_file():
                    documents.append((read_result_json(validation), "", steps[0]))
            except (OSError, ValueError) as exc:
                warnings.append({"code": "archive.validation", "message": str(exc)})
        seen_warnings = set()
        def collect_warnings(value, origin="", depth=0):
            if depth > 25:
                return
            if isinstance(value, list):
                for item in value:
                    collect_warnings(item, origin, depth + 1)
            elif isinstance(value, dict):
                origin = value.get("id", origin) if isinstance(value.get("id", origin), str) else origin
                for key, child in value.items():
                    if key in {"quality_warnings", "input_warnings"} and isinstance(child, list):
                        for warning in child:
                            if not isinstance(warning, dict):
                                continue
                            signature = json.dumps(warning, sort_keys=True, ensure_ascii=False)
                            if signature not in seen_warnings and len(seen_warnings) < 1000:
                                seen_warnings.add(signature)
                                warnings.append({**warning, "step_id": origin or None})
                    else:
                        collect_warnings(child, origin, depth + 1)
        for document, _, _ in documents:
            collect_warnings(document)
        if observation is None and self.status_observer:
            observation = self.status_observer(run, metadata)
        if observation and observation["status"] == "interrupted" and observation.get("status_reason") == "abandoned":
            # Display the interrupted lifecycle without changing completed step
            # evidence or any original workflow/run document.
            for step in steps:
                if step["status"] in {"running", "pending", "preparing"}:
                    step["status"] = "interrupted"
        return {"run": run, "metadata": metadata, "parameters": parameters, "samples": samples, "gui": gui,
                "steps": steps, "documents": documents, "warnings": warnings, "observation": observation}

    @staticmethod
    def _igv_sources(context):
        def records(rows):
            return (row for row in rows if isinstance(row, dict)) if isinstance(rows, list) else ()

        draft = context["gui"].get("draft")
        if isinstance(draft, dict):
            reference, samples = draft.get("reference"), draft.get("samples")
        else:
            parameters = context["parameters"]
            plan = parameters.get("plan")
            if not isinstance(plan, dict):
                return None, []
            mounts = {row["container_path"]: row["host_path"]
                      for row in records(context["metadata"].get("input_mounts"))
                      if isinstance(row.get("container_path"), str) and isinstance(row.get("host_path"), str)}
            references = set()
            for step in records(plan.get("steps")):
                inputs = step.get("inputs")
                if step.get("workflow") in ("dnp-call", "snp-call") and isinstance(inputs, dict):
                    path = inputs.get("reference")
                    if isinstance(path, str) and path in mounts:
                        references.add(mounts[path])
            reference = next(iter(references)) if len(references) == 1 else None
            bams = {row["id"] for row in records(plan.get("samples"))
                    if row.get("kind") == "bam" and isinstance(row.get("id"), str)}
            samples = [{"id": row.get("biological_id") or row["sample_id"],
                        "path": row.get("original_path"), "kind": "bam"}
                       for row in records(parameters.get("sample_mapping"))
                       if isinstance(row.get("sample_id"), str) and row["sample_id"] in bams]
        tracks = [{"name": row.get("id") or Path(row["path"]).name, "path": row["path"]}
                  for row in records(samples) if row.get("kind") == "bam"
                  and isinstance(row.get("path"), str) and row["path"]]
        return reference if isinstance(reference, str) else None, tracks

    def igv_sources(self, run_id, *, pin_tracks=False):
        context = self._context(run_id)
        fasta, tracks = self._igv_sources(context)
        if pin_tracks and tracks:
            metadata = context["metadata"]
            _, failure = check_receipt(self.receipts, context["run"], metadata)
            if failure:
                raise ValidationError(translation((
                    "Impossibile verificare gli input dell’esperimento. Seleziona i file manualmente in IGV.",
                    "The experiment inputs cannot be verified. Select the files manually in IGV.",
                ), self.language))
            inputs = metadata.get("inputs")
            evidence = {r["path"]: r for r in inputs if isinstance(r, dict)
                        and isinstance(r.get("path"), str)} if isinstance(inputs, list) else {}
            samples = {(s["biological_id"], s["path"]) for s in context["samples"]}
            for track in tracks:
                path = track["path"]
                row = evidence.get(path) if (track["name"], path) in samples else None
                # Preserve nanosecond stamps and filesystem IDs through the JS
                # number boundary. An empty binding must never mean a manual file.
                track["archive_input"] = {
                    "path": path, "sha256": row.get("sha256"),
                    "identity": {k: str(row.get(k)) for k in ("size_bytes", "mtime_ns", "ctime_ns", "device", "inode")},
                } if row else {}
        reference = {"fasta": fasta, "index": ""}
        draft = context["gui"].get("draft")
        recorded = draft.get("reference_genome") if isinstance(draft, dict) else None
        if (isinstance(recorded, dict) and fasta and recorded.get("fasta") == fasta
                and recorded.get("build") in ("grch37", "grch38", "custom")
                and recorded.get("index") == fasta + ".fai"):
            reference["index"] = recorded["index"]
            if recorded["build"] != "custom":
                reference["build"] = recorded["build"]
            for key in ("fasta_sha256", "index_sha256", "gzi_sha256"):
                if key in recorded:
                    reference[key] = recorded[key]
        if fasta:
            # Older runs may have captured full digests in the input manifest.
            evidence = context.get("metadata", {}).get("inputs", [])
            files = {row["path"]: row["sha256"] for row in evidence if isinstance(row, dict)
                     and isinstance(row.get("path"), str) and row.get("sha256")} if isinstance(evidence, list) else {}
            required = {"fasta_sha256": fasta, "index_sha256": fasta + ".fai"}
            if fasta.lower().endswith((".gz", ".bgz", ".bgzf")):
                required["gzi_sha256"] = fasta + ".gzi"
            for key, path in required.items():
                if key not in reference and path in files:
                    reference[key] = files[path]
            if not required.keys() <= reference.keys():
                reference["historical_identity_incomplete"] = True
        return reference, tracks

    def _run_record(self, run_id, context=None):
        ctx = context or self._context(run_id)
        md, gui = ctx["metadata"], ctx["gui"]
        name = _run_name(gui, md, run_id)
        state = dict(ctx.get("observation") or {"status": read_run_status(ctx["run"], md)})
        notes = {
            "checking": ("Verifica dello stato dell’esperimento in corso.", "Checking the experiment’s current state."),
            "abandoned": ("L’esecuzione non risulta più attiva e non è stata finalizzata. I risultati possono essere parziali; puoi rieseguire l’esperimento.", "The run is no longer active and was not finalized. Results may be partial; you can run the experiment again."),
            "unavailable": ("Impossibile confermare se l’esecuzione precedente è ancora attiva. Il runtime potrebbe non essere disponibile oppure un’altra analisi è in corso.", "The previous run’s activity could not be confirmed. The runtime may be unavailable or another analysis may be active."),
            "external": ("Questo esperimento importato non ha uno stato finale registrato. La sua attività non è verificabile su questo computer.", "This imported experiment has no recorded final status. Its activity cannot be verified on this computer."),
            "external_active": ("Il runtime segnala un’esecuzione ancora attiva, avviata fuori da questa sessione.", "The runtime reports an active run started outside this session."),
        }
        state["status_note"] = translation(notes[state["status_reason"]], self.language) if state.get("status_reason") in notes else None
        if isinstance(md.get("log_error"), str) and md["log_error"]:
            state["log_error"] = md["log_error"]
        source = md.get("source")
        version = recorded_client_version(source)
        reference, tracks = self._igv_sources(ctx)
        has_igv_inputs = bool(reference and tracks)
        return {"id": run_id, "run_token": self._selection_token(ctx["run"], md),
                "name": name, "workflow": md.get("workflow"), **state,
                "has_igv_inputs": has_igv_inputs, "started_at": md.get("started_at"),
                "finished_at": md.get("finished_at"), "version": version,
                "sample_count": len({s["biological_id"] for s in ctx["samples"]}),
                "samples": ctx["samples"], "modules": sorted({s["module"] for s in ctx["steps"] if s["module"]}),
                "markers": sorted({m for s in ctx["steps"] if s["marker"] for m in marker_types(s["marker"])}),
                "warnings": ctx["warnings"]}

    @staticmethod
    def _check_dnp_bindings(context):
        sealed = context["metadata"].get("result_receipt") == 1
        for document, _, standalone in context["documents"]:
            if standalone:
                if standalone["module"] == "dnp-call" and standalone["status"] == "succeeded":
                    verify_dnp_tables(context["parameters"], document.get("artifacts"), None, sealed=sealed)
            else:
                for step in document["steps"]:
                    if step["workflow"] == "dnp-call" and step["status"] == "succeeded":
                        verify_dnp_tables(context["parameters"], step.get("artifacts"), step["id"], sealed=sealed)

    def _integrity_warnings(self, context, status, *, zip_digests=None):
        run = context["run"]
        sealed, failure = check_receipt(self.receipts, run, context["metadata"], verified=zip_digests)
        if not sealed and zip_digests is not None:
            return []  # Preserve historical exports without independent receipts.
        if not failure:
            try:
                self._check_dnp_bindings(context)
            except ValueError:
                return [{"code": "archive.integrity", "message": translation((
                    "Le tabelle DNP non corrispondono ai campioni registrati. Controlla l’esperimento originale.",
                    "DNP tables do not match the recorded samples. Check the original experiment."
                ), self.language)}]
        if not sealed:
            return []
        if failure == "inputs":
            message = translation((
                "Impossibile confermare gli input usati nel calcolo. Referto e riuso dei risultati bloccati. "
                "Controlla i file originali e ripeti l’analisi.",
                "The inputs used for this calculation could not be verified. Reports and result reuse are blocked. "
                "Check the original files and rerun the analysis.",
            ), self.language)
            return [{"code": "archive.integrity", "source": "inputs", "message": message}]
        if failure == "receipt" and status in {"preparing", "running"}:
            message = translation((
                "Analisi in corso. Il referto sarà disponibile dopo la verifica finale dei risultati.",
                "Analysis in progress. Reports become available after the final result verification.",
            ), self.language)
            return [{"code": "archive.integrity", "pending": True, "message": message}]

        def error(name, step_id=None):
            message = translation((
                f"Integrità non verificata ({name}). Referto bloccato. Riaprire l’originale verificato o rieseguire l’analisi.",
                f"Integrity verification failed ({name}). Report blocked. Reopen the verified original or rerun the analysis.",
            ), self.language)
            return {"code": "archive.integrity", "step_id": step_id, "message": message}

        if failure or not context["documents"]:
            warning = error(failure or "inventory")
            if failure == "run.json":
                # This also prevents rebuilding a draft from altered parameters.
                warning["source"] = failure
            return [warning]
        warnings = []
        observed = set()

        def verify(value, prefix, step_id):
            if isinstance(value, list):
                for item in value:
                    verify(item, prefix, step_id)
            elif isinstance(value, dict):
                if "workflow" in value and isinstance(value.get("id"), str):
                    step_id = value["id"]
                path = value.get("path")
                if isinstance(path, str) and "sha256" in value:
                    relative = prefix + path
                    if relative.startswith("output/") and not PurePosixPath(path).is_absolute():
                        digest = value["sha256"]
                        key = (relative, str(digest))
                        if key not in observed:
                            observed.add(key)
                            try:
                                source = scoped_path(run, relative, file=True)
                                with source.open("rb") as stream:
                                    matches = hashlib.file_digest(stream, "sha256").hexdigest() == digest
                            except (OSError, ValueError):
                                matches = False
                            if not matches:
                                warnings.append(error(relative, step_id))
                            elif zip_digests is not None:
                                zip_digests[relative] = digest
                for item in value.values():
                    if isinstance(item, (list, dict)):
                        verify(item, prefix, step_id)

        for document, prefix, standalone in context["documents"]:
            if standalone:
                verify(document.get("artifacts", {}), prefix, standalone["id"])
            else:
                for step in document.get("steps", []):
                    verify(step.get("artifacts", {}), prefix, step["id"])
                verify(document.get("snp_summary", []), prefix, None)
                verify(document.get("presentation", {}), prefix, None)
        if not observed:
            warnings.append(error("inventory"))
        return warnings

    def metadata(self, run_id) -> dict:
        """Validated original metadata for rebuilding a plan; never frontend paths."""
        return self._metadata(run_id)[1]

    def phase_resources(self, run_id) -> dict:
        return phase_resource_summary(*self._metadata(run_id))

    def _checked_run(self, run_id, context=None):
        if context is None:
            context = self._context(run_id)
        record = self._run_record(run_id, context)
        record["integrity_required"] = context["metadata"].get("result_receipt") == 1
        context["warnings"].extend(self._integrity_warnings(context, record["status"]))
        return record, context

    def get_run(self, run_id) -> dict:
        record, context = self._checked_run(run_id)
        return self._run_details(record, context)

    def open_view(self, run_id, *, run_token=None):
        """Build one interactive view from a single checked archive inventory."""
        record, context = self._checked_run(run_id)
        if run_token is not None and run_token != record["run_token"]:
            raise self.archive_changed()
        # A settings warning belongs to the detail record, as in get_run().
        record["warnings"] = list(record["warnings"])
        details = self._run_details(record, context)
        index = index_artifacts(context)
        files = self._file_descriptors(run_id, context, artifact_index=index)
        inventory = self._window_files(context["run"], files)
        overview = self._build_overview(run_id, context, files, index)
        self.verify_selection(run_id, record["run_token"])
        return {"run": details, "overview": overview, "files": inventory}

    @contextmanager
    def reuse_snapshot(self, run_id):
        """Use one checked inventory during this draft operation, never across requests."""
        path = self._run(run_id)
        before = _file_stamp(path / "run.json")
        metadata = read_run_metadata(path)
        inventory = ("output/workflow/workflow-state.json" if metadata.get("workflow") in WORKFLOW_STEPS
                     else "work/scientific-validation.json")

        def sidecars():
            try:
                state = _file_stamp(scoped_path(path, inventory))
            except (OSError, ValueError):
                # The context reader handles unavailable outputs. Recalculating
                # from original inputs can still be valid in that case.
                state = None
            return _file_stamp(path / "gui.json"), state

        original = sidecars()
        record, context = self._checked_run(run_id, self._read_context(path, metadata))
        for warning in record["warnings"]:
            if warning.get("code") == "archive.integrity" and warning.get("source") == "run.json":
                raise ValidationError(warning["message"])
        # Result display settings, DNP diagnostics and file descriptors are
        # unrelated to rebuilding a draft. Families are a fallback for old runs.
        record.update(steps=context["steps"], draft=context["gui"].get("draft"),
                      recorded_parameters=context["parameters"])
        yield record, context
        # Reject a concurrent restore. Stamps supplement the receipt and file
        # digests, and never authorize reuse on a later request.
        if (self._run(run_id) != path or self._selection_token(path, metadata) != record["run_token"]
                or _file_stamp(path / "run.json") != before
                or sidecars() != original):
            raise self.archive_changed()

    def report_snapshot(self, run_id):
        """Resolve the record and report rows from one freshly checked inventory."""
        record, context = self._checked_run(run_id)
        return self._run_details(record, context), self._overview(run_id, context)

    def _run_details(self, record, context):
        # Read applied selections from the engine inventory covered by the local receipt.
        if record["integrity_required"] and not any(w.get("code") == "archive.integrity" for w in record["warnings"]):
            reviews = {step["id"]: step["locus_reviews"] for document, _, _ in context["documents"]
                       for step in document.get("steps", []) if step.get("status") == "succeeded" and step.get("locus_reviews")}
            if reviews:
                record["locus_reviews"] = reviews
        _, families = index_artifacts(context)
        settings = []
        dnp_acquisitions = []
        dnp_worker_reductions = []
        execution = context["gui"].get("execution", context["metadata"].get("execution_options"))
        admission = context["metadata"].get("concurrent_execution")
        if isinstance(admission, dict) and admission:
            execution = context["metadata"].get("execution_options", execution)
        requested = admission.get("requested_options", execution) if isinstance(admission, dict) else execution
        for step in context["steps"]:
            if step["module"] == "dnp-call":
                step_id = None if step["output_prefix"] == "output/" else step["id"]
                decision = read_dnp_access(context["run"], step_id)
                if decision is not None:
                    dnp_acquisitions.append(decision)
                dnp_worker_reductions.extend(_dnp_worker_reductions(context["run"], step_id, requested, decision))
            try:
                path = scoped_path(context["run"], step["output_prefix"] + "scientific-settings.json")
                if path.is_file():
                    settings.append({"step_id": step["id"], "module": step["module"], "marker": step["marker"], "document": read_result_json(path)})
            except (OSError, ValueError) as exc:
                record["warnings"].append({"code": "archive.settings", "message": str(exc)})
        record.update(steps=context["steps"], families=families, settings=settings,
                      dnp_acquisitions=dnp_acquisitions, dnp_worker_reductions=dnp_worker_reductions,
                      draft=context["gui"].get("draft"), execution=execution,
                      configuration_source="gui" if context["gui"].get("draft") else "run",
                      recorded_parameters=context["parameters"], error=_archived_error(context["metadata"]))
        return record

    def _file_descriptors(self, run_id, context=None, *, artifact_index=None, exporting=False):
        context = context or self._context(run_id)
        run = context["run"]
        index, families = artifact_index if artifact_index is not None else index_artifacts(context)
        samples = {s["id"]: s for s in context["samples"]}
        by_family_id = family_lookup(families, "id")
        aliases = sample_aliases(index)
        paths = []

        def incomplete(error):
            raise ValidationError(translation((
                "Impossibile elencare tutti i risultati. Controlla i permessi di lettura e riprova. Lo ZIP non è stato salvato.",
                "Could not list all results. Check read permissions and try again. The ZIP was not saved.",
            ), self.language)) from error

        # Browsing can show the accessible files. Export must not silently
        # replace an existing ZIP with only that subset.
        output = scoped_path(run, "output")
        if output.is_dir():
            for directory, directories, files in os.walk(output, followlinks=False,
                                                          onerror=incomplete if exporting else None):
                current = Path(directory)
                # An interrupted desktop submission can leave only gui.json,
                # before its run record exists. Neither belongs to this run.
                if any(name.casefold() in {"run.json", "gui.json"} for name in files):
                    directories.clear()
                    continue
                directories[:] = sorted(name for name in directories if not is_link(current / name)
                                        and name.casefold() not in PRIVATE_OUTPUT_DIRECTORIES)
                for name in sorted(files):
                    path = current / name
                    if name.casefold().startswith("receipts.sqlite3") or is_link(path):
                        continue
                    if path.is_file():
                        paths.append(path)
                    elif exporting and not path.exists():
                        incomplete(FileNotFoundError(path))
        # Standalone runs keep artifact identities and quality warnings here;
        # retain that evidence when exported results are opened elsewhere.
        # Other work files remain private and are not included in the export.
        for name in ("run.json", "gui.json", "execution.log", "run-report.html", "sample-map.tsv",
                     "work/scientific-validation.json"):
            if name == "gui.json" and not context["gui"]:
                continue
            try:
                path = scoped_path(run, name)
                if path.is_file():
                    paths.append(path)
            except ValueError:
                continue
        # All files in a step share a directory. Resolve its owner by path depth
        # instead of scanning the entire plan for every sample output.
        step_dirs = {PurePosixPath(step["output_prefix"]): step for step in context["steps"]}
        descriptors = []
        for path in paths:
            local = PurePosixPath(path.relative_to(run))
            relative = local.as_posix()
            info = dict(index.get(relative, {}))
            step = next((step_dirs[parent] for parent in local.parents if parent in step_dirs), None)
            if step:
                for key in ("module", "marker", "sample_id"):
                    if key not in info and step.get(key) is not None:
                        info[key] = step[key]
                info.setdefault("step_id", step["id"])
            # If no validated artifact mapping exists, retain the native alias.
            # Never infer a biological role from a filename or sample ordering.
            if step and "plots" in path.parts and not info.get("sample_id"):
                sample_id = aliases.get((step["id"], path.parent.name))
                if sample_id:
                    info["sample_id"] = sample_id
            if relative.startswith("output/workflow/snp_summary/"):
                info.update(module="snp-call", marker="SNP", group_id=local.parts[3])
            sample = info.get("sample_id")
            family_id = info.get("family_id")
            family = by_family_id.get((info.get("step_id"), family_id)) if isinstance(family_id, str) else None
            display = samples.get(sample, {}).get("label", sample)
            try:
                size = path.stat().st_size
            except FileNotFoundError as exc:
                if exporting:
                    incomplete(exc)
                continue
            descriptors.append({"id": hashlib.sha256(relative.encode("utf-8")).hexdigest()[:32],
                                "relative_path": relative, "name": path.name, "kind": _file_kind(path),
                                "label": _file_label(path.name, self.language), "size_bytes": size,
                                "canonical": "presentation" not in local.parts,
                                "sample_label": display, "family_label": family_label(family, samples),
                                **info})
        descriptors.sort(key=lambda f: (not f["canonical"], f.get("module", ""), f.get("marker", ""), f["relative_path"]))
        return descriptors

    def files(self, run_id) -> list[dict]:
        context = self._context(run_id)
        return self._window_files(context["run"], self._file_descriptors(run_id, context))

    @staticmethod
    def _window_files(run, files):
        # Bind unsigned files to this window's inventory, keeping physical
        # timestamps and file IDs out of portable scientific summaries.
        inventory = []
        for file in files:
            if file["kind"] == "table" and not file.get("recorded_sha256"):
                path = scoped_path(run, file["relative_path"], file=True)
                file = {**file, "table_version": table_version(path.stat())}
            inventory.append(file)
        return inventory

    def caller_count_tables(self, run_id, successful_steps, sample_ids, *, context=None):
        """Resolve reusable native counts from one inventory and check recorded hashes."""
        if not successful_steps:
            return
        if context is None:
            context = self._context(run_id)
        # File browsing also includes unlisted files (for example a backup under
        # an SNP step). Only the producer's own table inventory assigns a sample.
        sealed = context["metadata"].get("result_receipt") == 1
        steps = {step["id"]: step for step in context["steps"] if step["id"] in successful_steps
                 and step["module"] in ("dnp-call", "snp-call")}
        invalid = translation((
            "Le tabelle di calling non sono identificate in modo univoco. Riapri l’esperimento originale verificato.",
            "The calling tables cannot be uniquely verified. Reopen the original verified experiment.",
        ), self.language)
        # Also validate bindings when called independently of a draft.
        try:
            self._check_dnp_bindings(context)
        except ValueError as exc:
            raise ValidationError(invalid) from exc
        selected = {}
        paths = set()
        for document, prefix, standalone in context["documents"]:
            for record in ([document] if standalone else document["steps"]):
                step = steps.get(standalone["id"] if standalone else record["id"])
                if not step:
                    continue
                marker = step["marker"]
                artifacts = record.get("artifacts", {})
                tables = artifacts.get(marker.lower() + "-tables", []) if isinstance(artifacts, dict) else None
                if not isinstance(tables, list) or (sealed and not tables):
                    raise ValidationError(invalid)
                for table in tables:
                    if not isinstance(table, dict) or not isinstance(table.get("sample"), str):
                        raise ValidationError(invalid)
                    sample = table["sample"]
                    if sample not in sample_ids:
                        continue
                    key = (step["id"], sample)
                    digest = table.get("sha256")
                    if (key in selected or not isinstance(table.get("path"), str)
                            or (sealed and not digest)):
                        raise ValidationError(invalid)
                    relative = prefix + table["path"]
                    path = scoped_path(context["run"], relative)
                    expected_name = (path.name.startswith("full_output_") if marker == "DNP"
                                     else path.name == "SNPcall_output.txt")
                    if (not expected_name or path in paths or not relative.startswith(step["output_prefix"])
                            or "presentation" in PurePosixPath(relative).parts):
                        raise ValidationError(invalid)
                    self.require_count_table(path)
                    self.verify_count_table(path, digest)
                    paths.add(path)
                    selected[key] = ({"step_id": step["id"], "sample_id": sample, "marker": marker,
                                      "recorded_sha256": digest}, path)
        yield from sorted(selected.values(), key=lambda item: (item[0]["marker"], item[1].as_posix()))

    def require_count_table(self, path):
        if not path.is_file():
            raise ValueError(translation((
                f"La tabella dei conteggi {path.name} non è disponibile. Controlla i file dell’esperimento.",
                f"The recorded count table {path.name} is unavailable. Check the experiment files."
            ), self.language))

    def verify_count_table(self, path, digest, size=None):
        """Check the evidence actually recorded for an output or imported count table."""
        changed = type(size) is int and path.stat().st_size != size
        if not changed and digest is not None:
            with path.open("rb") as stream:
                changed = hashlib.file_digest(stream, "sha256").hexdigest() != digest
        if changed:
            raise _TableChanged(translation((
                f"La tabella dei conteggi {path.name} è cambiata dopo la verifica dell’esperimento.",
                f"The count table {path.name} has changed since the experiment was verified."
            ), self.language))

    def export_paths(self, run_id, *, digests=None) -> list[tuple[Path, str]]:
        """Validate one export and optionally retain verified output hashes for ZIP readback."""
        context = self._context(run_id)
        expected = {"run.json"}
        metadata = context["metadata"]
        if metadata.get("status") == "succeeded":
            # Use the recorded terminal outcome even when a damaged inventory
            # makes the observed status unreadable. Partial runs remain recoverable.
            if digests is None:
                digests = {}
            if self._integrity_warnings(context, "succeeded", zip_digests=digests):
                raise ValidationError(translation((
                    "Impossibile verificare tutti i risultati. Lo ZIP non è stato salvato. "
                    "Ripristina l’esperimento con la sua ricevuta o salva i file leggibili singolarmente.",
                    "Could not verify all results. The ZIP was not saved. "
                    "Restore the experiment with its receipt or save readable files individually.",
                ), self.language))
            if metadata.get("result_receipt") == 1:
                expected.add("output/workflow/workflow-state.json" if metadata["workflow"] in WORKFLOW_STEPS
                             else "work/scientific-validation.json")
        index = index_artifacts(context, expected_outputs=expected)
        files = self._file_descriptors(run_id, context, artifact_index=index, exporting=True)
        if expected.difference(item["relative_path"] for item in files):
            raise ValidationError(translation((
                "Alcuni risultati registrati non sono disponibili. Ripristinali prima di esportare lo ZIP "
                "oppure salva singolarmente i file accessibili.",
                "Some recorded results are unavailable. Restore them before exporting the ZIP "
                "or save the accessible files individually.",
            ), self.language))
        return [(scoped_path(context["run"], item["relative_path"], file=True), item["relative_path"])
                for item in files]

    def _file(self, run_id, file_id):
        if not isinstance(file_id, str) or not re.fullmatch(r"[a-f0-9]{32}", file_id):
            raise ValueError(translation((
                "Identificativo del file non valido.", "Invalid file ID."
            ), self.language))
        run = self._run(run_id)
        descriptor = next((item for item in self._file_descriptors(run_id) if item["id"] == file_id), None)
        if descriptor is None:
            raise ValueError(translation((
                "Il file non appartiene ai risultati dell’esperimento.", "The file does not belong to this experiment."
            ), self.language))
        return scoped_path(run, descriptor["relative_path"], file=True), descriptor

    def file_path(self, run_id, file_id) -> Path:
        return self._file(run_id, file_id)[0]

    def file_info(self, run_id, file_id) -> dict:
        return self._file(run_id, file_id)[1]

    def report_table(self, run_id, descriptor, *, limit, require_digest, curve=False):
        """Read the file and digest selected for this report, including on an early preview."""
        digest = descriptor.get("recorded_sha256")
        if require_digest and not digest:
            raise ValidationError(translation((
                f"Manca l’impronta verificata per {descriptor['name']}. Riapri i risultati.",
                f"The verified digest for {descriptor['name']} is missing. Reopen the results."), self.language))
        unavailable = translation((f"Il file verificato {descriptor['name']} non è disponibile. Riapri i risultati.",
                                    f"The verified file {descriptor['name']} is unavailable. Reopen the results."), self.language)
        try:
            path = scoped_path(self._run(run_id), descriptor["relative_path"], file=True)
        except (OSError, ValueError) as exc:
            if require_digest:
                raise ValidationError(unavailable) from exc
            raise
        try:
            if curve:
                return self._curve(path, descriptor, digest=digest)
            return self._table_page(run_id, path, descriptor, 0, limit, "", {}, verify=True)
        except (_TableChanged, OSError) as exc:
            if require_digest:
                raise ValidationError(str(exc) if isinstance(exc, _TableChanged) else unavailable) from exc
            raise

    def table(self, run_id, file_id, offset=0, limit=100, query="", filters=None, *,
              expected_version=None, diagnostic=False) -> dict:
        self._page(offset, limit)
        descriptor = None
        try:
            path, descriptor = self._file(run_id, file_id)
            if diagnostic is True:
                # Originals remain readable for diagnosis, detached from
                # analytical summaries and visibly marked by the viewer.
                descriptor = {**descriptor, "diagnostic": True}
            elif expected_version is not None and expected_version != (
                    descriptor.get("recorded_sha256") or table_version(path.stat())):
                raise _TableChanged("Table version changed")
            return self._table_page(run_id, path, descriptor, offset, limit, query, filters,
                                    expected_version=expected_version)
        except (OSError, ValueError) as exc:
            if expected_version is None or diagnostic is True:
                raise
            if isinstance(exc, (_TableChanged, OSError)) or descriptor is None:
                raise DesktopMessageError("table_changed", translation((
                    "La tabella è cambiata. Riapri l’esperimento per verificare i risultati.",
                    "The table has changed. Reopen the experiment to verify the results.",
                ), self.language)) from exc
            raise

    def _table_page(self, run_id, path, descriptor, offset, limit, query, filters, *, verify=False,
                    expected_version=None):
        if descriptor["kind"] != "table":
            raise ValueError(translation((
                "Il risultato selezionato non è una tabella.", "The selected result is not a table."
            ), self.language))
        if not isinstance(query, str) or len(query) > 1000 or not isinstance(filters or {}, dict):
            raise ValueError(translation((
                "Filtri della tabella non validi.", "Invalid table filters."
            ), self.language))
        mismatch = translation((f"La tabella {path.name} è cambiata dopo la verifica dell’esperimento.",
                                 f"The table {path.name} has changed since the experiment was verified."), self.language)
        changed = translation(("Il risultato è cambiato durante la lettura. Aggiorna la pagina.",
                                "The result changed while reading. Refresh the page."), self.language)
        columns, result, row_numbers, total, matched = read_table_page(
            path, offset, limit, query, filters or {}, indexes=self._table_indexes, verify=verify,
            recorded_digest=None if descriptor.get("diagnostic") else descriptor.get("recorded_sha256"),
            mismatch=mismatch, changed=changed, expected_version=expected_version)
        context = self._context(run_id)
        # A biological ID can itself be another sample's native alias.
        # Always resolve against the original mapping, independent of artifact order.
        labels_by_id = {s["id"]: s["label"] for s in context["samples"]}
        sample_labels = labels_by_id.copy()
        artifact_index, _ = index_artifacts(context)
        for item in artifact_index.values():
            if item.get("step_id") == descriptor.get("step_id") and item.get("native_name") and item.get("sample_id"):
                sample_labels[item["native_name"]] = labels_by_id.get(item["sample_id"], item["sample_id"])
        if descriptor.get("is_read_identity"):
            # View native aliases under the same logical IDs as the report.
            module, owner = descriptor.get("module"), descriptor.get("step_id")
            sample_labels = {}
            if module == "dnp-call" or context["metadata"].get("workflow") == "contamination":
                sample_labels = {item["native_name"]: item["sample_id"] for item in artifact_index.values()
                                 if item.get("step_id") == owner and item.get("native_name") and item.get("sample_id")}
            elif module == "snp-call":
                sample_labels = {"sample_0001": item["sample_id"] for path, item in artifact_index.items()
                                 if item.get("step_id") == owner and path.endswith("/SNPcall_output.txt")
                                 and item.get("sample_id")}
        elif descriptor.get("sample_id"):
            # SNP standalone summaries always name their one internal column sample_0001.
            sample_labels["sample_0001"] = descriptor.get("sample_label") or descriptor["sample_id"]
        return {"file": descriptor, "columns": [column_description(k, language=self.language, samples=sample_labels, headers=columns) for k in columns],
                "rows": result, "row_numbers": row_numbers, "total": total, "matched": matched,
                "offset": offset, "limit": limit, "has_more": offset + limit < matched}

    def curve(self, run_id, file_id) -> dict:
        """Read a complete recorded curve; never reconstruct or truncate values.

        This separate bounded read avoids rescanning large native tables once per
        page. Larger curves remain available through the table and original PDF.
        """
        path, descriptor = self._file(run_id, file_id)
        return self._curve(path, descriptor, digest=descriptor.get("recorded_sha256"))

    def _curve(self, path, descriptor, *, digest=None):
        if not is_prenatal_curve(descriptor):
            raise ValueError(translation(("Il risultato selezionato non è una curva CPI prenatale.",
                                           "The selected result is not a prenatal CPI curve."), self.language))
        too_large = translation((
            "La curva supera il limite del grafico interattivo. Consulta la tabella completa o il PDF originale.",
            "The curve exceeds the interactive chart limit. Open the full table or original PDF."), self.language)
        snapshot = _signature(path)
        if snapshot[0] > _MAX_CURVE_BYTES:
            if digest is not None:
                self.verify_count_table(path, digest)
            raise ValueError(too_large)
        x_key, y_key = "Iteration", "log_CPI"
        message = translation((f"La curva {path.name} è cambiata dopo la verifica dell’esperimento.",
                                f"The curve {path.name} has changed since the experiment was verified."), self.language)
        rows = []
        with open_table(path, digest=digest, mismatch=message) as (columns, records):
            if not {x_key, y_key}.issubset(columns):
                raise ValueError(translation(("La tabella non contiene le colonne richieste dalla curva.",
                                               "The table does not contain the required curve columns."), self.language))
            size = sum(len(column.encode("utf-8")) for column in columns)
            for fields in records:
                size += sum(len(value.encode("utf-8")) for value in fields)
                if len(rows) >= _MAX_CURVE_ROWS or size > _MAX_CURVE_BYTES:
                    raise ValueError(too_large)
                rows.append(dict(zip(columns, fields)))
        if snapshot != _signature(path):
            raise _TableChanged(translation(("La curva è cambiata durante la lettura. Aggiorna la pagina.",
                                              "The curve changed while reading. Refresh the page."), self.language))
        if digest is None and "median_fetal_reads" in descriptor:
            # Unverified legacy metadata cannot bind a read threshold to these rows.
            descriptor = {k: v for k, v in descriptor.items() if k != "median_fetal_reads"}
        return {"file": descriptor,
                "columns": [column_description(key, language=self.language, headers=columns) for key in columns],
                "rows": rows, "row_numbers": list(range(len(rows))), "total": len(rows), "matched": len(rows),
                "offset": 0, "limit": _MAX_CURVE_ROWS, "has_more": False,
                "curve": {"x_key": x_key, "y_key": y_key, "through_key": None, "interval_endpoints": None}}

    def _calling_stats(self, path, digest=None):
        signature = _signature(path)
        key = (str(path), signature, digest)
        with self._lock:
            cached = self._stats_cache.get(key)
        if cached is not None:
            if digest is not None:
                self.verify_count_table(path, digest)
            return dict(cached)
        count = reads = missing_counts = 0
        counts = Counter()
        message = f"{path.name}: " + translation(("La tabella dei genotipi è cambiata dopo la verifica dell’esperimento.",
                                                   "The genotype table has changed since the experiment was verified."), self.language)
        with open_table(path, digest=digest, mismatch=message, indexes=self._table_indexes) as (columns, records):
            recognized = "GT" in columns
            genotype_column = columns.index("GT") if recognized else None
            depth_column = columns.index("total_count") if "total_count" in columns else None
            identity_column = columns.index("read_identity") if "read_identity" in columns else None
            for fields in records:
                count += 1
                genotype = fields[genotype_column] if genotype_column is not None else None
                if genotype in {"0/0", "0/1", "1/1"}:
                    counts[genotype] += 1
                elif genotype in MISSING:
                    counts["unassigned"] += 1
                else:
                    recognized = False
                # SNPcall can write zero after removing the entire window.
                # Treat it like a missing DNP depth when summing all sites.
                identity = fields[identity_column] if identity_column is not None else None
                if identity and identity != "NA" and any(
                        event.endswith(":exclude_marker") for event in identity.split("|")):
                    missing_counts += 1
                    continue
                n = read_count(fields[depth_column]) if depth_column is not None else None
                if n is not None:
                    reads += n
                else:
                    missing_counts += 1
        if signature != _signature(path):
            raise ValueError("La tabella dei genotipi è cambiata durante la lettura.")
        result = {"site_count": count, "assigned": count - counts["unassigned"] if recognized else None,
                  "unassigned": counts["unassigned"] if recognized else None,
                  "read_observations": None if missing_counts else reads,
                  "sites_with_missing_read_counts": missing_counts,
                  "genotype_counts": dict(counts) if recognized else None}
        with self._lock:
            if len(self._stats_cache) >= 256:
                self._stats_cache.pop(next(iter(self._stats_cache)))
            self._stats_cache[key] = result
        return dict(result)

    def overview(self, run_id, module=None, marker=None) -> dict:
        if module is not None and module not in MODULE_LABELS:
            raise ValueError("Analisi dei risultati non riconosciuta.")
        if marker is not None and marker not in {"DNP", "SNP"}:
            raise ValueError("Marcatore dei risultati non riconosciuto.")
        _, context = self._checked_run(run_id)
        return self._overview(run_id, context, module, marker)

    def _overview(self, run_id, context, module=None, marker=None):
        artifact_index = index_artifacts(context)
        files = self._file_descriptors(run_id, context, artifact_index=artifact_index)
        return self._build_overview(run_id, context, files, artifact_index, module, marker)

    def _build_overview(self, run_id, context, files, artifact_index, module=None, marker=None):
        return build_overview(run_id, context, files, artifact_index, module, marker,
                              language=self.language, max_rows=_MAX_SUMMARY, calling_stats=self._calling_stats)
