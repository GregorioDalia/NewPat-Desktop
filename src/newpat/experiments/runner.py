from __future__ import annotations

import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import threading
import sqlite3
import uuid
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Iterator, TextIO

from newpat import __version__
from newpat.environment import setting
from newpat.errors import InputValidationError, RuntimeExecutionError, RuntimeInterruptedError, ValidationError, run_error_record
from newpat.experiments.bam_indexes import finish_indexes
from newpat.experiments.diagnostics import (
    diagnose, inspect_container, observe_lima_failure, sampled_oom_kills, settle_oom_observation,
)
from newpat.experiments.engine_contract import (
    BUNDLED_WORKFLOW_INTERFACES, CALLER_OVERLAP_INTERFACE, PLAN_WORKFLOWS, validate_engine_description,
)
from newpat.experiments.mounts import InputMounts
from newpat.experiments.options import ExecutionOptions
from newpat.experiments.performance import ContainerPerformanceObserver
from newpat.experiments.progress import ProgressObserver, ProgressRenderer, ProgressSnapshot
from newpat.experiments.recovery import (
    _native_daemon_matches, command_stopped_by_user, incomplete_runs, ownership_labels, reconcile_run,
    reports_missing_container,
)
from newpat.experiments.tracking import (
    RunOutcome, RunRecord, file_evidence, project_evidence, utc_now, verify_input_evidence,
)
from newpat.experiments.transport import DockerTransport, cleanup_process_options
from newpat.processes import background_process_options
from newpat.paths import ProjectLayout
from newpat.validation.integrity import verify_sha256_manifest


