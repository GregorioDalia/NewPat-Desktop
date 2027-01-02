"""One managed scientific step for standalone requests, plans and isolated workers."""

from __future__ import annotations

from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import shlex
import sys

from newpat_scientific import dnp, presentation, snp
from newpat_scientific.errors import PlanExecutionError, ValidationError
from newpat_scientific.files import require_snp_pileup
from newpat_scientific.parallel import THREAD_LIMITS, execution_environment
from newpat_scientific.progress import observed_phase as phase
from newpat_scientific.scratch import dnp_environment, shared_input_indexes
from newpat_scientific.settings import settings_context


CALLERS = {"dnp-call", "snp-call"}
_RESOURCE_KEYS = (
    "NEWPAT_FIXED_RESOURCE_BUDGET", "NEWPAT_CPU_LIMIT", "NEWPAT_MEMORY_LIMIT_MIB",
    "NEWPAT_MAX_WORKERS", "NEWPAT_EXECUTION_MODE", "NEWPAT_PARALLEL_CHILD",
    "NEWPAT_DNP_PILEUP_WORKERS", "NEWPAT_DNP_R_WORKERS",
)


class ProcessFailure(PlanExecutionError):
    """Preserve the native exit status alongside the stable plan error code."""

    def __init__(self, stage: str, returncode: int, log: str | None = None):
        self.returncode = returncode
        detail = f" See {log}." if log else ""
        super().__init__("execution.process", f"{stage} exited with code {returncode}.{detail}")


