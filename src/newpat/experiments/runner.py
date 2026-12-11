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
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Iterator, TextIO

from newpat import __version__
from newpat.environment import setting
from newpat.errors import RuntimeExecutionError, RuntimeInterruptedError, ValidationError, run_error_record
from newpat.experiments.diagnostics import (
    diagnose, inspect_container, observe_lima_failure, sampled_oom_kills, settle_oom_observation,
)
from newpat.experiments.mounts import InputMounts
from newpat.experiments.options import ExecutionOptions
from newpat.experiments.performance import ContainerPerformanceObserver
from newpat.experiments.progress import ProgressObserver, ProgressRenderer, ProgressSnapshot
from newpat.experiments.recovery import incomplete_runs, ownership_labels, reconcile_run
from newpat.experiments.tracking import (
    RunOutcome, RunRecord, file_evidence, project_evidence, read_run_status, utc_now, verify_input_evidence,
)
from newpat.experiments.transport import DockerTransport, cleanup_process_options
from newpat.processes import background_process_options
from newpat.paths import ProjectLayout
from newpat.validation.integrity import verify_sha256_manifest


BUNDLED_WORKFLOW_INTERFACES = {
    "dnp-call": "dnp-call-v2",
    "contamination": "contamination-v2",
    "snp-call": "snp-call-v3",
    "cpi": "cpi-v5",
    "cpin": "cpin-v3",
    "fetal-sex": "fetal-sex-v4",
}
BUNDLED_WORKFLOW_LABELS = {
    "contamination": "Contamination", "dnp-call": "DNPcall", "snp-call": "SNPcall", "cpi": "CPI prenatale",
    "cpin": "CPI postnatale", "fetal-sex": "Sesso fetale",
    "workflow-plan-all": "Workflow di analisi",
    "workflow-plan": "Workflow automatico",
    "workflow-plan-cpi": "Workflow automatico con CPI",
    "workflow-plan-snp": "Workflow SNPcall su piu' campioni",
    "workflow-plan-with-snp": "Workflow automatico con SNPcall",
}
PLAN_EXECUTION_INTERFACE = "workflow-plan-execution-v2"
CALLER_OVERLAP_INTERFACE = "fixed-grant-caller-overlap-v1"
PLAN_WORKFLOWS = {
    "workflow-plan-all": tuple(BUNDLED_WORKFLOW_INTERFACES),
    "workflow-plan": ("dnp-call", "contamination"),
    "workflow-plan-cpi": ("dnp-call", "contamination", "cpi"),
    "workflow-plan-snp": ("snp-call",),
    "workflow-plan-with-snp": ("dnp-call", "contamination", "cpi", "snp-call"),
}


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
        self.last_run_dir: Path | None = None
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

    def _finalize_status(self, record: RunRecord, status: str) -> None:
        """Set the terminal status before saving run metadata and its report."""
        record.data["status"] = status
        # A stopped plan can still have completed, reportable steps.
        has_inventory = (record.run_dir / "output/workflow/workflow-state.json").is_file()
        if self._bundled_workflow and status != "planned" and (status == "succeeded" or has_inventory):
            from newpat.experiments.result_receipts import receipt_database, record_receipt
            record.data["result_receipt"] = 1
            try:
                record_receipt(receipt_database(self.layout.data_dir), record.run_dir, record.data)
            except (OSError, ValueError, sqlite3.Error) as exc:
                self._write(f"Ricevuta di integrità non disponibile ({exc}). Il referto richiede una nuova verifica.\n")

    def _write_run_report(self, record: RunRecord) -> None:
        try:
            from newpat.run_report import write_run_report
            record.data["report"] = write_run_report(record.run_dir)
            self._write(f"Resoconto: {record.run_dir / record.data['report']['summary']}\n")
        except Exception as exc:
            # A report failure must be visible, but must not change the outcome
            # of a completed scientific computation or replace its exception.
            record.data["report_error"] = {"type": type(exc).__name__, "message": str(exc)}
            self._write("Resoconto leggibile non creato; risultati, execution.log e run.json "
                        "restano disponibili.\n")
        try:
            record.save()
        except (OSError, ValueError, TypeError) as exc:
            # The final scientific status was saved before this optional report
            # hook. A second metadata write must not replace that outcome.
            self._write(f"Metadati del resoconto non salvati ({type(exc).__name__}); "
                        "consultare il run.json gia' presente.\n")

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
        for evidence in self._record.data["inputs"]:
            verify_input_evidence(evidence, progress=self._hash_progress)
        self._record.data.setdefault("input_verifications", []).append({
            "phase": phase, "verified_at": utc_now(),
            "hashed_inputs": sum(item.get("sha256") is not None
                                 for item in self._record.data["inputs"]),
            "metadata_only_inputs": sum(item.get("sha256") is None
                                        for item in self._record.data["inputs"]),
        })
        self._record.save()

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

    @staticmethod
    def _validate_engine_description(
        description: Any, workflow: str | None = None,
    ) -> dict[str, Any]:
        """Validate the negotiated contract, recording image-owned source hashes."""
        digest = re.compile(r"[0-9a-f]{64}\Z")
        required_workflows = set(BUNDLED_WORKFLOW_INTERFACES)
        required_preparation = {
            "engine/main.py", "lib/newpat_scientific/__init__.py",
            "lib/newpat_scientific/errors.py", "lib/newpat_scientific/panels.py",
            "lib/newpat_scientific/files.py", "lib/newpat_scientific/contamination.py",
            "lib/newpat_scientific/fetal_sex.py",
            "lib/newpat_scientific/snp.py", "lib/newpat_scientific/dnp.py",
            "lib/newpat_scientific/cpi.py", "lib/newpat_scientific/cpin.py",
            "lib/newpat_scientific/settings.py", "lib/newpat_scientific/settings.R",
            "lib/newpat_scientific/settings_data.json",
            "lib/newpat_scientific/outputs.py",
            "lib/newpat_scientific/presentation.py", "lib/newpat_scientific/presentation.R",
            "lib/newpat_scientific/parallel.py", "lib/newpat_scientific/parallel.R",
            "lib/newpat_scientific/plots.R", "lib/newpat_scientific/snp_summary.py",
            "lib/newpat_scientific/snp_parallel.py",
        }

        def has_digest(value: Any) -> bool:
            return isinstance(value, str) and digest.fullmatch(value) is not None

        def relative_path(value: Any, prefix: str) -> bool:
            return (isinstance(value, str) and value.startswith(prefix) and "\\" not in value
                    and all(part not in ("", ".", "..") for part in value.split("/")))

        is_plan = workflow in PLAN_WORKFLOWS
        if is_plan:
            required_preparation.update({
                "lib/newpat_scientific/plan.py", "lib/newpat_scientific/executor.py",
            })
        expected_interfaces = (
            BUNDLED_WORKFLOW_INTERFACES if workflow is None else
            {name: BUNDLED_WORKFLOW_INTERFACES[name] for name in PLAN_WORKFLOWS[workflow]}
            if is_plan else
            {workflow: BUNDLED_WORKFLOW_INTERFACES.get(workflow)}
        )
        valid = isinstance(description, dict) and all(expected_interfaces.values())
        if valid:
            manifest = description.get("manifest")
            workflows = description.get("workflows")
            interfaces = description.get("workflow_interfaces")
            preparation = description.get("preparation")
            validation = description.get("scientific_validation")
            if (set(expected_interfaces) - {"contamination"}
                    or isinstance(validation, dict) and isinstance(validation.get("snp_panel_formats"), list)
                    and "headerless-chr-pos-ref-alt" in validation["snp_panel_formats"]):
                required_preparation.add("lib/newpat_scientific/chromosomes.py")
            parallel = description.get("parallel_execution")
            settings = description.get("scientific_settings")
            valid = (
                type(description.get("schema_version")) is int
                and description.get("schema_version") == 1
                and description.get("interface") == "native-r-v1"
                and isinstance(interfaces, dict)
                and all(interfaces.get(name) == expected
                        for name, expected in expected_interfaces.items())
                and isinstance(manifest, dict)
                and manifest.get("path") == "scientific/SHA256SUMS"
                and has_digest(manifest.get("sha256"))
                and isinstance(workflows, dict)
                and set(workflows) == required_workflows
                and all(isinstance(source, dict)
                        and relative_path(source.get("script"), "scientific/")
                        and has_digest(source.get("sha256")) for source in workflows.values())
                and isinstance(preparation, dict)
                and preparation.get("interface") == "workflow-preparation-v1"
                and isinstance(preparation.get("file_sha256"), dict)
                and isinstance(validation, dict)
                and isinstance(parallel, dict)
                and isinstance(settings, dict)
                and settings.get("interface") == "scientific-settings-v1"
                and isinstance(settings.get("workflows"), list)
                and all(isinstance(name, str) for name in settings["workflows"])
                and required_workflows.issubset(settings["workflows"])
                and parallel.get("interface") == "newpat-parallel-v1"
                and type(parallel.get("schema_version")) is int
                and parallel.get("schema_version") == 1
                and parallel.get("default_mode") == "auto"
                and parallel.get("modes") == ["auto", "serial"]
                and parallel.get("max_workers") is True
                and isinstance(parallel.get("workflows"), list)
                and (required_workflows - {"fetal-sex"}).issubset(
                    name for name in parallel["workflows"] if isinstance(name, str))
                and validation.get("interface") == "scientific-validation-v1"
                and validation.get("snp_alleles") == "uppercase-working-copy"
                and all(isinstance(validation.get(key), list)
                        and all(isinstance(name, str) for name in validation[key])
                        and required_workflows.issubset(validation[key])
                        for key in ("input_workflows", "output_workflows"))
            )
            if valid:
                files = preparation["file_sha256"]
                if description.get("manual_locus_review") == "table-step-v1":
                    required_preparation.add("lib/newpat_scientific/locus_review.py")
                if description.get("desktop_scheduling") == "step-budget-v1":
                    required_preparation.add("lib/newpat_scientific/desktop_scheduling.py")
                if description.get("experimental_caller_overlap") == CALLER_OVERLAP_INTERFACE:
                    required_preparation.add("lib/newpat_scientific/caller_budget.py")
                valid = required_preparation.issubset(files) and all(
                    (path == "engine/main.py" or relative_path(path, "lib/newpat_scientific/"))
                    and has_digest(value) for path, value in files.items()
                )
            if valid and is_plan:
                execution = description.get("plan_execution")
                valid = (
                    isinstance(execution, dict)
                    and execution.get("interface") == PLAN_EXECUTION_INTERFACE
                    and type(execution.get("schema_version")) is int
                    and execution["schema_version"] == 1
                    and isinstance(execution.get("workflows"), list)
                    and set(PLAN_WORKFLOWS[workflow]).issubset(
                        value for value in execution["workflows"] if isinstance(value, str)
                    )
                    and execution.get("scheduling") == "dependency-order-with-bounded-independent-snp"
                    and execution.get("resume") is False
                )
        if not valid:
            label = (BUNDLED_WORKFLOW_LABELS.get(workflow, workflow)
                     if workflow is not None else "dei moduli scientifici")
            contracts = ", ".join(str(value) for value in expected_interfaces.values())
            if is_plan:
                contracts = PLAN_EXECUTION_INTERFACE + ", " + contracts
            raise RuntimeExecutionError(
                f"L'immagine non offre il contratto {label} "
                f"incorporato richiesto ({contracts}), con metadati scientifici completi. "
                "Usare un runtime costruito per questa versione di NewPat."
                " Sono richiesti i controlli scientific-validation-v1 sugli input e sugli output."
                " Il runtime deve includere il supporto ai nomi originali nei risultati."
                " E' richiesto il parallelismo configurabile newpat-parallel-v1."
            )
        return description

    def _describe_bundled_engine(self) -> dict[str, Any]:
        if self._image_id is None:
            raise RuntimeExecutionError("Il runtime incorporato non è stato preparato.")
        probe_name = "newpat-probe-" + uuid.uuid4().hex
        try:
            output = self._capture([
                "docker", "run", "--rm", "--pull=never", "--name", probe_name,
                "--network", "none", "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m",
                "--env", "HOME=/tmp", "--env", "TMPDIR=/tmp", self._image_id,
                "python3", "/opt/newpat/engine/main.py", "describe", "--json",
            ], container_name=probe_name)
            description = json.loads(output)
        except (RuntimeExecutionError, ValueError) as exc:
            raise RuntimeExecutionError(
                "Verifica del motore scientifico incorporato fallita. "
                "Usare un runtime costruito per questa versione di NewPat."
                + (" Consultare execution.log per i dettagli." if self._record else "")
            ) from exc
        verified = self._validate_engine_description(
            description, self._bundled_workflow,
        )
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

    def _prepare_runtime(self) -> None:
        os_type = self._capture(["docker", "info", "--format", "{{.OSType}}"])
        if os_type != "linux":
            raise RuntimeExecutionError("Il runtime NewPat richiede Docker con container Linux.")
        # Compose provides image selection only. Probes run without host mounts.
        base = ["docker", "compose", "-f", self._transport.host_path(self.layout.compose_file)]
        config = json.loads(self._capture(base + ["config", "--format", "json"]))
        image_name = config["services"]["scientific"]["image"]
        inspected = json.loads(self._capture([
            "docker", "image", "inspect", image_name,
            "--format", '{"id":{{json .Id}},"os":{{json .Os}},"architecture":{{json .Architecture}}}',
        ]))
        image_id, image_os, architecture = (
            inspected["id"], inspected["os"], inspected["architecture"]
        )
        if image_os != "linux":
            raise RuntimeExecutionError("L'immagine scientifica deve essere Linux.")
        if (
            not isinstance(image_id, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) is None
        ):
            raise RuntimeExecutionError("Identità immutabile dell'immagine non valida.")
        self._image_id = image_id
        if self._record:
            self._record.data["runtime"] = {
                **self._transport.metadata,
                "requested_image": image_name, "image_id": image_id,
                "os": image_os, "architecture": architecture,
            }
            self._record.save()
        # Pin execution to this image ID; later changes to its tag cannot change this run.
        probe_name = "newpat-probe-" + uuid.uuid4().hex
        isolation = [
            "--network", "none", "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m",
            "--env", "HOME=/tmp", "--env", "TMPDIR=/tmp",
        ]
        versions = self._capture([
            "docker", "run", "--rm", "--pull=never", "--name", probe_name,
            *isolation, image_id, "sh", "-c",
            "set -e; Rscript -e 'cat(R.version.string, \"\\n\"); "
            "p <- c(\"argparse\",\"ComplexUpset\",\"dplyr\",\"ggplot2\",\"openxlsx\","
            "\"optparse\",\"patchwork\",\"purrr\",\"readr\",\"readxl\",\"stringr\","
            "\"tidyr\",\"tidyverse\"); "
            "for (x in p) cat(x, as.character(packageVersion(x)), \"\\n\")'; "
            "samtools --version",
        ], container_name=probe_name)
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
    ) -> Iterator[RunRecord]:
        if self._record is not None:
            raise RuntimeExecutionError("Questo runner sta già registrando un'esecuzione.")
        if (bundled_workflow is not None and bundled_workflow not in BUNDLED_WORKFLOW_INTERFACES
                and bundled_workflow not in PLAN_WORKFLOWS):
            raise ValidationError(f"Workflow incorporato non supportato: {bundled_workflow}")
        record = RunRecord(run_dir, workflow, parameters)
        self.last_run_dir = run_dir
        self._record = record
        self._bundled_workflow = bundled_workflow
        # A wizard can reuse this runner after WSL has stopped between analyses.
        self._backend_ready = False
        record.data["transport"] = self._transport.metadata
        lifetime = ExitStack()
        finalized = False
        persistence_error = None
        execution_error = None
        try:
            with record.log_path.open("x", encoding="utf-8", newline="\n") as log:
                self._log = log
                try:
                    lifetime.enter_context(self._analysis_session())
                    self._write(f"NewPat {workflow}: {run_dir}\n")
                    self._write_sample_mapping(parameters)
                    self.layout.ensure_storage_dirs()
                    record.data["execution_options"] = self.options.as_dict()
                    self._hash_progress_key = None
                    record.data["inputs"] = [file_evidence(
                        path, mode=self.options.input_hashes, progress=self._hash_progress,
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
                    self._finalize_status(record, "planned" if self.dry_run else "succeeded")
                except BaseException as exc:
                    execution_error = exc
                    with _finish_cleanup():
                        status = "interrupted" if isinstance(exc, (KeyboardInterrupt, SystemExit, RuntimeInterruptedError)) else "failed"
                        self._finalize_status(record, status)
                        record.data["error"] = run_error_record(exc)
                        try:
                            self._write(f"{record.data['status']}: {type(exc).__name__}: {exc}\n")
                        except OSError as log_error:
                            exc.add_note(f"execution.log: {log_error}")
                    raise
                else:
                    self._write(f"{record.data['status']}: {workflow}\n")
                finally:
                    with _finish_cleanup():
                        record.data["finished_at"] = utc_now()
                        try:
                            record.save()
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
                    lifetime.close()
            finally:
                self._log = None
                self._record = None
                self._image_id = None
                self._input_mounts_file = None
                self._engine_compose_file = None
                self._bundled_workflow = None
                self._backend_ready = False
            if (finalized or persistence_error) and self._run_finished_callback is not None:
                status = read_run_status(run_dir) if finalized else (
                    "interrupted" if record.data["status"] == "interrupted" else "failed")
                outcome = RunOutcome(run_dir, record.data["run_id"], status, persistence_error, record.data["error"])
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
            process = subprocess.Popen(
                docker_command, cwd=self.layout.project_dir, env=self._environment(),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                **background_process_options(),
            )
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
                if interrupted:
                    self._write("Annullamento richiesto. Attendere l'arresto del calcolo e il salvataggio dei log.\n")
                stage["status"] = "interrupted" if interrupted or isinstance(exc, RuntimeInterruptedError) else "failed"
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
                            self._write("Diagnostica prestazioni incompleta; consultare i file gia salvati.\n")
                    if process is not None:
                        if "container_diagnostics" not in stage:
                            stage["container_diagnostics"] = inspect_container(self, container_name, expected_labels)
                        observed = stage["container_diagnostics"]
                        if oom_evidence is not None:
                            observed["cgroup_oom_kill"] = oom_evidence
                        observed["diagnosis"] = diagnose(observed, stage["returncode"], interrupted=interrupted)
                        if observed.get("owned") is True:
                            # Never pass a reusable name after an inspection. A
                            # concurrent replacement cannot redirect our cleanup.
                            stage["container_cleanup"] = self._stop_container(observed["container_id"])
                        else:
                            stage["container_cleanup"] = {
                                "status": "absent" if observed.get("availability") == "absent" else "not_confirmed",
                                "reason": observed.get("reason", "ownership_not_verified"),
                            }
                            if stage["container_cleanup"]["status"] == "not_confirmed":
                                self._write("Identita del container non verificabile: arresto automatico non eseguito. "
                                            "Consultare la verifica delle esecuzioni prima di modificare le risorse.\n")
                        if process.poll() is None:
                            try:
                                process.terminate()
                                try:
                                    process.wait(timeout=10)
                                except subprocess.TimeoutExpired:
                                    process.kill()
                                    process.wait(timeout=5)
                            except (OSError, subprocess.SubprocessError) as cleanup_error:
                                stage["client_cleanup_error"] = str(cleanup_error)
                                self._write("Arresto del processo di collegamento al runtime non confermato; consultare execution.log.\n")
                    stage["finished_at"] = utc_now()
                    if self._record:
                        self._record.save()
                finally:
                    if progress_observer is not None:
                        try:
                            progress_observer.stop("cancelled" if interrupted else stage["status"])
                        except Exception as exc:
                            stage["progress"]["unavailable_reason"] = type(exc).__name__

    def _stop_container(self, container_name: str) -> dict[str, Any]:
        with _finish_cleanup():
            return self._stop_container_protected(container_name)

    def _stop_container_protected(self, container_name: str) -> dict[str, Any]:
        command = None
        graceful = None
        if self._bundled_workflow in PLAN_WORKFLOWS:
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
                           "absent" if any(message in result.stderr.lower() for message in
                                           ("no such container", "no such object")) else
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
            self._write(
                f"Arresto del container {container_name} non confermato; "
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
            raise ValidationError(
                f"Comando '{self._transport.executable}' non trovato nel PATH. "
                + self._transport.unavailable_message
            )
        if not self.layout.compose_file.is_file():
            raise ValidationError(f"compose.yaml non trovato: {self.layout.compose_file}")
        self.layout.ensure_storage_dirs()
        self._capture(["docker", "compose", "version"])
        if check_runtime:
            try:
                self._prepare_runtime()
                self._describe_bundled_engine()
                self._write("Contratti scientifici verificati: DNPcall, SNPcall, Contamination, CPI prenatale, CPI postnatale.\n")
            finally:
                self._image_id = None