@contextmanager
def _finish_cleanup() -> Iterator[None]:
    """Do not let a repeated Ctrl+C abandon a bounded stop or its evidence."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


class DockerComposeRunner:
    """Deliver command progress and the persisted run outcome to optional callbacks."""

    def __init__(
        self, layout: ProjectLayout, dry_run: bool = False, *,
        transport: DockerTransport | None = None,
        options: ExecutionOptions | None = None,
        progress_callback: Callable[[ProgressSnapshot], None] | None = None,
        run_finished_callback: Callable[[RunOutcome], None] | None = None,
    ) -> None:
        self.layout = layout
        self._progress_callback = progress_callback
        self._run_finished_callback = run_finished_callback
        self._write_lock = threading.RLock()
        self.dry_run = dry_run
        self.options = options if options is not None else ExecutionOptions()
        self._record: RunRecord | None = None
        self._log: TextIO | None = None
        self._image_id: str | None = None
        self._input_mounts_file: Path | None = None
        self._engine_compose_file: Path | None = None
        self._bundled_workflow: str | None = None
        self._transport = transport if transport is not None else DockerTransport.from_environment(
            dry_run=dry_run,
        )
        self._backend_ready = False
        self._producer_options = {}
        self.last_run_dir: Path | None = None
        self._scheduling_language = "it"
        self.admission_warning = False
        self._hash_progress_key: tuple[Path, int] | None = None

    @contextmanager
    def _analysis_session(self) -> Iterator[None]:
        if self.dry_run:
            yield
            return
        from newpat.resources import analysis_session
        # The resource manager shares this lock with VM reconfiguration.  The
        # lock is reentrant when record_run calls run in the same process.
        with analysis_session(self.layout):
            yield

    def _release_resources(self, stack: ExitStack) -> None:
        """Preserve the recorded outcome and any original error on release failure."""
        try:
            stack.close()
        except (OSError, RuntimeExecutionError, ValidationError) as exc:
            self.admission_warning = True
            warning = ("Could not confirm release of the resource reservation"
                       if self._scheduling_language == "en" else
                       "Rilascio della prenotazione delle risorse non confermato")
            with suppress(OSError, ValueError):
                self._write(f"{warning} ({type(exc).__name__}).\n", log=False)

    def _record_resource_snapshot(self) -> None:
        if self.dry_run or self._record is None:
            return
        try:
            from newpat.resources import ResourceManager
            self._record.data["resource_snapshot"] = ResourceManager(
                self._transport,
            ).snapshot(container_options=self.options)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError,
                RuntimeExecutionError, ValidationError) as exc:
            self._record.data["resource_snapshot"] = {
                "available": False, "reason": type(exc).__name__,
            }
            self._write("Risorse effettive non rilevate; l'analisi usa un processo e conserva i limiti configurati.\n")
        from newpat.resources import fixed_execution_budget
        self._record.data["resource_budget"] = fixed_execution_budget(
            self._record.data["resource_snapshot"], self.options,
        )
        self._record.save()

    def _log_failure(self, record: RunRecord, error: OSError) -> None:
        if "log_error" in record.data:
            return
        # A file exception may include a private path. Only retain its type and code.
        code = f", errno {error.errno}" if error.errno is not None else ""
        diagnostic = f"execution.log ({type(error).__name__}{code})"
        record.data["log_error"] = diagnostic
        with suppress(OSError):
            self._write(f"Registro tecnico incompleto: {diagnostic}.\n", log=False)

    @contextmanager
    def _execution_log(self, record: RunRecord) -> Iterator[None]:
        try:
            log = record.log_path.open("x", encoding="utf-8", newline="\n")
        except OSError as exc:
            self._log_failure(record, exc)
            raise
        self._log = log
        try:
            yield
        finally:
            self._log = None
            try:
                log.close()
            except OSError as exc:
                # A deferred flush must not replace a persisted result or its cause.
                self._log_failure(record, exc)

    def _final_message(self, record: RunRecord | None, text: str) -> None:
        """Only terminal diagnostics are optional. Earlier log errors still fail the run."""
        try:
            self._write(text)
        except OSError as exc:
            if record is not None:
                self._log_failure(record, exc)

    def _finalize_status(self, record: RunRecord, status: str) -> None:
        """Set the terminal status before saving run metadata and its report."""
        record.data["status"] = status
        if status == "planned":
            return
        try:
            # Even the inventory lookup can fail if a results volume goes
            # offline. Never replace the engine outcome with a receipt error.
            if status != "succeeded" and not self._check_partial_results(record):
                return
            if not self._bundled_workflow:
                return
            from newpat.experiments.result_receipts import receipt_database, record_receipt
            record.data["result_receipt"] = 1
            record_receipt(receipt_database(self.layout.data_dir), record.run_dir, record.data)
        except (OSError, ValueError, sqlite3.Error) as exc:
            self._final_message(record, f"Ricevuta di integrità non disponibile ({exc}). "
                                "Il referto richiede una nuova verifica.\n")

    def _write_run_report(self, record: RunRecord) -> None:
        try:
            from newpat.run_report import write_run_report
            record.data["report"] = write_run_report(record.run_dir)
            self._final_message(record, f"Resoconto: {record.run_dir / record.data['report']['summary']}\n")
        except Exception as exc:
            # A report failure must be visible, but must not change the outcome
            # of a completed scientific computation or replace its exception.
            record.data["report_error"] = {"type": type(exc).__name__, "message": str(exc)}
            self._final_message(record, "Resoconto leggibile non creato. "
                                "Risultati e run.json restano disponibili.\n")

    def _save_terminal_record(self, record: RunRecord, error: BaseException | None) -> None:
        try:
            record.save()
        except OSError:
            if not isinstance(error, KeyboardInterrupt):
                raise
            # A transient I/O failure during cancellation must not leave the
            # final run marked as running. Never retry the command itself.
            record.save()
            error.add_note("Stato finale salvato in run.json al secondo tentativo.")

    def _save_report_metadata(self, record: RunRecord) -> None:
        try:
            record.save()
        except (OSError, ValueError, TypeError) as exc:
            # The final scientific status was saved before this optional report
            # hook. A second metadata write must not replace that outcome.
            self._final_message(record, f"Metadati del resoconto non salvati ({type(exc).__name__}). "
                                "Consultare il run.json già presente.\n")

    def _write_sample_mapping(self, parameters: dict[str, Any]) -> None:
        from newpat.run_report import sample_rows
        rows = sample_rows({"parameters": parameters})
        if not rows:
            return
        self._write("Campioni: nomi originali e identificativi interni usati nei log tecnici.\n")
        for row in rows[:12]:
            # JSON quoting renders control characters harmlessly on terminals.
            original = json.dumps(row["original_name"], ensure_ascii=False)
            identifier = json.dumps(row["sample_id"], ensure_ascii=False)
            self._write(f"  {original}  [ID interno: {identifier}]\n")
        if len(rows) > 12:
            self._write(f"  Altri {len(rows) - 12} campioni: elenco completo nel resoconto del run.\n")

    def _base_command(self) -> list[str]:
        if self._engine_compose_file is not None:
            return ["docker", "compose", "-f", self._transport.host_path(self._engine_compose_file)]
        command = ["docker", "compose", "-f", self._transport.host_path(self.layout.compose_file)]
        if self._input_mounts_file is not None:
            command.extend(["-f", self._transport.host_path(self._input_mounts_file)])
        return command

    def _write_engine_compose(self, image: str) -> None:
        """Create an independent service; Compose overrides retain legacy mounts."""
        if self._record is None:
            raise RuntimeExecutionError("Il motore incorporato richiede un'esecuzione registrata.")
        run_dir = self._record.run_dir
        volumes = []
        if self._input_mounts_file is not None:
            document = json.loads(self._input_mounts_file.read_text(encoding="utf-8"))
            volumes.extend(document["services"]["scientific"]["volumes"])
        volumes.append({
            "type": "bind", "source": self._transport.host_path(run_dir).replace("$", "$$"),
            "target": str(self.layout.container_path(run_dir)).replace("$", "$$"),
            "read_only": False, "bind": {"create_host_path": False},
        })
        # No source means an isolated anonymous volume in this Docker daemon.
        # It is removed with the owned container after diagnostics are retained.
        volumes.append({"type": "volume", "target": "/scratch", "read_only": False})
        service = {
            "image": image,
            "user": "${NEWPAT_UID:-0}:${NEWPAT_GID:-0}",
            "read_only": True, "network_mode": "none",
            "tmpfs": ["/tmp:rw,nosuid,nodev,size=128m"],
            "working_dir": str(self.layout.container_path(run_dir / "work")),
            "volumes": volumes,
            "environment": {"HOME": "/tmp", "TMPDIR": "/tmp", "LANG": "C.UTF-8",
                            "LC_ALL": "C.UTF-8", "TZ": "Europe/Rome",
                            "NEWPAT_SCRATCH_ROOT": "/scratch"},
        }
        service["environment"].update({
            "NEWPAT_EXECUTION_MODE": self.options.execution_mode,
            "NEWPAT_DNP_BLOCK_BYTES": str(self.options.dnp_block_mib * 1024 * 1024),
            "NEWPAT_DNP_BLOCK_LOCI": str(self.options.dnp_block_loci),
            "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
            "VECLIB_MAXIMUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1", "BLIS_NUM_THREADS": "1",
            "VROOM_THREADS": "1",
        })
        if not self.dry_run:
            from newpat.resources import fixed_execution_budget
            budget = self._record.data.get("resource_budget")
            if budget is None:
                budget = fixed_execution_budget(self._record.data.get("resource_snapshot", {}), self.options)
                self._record.data["resource_budget"] = budget
            service["environment"]["NEWPAT_FIXED_RESOURCE_BUDGET"] = json.dumps(
                budget, ensure_ascii=True, allow_nan=False, separators=(",", ":"),
            )
            if setting("BENCHMARK_PANEL_CHECK") == "1":
                service["environment"]["NEWPAT_BENCHMARK_PANEL_CHECK"] = "1"
            trial = setting("EXPERIMENTAL_CALLER_OVERLAP") == "1"
            measure = setting("CALLER_BENCHMARK") == "1"
            if trial or measure:
                steps = self._record.data.get("parameters", {}).get("plan", {}).get("steps", ())
                if {"dnp-call", "snp-call"}.issubset(step["workflow"] for step in steps):
                    engine = self._record.data["runtime"]["engine"]
                    if engine.get("experimental_caller_overlap") == CALLER_OVERLAP_INTERFACE:
                        if trial:
                            service["environment"]["NEWPAT_EXPERIMENTAL_CALLER_OVERLAP"] = "1"
                        if measure:
                            service["environment"]["NEWPAT_CALLER_BENCHMARK"] = "1"
                    elif trial:
                        self._write("Il motore installato non supporta l'esecuzione sperimentale simultanea "
                                    "di DNPcall e SNPcall. NewPat usa la pianificazione ordinaria.\n")
        for limit in ("max_workers", "dnp_pileup_workers", "dnp_r_workers"):
            value = getattr(self.options, limit)
            if value is not None:
                service["environment"]["NEWPAT_" + limit.upper()] = str(value)
        if self.options.cpus is not None:
            service["environment"]["NEWPAT_CPU_LIMIT"] = str(self.options.cpus)
        if self.options.memory_mb is not None:
            service["environment"]["NEWPAT_MEMORY_LIMIT_MIB"] = str(self.options.memory_mb)
        if self._transport.backend == "lima":
            from newpat.macos_runtime import scientific_platform
            service["platform"] = scientific_platform(platform.machine().lower())
        service.update(self.options.compose_limits())
        destination = run_dir / "work" / "engine-compose.json"
        with destination.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump({"name": "newpat", "services": {"scientific": service}}, handle,
                      ensure_ascii=False, indent=2)
            handle.write("\n")
        self._engine_compose_file = destination
        self._record.data["engine_compose"] = "work/engine-compose.json"
        self._record.save()

    def _hash_progress(self, path: Path, completed: int, total: int) -> None:
        if total <= 16 * 1024 * 1024:
            return
        percent = 100 if total == 0 else min(100, completed * 100 // total)
        bucket = percent // 10
        key = (path, bucket)
        if self._hash_progress_key != key:
            self._hash_progress_key = key
            self._write(f"Checksum SHA-256 {path.name}: {percent}% (Ctrl+C per annullare)\n")

    def _verify_inputs(self, phase: str) -> None:
        if self._record is None:
            return
        self._hash_progress_key = None
        # A stopped job's progress callback would immediately raise cancellation
        # again, even for an intact input of a completed step.
        progress = None if phase == "after_failure" else self._hash_progress
        for evidence in self._record.data["inputs"]:
            verify_input_evidence(evidence, progress=progress)
        self._record.data.setdefault("input_verifications", []).append({
            "phase": phase, "verified_at": utc_now(),
            "hashed_inputs": sum(item.get("sha256") is not None
                                 for item in self._record.data["inputs"]),
            "metadata_only_inputs": sum(item.get("sha256") is None
                                        for item in self._record.data["inputs"]),
        })
        if phase != "after_failure":
            self._record.save()

    def _check_partial_results(self, record: RunRecord) -> bool:
        """Check provenance and return whether there is an inventory to seal."""
        error = record.data["error"]
        if error.get("code") == "unverified":
            return False  # Do not retry sealing an inventory that just failed verification.
        if error.get("code") in ("input_changed", "input_unavailable"):
            record.data["input_verification_error"] = error
        if (not self._bundled_workflow or self.dry_run
                or not (record.run_dir / "output/workflow/workflow-state.json").is_file()):
            return False
        if ("input_verification_error" in record.data
                or any(item["phase"] == "after_execution" for item in record.data.get("input_verifications", []))):
            return True
        try:
            self._verify_inputs("after_failure")
        except Exception as exc:
            # Keep the original execution error and the provenance failure separately.
            record.data["input_verification_error"] = run_error_record(exc)
            self._final_message(record, f"Verifica finale degli input non riuscita: {exc}\n")
        return True

    def reconcile_run(self, run_dir: Path, *, stop: bool = False) -> dict[str, Any]:
        if self.dry_run:
            raise ValidationError("La verifica delle esecuzioni richiede il runtime; rimuovere --dry-run.")
        if stop:
            with _finish_cleanup():
                return reconcile_run(self, run_dir, stop=True)
        return reconcile_run(self, run_dir, stop=stop)

    def incomplete_runs(self) -> list[dict[str, Any]]:
        if self.dry_run:
            raise ValidationError("La verifica delle esecuzioni richiede il runtime; rimuovere --dry-run.")
        return incomplete_runs(self)

    _validate_engine_description = staticmethod(validate_engine_description)

    def _probe_image(self, *command: str) -> str:
        """Check the pinned image without mounting client or experiment files."""
        if self._image_id is None:
            raise RuntimeExecutionError("Il runtime incorporato non è stato preparato.",
                                        code="runtime_unavailable")
        probe_name = "newpat-probe-" + uuid.uuid4().hex
        return self._capture([
            "docker", "run", "--rm", "--pull=never", "--name", probe_name,
            "--network", "none", "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m",
            "--env", "HOME=/tmp", "--env", "TMPDIR=/tmp", self._image_id, *command,
        ], container_name=probe_name)

    def _describe_bundled_engine(self) -> dict[str, Any]:
        try:
            output = self._probe_image("python3", "/opt/newpat/engine/main.py", "describe", "--json")
            description = json.loads(output)
        except (RuntimeExecutionError, ValueError, RecursionError) as exc:
            if getattr(exc, "code", None):
                raise
            raise RuntimeExecutionError(
                "Verifica del motore scientifico incorporato fallita. "
                "Usare un runtime costruito per questa versione di NewPat."
                + (" Consultare execution.log per i dettagli." if self._record else ""),
                code="runtime_check_failed",
            ) from exc
        verified = self._validate_engine_description(
            description, self._bundled_workflow,
        )
        if (self._record and any("index" in item for item in
                self._record.data.get("parameters", {}).get("plan", {}).get("samples", ()))
                and verified.get("alignment_indexes") != "verified-bai-v1"):
            raise RuntimeExecutionError("Il runtime installato non supporta la scelta degli indici BAM. Aggiornalo prima di avviare.")
        if self.options.dnp_pileup_workers is not None or self.options.dnp_r_workers is not None:
            plan = self._record.data.get("parameters", {}).get("plan", {}) if self._record else {}
            runs_dnp = (any(step.get("workflow") == "dnp-call" for step in plan["steps"]) if "steps" in plan
                        else self._bundled_workflow == "dnp-call" or
                        "dnp-call" in PLAN_WORKFLOWS.get(self._bundled_workflow, ()))
            if runs_dnp and verified["parallel_execution"].get("dnp_phase_worker_limits") is not True:
                raise RuntimeExecutionError(
                    "Il motore installato non supporta i limiti separati per pileup e calcolo R dei DNP. "
                    "Aggiornare il motore o ripristinare la selezione automatica delle due fasi.")
        if self.options.performance_diagnostics:
            capability = verified.get("performance_diagnostics")
            files = verified.get("preparation", {}).get("file_sha256", {})
            if (not isinstance(capability, dict)
                    or capability.get("interface") != "performance-diagnostics-v1"
                    or type(capability.get("schema_version")) is not int
                    or capability.get("schema_version") != 1
                    or "lib/newpat_scientific/performance.py" not in files):
                raise RuntimeExecutionError(
                    "La diagnostica prestazioni richiesta non e supportata dal motore scientifico. "
                    "Usare il runtime costruito per questa versione oppure disattivare la diagnostica."
                )
        if self._record:
            self._record.data["runtime"]["engine"] = verified
            self._record.save()
        return verified

    def _environment(self) -> dict[str, str]:
        environment = os.environ.copy()
        environment["NEWPAT_WORKSPACE_DIR"] = str(self.layout.workspace_dir)
        environment["NEWPAT_PROJECT_DIR"] = str(self.layout.project_dir)
        environment["NEWPAT_DATA_DIR"] = str(self.layout.data_dir)
        environment["NEWPAT_RUNS_DIR"] = str(self.layout.runs_dir)
        image = self._image_id or setting("RUNTIME_IMAGE")
        if image:
            environment["NEWPAT_RUNTIME_IMAGE"] = image
        if hasattr(os, "getuid") and hasattr(os, "getgid"):
            environment["NEWPAT_UID"] = str(os.getuid())
            environment["NEWPAT_GID"] = str(os.getgid())
        return environment

    def _write(self, text: str, *, terminal: bool = True, log: bool = True) -> None:
        with self._write_lock:
            if log and self._log is not None:
                self._log.write(text)
                self._log.flush()
            stdout = sys.stdout
            if not terminal or stdout is None:
                return
            try:
                stdout.write(text)
                stdout.flush()
            except UnicodeEncodeError:
                safe = text.encode(stdout.encoding or "utf-8", errors="replace").decode(
                    stdout.encoding or "utf-8"
                )
                stdout.write(safe)
                stdout.flush()

    def _capture(self, command: list[str], *, container_name: str | None = None) -> str:
        self._ensure_backend()
        return self._capture_process(
            self._transport.command(command, self._environment()), container_name=container_name,
        )

    def _ensure_backend(self) -> None:
        if self.dry_run or self._backend_ready:
            return
        command = self._transport.ensure_command()
        if command is not None:
            # The helper bounds both its startup lock and the daemon readiness wait.
            self._capture_process(command, timeout=420 if self._transport.backend == "lima" else 240)
        self._backend_ready = True

    def _capture_process(
        self, command: list[str], *, container_name: str | None = None, timeout: int = 90,
    ) -> str:
        check = {"argv": command, "started_at": utc_now(), "returncode": None}
        if self._record:
            self._record.data["checks"].append(check)
            self._record.save()
        self._write("$ " + subprocess.list2cmdline(command) + "\n", terminal=False)
        try:
            result = subprocess.run(
                command, cwd=self.layout.project_dir, env=self._environment(),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, check=False, stdin=subprocess.DEVNULL,
                **background_process_options(),
            )
            check["returncode"] = result.returncode
            self._write(result.stdout, terminal=result.returncode != 0)
            self._write(result.stderr, terminal=result.returncode != 0)
            if result.returncode:
                raise RuntimeExecutionError(
                    f"Controllo del runtime fallito (codice {result.returncode}). "
                    + self._transport.unavailable_message, code="runtime_check_failed",
                )
            return result.stdout.strip()
        except FileNotFoundError as exc:
            raise RuntimeExecutionError(self._transport.unavailable_message, code="runtime_unavailable") from exc
        except subprocess.TimeoutExpired as exc:
            raise RuntimeExecutionError(
                f"Il controllo del runtime ha superato {timeout} secondi. "
                + self._transport.unavailable_message, code="runtime_timeout",
            ) from exc
        finally:
            with _finish_cleanup():
                if container_name is not None and check["returncode"] != 0:
                    check["container_cleanup"] = self._stop_container(container_name)
                check["finished_at"] = utc_now()
                if self._record:
                    self._record.save()

    def _configured_image(self) -> str:
        base = ["docker", "compose", "-f", self._transport.host_path(self.layout.compose_file)]
        output = self._capture(base + ["config", "--format", "json"])
        try:
            image = json.loads(output)["services"]["scientific"]["image"]
            if not isinstance(image, str) or not image.strip() or "\0" in image:
                raise ValueError
            return image
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise RuntimeExecutionError(
                "Docker Compose non ha indicato un'immagine valida per il servizio scientifico.",
                code="runtime_check_failed",
            ) from exc

    def _inspect_image(self, image_name: str) -> tuple[str, str]:
        output = self._capture([
            "docker", "image", "inspect", image_name,
            "--format", '{"id":{{json .Id}},"os":{{json .Os}},"architecture":{{json .Architecture}}}',
        ])
        try:
            inspected = json.loads(output)
            image_id, image_os, architecture = inspected["id"], inspected["os"], inspected["architecture"]
            if not isinstance(architecture, str) or not architecture.strip():
                raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise RuntimeExecutionError(
                "Docker ha restituito metadati incompleti o non validi per l'immagine scientifica.",
                code="runtime_check_failed",
            ) from exc
        if image_os != "linux":
            raise RuntimeExecutionError("L'immagine scientifica deve essere Linux.", code="runtime_check_failed")
        if not isinstance(image_id, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise RuntimeExecutionError("Identità immutabile dell'immagine non valida.", code="runtime_check_failed")
        return image_id, architecture

    def _prepare_runtime(self) -> None:
        # A named context can be repointed to another daemon without changing
        # its name. Capture the native engine identity in the existing probe.
        native = self._transport.backend == "native"
        fields = "{{.OSType}} {{.ID}}" if native else "{{.OSType}}"
        os_type, _, daemon = self._capture(["docker", "info", "--format", fields]).partition(" ")
        if os_type != "linux":
            raise RuntimeExecutionError("Il runtime NewPat richiede Docker con container Linux.",
                                        code="runtime_check_failed")
        image_name = self._configured_image()
        image_id, architecture = self._inspect_image(image_name)
        self._image_id = image_id
        if self._record:
            self._record.data["runtime"] = {
                **self._transport.metadata,
                **({"docker_daemon_id": daemon} if native and daemon else {}),
                "requested_image": image_name, "image_id": image_id,
                "os": os_type, "architecture": architecture,
            }
            self._record.save()
        # Pin execution to this image ID; later changes to its tag cannot change this run.
        versions = self._probe_image(
            "sh", "-c",
            "set -e; Rscript -e 'cat(R.version.string, \"\\n\"); "
            "p <- c(\"argparse\",\"ComplexUpset\",\"dplyr\",\"ggplot2\",\"openxlsx\","
            "\"optparse\",\"patchwork\",\"purrr\",\"readr\",\"readxl\",\"stringr\","
            "\"tidyr\",\"tidyverse\"); "
            "for (x in p) cat(x, as.character(packageVersion(x)), \"\\n\")'; "
            "samtools --version",
        )
        if self._record:
            self._record.data["runtime"]["versions_output"] = versions
            self._record.save()
            self._write("Runtime scientifico pronto.\n")
        else:
            self._write(f"Runtime: {image_id} ({architecture})\n{versions}\n")

    @contextmanager
    def record_run(
        self, run_dir: Path, *, workflow: str, inputs: list[Path], parameters: dict[str, Any],
        mounts: InputMounts | None = None,
        bundled_workflow: str | None = None,
        full_hash_inputs: frozenset[Path] = frozenset(),
    ) -> Iterator[RunRecord]:
        if self._record is not None:
            raise RuntimeExecutionError("Questo runner sta già registrando un'esecuzione.")
        if (bundled_workflow is not None and bundled_workflow not in BUNDLED_WORKFLOW_INTERFACES
                and bundled_workflow not in PLAN_WORKFLOWS):
            raise ValidationError(f"Workflow incorporato non supportato: {bundled_workflow}")
        # A published "preparing" run must already be protected from stale
        # run recovery, even when acquiring the runtime lock was slow.
        lifetime = ExitStack()
        self.admission_warning = False
        self.last_run_dir = None
        try:
            lifetime.enter_context(self._analysis_session())
            record = RunRecord(run_dir, workflow, parameters, transport=self._transport.metadata)
        except BaseException:
            self._release_resources(lifetime)
            raise
        self.last_run_dir = run_dir
        self._record = record
        self._bundled_workflow = bundled_workflow
        # A wizard can reuse this runner after WSL has stopped between analyses.
        self._backend_ready = False
        finalized = False
        persistence_error = None
        execution_error = None
        try:
            with ExitStack() as logs:
                try:
                    # The initial run record already exists. Opening the log
                    # must go through the same failure path as other setup.
                    logs.enter_context(self._execution_log(record))
                    self._write(f"NewPat {workflow}: {run_dir}\n")
                    self._write_sample_mapping(parameters)
                    for choice in parameters.get("alignment_indexes", ()):
                        self._write("BAM " + json.dumps(choice, ensure_ascii=False) + "\n")
                    self.layout.ensure_storage_dirs()
                    record.data["execution_options"] = self.options.as_dict()
                    self._hash_progress_key = None
                    record.data["inputs"] = [file_evidence(
                        path, mode="full" if path in full_hash_inputs else self.options.input_hashes,
                        progress=self._hash_progress,
                    ) for path in inputs]
                    record.data["input_hash_limit_bytes"] = (
                        None if self.options.input_hashes == "full" else record.data["input_hash_limit_bytes"]
                    )
                    if parameters.get("parallel"):
                        self._write(
                            "Il parametro DNPcall --parallel e' mantenuto per compatibilita'. "
                            "Modalita' e massimo di processi sono definiti dalle opzioni di esecuzione; "
                            "il budget automatico rispetta le risorse CPU e RAM disponibili.\n"
                        )
                    record.data["source"] = project_evidence(self.layout.project_dir)
                    if bundled_workflow is not None:
                        record.data["source"]["role"] = "client"
                        record.data["bundled_workflow"] = bundled_workflow
                    record.data["input_mounts"] = []
                    if mounts is not None:
                        if mounts.layout != self.layout:
                            raise ValidationError("I mount appartengono a un altro workspace.")
                        mount_file = run_dir / "work" / "input-mounts.json"
                        mounts.write_override(mount_file, source_path=self._transport.host_path)
                        self._input_mounts_file = mount_file
                        record.data["input_mounts"] = mounts.mappings
                        if mounts.fasta_validation_seconds is not None:
                            record.data["host_reference_check_seconds"] = mounts.fasta_validation_seconds
                        key = "input_mount_manifest" if bundled_workflow else "compose_override"
                        record.data[key] = "work/input-mounts.json"
                    record.save()
                    if bundled_workflow is None:
                        verify_sha256_manifest(self.layout.project_dir / "scientific" / "SHA256SUMS")
                    if not self.dry_run:
                        self._prepare_runtime()
                        self._record_resource_snapshot()
                    if bundled_workflow is not None:
                        if self.dry_run:
                            record.data["engine_verification"] = "not_run_dry_run"
                            image = f"${{NEWPAT_RUNTIME_IMAGE:-newpat-scientific-runtime:{__version__}}}"
                        else:
                            self._describe_bundled_engine()
                            record.data["engine_verification"] = "verified"
                            image = self._image_id
                            if not isinstance(image, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", image) is None:
                                raise RuntimeExecutionError("Identità immutabile dell'immagine non valida.")
                        self._write_engine_compose(image)
                    record.data["status"] = "planned" if self.dry_run else "running"
                    if bundled_workflow and not self.dry_run:
                        record.data["result_receipt"] = 1
                    record.save()
                    yield record
                    self._verify_inputs("after_execution")
                    if not self.dry_run:
                        finish_indexes(record, lambda text: self._final_message(record, text), success=True)
                    self._finalize_status(record, "planned" if self.dry_run else "succeeded")
                except BaseException as exc:
                    execution_error = exc
                    with _finish_cleanup():
                        status = "interrupted" if isinstance(exc, (KeyboardInterrupt, SystemExit, RuntimeInterruptedError)) else "failed"
                        if not self.dry_run:
                            finish_indexes(record, lambda text: self._final_message(record, text), success=False)
                        if status == "failed":
                            for choice in parameters.get("alignment_indexes", ()):
                                if choice.get("verification") == "failed":
                                    sid = choice["sample_id"]
                                    execution_error = InputValidationError(
                                        "unverified_bai", f"{sid} · BAI non verificabile. Scegli un altro BAI "
                                        "o crea un nuovo indice.", filename=sid)
                                    break
                        record.data["error"] = run_error_record(execution_error)
                        self._finalize_status(record, status)
                        self._final_message(record, f"{record.data['status']}: {type(exc).__name__}: {exc}\n")
                        if log_error := record.data.get("log_error"):
                            exc.add_note(log_error)
                    if execution_error is not exc:
                        raise execution_error from exc
                    raise
                else:
                    self._final_message(record, f"{record.data['status']}: {workflow}\n")
                finally:
                    with _finish_cleanup():
                        record.data["finished_at"] = utc_now()
                        try:
                            self._save_terminal_record(record, execution_error)
                        except OSError as save_error:
                            persistence_error = f"run.json: {save_error}"
                            if execution_error is None:
                                raise RuntimeExecutionError(persistence_error) from save_error
                            execution_error.add_note(persistence_error)
                            if isinstance(execution_error, Exception):
                                raise RuntimeExecutionError(f"{execution_error} ({persistence_error})") from execution_error
                            # Preserve interrupt semantics; the callback also carries the storage error.
                        else:
                            finalized = True
                            self._write_run_report(record)
        finally:
            try:
                with _finish_cleanup():
                    try:
                        if finalized:
                            # Include the log close diagnostic in the optional metadata write.
                            self._save_report_metadata(record)
                    finally:
                        self._release_resources(lifetime)
            finally:
                self._record = None
                self._image_id = None
                self._input_mounts_file = None
                self._engine_compose_file = None
                self._bundled_workflow = None
                self._backend_ready = False
            if (finalized or persistence_error) and self._run_finished_callback is not None:
                # Report the verified outcome we saved. Later loss of access
                # is an archive availability issue, not a second run outcome.
                status = record.data["status"] if finalized else (
                    "interrupted" if record.data["status"] == "interrupted" else "failed")
                outcome = RunOutcome(run_dir, record.data["run_id"], status, persistence_error,
                                     record.data["error"], record.data.get("log_error"))
                try:
                    self._run_finished_callback(outcome)
                except Exception:
                    # Presentation failures must not change a recorded outcome.
                    pass

    def run(
        self, command: Iterable[str | PurePosixPath], *, working_dir: PurePosixPath | None = None
    ) -> None:
        with self._analysis_session():
            self._run_command(command, working_dir=working_dir)

    def _start_command(self, stage):
        """Create the client at the point where a GUI cancellation must serialize."""
        return subprocess.Popen(
            stage["argv"], cwd=self.layout.project_dir, env=self._environment(),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            **background_process_options(), **self._producer_options,
        )

    def _command_failed(self) -> None:
        """Notify interactive runners before diagnostics and cleanup can block."""

    def _run_command(
        self, command: Iterable[str | PurePosixPath], *, working_dir: PurePosixPath | None = None
    ) -> None:
        if self._record is None:
            self._backend_ready = False
        if not self.dry_run:
            self._ensure_backend()
        self._verify_inputs("before_execution")
        container_name = "newpat-run-" + uuid.uuid4().hex
        docker_command = self._base_command() + [
            # Retain the stopped container until state/limits have been recorded;
            # finally removes only its verified immutable ID on every outcome.
            "run", "-T", "--pull", "never", "--name", container_name,
        ]
        expected_labels = {"org.newpat.execution-token": uuid.uuid4().hex}
        oom_token = expected_labels["org.newpat.execution-token"]
        if self._record is not None:
            expected_labels.update(ownership_labels(
                self._record.run_dir, self._record.data["run_id"],
            ))
        for key, value in expected_labels.items():
            docker_command.extend(["--label", f"{key}={value}"])
        if working_dir is not None:
            docker_command.extend(["--workdir", str(working_dir)])
        progress_directory = None
        if self._record is not None and self._bundled_workflow is not None:
            number = len(self._record.data["commands"]) + 1
            progress_directory = self._record.run_dir / "progress"
            if number > 1:
                progress_directory = progress_directory / f"command-{number:03d}"
            docker_command.extend([
                "--env", "NEWPAT_PROGRESS_DIR=" + str(self.layout.container_path(progress_directory)),
                "--env", "NEWPAT_OOM_TOKEN=" + oom_token,
            ])
        performance_directory = None
        fresh_samples = False
        if self.options.performance_diagnostics and self._record is not None:
            number = len(self._record.data["commands"]) + 1
            performance_directory = self._record.run_dir / "performance"
            if number > 1:
                performance_directory = performance_directory / f"command-{number:03d}"
            fresh_samples = not os.path.lexists(performance_directory / "engine")
            docker_command.extend([
                "--env", "NEWPAT_PERFORMANCE_DIR=" + str(
                    self.layout.container_path(performance_directory / "engine")),
            ])
        docker_command.append("scientific")
        docker_command.extend(str(part) for part in command)
        docker_command = self._transport.command(docker_command, self._environment())
        stage: dict[str, Any] = {
            "argv": docker_command, "working_dir": str(working_dir) if working_dir else None,
            "container_name": container_name, "started_at": utc_now(),
            "finished_at": None, "returncode": None,
            "status": "planned" if self.dry_run else "running",
        }
        if progress_directory is not None:
            stage["progress"] = {"interface": "newpat-progress-v1", "directory":
                                 progress_directory.relative_to(self._record.run_dir).as_posix()}
        if self._record:
            self._record.data["commands"].append(stage)
            self._record.save()
        self._write("$ " + subprocess.list2cmdline(docker_command) + "\n")
        if self.dry_run:
            stage["finished_at"] = utc_now()
            if self._record:
                self._record.save()
            return
        process = None
        observer = None
        progress_observer = None
        oom_evidence = None
        interrupted = False
        try:
            process = self._start_command(stage)
            if progress_directory is not None:
                try:
                    from newpat.run_report import sample_rows
                    progress_directory.mkdir(parents=True, exist_ok=True)
                    callback = self._progress_callback or ProgressRenderer(
                        lambda text: self._write(text, log=False),
                        sample_names={row["sample_id"]: row["original_name"]
                                      for row in sample_rows(self._record.data)},
                        is_tty=bool(getattr(sys.stdout, "isatty", lambda: False)()),
                    )
                    progress_observer = ProgressObserver(progress_directory, callback)
                    progress_observer.start()
                except Exception as exc:
                    stage["progress"]["unavailable_reason"] = type(exc).__name__
            if performance_directory is not None:
                try:
                    observer = ContainerPerformanceObserver(
                        self, container_name, expected_labels, performance_directory,
                    )
                    observer.start()
                except Exception as exc:
                    observer = None
                    stage["performance_diagnostics"] = {
                        "enabled": True, "status": "unavailable", "reason": type(exc).__name__,
                    }
                    self._write("Diagnostica prestazioni esterna non avviata; il calcolo prosegue.\n")
            assert process.stdout is not None
            with process.stdout:
                for line in process.stdout:
                    self._write(line)
                    if progress_directory is not None and line.startswith("NewPat cgroup oom_kill "):
                        event = re.fullmatch(rf"NewPat cgroup oom_kill {oom_token} ([0-9]{{1,30}}) ([0-9]{{1,30}})",
                                             line.rstrip("\r\n"))
                        if event and int(event[2]) > int(event[1]):
                            oom_evidence = {"before": int(event[1]), "after": int(event[2]), "source": "engine"}
            stage["returncode"] = process.wait()
            if stage["returncode"]:
                self._command_failed()
            with _finish_cleanup():
                stage["container_diagnostics"] = inspect_container(self, container_name, expected_labels)
                stage["container_diagnostics"] = settle_oom_observation(
                    self, container_name, expected_labels, stage["container_diagnostics"], stage["returncode"],
                )
                observed = stage["container_diagnostics"]
                if (oom_evidence is None and fresh_samples and stage["returncode"] in (137, -9)
                        and observed.get("owned") is True and observed["state"].get("exit_code") == 137
                        and observed["state"].get("status") in {"exited", "dead"}):
                    samples = (performance_directory / "engine" / "samples.jsonl").relative_to(self._record.run_dir)
                    oom_evidence = sampled_oom_kills(self._record.run_dir, samples.as_posix())
                if oom_evidence is not None:
                    stage["container_diagnostics"]["cgroup_oom_kill"] = oom_evidence
                observe_lima_failure(self._transport, stage["container_diagnostics"], stage["returncode"],
                                     started_at=stage["started_at"])
                stage["container_diagnostics"]["diagnosis"] = diagnose(
                    stage["container_diagnostics"], stage["returncode"], interrupted=False,
                )
            if stage["returncode"]:
                diagnosis = stage["container_diagnostics"]["diagnosis"]
                if (self._record is not None and diagnosis["kind"] != "oom_confirmed"
                        and command_stopped_by_user(self._record.run_dir, self._record.data["run_id"], stage)):
                    raise KeyboardInterrupt("Analisi annullata dall’utente.")
                message = f"Il comando di esecuzione è terminato con codice {stage['returncode']}. {diagnosis['message']}"
                if diagnosis["kind"] == "lima_vm_stopped":
                    raise RuntimeInterruptedError(message, code=diagnosis["kind"])
                raise RuntimeExecutionError(message, code=diagnosis["kind"])
            stage["status"] = "succeeded"
        except FileNotFoundError as exc:
            stage["status"] = "failed"
            raise RuntimeExecutionError(self._transport.unavailable_message, code="runtime_unavailable") from exc
        except BaseException as exc:
            interrupted = isinstance(exc, (KeyboardInterrupt, SystemExit))
            with _finish_cleanup():
                stage["status"] = "interrupted" if interrupted or isinstance(exc, RuntimeInterruptedError) else "failed"
                if interrupted:
                    self._final_message(self._record, "Annullamento richiesto. Attendere l'arresto del calcolo "
                                        "e il salvataggio dei log.\n")
                if process is not None:
                    stage["returncode"] = process.poll()
            raise
        finally:
            with _finish_cleanup():
                try:
                    if observer is not None:
                        try:
                            summary = observer.stop()
                            stage["performance_diagnostics"] = {
                                "enabled": True, "status": summary["status"],
                                "reason": summary.get("reason"),
                                "sample_count": summary.get("sample_count", 0),
                                "directory": performance_directory.relative_to(self._record.run_dir).as_posix(),
                                "summary": ((performance_directory / "summary.json").relative_to(
                                    self._record.run_dir).as_posix()
                                    if summary.get("summary", "summary.json") is not None else None),
                            }
                        except Exception as exc:
                            stage["performance_diagnostics"] = {
                                "enabled": True, "status": "partial", "reason": type(exc).__name__,
                            }
                            self._final_message(self._record, "Diagnostica prestazioni incompleta. "
                                                "Consultare i file gia salvati.\n")
                    if process is not None:
                        self._cleanup_command(process, stage, expected_labels, interrupted, oom_evidence)
                    stage["finished_at"] = utc_now()
                    if self._record:
                        try:
                            self._record.save()
                        except OSError as exc:
                            if stage["status"] not in ("interrupted", "failed"):
                                raise
                            # record_run will try the complete record again. The
                            # cleanup write must not mask the command's cause.
                            stage["persistence_error"] = f"run.json: {exc}"
                            self._final_message(self._record, "Stato del comando non salvato. "
                                                "Nuovo tentativo con il salvataggio finale di run.json.\n")
                finally:
                    if progress_observer is not None:
                        try:
                            progress_observer.stop("cancelled" if interrupted else stage["status"])
                        except Exception as exc:
                            stage["progress"]["unavailable_reason"] = type(exc).__name__

    def _finish_client(self, process, stage: dict) -> None:
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        except (OSError, subprocess.SubprocessError) as exc:
            stage["client_cleanup_error"] = str(exc)
            self._final_message(self._record, "Arresto del processo di collegamento al runtime non confermato. "
                                "Consultare execution.log.\n")

    def _cleanup_command(self, process, stage, expected_labels, interrupted, oom_evidence):
        name = stage["container_name"]
        observed = stage.get("container_diagnostics")
        client_checked = False
        if observed is None:
            observed = inspect_container(self, name, expected_labels)
            # If Compose was still starting a container when interrupted, the
            # first negative observation is provisional. Wait for the producer
            # to exit, then check ownership again before releasing its budget.
            if observed.get("availability") == "absent":
                self._finish_client(process, stage)
                client_checked = True
                if "client_cleanup_error" not in stage:
                    observed = inspect_container(self, name, expected_labels)
            stage["container_diagnostics"] = observed
        if oom_evidence is not None:
            observed["cgroup_oom_kill"] = oom_evidence
        observed["diagnosis"] = diagnose(observed, stage["returncode"], interrupted=interrupted)
        if observed.get("owned") is True:
            # Never pass a reusable name after an inspection.
            cleanup = self._stop_container(observed["container_id"])
        else:
            cleanup = {
                "status": "absent" if observed.get("availability") == "absent" else "not_confirmed",
                "reason": observed.get("reason", "ownership_not_verified"),
            }
            if cleanup["status"] == "not_confirmed":
                self._final_message(self._record, "Identita del container non verificabile: arresto automatico non "
                                    "eseguito. Consultare la verifica delle esecuzioni prima di modificare le risorse.\n")
        if not client_checked:
            self._finish_client(process, stage)
        if "client_cleanup_error" in stage and cleanup["status"] == "absent":
            cleanup = {"status": "not_confirmed", "reason": "client_cleanup_error"}
        stage["container_cleanup"] = cleanup

    def _stop_container(self, container_name: str, *, graceful_stop: bool | None = None,
                        expected_daemon: str | None = None) -> dict[str, Any]:
        if graceful_stop is None:
            graceful_stop = self._bundled_workflow in PLAN_WORKFLOWS
        with _finish_cleanup():
            return self._stop_container_protected(container_name, graceful_stop, expected_daemon)

    def _stop_container_protected(self, container_name: str, graceful_stop: bool,
                                  expected_daemon: str | None) -> dict[str, Any]:
        command = None
        graceful = None
        if graceful_stop:
            if expected_daemon and not _native_daemon_matches(self, expected_daemon, timeout=5):
                return {"status": "not_confirmed", "reason": "unverified_daemon"}
            # The plan coordinator must receive SIGTERM before removal so it
            # can stop its child process group and persist cancelled/blocked
            # step states. Forced removal remains a bounded fallback.
            try:
                stop_command = self._transport.command(
                    ["docker", "stop", "--time", "10", container_name], self._environment(),
                )
                stopped = subprocess.run(
                    stop_command, env=self._environment(), capture_output=True,
                    text=True, encoding="utf-8", errors="replace", timeout=20, check=False,
                    stdin=subprocess.DEVNULL, **cleanup_process_options(),
                )
                graceful = {"returncode": stopped.returncode, "message": stopped.stderr.strip()}
            except (OSError, subprocess.SubprocessError, RuntimeExecutionError, ValidationError) as exc:
                graceful = {"returncode": None, "message": str(exc)}
        if expected_daemon and not _native_daemon_matches(self, expected_daemon, timeout=5):
            return {"status": "not_confirmed", "reason": "unverified_daemon"}
        try:
            command = self._transport.command(
                ["docker", "rm", "--force", "--volumes", container_name], self._environment(),
            )
            result = subprocess.run(
                command, env=self._environment(),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=15, check=False,
                stdin=subprocess.DEVNULL, **cleanup_process_options(),
            )
            cleanup = {
                "status": ("removed" if result.returncode == 0 else
                           "stopped" if graceful and graceful["returncode"] == 0 else
                           "absent" if reports_missing_container(result.stderr, container_name) else
                           "not_confirmed"),
                "returncode": result.returncode, "message": result.stderr.strip(),
            }
        except (OSError, subprocess.SubprocessError, RuntimeExecutionError, ValidationError) as exc:
            cleanup = {"status": "stopped" if graceful and graceful["returncode"] == 0 else "not_confirmed",
                       "returncode": None, "message": str(exc)}
        cleanup["argv"] = command
        if graceful is not None:
            cleanup["graceful_stop"] = graceful
        if cleanup["status"] == "not_confirmed":
            self._final_message(
                self._record, f"Arresto del container {container_name} non confermato; "
                "verificarne lo stato nel runtime NewPat.\n"
            )
        return cleanup

    def build(self) -> None:
        self._backend_ready = False
        if not self.dry_run:
            self._ensure_backend()
        command = self._base_command() + ["build", "scientific"]
        command = self._transport.command(command, self._environment())
        self._write("$ " + subprocess.list2cmdline(command) + "\n")
        if self.dry_run:
            return
        try:
            subprocess.run(
                command, cwd=self.layout.project_dir, env=self._environment(), check=True,
            )
        except FileNotFoundError as exc:
            raise RuntimeExecutionError(self._transport.unavailable_message) from exc
        except subprocess.CalledProcessError as exc:
            raise RuntimeExecutionError(f"Build del runtime fallita con codice {exc.returncode}.") from exc

    def doctor(self, check_runtime: bool) -> None:
        if self.dry_run:
            raise ValidationError("doctor richiede controlli reali; rimuovere --dry-run.")
        self._backend_ready = False
        if shutil.which(self._transport.executable) is None:
            raise RuntimeExecutionError(
                f"Comando '{self._transport.executable}' non trovato nel PATH. "
                + self._transport.unavailable_message, code="runtime_unavailable",
            )
        if not self.layout.compose_file.is_file():
            raise RuntimeExecutionError(f"compose.yaml non trovato: {self.layout.compose_file}",
                                        code="runtime_check_failed")
        self.layout.ensure_storage_dirs()
        self._capture(["docker", "compose", "version"])
        if check_runtime:
            try:
                self._prepare_runtime()
                self._describe_bundled_engine()
                self._write("Contratti scientifici verificati: DNPcall, SNPcall, Contamination, "
                            "CPI prenatale, CPI postnatale, Sesso fetale.\n")
            finally:
                self._image_id = None
