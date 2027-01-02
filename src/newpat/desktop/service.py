"""Narrow JSON-RPC application facade for the native desktop window.

No RPC name is evaluated and no arbitrary command line is accepted. Platform
file dialogs and rendering are injected by the desktop host.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import uuid

from newpat import __version__
from newpat.errors import DesktopMessageError, NewPatError, ValidationError
from newpat.experiments.options import ExecutionOptions, MAX_CPUS, MAX_MEMORY_MIB, MAX_WORKERS, MIN_MEMORY_MIB
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.tracking import read_run_metadata
from newpat.desktop.calling_review import (
    draft_digest, legacy_count_snapshot, resume_calling_review, verify_imported_counts,
)
from newpat.desktop.fetal_interpretation import RATIO_COMBINATIONS
from newpat.desktop.frequency_review import review_frequencies
from newpat.desktop.jobs import JobManager
from newpat.desktop.marker_panels import historical_calling_build, historical_table_panel_build, marker_catalog
from newpat.desktop.plan import prepare_analysis
from newpat.desktop.result_files import index_artifacts
from newpat.desktop.result_tables import PageIndexCache
from newpat.paths import IMPORTED_RUN_PREFIX, ProjectLayout
from newpat.preferences import Preferences, PreferencesStore, settings_file_lock
from newpat.resources import ResourceLockBusy, ResourceManager, analysis_reservation, fixed_execution_budget, update_session
from newpat.scientific_options import effective_config, normalize_config
from newpat.updates import DownloadTransfer, download_in_session
from newpat_scientific.catalog import load_catalog
from newpat_scientific.fetal_sex import CLASSIFICATION_THRESHOLDS
from newpat_scientific.settings import describe_settings


def _archived_settings(draft: dict, parameters: dict) -> dict:
    """Fill gaps in older GUI drafts from the settings actually recorded at run time."""
    recorded = normalize_config(parameters.get("scientific_settings_effective", {}))
    for module, values in normalize_config(draft.get("scientific_settings", {})).items():
        recorded.setdefault(module, {}).update(values)
    return recorded


@dataclass
class _InstallAttempt:
    """Only the last admitted attempt can supply a lost reply to the desktop."""

    offer_id: str
    attempt_id: str | None
    result: dict | None = None
    error_code: str | None = None


class GuiService:
    def __init__(self, base_layout: ProjectLayout | None = None, host: dict | None = None,
                 *, preferences_store=None, jobs=None, resource_factory=None,
                 results_factory=None, run_observer=None, update_opener=None):
        self.base_layout = base_layout or ProjectLayout.discover()
        self.host = dict(host or {})
        self.preferences_store = preferences_store or PreferencesStore()
        self.jobs = jobs or JobManager()
        self.resource_factory = resource_factory or ResourceManager.from_environment
        self.results_factory = results_factory
        self._update_opener = update_opener
        self._update_transfer = DownloadTransfer()
        self._plans = OrderedDict()
        self._locus_indexes = PageIndexCache()
        self._resource_previews = OrderedDict()
        self._update_offers = {}
        self._update_revision = 0
        self._downloads = {}
        self._submitting = 0
        self._update_busy = False
        self._handoff_pending = None
        self._last_install = None
        self._baseline = None
        self._results_key = None
        self._results_store = None
        self._lock = threading.RLock()
        from newpat.desktop.lifecycle import RunObserver
        self.run_observer = run_observer or RunObserver(lambda: self.layout, self.jobs)

    @property
    def layout(self) -> ProjectLayout:
        return self.preferences_store.load().effective_layout(self.base_layout, reading_archive=True)

    def _registry_path(self) -> Path:
        return self.preferences_store.path.with_name("gui-imports.json")

    def diagnostic_roots(self) -> frozenset[Path]:
        """Read the registry even when settings prevent opening the archive."""
        from newpat.desktop.results import ResultsStore
        return ResultsStore(self.base_layout.runs_dir, registry_path=self._registry_path()).registered_roots()

    def _results(self, run_id=None, run_token=None):
        layout = self.layout
        key = (layout.runs_dir, self.ui_get()["language"], self._registry_path(), layout.data_dir)
        from newpat.desktop.results import ResultsStore
        with self._lock:
            if key != self._results_key:
                self._results_store = (self.results_factory(key[0]) if self.results_factory is not None
                                       else ResultsStore(key[0], language=key[1], registry_path=key[2],
                                                         data_dir=key[3], status_observer=self.run_observer.observe))
                self._results_key = key
            store = self._results_store
        # Check and serve the request using the very same archive, even if a
        # second window saves different preferences between those operations.
        if run_token is not None:
            store.verify_selection(run_id, run_token)
        return store

    def call(self, method: str, params: dict | None = None):
        if not isinstance(method, str) or (params is not None and not isinstance(params, dict)):
            raise DesktopMessageError("ui_request", "Richiesta dell’interfaccia non valida.")
        params = params or {}
        handlers = {
            "bootstrap": self.bootstrap, "catalog.get": self.catalog,
            "preferences.get": self.preferences_get, "preferences.save": self.preferences_save,
            "ui.get": self.ui_get, "ui.save": self.ui_save,
            "plan.preview": self.plan_preview, "plan.loci": self.plan_loci,
            "plan.dnp_frequencies": self.plan_dnp_frequencies,
            "plan.review_loci": self.plan_review_loci, "analysis.start": self.analysis_start,
            "jobs.list": self.jobs.list, "jobs.get": self.jobs.get, "jobs.logs": self.jobs.logs,
            "jobs.cancel": self.jobs.cancel, "jobs.active": self.jobs.active, "jobs.remove": self.job_remove,
            "jobs.result_id": self.job_result_id, "close_status": self.jobs.active, "run.reuse": self.run_reuse,
            "run.review_calling": self.review_calling,
            "run.prepare": self.run_prepare, "runs.remove": self.run_remove,
            "run.igv": self.run_igv,
            "resources.get": self.resources_get, "resources.preview": self.resources_preview,
            "resources.apply": self.resources_apply, "environment.check": self.environment_check,
            "installation.get": self.installation_get,
            "installation.maintain": self.installation_maintain,
            "updates.check": self.updates_check, "updates.download": self.updates_download,
            "updates.install": self.updates_install, "updates.reveal": self.updates_reveal,
            "updates.handoff_status": self.updates_handoff_status,
        }
        if method in handlers:
            return handlers[method](**params)
        if method == "runs.open":
            store = self._results(params.get("run_id"), params.get("run_token"))
            return store.open_view(**params)
        result_methods = {"runs.list": "list_runs", "runs.get": "get_run", "runs.resources": "phase_resources",
                          "runs.files": "files", "runs.table": "table", "runs.curve": "curve",
                          "runs.overview": "overview", "runs.import": "register_run"}
        if method in result_methods:
            arguments = params.copy()
            store = self._results(arguments.get("run_id"), arguments.pop("run_token", None))
            return getattr(store, result_methods[method])(**arguments)
        if method in self.host:
            return self.host[method](deepcopy(params))
        raise KeyError(method)

    def bootstrap(self) -> dict:
        preferences = self.preferences_get()
        layout = Preferences.from_dict(preferences).effective_layout(self.base_layout, reading_archive=True)
        return {"version": __version__, "settings": {"schema_version": 1, "workflows": describe_settings()},
                "catalog": load_catalog(), "preferences": preferences,
                "marker_panels": marker_catalog(),
                "scientific_settings": effective_config(preferences["scientific_settings"]),
                "fetal_classification": {"combinations": [dict(m) for m in RATIO_COMBINATIONS],
                                         "thresholds": list(CLASSIFICATION_THRESHOLDS)},
                "layout": {"data_dir": str(layout.data_dir), "runs_dir": str(layout.runs_dir),
                           "project_dir": str(layout.project_dir)},
                "execution_defaults": ExecutionOptions().as_dict(),
                "execution_minima": {"memory_mb": MIN_MEMORY_MIB},
                "execution_maxima": {"cpus": MAX_CPUS, "memory_mb": MAX_MEMORY_MIB, "workers": MAX_WORKERS},
                "execution": ExecutionOptions(**preferences["execution"]).as_dict(),
                "ui": self.ui_get(), "jobs": self.jobs.list(include_logs=False)}

    def catalog(self) -> dict:
        return {"settings": {"schema_version": 1, "workflows": describe_settings()}, "catalog": load_catalog()}

    def preferences_get(self) -> dict:
        value = self.preferences_store.load()
        with self._lock:
            self._baseline = value
        return value.to_dict()

    def preferences_save(self, preferences: dict, baseline: dict | None = None,
                         profile_name: str | None = None) -> dict:
        value = Preferences.from_dict(preferences)
        with self._lock:
            original = Preferences.from_dict(baseline) if baseline is not None else self._baseline
        if original is None or (profile_name is not None and baseline is None):
            raise DesktopMessageError("preferences_open", "Aprire le preferenze prima di salvarle.")

        def validate(merged):
            # PreferencesStore holds the same settings lock as job registration.
            if (value.data_dir, value.runs_dir) != (original.data_dir, original.runs_dir) and self.jobs.active()["active"]:
                raise DesktopMessageError("preferences_busy", "Attendere il completamento dell’analisi prima di cambiare le cartelle.")
            merged.effective_layout(self.base_layout)

        saved = self.preferences_store.save(value, baseline=original, profile_name=profile_name, validate=validate)
        with self._lock:
            self._baseline = saved
            if original.update_channel != saved.update_channel:
                # This includes concurrent changes merged by PreferencesStore.
                self._invalidate_updates()
        return saved.to_dict()

    def _ui_path(self) -> Path:
        return self.preferences_store.path.with_name("gui-preferences.json")

    def ui_get(self) -> dict:
        path = self._ui_path()
        defaults = {"language": "it", "reduce_motion": False}
        if not path.exists():
            return defaults
        if path.is_symlink() or path.stat().st_size > 4096:
            raise DesktopMessageError("ui_invalid", "Preferenze dell’interfaccia non valide.")
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DesktopMessageError("ui_read", "Impossibile leggere le preferenze dell’interfaccia.") from exc
        return self._validate_ui(value)

    @staticmethod
    def _validate_ui(value: dict) -> dict:
        if (not isinstance(value, dict) or set(value) != {"language", "reduce_motion"}
                or value.get("language") not in {"it", "en"}
                or type(value.get("reduce_motion")) is not bool):
            raise DesktopMessageError("ui_options", "Scegliere italiano o inglese e una preferenza di movimento valida.")
        return dict(value)

    def ui_save(self, preferences: dict) -> dict:
        value = self._validate_ui(preferences)
        path = self._ui_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            raise DesktopMessageError("ui_link", "Il file delle preferenze non deve essere un collegamento.")
        temporary = path.with_name(".gui-" + uuid.uuid4().hex + ".json")
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                json.dump(value, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return value

    def reference_catalog(self, language: str):
        from newpat.desktop.references import ReferenceCatalog
        return ReferenceCatalog(self.preferences_store.path.with_name("references.json"), language=language)

    def plan_dnp_frequencies(self, draft: dict, mode="different", offset=0, source_sha256=None):
        return review_frequencies(draft, language=self.ui_get()["language"], mode=mode,
                                  offset=offset, source_sha256=source_sha256)

    def plan_preview(self, draft: dict) -> dict:
        preferences = self.preferences_store.load()
        language = self.ui_get()["language"]
        prepared = prepare_analysis(draft, preferences.effective_layout(self.base_layout), preferences,
                                    language=language, reference_catalog=self.reference_catalog(language))
        self._verify_calling_source(prepared)
        token = uuid.uuid4().hex
        with self._lock:
            self._plans[token] = prepared
            while len(self._plans) > 10:
                self._plans.popitem(last=False)
        return {"preview_id": token, **deepcopy(prepared.preview)}

    def _verify_calling_source(self, prepared):
        """Check the parent archive again, independently of this preview's file snapshot."""
        draft = prepared.draft
        en = prepared.language == "en"
        invalid = ("Reopen the original experiment to select its verified count tables." if en else
                   "Riapri l’esperimento originale per selezionare le tabelle di conteggi verificate.")
        if ("calling_run" in draft) != ("calling_run_token" in draft):
            raise ValidationError(invalid)
        if "calling_source" in draft:
            origin = draft["calling_source"]
            if ("calling_run" in draft or not isinstance(origin, dict)
                    or not isinstance(origin.get("run_id"), str)
                    or not isinstance(origin.get("module"), str)):
                raise ValidationError(invalid)
            prior = self.run_prepare(origin["run_id"], origin["module"], from_calling_tables=True)
            if origin != prior.get("calling_source"):
                raise ValidationError(invalid)
        elif "calling_run" in draft:
            token = draft["calling_run_token"]
            if not isinstance(token, str) or not token:
                raise ValidationError(invalid)
            prior = self.review_calling(draft["calling_run"], run_token=token)
        else:
            return
        build = prior.get("custom_panel_assembly")
        if build and draft.get("custom_panel_assembly") != build:
            raise ValidationError("Keep the reference assembly of the original calling experiment." if en else
                                  "Mantieni l’assembly del riferimento usato per il calling originale.")

        def identity(row):
            return row["id"], row["kind"], row["path"], row.get("fetal_only", False)

        sources = {identity(s) for s in prior["samples"]}
        original = prior.get("fetal_sex")
        if original and not original.get("source"):
            # The GUI promotes legacy maternal paths into registered, sex-only
            # table rows when opening an old two- or three-table configuration.
            for role in ("dnp", "autosomes", "x", "y"):
                if path := original.get(role):
                    kind = "snp-table" if role == "y" else "dnp-table"
                    sources.add((original["id"], kind, path, True))
        if original and original.get("autosomes"):
            # Sharing a separate autosomal table changes its use, not the
            # sample, the marker or the original assignment of X and Y.
            sources.update({(sid, kind, path, not reserved) for sid, kind, path, reserved in sources
                            if sid == original["id"] and path == original["autosomes"]})
        if draft["caller"] != "tables" or any(identity(s) not in sources for s in draft["samples"]):
            raise ValidationError("To change sample identities or add files, start a new experiment." if en else
                                  "Per cambiare gli identificativi dei campioni o aggiungere file avvia un nuovo esperimento.")
        # A regional assignment can otherwise exchange X and autosomes for
        # the same sample and marker type without changing any sample row.
        current = draft.get("fetal_sex")
        if original and original.get("regional") and not (current or {}).get("regional"):
            if any(not row.get("fetal_only") and row["path"] in (original["x"], original["y"])
                   for row in draft["samples"]):
                raise ValidationError(invalid)
        if current:
            if not current.get("source") and not original:
                raise ValidationError(invalid)
            if original and (original.get("regional") or not current.get("source")) and any(
                    original.get(k) != current.get(k) for k in ("id", "dnp", "autosomes", "x", "y")):
                raise ValidationError(invalid)
        prepared.assert_inputs_unchanged()

    def _review_target(self, preview_id: str, step: str, sample: str):
        with self._lock:
            prepared = self._plans.get(preview_id)
        if prepared is None:
            raise DesktopMessageError("preview_expired", "Verifica di nuovo l’esperimento.")
        self._check_storage(prepared)
        target = next((t for t in prepared.preview["reviewable_tables"]
                       if t["step"] == step and t["sample"] == sample), None)
        if target is None:
            raise ValidationError("Select an input table from this analysis." if prepared.language == "en"
                                  else "Seleziona una tabella di ingresso di questa analisi.")
        paths = {row["sample_id"]: Path(row["original_path"]) for row in prepared.preview["samples"]}
        prepared.assert_inputs_unchanged()
        return prepared, target, paths

    def plan_loci(self, preview_id: str, step: str, sample: str, offset=0, limit=100, query=""):
        from newpat_scientific.locus_review import review_page
        prepared, target, paths = self._review_target(preview_id, step, sample)
        return review_page(paths[sample], target["marker"], offset=offset, limit=limit, query=query,
                           indexes=self._locus_indexes, language=prepared.language)

    def plan_review_loci(self, preview_id: str, step: str, sample: str, source_sha256: str, loci: list,
                         reasons: list | None = None):
        from newpat_scientific.locus_review import EmptyFetalRegion, cpi_table_selection, validate_review
        prepared, target, paths = self._review_target(preview_id, step, sample)
        draft = deepcopy(prepared.draft)
        reviews = draft.setdefault("locus_reviews", {}).setdefault(step, {})
        proposed = {"source_sha256": source_sha256, "loci": loci}
        if reasons is not None:
            proposed["reasons"] = reasons
        selected = validate_review(proposed, target["marker"], allow_empty=True)
        if reasons is not None:
            if any(reason.strip() for reason in reasons):
                proposed["reasons"] = [s.strip() for s in reasons]
            else:
                proposed.pop("reasons")
        if target["module"] in {"cpi", "cpin"}:
            previous = reviews.get(sample, {})
            for table in prepared.preview["reviewable_tables"]:
                if table["step"] != step:
                    continue
                sid = table["sample"]
                matching = cpi_table_selection(paths[sid], table["marker"], reviews.get(sid, {}), proposed, previous)
                if sid == sample and (matching["source_sha256"] != source_sha256
                                      or {tuple(key) for key in matching["loci"]} != selected):
                    raise ValidationError("La selezione non corrisponde alla tabella visualizzata." if prepared.language == "it"
                                          else "The selection does not match the displayed table.")
                reviews[sid] = matching  # Pin even tables in which the site was absent.
            family_scopes = draft.setdefault("locus_review_families", {})
            if any(r["loci"] for r in reviews.values()):
                family_scopes[step] = target["family_scope"]
            else:
                reviews.clear()
                family_scopes.pop(step, None)
                if not family_scopes:
                    del draft["locus_review_families"]
        elif selected:
            reviews[sample] = proposed
        else:
            reviews.pop(sample, None)
        if not reviews:
            del draft["locus_reviews"][step]
        if not draft["locus_reviews"]:
            del draft["locus_reviews"]
        try:
            preview = self.plan_preview(draft)
        except EmptyFetalRegion as exc:
            return {"fetal_region_excluded": str(exc)}
        return {**preview, "locus_reviews": draft.get("locus_reviews", {}),
                "locus_review_families": draft.get("locus_review_families", {})}

    def _check_storage(self, prepared):
        if prepared.layout != self.preferences_store.load().effective_layout(self.base_layout):
            raise DesktopMessageError("storage_changed",
                                      "Le cartelle dei dati o dei risultati sono cambiate. Verifica di nuovo l’esperimento.")

    @contextmanager
    def _storage_guard(self, prepared):
        # Input verification can take time. Lock only the last layout check and
        # queue insertion so a concurrent preference save cannot split them.
        with settings_file_lock(self.preferences_store.path):
            self._check_storage(prepared)
            yield

    def analysis_start(self, preview_id: str, confirm_external_bai: bool = False) -> dict:
        generation = self.jobs.submission_generation()
        # Keep the shared runtime lease from input verification until the job finishes.
        # Concurrent analyses can share it, but a package operation cannot.
        with ExitStack() as submission:
            with self._lock:
                if self._update_busy or self._handoff_pending:
                    raise DesktopMessageError("analysis_after_update",
                                              "Aggiornamento in corso. Attendi prima di avviare un’analisi.")
                try:
                    submission.enter_context(analysis_reservation())
                except ResourceLockBusy as exc:
                    raise DesktopMessageError("analysis_runtime_busy", str(exc)) from exc
                prepared = self._plans.get(preview_id)
                if (prepared and confirm_external_bai is not True and any(
                        row["requested"] == "external" for row in prepared.preview.get("alignment_indexes", []))):
                    raise ValidationError("Confirm the selected BAI files for this experiment." if prepared.language == "en"
                                          else "Conferma i BAI selezionati per questo esperimento.")
                self._plans.pop(preview_id, None)
                if prepared is None:
                    raise DesktopMessageError("preview_expired", "Il riepilogo non è più disponibile. Verificare di nuovo l’esperimento.")
                self._submitting += 1
            try:
                self._check_storage(prepared)
                self._verify_calling_source(prepared)
                return self.jobs.start(prepared, generation=generation, guard=self._storage_guard(prepared),
                                       reservation=submission)
            finally:
                with self._lock:
                    self._submitting -= 1

    def _derived_name(self, base, module=None):
        italian, english = {None: ("nuova analisi", "new analysis"), "contamination": ("contaminazione", "contamination"),
                            "cpi": ("CPI prenatale", "Prenatal CPI"), "cpin": ("CPI postnatale", "Postnatal CPI"),
                            "fetal-sex": ("sesso fetale", "fetal sex")}[module]
        suffix = " · " + (english if self.ui_get()["language"] == "en" else italian)
        # Generated names must fit the same 120-character field as typed names.
        return str(base)[:120 - len(suffix)].rstrip() + suffix

    @staticmethod
    def _requested_execution(metadata):
        admission = metadata.get("concurrent_execution")
        if isinstance(admission, dict) and isinstance(admission.get("requested_options"), dict):
            return admission["requested_options"]
        return metadata.get("execution_options", {})

    def review_calling(self, run_id: str, *, run_token: str | None = None) -> dict:
        store = self._results(run_id, run_token)
        draft = resume_calling_review(store, run_id, self.ui_get()["language"])
        if run_token is not None and run_token != draft["calling_run_token"]:
            raise store.archive_changed()
        return draft

    def run_reuse(self, run_id: str, *, run_token: str | None = None) -> dict:
        store = self._results(run_id, run_token)
        with store.reuse_snapshot(run_id) as (run, context):
            return self._reuse_draft(store, run, context)

    @staticmethod
    def _clear_index_exports(draft):
        # Keep external associations visible for a fresh confirmation. An
        # export is a one-time request and its destination may already exist.
        for row in draft.get("samples", []):
            option = row.get("bam_index") if isinstance(row, dict) else None
            if isinstance(option, dict) and option.get("mode") == "export":
                row.pop("bam_index")

    def _reuse_draft(self, store, run, context):
        run_id, metadata = run["id"], context["metadata"]
        draft = run.get("draft")
        if isinstance(draft, dict):
            draft = deepcopy(draft)
            self._clear_index_exports(draft)
            draft.pop("locus_reviews", None)  # A new analysis starts with the original tables.
            draft.pop("locus_review_families", None)
            draft.pop("calling_run", None)
            draft.pop("calling_run_token", None)
            draft.pop("calling_source", None)
            draft.pop("detected_panel_assembly", None)
            if assembly := run.get("recorded_parameters", {}).get("custom_panel_assembly"):
                draft["custom_panel_assembly"] = assembly
            parameters = run.get("recorded_parameters", {})
            if "scientific_settings" in draft or "scientific_settings_effective" in parameters:
                draft["scientific_settings"] = _archived_settings(draft, parameters)
            draft["name"] = self._derived_name(draft.get("name", run_id))
            return draft
        if metadata.get("workflow") == "fetal-sex":
            # A standalone CLI run used the user's original tables. Rebuild an
            # editable input draft with the usual archive checks, as for GUI runs.
            return self._module_draft(store, run, context, {}, "fetal-sex", from_calling_tables=False)
        if metadata.get("workflow") != "analysis":
            raise DesktopMessageError("reuse_legacy", "Per questo esperimento precedente creare una nuova analisi e selezionare i file. I risultati restano consultabili.")
        try:
            draft = self._draft_from_run_parameters(metadata)
            draft["name"] = self._derived_name(run["name"])
            return draft
        except (KeyError, TypeError, ValueError) as exc:
            raise DesktopMessageError("reuse_missing", "La configurazione precedente non contiene tutti i collegamenti ai file. Creare un nuovo esperimento.") from exc

    def run_remove(self, run_id: str, *, run_token: str | None = None) -> dict:
        store = self._results(run_id, run_token)
        if run_token is None and isinstance(run_id, str) and run_id.startswith(IMPORTED_RUN_PREFIX):
            # An unavailable card only authorizes forgetting a missing path.
            # Never fall through to hiding whichever record now occupies it.
            if not store.forget_missing_import(run_id):
                raise store.archive_changed()
            return {"removed": True, "run_id": run_id, "outputs_preserved": True}
        path, metadata = store._metadata(run_id)
        token = store._selection_token(path, metadata)
        if run_token is not None and run_token != token:
            raise store.archive_changed()
        finished = self.jobs.finished_for(path, metadata.get("run_id"))
        if finished is None and not self.run_observer.inspect(path, metadata).get("can_remove"):
            english = self.ui_get()["language"] == "en"
            raise ValidationError("This experiment may still be active. Wait until its status can be verified before removing it from the list."
                                  if english else "L’esperimento potrebbe essere ancora attivo. Attendi che il suo stato sia verificabile prima di rimuoverlo dalla lista.")
        result = store.remove_run(run_id, run_token=token)
        if finished is not None:
            self.jobs.discard(finished)
        return result

    def job_result_id(self, job_id: str) -> dict:
        job = self.jobs.get(job_id)
        if not job["run_id"] or not job["run_uuid"]:
            raise DesktopMessageError("results_pending", "I risultati dell’esperimento non sono ancora disponibili.")
        path = Path(job["results_root"]) / job["run_id"]
        return self._results().session_selection(path, expected_uuid=job["run_uuid"])

    def job_remove(self, job_id: str) -> dict:
        job = self.jobs.get(job_id)
        if not job["finished_at"]:
            raise DesktopMessageError("remove_after_run", "Attendere la fine dell’esperimento prima di rimuovere la scheda.")
        archive_id = None
        if job["run_id"] and job["run_uuid"]:
            # A missing or replaced result only dismisses this session card.
            # Never hide or evict the replacement from archive navigation.
            path = Path(job["results_root"]) / job["run_id"]
            store = self._results()
            try:
                metadata = store.session_metadata(path)
            except (OSError, ValueError):
                metadata = {}
            if metadata.get("run_id") == job["run_uuid"]:
                archive_id = store.identifier_for_path(path)
                store.hide_path(path, metadata)
        self.jobs.discard(job_id)
        return {"removed": True, "run_id": job["run_id"] if archive_id else None,
                "archive_id": archive_id, "outputs_preserved": True}

    def run_igv(self, run_id: str, locus: str | None = None, *, run_token: str | None = None) -> dict:
        """Select recorded reference/BAM sources, preserving every original file."""
        reference, tracks = self._results(run_id, run_token).igv_sources(run_id, pin_tracks=True)
        english = self.ui_get()["language"] == "en"
        if not reference.get("fasta") or not tracks:
            raise ValidationError("This experiment has no recorded FASTA reference and BAM inputs. Select the files in IGV."
                                  if english else "Questo esperimento non contiene i collegamenti a un riferimento FASTA e a file BAM. Seleziona i file nella pagina IGV.")
        if locus is not None and (not isinstance(locus, str) or len(locus) > 300
                or not re.fullmatch(r"[A-Za-z0-9_.-]+(?::[0-9,]+(?:-[0-9,]+)?)?", locus)):
            raise ValidationError("Invalid genomic coordinates." if english else "Coordinate genomiche non valide.")
        return {"reference": reference, "tracks": tracks, "locus": locus or "all"}

    @staticmethod
    def _sex_chromosome_callers(plan):
        for step in plan.get("steps", []):
            if step["workflow"] == "fetal-sex" and "region_markers" in step["parameters"]:
                return {step["inputs"][r]["step"] for r in ("x", "y") if isinstance(step["inputs"][r], dict)}
        return set()

    @staticmethod
    def _recorded_fetal_inputs(recorded):
        if "bam" in recorded:
            fetal = {"id": recorded["sample_id"], "source": "bam"}
            if panels := recorded.get("panels"):
                fetal["panels"] = {"autosomes": panels["autosomes"]["marker"],
                                   "x": dict(panels["x"]), "y": dict(panels["y"])}
            return fetal
        roles = ("autosomes", "x", "y") if "autosomes" in recorded or "x" in recorded else ("dnp", "y")
        fetal = {"id": recorded.get("sample_id", ""), **{role: recorded.get(role, "") for role in roles}}
        if recorded.get("source") == "sample-tables" or recorded.get("region_markers"):
            fetal["source"] = "sample-tables"
            if recorded.get("regional") or recorded.get("region_markers"):
                fetal["regional"] = True
            if recorded.get("downstream_dnp"):
                fetal["downstream_dnp"] = recorded["downstream_dnp"]
        return fetal

    def run_prepare(self, run_id: str, module: str, from_calling_tables: bool = False, *, run_token: str | None = None) -> dict:
        """Prepare an analysis using its recorded input mode.

        Output identities come from the results adapter's validated artifact
        mapping. Imported count inputs retain their explicit biological IDs.
        Missing family roles/population resources stay empty for user selection.
        """
        if module not in {"contamination", "cpi", "cpin", "fetal-sex"}:
            raise DesktopMessageError("counts_module", "Scegliere un modulo disponibile per le tabelle di conteggi.")
        store = self._results(run_id, run_token)
        with store.reuse_snapshot(run_id) as (run, context):
            return self._prepare_draft(store, run, context, module, from_calling_tables)

    def _prepare_draft(self, store, run, context, module, from_calling_tables):
        run_id, metadata = run["id"], context["metadata"]
        # A standalone fetal run is defined by its own recorded role mapping.
        # A loose GUI draft next to the result cannot change those identities.
        standalone = metadata.get("workflow") == "fetal-sex" and run.get("integrity_required")
        source = {} if standalone else run.get("draft")
        if not isinstance(source, dict):
            try:
                source = self._draft_from_run_parameters(metadata) if metadata.get("workflow") == "analysis" else {}
            except (KeyError, TypeError, ValueError) as exc:
                if run.get("integrity_required"):
                    raise DesktopMessageError("reuse_missing", "Seleziona di nuovo i file in un nuovo esperimento.") from exc
                source = {}
        source = deepcopy(source)
        self._clear_index_exports(source)
        draft = self._module_draft(store, run, context, source, module, from_calling_tables)
        # Both archive actions can reuse counts. Older maternal tables may be
        # recorded only by role, while an empty draft has no parent inputs.
        fetal = draft.get("fetal_sex") or {}
        if draft["caller"] == "tables" and (draft["samples"] or any(
                fetal.get(role) for role in ("dnp", "autosomes", "x", "y"))):
            if standalone:
                verify_imported_counts(store, metadata, [], fetal, store.language)
            parameters = run.get("recorded_parameters")
            build = historical_calling_build(source, store.language, parameters)
            if build:
                draft["custom_panel_assembly"] = build
            draft["calling_source"] = {"run_id": run_id, "module": module,
                                       "identity": metadata.get("run_id"), "assembly": build}
            if not build and (previous := historical_table_panel_build(source, parameters)):
                draft["calling_source"]["previous_panel_assembly"] = previous
            if not run.get("integrity_required"):
                draft["calling_source"]["snapshot"] = legacy_count_snapshot(store, draft)
        return draft

    def _module_draft(self, store, run, context, source, module, from_calling_tables):
        run_id, metadata = run["id"], context["metadata"]
        parameters = metadata.get("parameters", {})
        previous_fetal = source.get("fetal_sex") or {}
        recorded_fetal = parameters.get("fetal_sex") or {}
        fetal = previous_fetal or (self._recorded_fetal_inputs(recorded_fetal) if recorded_fetal else {})
        # Only a fresh calculation from the maternal alignment can proceed
        # independently of the archived outputs.
        recalculate_bam = module == "fetal-sex" and fetal.get("source") == "bam" and not from_calling_tables
        for warning in run.get("warnings", []):
            if warning.get("code") == "archive.assembly" and not recalculate_bam:
                raise ValidationError(warning["message"])
            if warning.get("code") == "archive.integrity" and (not recalculate_bam or warning.get("source") == "inputs"):
                raise ValidationError(warning["message"])
        checked = metadata.get("workflow") == "analysis" and run.get("integrity_required") and not recalculate_bam
        if checked:
            pending = parameters.get("calling_review")
            if pending and pending.get("draft_sha256") != draft_digest(source):
                raise ValidationError("Reopen the original calling draft." if store.language == "en"
                                      else "Riapri la configurazione originale del calling.")
            source["samples"] = verify_imported_counts(
                store, metadata, source.get("samples", []),
                fetal if module == "fetal-sex" else None, store.language)
        if module == "fetal-sex" and fetal:
            settings = _archived_settings(source, parameters)
            draft = {"name": self._derived_name(run.get("name") or run_id, module),
                     "caller": "tables", "samples": [], "fetal_sex": fetal,
                     "scientific_settings": effective_config(settings),
                     "execution": source.get("execution", self._requested_execution(metadata))}
            if from_calling_tables and fetal.get("source") == "bam":
                plan = parameters.get("plan", {})
                sex_step = next((s for s in plan.get("steps", []) if s["workflow"] == "fetal-sex"), {})
                roles = sex_step.get("inputs") or parameters.get("calling_review", {}).get("maternal_tables", {})
                successful = {s["id"] for s in run.get("steps", []) if s["status"] == "succeeded"}
                producers = {ref["step"] for ref in roles.values() if isinstance(ref, dict)}
                mother = fetal["id"]
                if not producers or not producers <= successful:
                    raise ValidationError("Select the completed maternal count tables in a new analysis."
                                          if store.language == "en" else
                                          "Seleziona le tabelle materne di calling completate in una nuova analisi.")
                choices = {(entry["step_id"], entry["sample_id"]): (entry["marker"], path)
                           for entry, path in store.caller_count_tables(run_id, producers, {mother}, context=context)}
                assignment = {"source": "sample-tables", "id": mother}
                for role, ref in roles.items():
                    choice = choices.get((ref["step"], ref["sample"]))
                    if choice is None:
                        raise ValidationError("Missing maternal count table." if store.language == "en"
                                              else "Tabella di conteggi materni mancante.")
                    marker, path = choice
                    draft["samples"].append({"id": mother, "kind": marker.lower() + "-table",
                                             "path": str(path), "fetal_only": True})
                    assignment[role] = str(path)
                if "autosomes" in roles:
                    assignment["regional"] = True
                draft["fetal_sex"] = assignment
            elif recalculate_bam:
                draft.update(caller=fetal["panels"]["autosomes"].lower() if fetal.get("panels") else "both",
                             samples=[row for row in source.get("samples", [])
                             if row.get("kind") == "bam" and row.get("id") == fetal["id"]],
                             resources={m: {"panel": source.get("resources", {}).get(m, {}).get("panel")}
                                        for m in ("DNP", "SNP")})
                for key in ("reference", "reference_id", "reference_genome"):
                    if key in source:
                        draft[key] = source[key]
            elif fetal.get("source") == "sample-tables":
                paths = {fetal[role] for role in ("dnp", "autosomes", "x", "y") if role in fetal}
                draft["samples"] = [row for row in source.get("samples", []) if row.get("path") in paths]
                if not draft["samples"] and recorded_fetal.get("region_markers"):
                    draft["samples"] = [
                        {"id": fetal["id"], "path": recorded_fetal[role], "kind": marker.lower() + "-table", "fetal_only": True}
                        for role, marker in recorded_fetal["region_markers"].items()]
            return draft
        mapping = {row["sample_id"]: row.get("biological_id", row["sample_id"])
                   for row in parameters.get("sample_mapping", [])
                   if isinstance(row, dict) and isinstance(row.get("sample_id"), str)}
        successful = {step["id"] for step in run.get("steps", [])
                      if step.get("status") == "succeeded" and step.get("module") in {"dnp-call", "snp-call"}}
        successful -= self._sex_chromosome_callers(parameters.get("plan", {}))
        regional = parameters.get("calling_review", {}).get("maternal_tables", {})
        if "autosomes" in regional:
            successful -= {regional[role]["step"] for role in ("x", "y")}
        samples = {}
        for entry, path in store.caller_count_tables(run_id, successful, mapping, context=context):
            marker = entry["marker"]
            identifier = mapping[entry["sample_id"]]
            if not identifier:
                continue
            key = (marker, identifier)
            if key in samples:
                raise ValidationError(
                    "Several tables match the same sample. Select the files explicitly in a new experiment."
                    if store.language == "en" else
                    "Più tabelle corrispondono allo stesso campione. Selezionare esplicitamente i file in un nuovo esperimento.")
            samples[key] = {"id": identifier, "path": str(path), "kind": marker.lower() + "-table"}
        # A tables-only/mixed experiment may already contain original counts,
        # without any caller-owned output. These paths were recorded as inputs.
        evidence = {Path(item["path"]): item for item in metadata.get("inputs", [])
                    if isinstance(item, dict) and isinstance(item.get("path"), str)}
        omitted_dnp = None
        if previous_fetal.get("source") == "sample-tables" and previous_fetal.get("downstream_dnp") in ("autosomes", "x"):
            other = "x" if previous_fetal["downstream_dnp"] == "autosomes" else "autosomes"
            omitted_dnp = previous_fetal.get(other)
        regional_only = {previous_fetal.get(r) for r in ("x", "y")} if previous_fetal.get("regional") else set()
        for row in source.get("samples", []):
            if not isinstance(row, dict) or row.get("kind") not in {"dnp-table", "snp-table"}:
                continue
            if row.get("fetal_only") or row.get("path") == omitted_dnp or row.get("path") in regional_only:
                continue
            marker, identifier = row["kind"][:3].upper(), row.get("id")
            path = Path(row.get("path", "")).expanduser()
            if not isinstance(identifier, str) or not path.is_absolute():
                continue
            store.require_count_table(path)
            path = path.resolve()
            key = (marker, identifier)
            if key in samples and Path(samples[key]["path"]) != path:
                raise ValidationError(
                    "The counts for a sample are ambiguous. Select the files explicitly in a new experiment."
                    if store.language == "en" else
                    "Conteggi ambigui per un campione. Selezionare esplicitamente i file in un nuovo esperimento.")
            recorded = evidence.get(path, {})
            if not checked:
                store.verify_count_table(path, recorded.get("sha256"), recorded.get("size_bytes"))
            samples[key] = {"id": identifier, "path": str(path), "kind": row["kind"]}
        if module == "fetal-sex":
            settings = _archived_settings(source, parameters)
            return {"name": self._derived_name(run.get("name") or run_id, module),
                    "caller": "tables", "samples": list(samples.values()),
                    "fetal_sex": {"source": "sample-tables", "id": "", "dnp": "", "y": ""},
                    "scientific_settings": effective_config(settings),
                    "execution": source.get("execution", self._requested_execution(metadata))}
        if not samples:
            raise ValidationError(
                "No complete count tables are linked to the samples. Start a new experiment from existing tables and select the files to reuse the counts."
                if store.language == "en" else
                "Non sono disponibili conteggi completi associati ai campioni. Creare un nuovo esperimento da tabelle esistenti e selezionare i file. I calcoli precedenti non saranno ripetuti.")
        markers = {marker for marker, _identifier in samples}
        resources = {"DNP": {}, "SNP": {}}
        for marker in markers:
            previous = source.get("resources", {}).get(marker, {})
            parameter_marker = "SNP" if str(metadata.get("workflow", "")).startswith("snp") else parameters.get("marker_type", "DNP")
            recorded = parameters if marker == parameter_marker else {}
            # Missing fields can receive a preset. A saved null or an empty
            # cutoff list instead records a deliberate removal in the wizard.
            selected = resources[marker]
            if module == "contamination":
                if "contamination_panel" in previous:
                    selected["contamination_panel"] = previous["contamination_panel"]
                elif panel := previous.get("panel") or recorded.get("contamination_panel") or recorded.get("panel"):
                    selected["contamination_panel"] = panel
            else:
                field = "cpi_cutoffs" if module == "cpi" else "cpin_panel"
                if field in previous:
                    selected[field] = previous[field]
                if "popfreq" in previous:
                    selected["popfreq"] = previous["popfreq"]
                elif recorded.get("popfreq"):
                    selected["popfreq"] = recorded["popfreq"]
        families = {"cpi": [], "cpin": []}
        if module in families:
            roles = ("mother", "father") if module == "cpi" else ("mother", "father", "child")
            candidates = source.get("families", {}).get(module, [])
            if not candidates:
                _, recorded_families = index_artifacts(context, families_only=True)
                candidates = [{"id": row.get("id"), **{role: mapping.get(row.get(role), row.get(role)) for role in roles}}
                              for row in recorded_families if row.get("module") == module]
            for family in candidates:
                if (isinstance(family, dict) and isinstance(family.get("id"), str)
                        and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,47}", family["id"])
                        and all((marker, family.get(role)) in samples for marker in markers for role in roles)
                        and len({family[role] for role in roles}) == len(roles)):
                    row = {"id": family["id"], **{role: family[role] for role in roles}}
                    if row not in families[module]:
                        families[module].append(row)
        settings = _archived_settings(source, parameters)
        return {"name": self._derived_name(run.get("name") or run_id, module),
                "caller": "tables", "samples": list(samples.values()), "reference": None,
                "branches": {marker: [module] if marker in markers else [] for marker in ("DNP", "SNP")},
                "resources": resources, "families": families,
                "scientific_settings": effective_config(settings),
                "execution": source.get("execution", self._requested_execution(metadata))}

    def _draft_from_run_parameters(self, metadata: dict) -> dict:
        p = metadata["parameters"]
        plan = p["plan"]
        # Before receipt v3 only the input evidence and the plan were
        # protected. Never infer a host file from an ambiguous alias or
        # re-resolve the archived paths against today's filesystem.
        recorded = [item["path"] for item in metadata["inputs"]]
        bindings = metadata["input_mounts"]
        mounts = {item["container_path"]: item["host_path"] for item in bindings}
        if (len(mounts) != len(bindings) or len(set(recorded)) != len(recorded)
                or set(mounts.values()) != set(recorded)
                or any(not isinstance(path, str) or not path for path in recorded)):
            raise ValueError("Invalid input bindings")
        mapping = {item["sample_id"]: item for item in p["sample_mapping"]}
        samples = []
        fetal = p.get("fetal_sex") or {}
        for sample in plan["samples"]:
            row = mapping[sample["id"]]
            if mounts[sample["path"]] != row["original_path"]:
                raise ValueError("Inconsistent sample binding")
            role = row.get("fetal_sex_role")
            if not role or row.get("shared_fetal_sex_table") or fetal.get("source") == "sample-tables" or fetal.get("region_markers"):
                samples.append({"id": row.get("biological_id", sample["id"]),
                                "path": row["original_path"], "kind": sample["kind"],
                                **({"fetal_only": True} if role in fetal.get("fetal_only_roles", []) or
                                   (role and fetal.get("region_markers") and fetal.get("source") != "sample-tables"
                                    and not row.get("shared_fetal_sex_table")) else {})})
                option = sample.get("index")
                if isinstance(option, dict) and option.get("mode") == "external":
                    samples[-1]["bam_index"] = {"mode": "external", "path": mounts[option["path"]]}
        draft = {"name": self._derived_name(metadata.get("run_name", "NewPat")),
                 "caller": p["caller"], "samples": samples, "branches": p["analyses_by_marker"],
                 "resources": {"DNP": {}, "SNP": {}}, "families": {"cpi": [], "cpin": []},
                 "scientific_settings": normalize_config(p.get("scientific_settings_effective", {})),
                 "execution": self._requested_execution(metadata)}
        if assembly := p.get("custom_panel_assembly"):
            draft["custom_panel_assembly"] = assembly
        regional_callers = self._sex_chromosome_callers(plan)
        for step in plan["steps"]:
            if step["id"] in regional_callers:
                continue
            workflow, inputs, parameters = step["workflow"], step["inputs"], step["parameters"]
            if workflow == "fetal-sex":
                draft["fetal_sex"] = self._recorded_fetal_inputs(p["fetal_sex"])
                continue
            marker = "DNP" if workflow == "dnp-call" else "SNP" if workflow == "snp-call" else parameters["marker_type"]
            resource = draft["resources"][marker]
            if workflow in {"dnp-call", "snp-call"}:
                resource["panel"] = mounts[inputs["panel"]]
                if inputs.get("reference"):
                    draft["reference"] = mounts[inputs["reference"]]
            elif workflow == "contamination":
                resource["contamination_panel"] = mounts[inputs["panel"]]
            elif workflow in {"cpi", "cpin"}:
                resource["popfreq"] = mounts[inputs["popfreq"]]
                if workflow == "cpi" and inputs.get("cutoffs"):
                    resource["cpi_cutoffs"] = [{"label": row["label"], "path": mounts[row["path"]]}
                                               for row in inputs["cutoffs"]]
                elif workflow == "cpin" and inputs.get("markers"):
                    resource["cpin_panel"] = mounts[inputs["markers"]]
                for family in inputs["pairs" if workflow == "cpi" else "trios"]:
                    row = {"id": family["id"]}
                    for role in (("mother", "father") if workflow == "cpi" else ("mother", "father", "child")):
                        sid = family[role]["sample"]
                        row[role] = mapping.get(sid, {}).get("biological_id", sid)
                    if row not in draft["families"][workflow]:
                        draft["families"][workflow].append(row)
        return draft

    def _resource_manager(self):
        manager = self.resource_factory(self.layout)
        manager.language = self.ui_get()["language"]
        return manager

    def resources_get(self) -> dict:
        preferences = self.preferences_store.load()
        snapshot = self._resource_manager().snapshot(
            container_options=ExecutionOptions(**preferences.execution))
        return {**snapshot, "automatic_analysis_budget": fixed_execution_budget(snapshot)}

    def resources_preview(self, memory_mib: int, cpus: int) -> dict:
        manager = self._resource_manager()
        change = manager.preview(memory_mib, cpus)
        token = uuid.uuid4().hex
        with self._lock:
            self._resource_previews[token] = (manager, change)
            while len(self._resource_previews) > 10:
                self._resource_previews.popitem(last=False)
        return {"preview_id": token, **change.as_dict()}

    def resources_apply(self, preview_id: str, confirmed: bool = False,
                        restart_confirmed: bool = False) -> dict:
        if self.jobs.active()["active"]:
            raise DesktopMessageError("resources_busy", "Attendere l’analisi prima di modificare le risorse.")
        with self._lock:
            selected = self._resource_previews.get(preview_id)
        if selected is None:
            raise DesktopMessageError("resources_expired", "Ripetere l’anteprima delle risorse prima di applicare la modifica.")
        manager, change = selected
        result = manager.apply(change, confirmed=confirmed, restart_confirmed=restart_confirmed)
        with self._lock:
            self._resource_previews.pop(preview_id, None)
        return result

    def environment_check(self, check_runtime: bool = True) -> dict:
        if type(check_runtime) is not bool:
            raise DesktopMessageError("environment_request", "Verifica dell’ambiente non valida.")
        logs = []
        class CheckRunner(DockerComposeRunner):
            def _write(self, text, *, terminal=True, log=True):
                logs.extend(str(text).splitlines())
        runner = CheckRunner(self.layout)
        runner.doctor(check_runtime)
        return {"status": "passed", "runtime_checked": check_runtime, "logs": logs[-250:]}

    def installation_get(self) -> dict:
        from newpat.installation import installation_inventory
        return installation_inventory(self.layout.project_dir)

    def installation_maintain(self, operation: str, target: str,
                             confirmed: bool = False) -> dict:
        if confirmed is not True:
            raise DesktopMessageError("maintenance_confirmation", "Confermare l’operazione di manutenzione selezionata.")
        if self.jobs.active()["active"]:
            raise DesktopMessageError("maintenance_busy", "Attendere il termine dell’analisi prima della manutenzione.")
        from newpat.installation import start_maintenance
        path = start_maintenance(self.layout.project_dir, operation, target)
        return {"status": "handoff_started", "close_required": True, "record": str(path)}

    def _invalidate_updates(self):
        self._update_revision += 1
        self._update_offers.clear()
        self._downloads.clear()
        self._last_install = None

    def _require_update_channel(self, channel):
        # A concurrent GUI or CLI can change preferences without notifying us.
        if channel != self.preferences_store.load().update_channel:
            self._invalidate_updates()
            raise DesktopMessageError("update_channel_changed", "Il canale di aggiornamento è cambiato.")

    def _current_offer(self, offer_id, *, downloaded=None):
        selected = self._update_offers.get(offer_id)
        if not selected or (downloaded is not None and self._downloads.get(offer_id) is not downloaded):
            raise DesktopMessageError("update_search_again", "Ripetere la ricerca degli aggiornamenti.")
        client, offer, channel = selected
        # Bind to the requested feed. Testing can legitimately offer a stable release.
        self._require_update_channel(channel)
        return client, offer

    def updates_check(self, channel: str | None = None) -> dict:
        from newpat.updates import UpdateClient, UpdateError, detect_platform
        from newpat.update_handoff import windows_installation_platform
        if channel is not None and channel not in ("stable", "testing"):
            raise DesktopMessageError("update_channel", "Canale aggiornamenti non valido.")
        with self._lock:
            if channel is None:
                channel = self.preferences_store.load().update_channel
            else:
                self._require_update_channel(channel)
            self._invalidate_updates()
            revision = self._update_revision
        try:
            platform = detect_platform()
        except UpdateError as exc:
            return {"status": exc.status, "message": str(exc), "offer": None}
        if platform == "windows-x86_64":
            platform = windows_installation_platform(self.layout.project_dir)
        client = UpdateClient(opener=self._update_opener, transfer=self._update_transfer)
        result = client.check(__version__, channel, platform)
        output = asdict(result)
        with self._lock:
            # A slow startup check must not replace a more recent manual selection.
            if revision != self._update_revision:
                raise DesktopMessageError("update_search_again", "Ripetere la ricerca degli aggiornamenti.")
            self._require_update_channel(channel)
            if result.offer is not None:
                token = uuid.uuid4().hex
                self._update_offers[token] = (client, result.offer, channel)
                output["offer_id"] = token
        return output

    @contextmanager
    def _update_operation(self, *, install: _InstallAttempt | None = None):
        # Admission is atomic with analysis_start. A successful handoff also
        # keeps this session closed to submissions until the native host exits.
        with self._lock:
            if self._update_busy or self._handoff_pending:
                raise DesktopMessageError("handoff_pending", "Aggiornamento già in corso.")
            if self._submitting or self.jobs.active()["active"]:
                raise DesktopMessageError("update_after_run", "Attendere il termine dell’analisi prima dell’aggiornamento.")
            self._update_busy = True
        try:
            with ExitStack() as lease:
                lease.enter_context(update_session())
                yield lease
        except ResourceLockBusy as exc:
            if install is not None:
                install.error_code = "update_runtime_busy"
            raise DesktopMessageError("update_runtime_busy", str(exc)) from exc
        except DesktopMessageError as exc:
            if install is not None:
                install.error_code = exc.code
            raise
        finally:
            with self._lock:
                # A status reader sees either the running operation or its final
                # result after the lease has been released or transferred.
                if install is not None:
                    self._last_install = install
                self._update_busy = False

    def updates_download(self, offer_id: str) -> dict:
        with self._update_operation():
            with self._lock:
                client, offer = self._current_offer(offer_id)
            from newpat.update_handoff import update_cache_directory
            downloaded = download_in_session(client, offer, update_cache_directory(self.layout.project_dir) / offer.version)
            with self._lock:
                self._current_offer(offer_id)
                self._downloads[offer_id] = downloaded
            return {"offer_id": offer_id, "status": "verified", "path": str(downloaded),
                    "offer": asdict(offer)}

    def _recheck_download(self, offer_id, downloaded):
        # Hashing the package can take long enough for an offer to expire.
        with self._lock:
            self._current_offer(offer_id, downloaded=downloaded)

    def _revoke_download(self, offer_id, downloaded):
        with self._lock:
            self._current_offer(offer_id, downloaded=downloaded)
            del self._downloads[offer_id]
        return DesktopMessageError("update_package", "Pacchetto assente o modificato. Ripetere il download.")

    def _downloaded_update(self, offer_id: str):
        with self._lock:
            downloaded = self._downloads.get(offer_id)
            if downloaded is None:
                raise DesktopMessageError("update_download_first", "Scaricare e verificare l’aggiornamento prima di installarlo.")
            _, offer = self._current_offer(offer_id, downloaded=downloaded)
        if offer.asset.platform.startswith("darwin-"):
            from newpat.update_handoff import verify_downloaded_package
            try:
                package = verify_downloaded_package(offer, downloaded)
            except (OSError, NewPatError) as exc:
                raise self._revoke_download(offer_id, downloaded) from exc
            self._recheck_download(offer_id, downloaded)
            return offer, package
        return offer, downloaded

    def updates_reveal(self, offer_id: str) -> dict:
        with self._update_operation():
            offer, downloaded = self._downloaded_update(offer_id)
            if not offer.asset.platform.startswith("darwin-"):
                raise DesktopMessageError("update_package", "Il pacchetto macOS scaricato non è disponibile.")
            try:
                subprocess.run(["/usr/bin/open", "-R", str(downloaded)], check=True, timeout=15)
            except (OSError, subprocess.SubprocessError) as exc:
                raise DesktopMessageError("update_finder", "Impossibile mostrare il pacchetto nel Finder.") from exc
            return {"status": "revealed"}

    def updates_install(self, offer_id: str, confirmed: bool = False, attempt_id: str | None = None) -> dict:
        if confirmed is not True:
            raise DesktopMessageError("update_confirmation", "Confermare l’installazione dell’aggiornamento verificato.")
        attempt = _InstallAttempt(offer_id, attempt_id)
        with self._update_operation(install=attempt) as lease:
            attempt.result = self._install_verified(offer_id)
            if attempt.result["close_required"]:
                with self._lock:
                    self._handoff_pending = (attempt, lease.pop_all())
            return attempt.result

    def _install_verified(self, offer_id):
        from newpat.update_handoff import ManualInstallRequired, UpdatePackageError, begin_update
        offer, downloaded = self._downloaded_update(offer_id)
        if offer.asset.platform.startswith("darwin-"):
            return {"status": "manual_install", "path": str(downloaded), "close_required": False}
        try:
            started = begin_update(offer, downloaded, self.layout.project_dir,
                                   before_handoff=lambda: self._recheck_download(offer_id, downloaded))
        except ManualInstallRequired as exc:
            return {"status": "manual_install", "command": exc.command,
                    "reason": exc.reason, "close_required": False}
        except UpdatePackageError as exc:
            raise self._revoke_download(offer_id, downloaded) from exc
        return {"status": "handoff_started" if started else "not_started", "close_required": bool(started)}

    def updates_handoff_status(self, offer_id: str, attempt_id: str | None = None) -> dict:
        """Observe an install without starting a second worker or releasing its lease."""
        with self._lock:
            if self._update_busy:
                return {"status": "preparing_install", "close_required": False}
            pending = self._handoff_pending
            if (pending is not None and pending[0].offer_id == offer_id
                    and (attempt_id is None or pending[0].attempt_id == attempt_id)):
                return {"status": "handoff_started", "close_required": True}
            previous = self._last_install
            result = {"status": "not_started", "close_required": False}
            if previous and (previous.offer_id, previous.attempt_id) == (offer_id, attempt_id):
                if previous.error_code:
                    result["error_code"] = previous.error_code
                elif previous.result and previous.result["status"] == "manual_install":
                    return dict(previous.result)
            return result

    def release_handoff(self):
        """Finish update activity only when this window has actually closed."""
        self._update_transfer.close()
        with self._lock:
            pending, self._handoff_pending = self._handoff_pending, None
        if pending:
            _, lease = pending
            lease.close()
