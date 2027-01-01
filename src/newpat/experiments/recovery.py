"""Inspect recorded containers and stop only those owned by the selected run.

Inspection never rewrites the original run status. It is not scientific resume.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any

from newpat.errors import RuntimeExecutionError, ValidationError
from newpat.experiments.engine_contract import PLAN_WORKFLOWS
from newpat.paths import ARCHIVE_INTERNAL_DIRECTORIES
from newpat.preferences import settings_file_lock
from newpat.processes import background_process_options, producer_active
from newpat.resources import ResourceLockBusy, admission_directory, resource_file_lock
from newpat.experiments.tracking import read_run_metadata, read_run_status, utc_now
from newpat.experiments.transport import cleanup_process_options


CONTAINER_NAME = re.compile(r"newpat-run-[0-9a-f]{32}\Z")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
CONTAINER_ID = re.compile(r"[0-9a-f]{64}\Z")
LIVE_STATES = frozenset({"created", "running", "restarting", "paused"})
FINISHED_STATES = frozenset({"exited", "dead"})
RECOVERABLE_STATES = LIVE_STATES | FINISHED_STATES
CONTAINER_STATES = RECOVERABLE_STATES | {"removing"}
_MISSING = re.compile(
    r"(?:Error(?: response from daemon)?: )?No such (?:container|object)(?:: (\S+))?", re.IGNORECASE,
)


def reports_missing_container(message: str, target: str) -> bool:
    """Only accept a single-target Docker error. Reject conflicting names or extra diagnostics."""
    match = _MISSING.fullmatch(message.strip())
    return bool(match and match[1] in (None, target))


def cleanup_targets(report: dict) -> list[dict]:
    """Use the same ownership check in the desktop, the wizard and the actual stop."""
    if report.get("backend_matches") is not True or report.get("error"):
        return []
    targets = [item for item in report["containers"] if item.get("state") in RECOVERABLE_STATES]
    return targets if all(item.get("owned") is True for item in targets) else []


def cleanup_confirmed(report: dict, *, allow_stopped: bool = False) -> bool:
    """Stopping the calculation can succeed even when a volume remains to be removed."""
    items = report.get("containers", [])
    if not items or report.get("backend_matches") is not True or report.get("error"):
        return False
    accepted = ("removed", "absent", "stopped") if allow_stopped else ("removed", "absent")
    return all(item.get("state") == "absent" or item.get("cleanup", {}).get("status") in accepted
               for item in items)


def ownership_labels(run_dir: Path, run_id: str) -> dict[str, str]:
    return {
        "org.newpat.product": "newpat-desktop",
        "org.newpat.run-id": run_id,
        "org.newpat.run-path-sha256": hashlib.sha256(
            str(run_dir.resolve()).encode("utf-8")
        ).hexdigest(),
    }


def _load_record(runner, run_dir: Path) -> tuple[Path, dict[str, Any]]:
    run_dir = run_dir.expanduser().resolve()
    runs_root = runner.layout.runs_dir.resolve()
    if run_dir == runs_root or not run_dir.is_relative_to(runs_root):
        raise ValidationError("Scegliere un run all'interno della cartella risultati configurata.")
    try:
        record = read_run_metadata(run_dir)
    except (OSError, ValueError) as exc:
        raise ValidationError(f"Impossibile leggere il record del run: {run_dir}") from exc
    if not isinstance(record.get("commands"), list):
        raise ValidationError("Schema del record del run non supportato.")
    # A missing command identity must not be interpreted as a run that never
    # started a container. Validate every entry before contacting the runtime.
    for command in record["commands"]:
        name = command.get("container_name") if isinstance(command, dict) else None
        if not isinstance(name, str) or not CONTAINER_NAME.fullmatch(name):
            raise ValidationError("Nome del container non verificabile nel registro dell'esecuzione.")
        if "container_cleanup" in command:
            cleanup = command["container_cleanup"]
            if not isinstance(cleanup, dict) or not isinstance(cleanup.get("status"), str):
                raise ValidationError("Esito della pulizia del container non leggibile.")
    return run_dir, record


def _inspect(runner, name: str, *, timeout: int = 20) -> dict[str, Any]:
    command = ["docker", "container", "inspect", name, "--format",
               '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},'
               '"labels":{{json .Config.Labels}},"state":{{json .State.Status}}}']
    try:
        # Do not ensure/start a WSL daemon for this read-only observation.
        result = subprocess.run(
            runner._transport.command(command, runner._environment()),
            env=runner._environment(), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=False,
            stdin=subprocess.DEVNULL, **background_process_options(),
        )
        if result.returncode:
            missing = reports_missing_container(result.stderr, name)
            return {"state": "absent" if missing else "unavailable",
                    "error": result.stderr.strip()}
        value = json.loads(result.stdout)
        if (not isinstance(value, dict) or not isinstance(value.get("id"), str)
                or not CONTAINER_ID.fullmatch(value["id"])
                or not isinstance(value.get("state"), str)
                or value["state"] not in CONTAINER_STATES):
            raise ValueError("Risposta del runtime non valida.")
        return value
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError, RuntimeExecutionError,
            ValidationError) as exc:
        return {"state": "unavailable", "error": str(exc)}


def reconcile_run(runner, run_dir: Path, *, stop: bool = False) -> dict[str, Any]:
    run_dir, record = _load_record(runner, run_dir)
    return _reconcile_record(runner, run_dir, record, read_run_status(run_dir, record), stop=stop)


def _recovery_history(destination: Path) -> list:
    try:
        mode = destination.lstat().st_mode
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise ValidationError("Impossibile verificare il precedente recovery.json.") from exc
    if stat.S_ISLNK(mode):
        raise ValidationError("recovery.json non deve essere un collegamento simbolico.")
    try:
        previous_reports = read_run_metadata(destination.parent, destination.name).get("observations")
        if not isinstance(previous_reports, list) or not all(isinstance(item, dict) for item in previous_reports):
            raise ValueError
        return previous_reports
    except (OSError, ValueError) as exc:
        raise ValidationError("Il precedente recovery.json non è leggibile o ha un formato non supportato.") from exc


def _native_daemon_matches(runner, expected: str, *, timeout: int = 20) -> bool:
    """A context name alone cannot identify the Docker daemon behind it."""
    try:
        environment = runner._environment()
        result = subprocess.run(
            runner._transport.command(["docker", "info", "--format", "{{.ID}}"], environment),
            env=environment, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, check=False, stdin=subprocess.DEVNULL, **background_process_options(),
        )
        return result.returncode == 0 and result.stdout.strip() == expected
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeExecutionError, ValidationError):
        return False


def _observe_containers(runner, run_dir: Path, record: dict, status: str, *, stop: bool) -> dict[str, Any]:
    transport = record.get("transport", {})
    current = runner._transport.metadata
    backend_matches = isinstance(transport, dict) and all(
        transport.get(key) == current.get(key) for key in ("backend", "wsl_distro", "lima_home", "lima_instance")
    )
    runtime = record.get("runtime")
    runtime = runtime if isinstance(runtime, dict) else {}
    native = current.get("backend") == "native"
    daemon = runtime.get("docker_daemon_id")
    verified_daemon = False
    if native and backend_matches:
        target = transport.get("docker_target_sha256")
        if target is not None:
            backend_matches = bool(target and target == current.get("docker_target_sha256"))
        if backend_matches and record["commands"] and daemon is not None:
            verified_daemon = (isinstance(daemon, str) and bool(daemon)
                               and _native_daemon_matches(runner, daemon))
            backend_matches = verified_daemon
    report = {
        "run_dir": str(run_dir), "run_name": record.get("run_name", run_dir.name),
        "recorded_status": status, "observed_at": utc_now(),
        "backend_matches": backend_matches, "containers": [], "stop_requested": stop,
    }
    run_id = record.get("run_id")
    valid_id = isinstance(run_id, str) and re.fullmatch(r"[0-9a-f]{32}", run_id)
    expected_labels = ownership_labels(run_dir, run_id) if valid_id else {}
    image = runtime.get("image_id")
    # Sample the producer *before* inspecting the runtime. An absent reply
    # received just as the child exits must not confirm an earlier stop.
    grant = record.get("concurrent_execution")
    reservation = grant.get("reservation_id") if isinstance(grant, dict) else None
    starting = set()
    if (backend_matches and valid_id and isinstance(reservation, str)
            and re.fullmatch(r"[0-9a-f]{32}", reservation)
            and producer_active(admission_directory(Path.home().resolve(), current) / (reservation + ".launch"))):
        starting = {cmd["container_name"] for cmd in record["commands"] if cmd.get("status") == "running"}
    for name in dict.fromkeys(command["container_name"] for command in record["commands"]):
        item: dict[str, Any] = {"container_name": name, "owned": False}
        report["containers"].append(item)
        if not backend_matches:
            item.update(state="identity_mismatch", error="Impossibile confermare il runtime del run.")
            continue
        observed = _inspect(runner, name)
        # Context names can keep their value while their endpoint changes.
        # A negative inspection especially must belong to the recorded daemon.
        if verified_daemon and not _native_daemon_matches(runner, daemon):
            report["backend_matches"] = backend_matches = False
            item.update(state="identity_mismatch", error="Motore Docker cambiato o non verificabile.")
            continue
        if native and observed["state"] == "absent" and not verified_daemon:
            # Older records may still positively identify a live container via
            # its labels. Absence on an unverified daemon proves nothing.
            item.update(state="unavailable", error="Identità del motore Docker non verificata.")
            continue
        if observed["state"] == "absent" and name in starting:
            item["state"] = "starting"
            continue
        item["state"] = observed["state"]
        if observed.get("error"):
            item["error"] = observed["error"]
        if "id" not in observed:
            continue
        item["container_id"] = observed["id"]
        labels = observed.get("labels") or {}
        item["owned"] = bool(
            expected_labels and isinstance(labels, dict)
            and all(labels.get(key) == value for key, value in expected_labels.items())
            and observed.get("name") == "/" + name
            and isinstance(image, str) and IMAGE_ID.fullmatch(image)
            and observed.get("image") == image
        )
        if not item["owned"]:
            item["error"] = (
                "Identita non confermata: i record precedenti alla 0.7.2 sono consultabili "
                "ma non autorizzano l'arresto automatico."
            )
    return report


def _recover_container(runner, item: dict, *, native: bool, daemon: str | None, graceful: bool) -> dict:
    """Only credit a terminal state observed on the verified native engine."""
    identifier = item["container_id"]
    if not native or daemon is None:
        cleanup = runner._stop_container(identifier, graceful_stop=graceful)
        # Legacy native records can positively identify a container, but a
        # missing ID alone cannot establish absence on the original engine.
        if native and cleanup.get("status") == "absent":
            return {**cleanup, "status": "not_confirmed", "reason": "unverified_daemon"}
        return cleanup
    cleanup = runner._stop_container(identifier, graceful_stop=graceful, expected_daemon=daemon)
    if cleanup.get("status") not in {"removed", "absent", "stopped"}:
        return cleanup
    # Inspect the immutable ID, not a possibly reused name. Check the engine
    # again after the observation, before publishing any success in the journal.
    final = _inspect(runner, identifier, timeout=5)
    if not _native_daemon_matches(runner, daemon, timeout=5):
        return {**cleanup, "status": "not_confirmed", "reason": "unverified_daemon"}
    if final["state"] == "absent":
        return cleanup
    if (cleanup["status"] == "stopped" and final.get("id") == identifier
            and final["state"] in FINISHED_STATES):
        return cleanup
    return {**cleanup, "status": "not_confirmed", "reason": "terminal_state_unverified"}


def _reconcile_record(runner, run_dir: Path, record: dict, status: str, *, stop: bool) -> dict[str, Any]:
    if stop and runner.dry_run:
        raise ValidationError("L'arresto richiede una verifica reale; rimuovere --dry-run.")
    report = _observe_containers(runner, run_dir, record, status, stop=stop)
    # A repeated stop may find every recorded container already absent.
    # No cleanup command or journal write is needed in that case.
    if not stop or cleanup_confirmed(report):
        return report
    pending = [item["container_name"] for item in report["containers"] if item["state"] == "starting"]
    if pending and report["backend_matches"]:
        report["run_id"] = record["run_id"]
        report["stop_pending"] = True
        _append_observation(run_dir / "recovery.json", report)
        _defer_stop(runner, run_dir, record["run_id"], pending[0])
        return report
    return _finish_stop(runner, run_dir, record, report)


def _defer_stop(runner, run_dir, run_id, name):
    """The original CLI or desktop may already be gone. Retry independently."""
    code = ("import sys; sys.path.insert(0,sys.argv.pop(1)); "
            "from newpat.experiments.recovery import retry_pending_stop; "
            "retry_pending_stop(*sys.argv[1:])")
    try:
        subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", code, str(Path(__file__).resolve().parents[2]),
             str(run_dir), run_id, name], env=runner._environment(),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            **cleanup_process_options(),
        )
    except OSError:
        # The durable request remains unconfirmed. The CLI asks the user to
        # inspect and retry instead of promising that the worker has started.
        return


def retry_pending_stop(directory: str, run_id: str, name: str) -> None:
    """Watch only the requested command, never stop by name or by PID."""
    from newpat.experiments.runner import DockerComposeRunner
    from newpat.paths import ProjectLayout

    runner = DockerComposeRunner(ProjectLayout.discover())
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        run_dir, record = _load_record(runner, Path(directory))
        if record.get("run_id") != run_id:
            return
        report = _observe_containers(runner, run_dir, record, read_run_status(run_dir, record), stop=True)
        target = next((item for item in report["containers"] if item["container_name"] == name), None)
        if not target or not report["backend_matches"]:
            return
        if target in cleanup_targets(report):
            report["containers"] = [target]
            _finish_stop(runner, run_dir, record, report)
            return
        if target["state"] != "starting":
            return
        time.sleep(0.5)


def _finish_stop(runner, run_dir: Path, record: dict, report: dict) -> dict:
    # A client/VM interruption can leave an exited container and its anonymous
    # scratch volume behind. The same identity checks govern its removal.
    recoverable = cleanup_targets(report)
    if not recoverable:
        raise ValidationError("Nessun container identificato in modo sicuro per la pulizia di questo run.")
    destination = run_dir / "recovery.json"
    # Refuse an unreadable journal before stopping any container.
    try:
        _recovery_history(destination)
    except ValidationError as exc:
        raise ValidationError(f"{exc} arresto non eseguito.") from exc
    workflow = record.get("bundled_workflow")
    graceful = isinstance(workflow, str) and workflow in PLAN_WORKFLOWS
    # Multiple clients may stop concurrently. Hold a shared lease until the
    # journal is durable, so a nonzero exit cannot outrun its stop evidence.
    native = runner._transport.metadata.get("backend") == "native"
    runtime = record.get("runtime")
    daemon = runtime.get("docker_daemon_id") if isinstance(runtime, dict) else None
    with resource_file_lock(run_dir / "recovery-stop.lock", exclusive=False):
        report["run_id"] = record["run_id"]
        for item in recoverable:
            item["cleanup"] = _recover_container(
                runner, item, native=native, daemon=daemon, graceful=graceful)
            if item["cleanup"].get("reason") == "unverified_daemon":
                report["backend_matches"] = False
                break
        _append_observation(destination, report)
    return report


def command_stopped_by_user(run_dir: Path, run_id: str, stage: dict) -> bool:
    """Only credit confirmed stops of this live command, never an exit code alone."""
    guard = run_dir / "recovery-stop.lock"
    expected_id = stage["container_diagnostics"].get("container_id")
    try:
        if not guard.is_file():
            return False
        # Stop, removal and journal lock take at most 20, 15 and 5 seconds,
        # plus up to four 5-second native identity and terminal checks.
        deadline = time.monotonic() + 61
        while True:
            try:
                with resource_file_lock(guard, exclusive=True):
                    history = _recovery_history(run_dir / "recovery.json")
                break
            except ResourceLockBusy:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.05)
    except (OSError, ValidationError):
        return False

    for report in reversed(history):
        items = report.get("containers")
        if (report.get("run_id") != run_id or report.get("backend_matches") is not True
                or report.get("stop_requested") is not True or not isinstance(items, list)):
            continue
        for item in items:
            if (isinstance(item, dict) and item.get("owned") is True
                    and item.get("container_name") == stage["container_name"]
                    and isinstance(item.get("container_id"), str) and CONTAINER_ID.fullmatch(item["container_id"])
                    and (not expected_id or expected_id == item["container_id"])
                    and isinstance(item.get("state"), str) and item["state"] in LIVE_STATES
                    and isinstance(item.get("cleanup"), dict)
                    and item["cleanup"].get("status") in ("removed", "stopped")):
                return True
    return False


def _append_observation(destination: Path, report: dict) -> None:
    # Container cleanup can take minutes. Serialize only the journal update and
    # read it again under the lock to keep observations from other clients.
    with settings_file_lock(destination):
        previous_reports = _recovery_history(destination)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                             prefix=".recovery-", suffix=".json", delete=False) as handle:
                temporary = Path(handle.name)
                json.dump({"schema_version": 1, "observations": [*previous_reports, report]},
                          handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            temporary.replace(destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def incomplete_runs(runner) -> list[dict[str, Any]]:
    reports = []
    if not runner.layout.runs_dir.is_dir():
        return reports
    # Match the archive's grouping folders, never descending into a run's
    # contents or crossing a symlink or a Windows junction.
    for directory, directories, files in os.walk(runner.layout.runs_dir, followlinks=False):
        path = Path(directory) / "run.json"
        if "run.json" not in files:
            directories[:] = sorted(name for name in directories
                                    if name not in ARCHIVE_INTERNAL_DIRECTORIES
                                    and not (path.parent / name).is_junction())
            continue
        directories.clear()
        try:
            run_dir, record = _load_record(runner, path.parent)
            cleanup_pending = any(
                command.get("container_cleanup", {}).get("status") in {"stopped", "not_confirmed"}
                for command in record["commands"]
            )
            status = read_run_status(run_dir, record)
            if status not in {"planned", "succeeded"} or cleanup_pending:
                reports.append(_reconcile_record(runner, run_dir, record, status, stop=False))
        except (ValidationError, OSError) as exc:
            reports.append({"run_dir": str(path.parent), "run_name": path.parent.name,
                            "recorded_status": "unreadable", "observed_at": utc_now(),
                            "backend_matches": False, "containers": [], "stop_requested": False,
                            "error": str(exc)})
    return reports
