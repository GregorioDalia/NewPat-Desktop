"""Asynchronous desktop jobs around the existing runner, with owned cancellation."""
from __future__ import annotations

from collections import OrderedDict, deque
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
import json
from itertools import islice
from pathlib import Path
import threading
import time
import uuid

from newpat.environment import setting
from newpat.errors import DesktopMessageError, RuntimeInterruptedError, ValidationError, run_error_record
from newpat.experiments.index_session import IndexSession
from newpat.experiments.options import MIN_MEMORY_MIB
from newpat.experiments.progress import ProgressSnapshot
from newpat.experiments.recovery import cleanup_confirmed, cleanup_targets, reconcile_run
from newpat.experiments.tracking import read_run_status
from newpat.experiments.workflows import Workflows
from newpat.resources import fixed_execution_budget
from newpat.run_report import read_dnp_access
from newpat.desktop.admission import CoordinatedComposeRunner, DesktopAdmission
from newpat.desktop.calling_review import draft_digest
from newpat.desktop.plan import PreparedAnalysis

_TERMINAL = {"succeeded", "failed", "interrupted", "planned"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _preparation_limit(snapshot: dict) -> int:
    budget = fixed_execution_budget(snapshot)
    if budget["cpu_limit"] is None or budget["memory_budget_mib"] is None:
        return 1
    # Hashes and runtime probes share storage. Add one simultaneous preparer
    # per doubling of capacity, using the minimum container limit as a unit.
    lanes = min(budget["worker_ceiling"], budget["memory_budget_mib"] // MIN_MEMORY_MIB)
    return max(1, lanes.bit_length())


class Job:
    def __init__(self, prepared: PreparedAnalysis, manager: JobManager | None = None):
        self.id = uuid.uuid4().hex
        self.prepared = prepared
        self.name = prepared.draft["name"]
        self.status = "starting"
        self.created_at = _now()
        self.started_monotonic = time.monotonic()
        self.queue_seconds = None
        self.finished_at = None
        self.run_dir: Path | None = None
        self.run_uuid: str | None = None
        self.progress = None
        self.dnp_acquisitions = {}
        self.error: dict[str, str] | None = None
        self.persistence_error = None
        self.log_error = None
        self.admission_warning = False
        self.logs = deque(maxlen=250)
        self.log_revision = 0
        self.events = deque(maxlen=5)
        self.event_revision = 0
        labels = [sample["id"] for sample in prepared.draft.get("samples", [])]
        if prepared.draft.get("fetal_sex"):
            labels.append(prepared.draft["fetal_sex"]["id"])
        self.sample_labels = tuple(dict.fromkeys(labels))
        self.cancel_event = threading.Event()
        self.admission_wakeup = threading.Event()
        self.done = threading.Event()
        self.lock = threading.RLock()
        self.runner = None
        self.thread = None
        self._manager = manager
        self.reservation: ExitStack | None = None

    def admission_ready(self, snapshot: dict | None = None) -> None:
        if self._manager is not None:
            self._manager.preparation_finished(self.id, snapshot)

    def queued_siblings(self) -> int:
        return self._manager.waiting_to_prepare() if self._manager is not None else 0

    def snapshot(self, *, include_logs=True) -> dict:
        with self.lock:
            status = "finalizing" if self.status in _TERMINAL and not self.done.is_set() else self.status
            error = self.error or {}
            # During preparation only the runner knows when run.json has been published.
            run_dir = self.run_dir or getattr(self.runner, "last_run_dir", None)
            return {"id": self.id, "name": self.name, "status": status,
                    "created_at": self.created_at, "finished_at": self.finished_at,
                    "run_id": run_dir.name if run_dir else None,
                    "run_uuid": self.run_uuid or getattr(self.runner, "running_uuid", None),
                    "results_root": str(self.prepared.layout.runs_dir),
                    "review_after_calling": self.prepared.draft.get("review_after_calling", False),
                    "progress": deepcopy(self.progress),
                    "error": error.get("message") or error.get("type") or self.persistence_error,
                    "error_code": error.get("code"), "error_filename": error.get("filename"),
                    "persistence_error": self.persistence_error,
                    "log_error": self.log_error,
                    "admission_warning": self.admission_warning,
                    "dnp_acquisitions": list(self.dnp_acquisitions.values()),
                    "log_revision": self.log_revision, "event_revision": self.event_revision,
                    "events": list(self.events), "sample_count": len(self.sample_labels),
                    "only_sample": self.sample_labels[0] if len(self.sample_labels) == 1 else None,
                    **({"logs": list(self.logs)} if include_logs else {}),
                    "cancel_requested": self.cancel_event.is_set()}

    def log_since(self, after: int) -> dict:
        with self.lock:
            first = self.log_revision - len(self.logs)
            reset = after < first or after > self.log_revision
            start = 0 if reset else after - first
            return {"lines": list(islice(self.logs, start, None)), "reset": reset,
                    "revision": self.log_revision, "limit": self.logs.maxlen}

    def log(self, text: str) -> None:
        with self.lock:
            for line in str(text).splitlines():
                self.logs.append(line[:4000])
                self.log_revision += 1

    def _record_dnp_access(self):
        if self.run_dir is None:
            return
        for step in self.prepared.preview["steps"]:
            step_id = step["id"]
            if step["workflow"] == "dnp-call" and step_id not in self.dnp_acquisitions:
                decision = read_dnp_access(self.run_dir, step_id)
                if decision is not None:
                    self.dnp_acquisitions[step_id] = decision

    def progressed(self, progress) -> None:
        with self.lock:
            self.progress = asdict(progress)
            if progress.phase:
                entry = {"phase": progress.phase, "workflow": progress.workflow,
                         "step_id": progress.step_id, "sample_ids": progress.sample_ids}
                if not self.events or entry != self.events[-1]["progress"]:
                    self.events.append({"at": _now(), "progress": entry})
                    self.event_revision += 1
                    if progress.workflow == "dnp-call":
                        self._record_dnp_access()

    def outcome(self, outcome) -> None:
        with self.lock:
            self.run_dir = Path(outcome.run_dir)
            self.run_uuid = outcome.run_id
            self.status = outcome.status
            self.persistence_error = getattr(outcome, "persistence_error", None)
            self.log_error = getattr(outcome, "log_error", None)
            self.error = getattr(outcome, "error", None)
            self._record_dnp_access()


class GuiRunner(CoordinatedComposeRunner):
    _startup_lock = threading.Lock()

    def __init__(self, prepared: PreparedAnalysis, job: Job):
        self.job = job
        super().__init__(prepared.layout, options=prepared.execution,
                         index_session=job._manager._index_session if job._manager is not None else None,
                         progress_callback=job.progressed, run_finished_callback=job.outcome,
                         queued_siblings=job.queued_siblings,
                         after_admission=self._admitted,
                         language=job.prepared.language)

        self._admission = DesktopAdmission(self._transport.metadata, job.id, wakeup=job.admission_wakeup)

    @property
    def running_uuid(self) -> str | None:
        # Preparation can already expose a result before record_run yields.
        record = self._record
        return record.data["run_id"] if record is not None else None

    def _cancel_point(self) -> None:
        if self.job.cancel_event.is_set():
            raise KeyboardInterrupt("Analisi annullata dall’utente.")

    def _ensure_backend(self) -> None:
        if self.dry_run or self._backend_ready or self._transport.backend == "native":
            return super()._ensure_backend()
        # WSL and Lima startup helpers take bounded, exclusive runtime locks.
        # Wait locally for other GUI startups; release before scientific work.
        while not self._startup_lock.acquire(timeout=0.2):
            self._cancel_point()
        try:
            self._cancel_point()
            super()._ensure_backend()
        finally:
            self._startup_lock.release()

    def _write(self, text, *, terminal=True, log=True):
        self.job.log(text)
        # Preserve the native execution log without printing to a hidden console.
        with self._write_lock:
            if log and self._log is not None:
                self._log.write(str(text))
                self._log.flush()

    def _preparation_progress(self, phase, completed=None, total=None):
        self.job.progressed(ProgressSnapshot(
            status="running", elapsed_seconds=max(0, time.monotonic() - self.job.started_monotonic),
            phase=phase, sample_ids=(), completed=completed, total=total,
            unit="bytes" if total is not None else None))

    def _prepare_runtime(self):
        self._cancel_point()
        self._preparation_progress("preparing-runtime")
        result = super()._prepare_runtime()
        self._cancel_point()
        return result

    def _describe_bundled_engine(self):
        self._cancel_point()
        self._preparation_progress("verifying-engine")
        result = super()._describe_bundled_engine()
        self._cancel_point()
        return result

    def _admitted(self):
        data = self._record.data
        timing = data["concurrent_execution"]
        timing["submission_to_admission_seconds"] = time.monotonic() - self.job.started_monotonic
        if self.job.queue_seconds is not None:
            timing["desktop_queue_seconds"] = self.job.queue_seconds
        self.job.admission_ready(data["resource_snapshot"])

    def _queue_snapshot(self, cpus):
        self._cancel_point()
        manager = self.job._manager
        return manager.queue_snapshot(cpus) if manager is not None else super()._queue_snapshot(cpus)

    def _wait_for_admission(self, first_wait):
        if first_wait:
            self._preparation_progress("waiting-for-resources")
        self._cancel_point()
        self._admission.wait_for_change()
        self._cancel_point()

    def _hash_progress(self, path, completed, total):
        self._cancel_point()
        self._preparation_progress("checking-inputs", completed, total)
        super()._hash_progress(path, completed, total)

    def _verify_inputs(self, phase):
        super()._verify_inputs(phase)
        if phase == "before_execution":
            # The final native daemon check can outlast a stop request.
            self._cancel_point()

    def _start_command(self, stage):
        # Serialize just the final decision and process creation with cancel().
        # Keep disk writes and the potentially slow engine probes outside the lock.
        with self.job.lock:
            if self.job.cancel_event.is_set():
                # The intent to launch was already journaled. No container was
                # started, so the reservation can be released without a probe.
                stage["started_at"] = None
                self._cancel_point()
            return super()._start_command(stage)

    def _command_failed(self):
        with self.job.lock:
            if not self.job.cancel_event.is_set():
                self.job.status = "finalizing"

    def _finalize_status(self, record, status):
        # The last input hash is still cancellable. Once a terminal result is
        # chosen, reject later stop requests while its report is being written.
        with self.job.lock:
            if status in {"planned", "succeeded"}:
                self._cancel_point()
            self.job.status = "finalizing"
        # Input rechecks and receipt creation can involve slow storage.
        return super()._finalize_status(record, status)

    @contextmanager
    def record_run(self, run_dir, *, parameters, **kwargs):
        gui = {"schema_version": 1, "name": self.job.name,
               "draft": deepcopy(self.job.prepared.draft),
               "execution": self.options.as_dict(),
               "scientific_settings": deepcopy(self.job.prepared.preview["effective_settings"])}
        with (Path(run_dir) / "gui.json").open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(gui, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write("\n")
        # Bind the whole sidecar to the receipt without requiring its presence
        # for reports. Retain the reviewed title even after a partial restore.
        snapshot = {"name": gui["name"], "sha256": draft_digest(gui)}
        # Keep a declaration separate from a detection on imported lists.
        assembly = {key: gui["draft"][key] for key in ("custom_panel_assembly", "detected_panel_assembly")
                    if gui["draft"].get(key)}
        parameters = {**parameters, **assembly, "gui_snapshot": snapshot}
        with super().record_run(run_dir, parameters=parameters, **kwargs) as record:
            with self.job.lock:
                self.job.run_dir = record.run_dir
                self.job.run_uuid = record.data["run_id"]
            self._cancel_point()
            self.job.prepared.assert_inputs_unchanged()
            yield record
            self._cancel_point()

    def run(self, *args, **kwargs):
        self._cancel_point()
        try:
            result = super().run(*args, **kwargs)
        except Exception as exc:
            # Positive Docker evidence takes precedence even if a stop request
            # was in flight before the client reported its exit.
            if getattr(exc, "code", None) == "oom_confirmed":
                raise
            # Stopping the positively identified container unblocks stdout. Keep
            # the same interrupted status as the CLI's KeyboardInterrupt path.
            self._cancel_point()
            raise
        self._cancel_point()
        return result


class JobManager:
    def __init__(self, *, runner_factory=GuiRunner, workflows_factory=Workflows,
                 reconcile=reconcile_run):
        self._index_session = IndexSession() if setting("EXPERIMENTAL_INDEX_REUSE") == "1" else None
        self._runner_factory = runner_factory
        self._workflows_factory = workflows_factory
        self._reconcile = reconcile
        self._jobs: dict[str, Job] = {}
        self._pending: OrderedDict[str, Job] = OrderedDict()
        self._preparing: set[str] = set()
        self._preparation_slots = 1
        self._finished: OrderedDict[str, None] = OrderedDict()
        self._lock = threading.RLock()
        self._closed = False
        self._stopping = False
        self._generation = 0

    def list(self, include_logs: bool = True) -> list[dict]:
        if type(include_logs) is not bool:
            raise ValidationError("Opzione registro non valida.")
        with self._lock:
            return [job.snapshot(include_logs=include_logs) for job in reversed(list(self._jobs.values()))]

    def active(self) -> dict:
        # The core may report its final status while it is still persisting the
        # report and closing resources. Wait for the worker's completion event.
        with self._lock:
            jobs = [job.snapshot(include_logs=False) for job in self._jobs.values() if not job.done.is_set()]
        return {"active": bool(jobs), "jobs": jobs}

    def stop_accepting(self) -> None:
        """Reject in-flight submissions once the native host is gone."""
        with self._lock:
            self._closed = True
            if self._index_session is not None and len(self._finished) == len(self._jobs):
                self._index_session.close()

    def close_if_idle(self) -> tuple[str, ...]:
        """Seal this session against submissions or return the jobs preventing closure."""
        with self._lock:
            active = tuple(job.id for job in self._jobs.values() if not job.done.is_set())
            if not active:
                # The native window can close while an RPC is still verifying
                # files. Commit the decision under the same lock as submission.
                self.stop_accepting()
            return active

    def cancel_for_close(self) -> bool:
        """Cancel the jobs present at confirmation and report whether it is safe to close."""
        with self._lock:
            # The native prompt may have been open for a long time. Refresh the
            # snapshot and stop the queue under the same lock as dispatch.
            self._generation += 1
            pending = self.close_if_idle()
            self._stopping = bool(pending)
            failure = None
            for job_id in pending:
                try:
                    self.cancel(job_id)
                except ValidationError as exc:
                    # A stop worker may fail to start. Still cancel every other job.
                    failure = exc
            if failure is not None:
                raise failure
            return not self.close_if_idle()

    def submission_generation(self, expected: int | None = None) -> int:
        """Invalidate in-flight file checks even when the stop completes before they do."""
        with self._lock:
            if self._closed or self._stopping or (expected is not None and expected != self._generation):
                raise DesktopMessageError("session_closed", "NewPat è in chiusura. Analisi non avviata.")
            return self._generation

    def get(self, job_id: str) -> dict:
        return self._get(job_id).snapshot()

    def logs(self, job_id: str, after: int = 0) -> dict:
        if type(after) is not int or after < 0:
            raise ValidationError("Posizione nel registro non valida.")
        return self._get(job_id).log_since(after)

    def _get(self, job_id: str) -> Job:
        if not isinstance(job_id, str):
            raise ValidationError("Identificativo dell’attività non valido.")
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise ValidationError("Attività non trovata in questa sessione.")
        return job

    def start(self, prepared: PreparedAnalysis, *, generation: int | None = None,
              guard: AbstractContextManager | None = None, reservation: ExitStack | None = None) -> dict:
        if generation is None:
            generation = self.submission_generation()
        prepared.assert_inputs_unchanged()
        with (guard if guard is not None else nullcontext()), self._lock:
            self.submission_generation(generation)
            # Keep completed observations bounded; persisted run.json is the archive.
            while len(self._jobs) >= 100 and self._finished:
                job_id, _ = self._finished.popitem(last=False)
                del self._jobs[job_id]
            job = Job(prepared, self)
            # Transfer the preflight lock to the worker before publishing the job.
            if reservation is not None:
                job.reservation = reservation.pop_all()
            job.status = "queued"
            self._jobs[job.id] = job
            self._pending[job.id] = job
            self._dispatch()
        return job.snapshot()

    def waiting_to_prepare(self) -> int:
        with self._lock:
            return len(self._pending)

    def queue_snapshot(self, cpus):
        """Return anonymous backlog count and named requests without tickets."""
        with self._lock:
            count = len(self._pending)
            # If even the CPU lanes cannot cover all peers, _share uses
            # proportional shares. Keep large bursts constant-time here.
            if not count or count >= int(cpus or 0):
                return count, {}
            return 0, {key: job.prepared.execution for key, job in self._pending.items()}

    def preparation_finished(self, job_id: str, snapshot: dict | None = None) -> None:
        with self._lock:
            self._preparing.discard(job_id)
            if snapshot is not None:
                # The runner has measured the live VM for its own admission.
                # Reuse that observation without a probe on the submission RPC.
                self._preparation_slots = _preparation_limit(snapshot)
            self._dispatch()

    def _dispatch(self) -> None:
        while self._pending and len(self._preparing) < self._preparation_slots:
            job_id, job = self._pending.popitem(last=False)
            job.thread = threading.Thread(target=self._execute, args=(job,),
                                          name="newpat-analysis-" + job.id[:8], daemon=False)
            self._preparing.add(job_id)
            try:
                job.thread.start()
            except RuntimeError as exc:
                job.thread = None
                self._preparing.discard(job_id)
                if any(other.thread is not None and not other.done.is_set() for other in self._jobs.values()):
                    self._pending[job_id] = job
                    self._pending.move_to_end(job_id, last=False)
                    return  # Retry on the next admission or completion.
                with job.lock:
                    job.status = "failed"
                    job.error = {"code": "start_failed", "message": str(exc)}
                    self._mark_finished(job)

    def _mark_finished(self, job: Job) -> None:
        # Called with both the manager and job locks held.
        job.finished_at = _now()
        self._finished[job.id] = None
        if job.reservation is not None:
            try:
                job.reservation.close()
            except OSError:
                job.admission_warning = True
            job.reservation = None
        job.done.set()
        if len(self._finished) == len(self._jobs):
            self._stopping = False
            if self._closed and self._index_session is not None:
                self._index_session.close()
            # Maintenance can resize or replace the VM between bursts.
            self._preparation_slots = 1

    def finished_for(self, path: Path, run_uuid: str | None) -> str | None:
        if not run_uuid:
            return None
        with self._lock:
            return next((job.id for job in self._jobs.values()
                         if job.done.is_set() and job.run_dir == path and job.run_uuid == run_uuid), None)

    def discard(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                if not job.done.is_set():
                    raise ValidationError("Attendere la fine dell’esperimento prima di rimuovere la scheda.")
                self._finished.pop(job_id, None)
                del self._jobs[job_id]

    def _execute(self, job: Job) -> None:
        try:
            job.queue_seconds = time.monotonic() - job.started_monotonic
            if job.cancel_event.is_set():
                raise KeyboardInterrupt("Analisi annullata prima dell’avvio.")
            with job.lock:
                if not job.cancel_event.is_set():
                    job.status = "starting"
            job.progressed(ProgressSnapshot(
                status="starting", elapsed_seconds=time.monotonic() - job.started_monotonic,
                phase="checking-inputs", sample_ids=()))
            job.prepared.assert_inputs_unchanged()
            runner = self._runner_factory(job.prepared, job)
            with job.lock:
                job.runner = runner
                if job.cancel_event.is_set():
                    raise KeyboardInterrupt("Analisi annullata prima dell’avvio.")
                job.status = "running"
            workflows = self._workflows_factory(job.prepared.layout, runner,
                                                job.prepared.scientific_settings)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            run_dir = workflows.analyze(caller=job.prepared.draft["caller"], analyses=[],
                                        run_name=f"analysis-{stamp}-{job.id[:8]}",
                                        **deepcopy(job.prepared.inputs))
            with job.lock:
                job.run_dir = Path(run_dir)
                # The runner callback has the verified, persisted outcome.
                # Only runners without that callback need a fresh disk read.
                if job.status not in _TERMINAL:
                    job.status = read_run_status(job.run_dir)
                if job.status not in _TERMINAL:
                    job.status = "failed"
                    job.error = {"code": "unverified",
                                 "message": "Il risultato finale non è verificabile: consultare il registro dell’esperimento."}
        except (KeyboardInterrupt, Exception) as exc:
            with job.lock:
                # The final callback has the original cause and status even when a
                # failed run.json write wraps the exception raised by the runner.
                if not job.persistence_error:
                    interrupted = isinstance(exc, (KeyboardInterrupt, RuntimeInterruptedError))
                    job.status = "interrupted" if interrupted else "failed"
                    job.error = run_error_record(exc)
        finally:
            with self._lock:
                with job.lock:
                    if job.runner is not None and job.runner.last_run_dir is not None:
                        job.run_dir = job.runner.last_run_dir
                    job.admission_warning = getattr(job.runner, "admission_warning", False) is True
                    self._mark_finished(job)
                self.preparation_finished(job.id)

    def cancel(self, job_id: str) -> dict:
        with self._lock:
            job = self._get(job_id)
            if self._pending.pop(job_id, None) is not None:
                with job.lock:
                    job.cancel_event.set()
                    job.status = "interrupted"
                    self._mark_finished(job)
                return job.snapshot()
        with job.lock:
            if job.status == "finalizing" or job.status in _TERMINAL:
                return job.snapshot()
            if job.cancel_event.is_set():
                return job.snapshot()
            # Publish the request only after the stop worker has started.
            # The worker reads the job under this same lock. A failed start
            # therefore leaves the running job visible and cancellable.
            try:
                threading.Thread(target=self._stop_owned, args=(job,),
                                 name="newpat-stop-" + job.id[:8], daemon=True).start()
            except (RuntimeError, OSError) as exc:
                raise DesktopMessageError(
                    "stop_start_failed", "Impossibile avviare l’arresto dell’esperimento. Riprova."
                ) from exc
            job.cancel_event.set()
            job.admission_wakeup.set()
            job.status = "cancel_requested"
            job.log("Annullamento richiesto: attendo l’arresto sicuro e il salvataggio dei risultati disponibili.")
        return job.snapshot()

    def _stop_owned(self, job: Job) -> None:
        last_message = None
        while not job.done.wait(0.5):
            with job.lock:
                runner, path = job.runner, job.run_dir
            if runner is None or path is None:
                continue
            try:
                # Core reconciliation verifies backend, run labels, immutable
                # container ID and image before touching any runtime process.
                observation = self._reconcile(runner, path, stop=False)
                if cleanup_targets(observation):
                    stopped = self._reconcile(runner, path, stop=True)
                    if cleanup_confirmed(stopped, allow_stopped=True):
                        return
                    message = "Il runtime non ha ancora confermato l’arresto; riprovo."
                    if message != last_message:
                        job.log(message)
                        last_message = message
            except Exception as exc:
                message = str(exc)
                if message != last_message:
                    job.log("Arresto in attesa di conferma del runtime: " + message)
                    last_message = message
            job.done.wait(1)

    def wait(self, job_id: str, timeout: float | None = None) -> dict:
        """For shutdown and tests; RPC uses nonblocking jobs.get instead."""
        job = self._get(job_id)
        job.done.wait(timeout)
        return job.snapshot()