class ScientificStep:
    """Own one adapter, its supervised commands and validation before publication.

    The caller of prepare_caller or activate owns the enclosing ExitStack. A
    plan supplies its own private index scope, log record and persistence hook.
    No run state, process or input index is retained on the class.
    """

    def __init__(self, request, cancellation, run_process, atomic_json, *, record=None, persist=None):
        self.request = request
        self.workflow = request["workflow"]
        self.work = Path(request["work_dir"])
        self.cwd = self.work if record is not None or self.workflow in CALLERS else Path.cwd()
        self.cancellation = cancellation
        self.run_process = run_process
        self.atomic_json = atomic_json
        self.record = record
        self.persist = persist
        self.step_id = record["id"] if record is not None else None
        self.resources = {name: os.environ.get(name) for name in _RESOURCE_KEYS}
        self.commands = []
        self.stage = "preparation"

    def checkpoint(self):
        self.cancellation.check()

    def _restore_resources(self):
        # The desktop owns the grant. Only a new step may accept a different
        # explicit grant. A command or embedding hook cannot raise the next cap.
        for key, value in self.resources.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    @contextmanager
    def _diagnostics(self):
        path = self.work / "caller-coordination.json"
        report = {
            "schema_version": 1, "interface": "caller-coordination-v1",
            "workflow": self.workflow, "step_id": self.step_id,
            "resources": {k: v for k, v in self.resources.items() if v is not None},
            "threads": THREAD_LIMITS, "commands": self.commands,
        }
        try:
            yield
            self.checkpoint()
        except KeyboardInterrupt:
            report.update(status="cancelled", exit_code=self.cancellation.exit_code, error="execution.cancelled")
            raise
        except Exception as exc:
            error = "execution.input" if isinstance(exc, ValidationError) else "execution.internal"
            if isinstance(exc, (ValueError, OSError)):
                error = "execution.io"
            report.update(status="failed", exit_code=getattr(exc, "returncode", 2), error=getattr(exc, "code", error))
            raise
        else:
            report.update(status="succeeded", exit_code=0, error=None)
        finally:
            try:
                self.atomic_json(path, {**report, "stage": self.stage})
            except OSError as exc:
                # A diagnostics write must never mask the original exit or stop.
                print(f"Cannot save caller diagnostics: {exc}", file=sys.stderr, flush=True)

    def activate(self, stack: ExitStack):
        """Install the same settings, worker caps and scratch before any child."""
        stack.enter_context(settings_context(self.workflow, self.request["scientific_settings"], self.work))
        stack.enter_context(execution_environment(self.work))
        stack.enter_context(dnp_environment(self.workflow, self.work))
        self.checkpoint()

    def prepare_caller(self, stack: ExitStack) -> list[str]:
        self.checkpoint()
        for name in ("caller-coordination.json", "scientific-validation.json"):
            destination = self.work / name
            if destination.exists() or destination.is_symlink():
                raise PlanExecutionError("execution.destination", f"Existing caller evidence: {name}.")
        stack.callback(self._restore_resources)
        if self.workflow == "dnp-call":
            prepared = dnp.prepare_dnp(self.request, cancelled=self.cancellation.requested)
            self.cwd = prepared.working_dir
        elif self.workflow == "snp-call":
            prepared = snp.prepare_snp(self.request, cancelled=self.cancellation.requested)
        else:
            raise PlanExecutionError("execution.workflow", "Expected a calling module.")
        stack.enter_context(self._diagnostics())
        self._restore_resources()
        self.checkpoint()
        if self.record is None and (self.workflow == "dnp-call" or prepared.preparation_command is not None):
            stack.enter_context(shared_input_indexes(self.cwd))
        self.activate(stack)
        # DNP's native adapter still chooses the acquisition budget and invokes
        # its Python helper in the supervised R group. Imported SNP skips acquisition.
        if self.workflow == "snp-call" and prepared.preparation_command is not None:
            self._acquire_snp(prepared)
        return prepared.native_arguments

    def _acquire_snp(self, prepared):
        def check(command):
            name = "index-budget" if command[0] == "Rscript" else {
                "view": "bam-header", "dict": "reference-md5", "index": "alignment-index",
            }[command[1]]
            return self._command(command, name)

        status, command = prepared.plan_acquisition(
            check, self.work, cancelled=self.cancellation.requested)
        self.checkpoint()
        if status:
            raise ProcessFailure("SNP preparation", status)
        if not command:
            raise PlanExecutionError("execution.process", "Missing SNP acquisition command.")
        with phase("pileup", workflow=self.workflow, step=self.step_id):
            try:
                self._command(command, "preparation")
            except BaseException:
                # Only this adapter's newly generated file belongs to this
                # invocation. Preserve imported pileups and completed evidence.
                try:
                    prepared.generated_pileup.unlink(missing_ok=True)
                except OSError as exc:
                    print(f"Cannot remove incomplete SNP pileup: {exc}", file=sys.stderr, flush=True)
                raise
            require_snp_pileup(prepared.generated_pileup, generated=True)
            self.checkpoint()

    def _command(self, command, name):
        self.checkpoint()
        scientific = name == "command"
        self.stage = "r-execution" if scientific else ("pileup" if name == "preparation" else name)
        log = None
        log_name = None
        record = self.record
        if record is not None:
            log = self.work.parent / f"{name}.log"
            log_name = Path(record["log"]).with_name(log.name).as_posix()
            if scientific:
                record["command"] = command
            else:
                record.update(preparation_command=command, preparation_log=log_name, preparation_exit_code=None)
            self.persist()
            label = self.workflow if scientific else name
            print(f"Workflow step {self.step_id}: {label} (log: {log_name})", file=sys.stderr, flush=True)
        elif not scientific:
            print("$ " + shlex.join(command), flush=True)
        self.checkpoint()
        entry = {"stage": self.stage, "exit_code": None}
        self.commands.append(entry)
        try:
            code = self.run_process(command, self.cwd, log)
        finally:
            if self.workflow in CALLERS:
                self._restore_resources()
                os.environ.update(THREAD_LIMITS)
            self.checkpoint()
        if type(code) is not int or code < 0:
            raise PlanExecutionError("execution.process", f"{self.stage} returned an invalid exit code.")
        entry["exit_code"] = code
        if record is not None:
            if not scientific:
                record["preparation_exit_code"] = code
            if scientific or code:
                record["exit_code"] = code
        if code:
            raise ProcessFailure(f"{self.step_id or self.workflow} {self.stage}", code, log_name)
        return code

    @contextmanager
    def _phase(self, name):
        self.stage = name
        with phase(name, workflow=self.workflow, step=self.step_id):
            self.checkpoint()
            yield
            self.checkpoint()

    def calculate(self, script: Path, native: list[str], validate, root: Path) -> dict:
        """Publish only after a successful command and validated scientific output."""
        with self._phase("presentation-preparation"):
            command = presentation.prepare_presentation(self.request, script, native)
        with self._phase("r-execution"):
            self._command(command, "command")
        with self._phase("output-validation"):
            if self.workflow == "fetal-sex":
                from newpat_scientific.fetal_sex import publish_outputs
                publish_outputs(self.request)
            elif self.workflow == "cpi":
                from newpat_scientific.cpi import publish_cpi_summary
                publish_cpi_summary(self.request)
            artifacts = validate()
        with self._phase("presentation-finalization"):
            rendered = presentation.finish_presentation(self.request, root)
        if rendered is not None:
            artifacts["presentation"] = rendered
        for warning in artifacts.get("quality_warnings", []):
            print(f"NewPat output warning [{warning['code']}]: {warning}", file=sys.stderr, flush=True)
        self.checkpoint()
        return artifacts
