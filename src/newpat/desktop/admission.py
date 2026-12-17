"""Coordinate CPU and memory grants across NewPat clients on one runtime."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from dataclasses import dataclass, replace
from functools import partial
import json
import math
from pathlib import Path
import subprocess
import threading
import time
import uuid

from newpat.errors import RuntimeExecutionError, ValidationError
from newpat.experiments.options import ExecutionOptions, MIN_MEMORY_MIB
from newpat.experiments.recovery import _native_daemon_matches
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.transport import DockerTransport, WslDockerTransport
from newpat.preferences import settings_file_lock
from newpat.processes import background_process_options, producer_active, producer_lease
from newpat.resources import (
    ResourceLockBusy, ResourceManager, _config_bytes, _wsl_ticket_distro, admission_directory,
    analysis_reservation,
    fixed_execution_budget, resource_file_lock,
)


_ORPHAN_INTERVAL = 2.0
_ADMISSION_POLL_SECONDS = 0.3


# Notifications are local hints. Only a fresh check under the shared file
# lock can grant resources, including after a missed or spurious wake-up.
_waiters: dict[Path, set[threading.Event]] = {}
_waiters_lock = threading.Lock()


@dataclass(frozen=True)
class Allocation:
    cpus: float | None
    memory_mib: int | None
    participants: int

    def apply_to(self, requested: ExecutionOptions) -> ExecutionOptions:
        """Bound manual limits and enforce both shares when jobs run together."""
        def limit(explicit, assigned):
            if assigned is None or (self.participants == 1 and explicit is None):
                return explicit
            return assigned

        return replace(requested, cpus=limit(requested.cpus, self.cpus),
                       memory_mb=limit(requested.memory_mb, self.memory_mib))


def _share(available, lanes, pending, limits):
    # When all waiting jobs fit, reserve only what a capped peer can use.
    # Unknown (including older) peers retain their proportional share.
    if lanes == pending:
        for limit in sorted(limits):
            if lanes == 1 or limit >= available // lanes:
                break
            available -= limit
            lanes -= 1
    return available // lanes


def _allocate(cpus, memory, requested, running, pending, waiting=()):
    """Divide the uncommitted capacity only. CPU quotas use Docker's nanocpu unit."""
    participants = len(running) + pending
    if memory is not None and memory < MIN_MEMORY_MIB:
        memory = None
    if cpus is None or memory is None or any(
        row["cpus"] is None or row["memory_mib"] is None for row in running
    ):
        if running:
            return None
        # Admit one calculation exclusively. A missing measurement must not
        # discard a known bound on the other explicitly requested resource.
        cpu_cap = min(requested.cpus, cpus) if requested.cpus is not None and cpus is not None else None
        mem_cap = min(requested.memory_mb, memory) if requested.memory_mb is not None and memory is not None else None
        return Allocation(cpu_cap, mem_cap, 1)
    total_cpu = round(cpus * 10**9)
    requested_cpu = round((requested.cpus or cpus) * 10**9)
    if total_cpu < 1 or requested_cpu < 1:
        raise ValidationError("Il limite CPU è inferiore alla precisione supportata dal runtime.")
    free_cpu = total_cpu - sum(round(row["cpus"] * 10**9) for row in running)
    free_mem = memory - sum(row["memory_mib"] for row in running)
    # An automatic concurrent job normally gets at least one CPU and its
    # proportional share of guest RAM. Explicit smaller ceilings are honored.
    cpu_floor = min(total_cpu, 10**9, requested_cpu)
    mem_per_cpu = max(MIN_MEMORY_MIB, math.floor(memory / max(1, math.floor(cpus))))
    mem_floor = min(memory, requested.memory_mb or memory, mem_per_cpu)
    if free_cpu < max(1, cpu_floor) or free_mem < mem_floor:
        return None
    lanes = max(1, min(pending, free_cpu // 10**9, free_mem // mem_per_cpu))
    cpu_caps = (round(row["requested_cpus"] * 10**9) for row in waiting if row.get("requested_cpus") is not None)
    mem_caps = (row["requested_memory_mib"] for row in waiting if row.get("requested_memory_mib") is not None)
    cpu_quota = min(requested_cpu, _share(free_cpu, lanes, pending, cpu_caps)) / 10**9
    memory_quota = min(requested.memory_mb or memory, _share(free_mem, lanes, pending, mem_caps))
    return Allocation(cpu_quota, memory_quota, participants)


@dataclass(frozen=True)
class _Orphan:
    path: Path
    contents: bytes | None
    distro: str | None
    damaged: bool
    daemon_id: str | None
    identity_backup: bytes | None


def _parse_ticket(contents):
    """Treat incomplete grants as unknown reservations, never as free capacity."""
    try:
        row = json.loads(contents)
        if not isinstance(row, dict) or row.get("state") not in ("preparing", "ready", "running"):
            return None
        if row["state"] == "running":
            if type(row.get("participants")) is not int or row["participants"] < 1:
                return None
            ExecutionOptions(cpus=row["cpus"], memory_mb=row["memory_mib"])
        else:
            if row["state"] == "ready" and type(row.get("since")) is not int:
                return None
            ExecutionOptions(cpus=row.get("requested_cpus"), memory_mb=row.get("requested_memory_mib"))
    except (ValueError, KeyError, RecursionError, ValidationError):
        return None
    return row


def _native_ticket_daemon(contents, backup):
    """Read identity independently of allocation parsing, including older tickets."""
    try:
        try:
            data = json.loads(contents or b"{}")
        except (ValueError, RecursionError):
            data = None
        recorded = data.get("docker_daemon_id") if isinstance(data, dict) else None
        daemon = json.loads(backup) if backup is not None else recorded
        if not isinstance(daemon, str) or not daemon.strip() or (recorded is not None and daemon != recorded):
            raise ValueError
        return daemon
    except (ValueError, RecursionError) as exc:
        raise RuntimeExecutionError(
            "Identità Docker della prenotazione non verificabile. Ripristinare la registrazione originale "
            "e controllare il motore prima di riprovare.", code="native_reservation_unverified") from exc


class DesktopAdmission:
    def __init__(self, runtime, job_id, *, home=None, wakeup=None):
        self.wakeup = wakeup if wakeup is not None else threading.Event()
        self.wsl_distro = runtime["wsl_distro"] if runtime["backend"] == "wsl" else None
        self.home = (home or Path.home()).resolve()
        self.backend = runtime["backend"]
        self.directory = admission_directory(self.home, runtime)
        self.id = job_id
        self.path = self.directory / (job_id + ".json")
        self._identity_suffix = {"native": ".daemon", "wsl": ".wsl"}.get(self.backend)
        # Aliases have distinct target directories but can refer to one daemon.
        # Serialize their grants even before the runtime identity is known.
        guard_dir = self.directory.parent if self.backend == "native" else self.directory
        self.guard = guard_dir / "admission"
        self.unconfirmed_cleanup = False
        self._orphan_checks = {}
        self._last_orphan_check = None

    @contextmanager
    def _watch_queue(self):
        # Subscribe before the first check. A release between a failed
        # attempt and wait() must remain visible to the waiter.
        with _waiters_lock:
            _waiters.setdefault(self.guard, set()).add(self.wakeup)
        try:
            yield
        finally:
            with _waiters_lock:
                events = _waiters[self.guard]
                events.remove(self.wakeup)
                if not events:
                    del _waiters[self.guard]

    def _notify_waiters(self):
        with _waiters_lock:
            events = tuple(_waiters.get(self.guard, ()))
        for event in events:
            event.set()

    def wait_for_change(self):
        # Other client processes and unconfirmed exits still need polling.
        return self.wakeup.wait(_ADMISSION_POLL_SECONDS)

    def _ticket_paths(self):
        """Read all native registrations under one lock, excluding Lima and WSL."""
        directories = {self.directory}
        if self.backend == "native":
            for folder in self.directory.parent.iterdir():
                if folder.is_symlink() or folder.is_junction():
                    raise ValidationError("Cartella di coordinamento non valida.")
                if folder.is_dir() and (folder / ".native").is_file():
                    directories.add(folder)
        for folder in directories:
            if folder.exists():
                # A surviving identity also covers loss of the allocation file.
                suffixes = {".json", self._identity_suffix}
                yield from {path.with_suffix(".json") for path in folder.iterdir() if path.suffix in suffixes}

    @staticmethod
    def _write(path, row):
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(row, allow_nan=False), encoding="utf-8")
        temporary.replace(path)

    def _remove(self, path, *, quarantine=False):
        if quarantine:
            path.replace(path.with_suffix(f".{uuid.uuid4().hex}.invalid"))
        else:
            path.unlink(missing_ok=True)
        if self._identity_suffix:
            path.with_suffix(self._identity_suffix).unlink(missing_ok=True)
        path.with_suffix(".owner").unlink(missing_ok=True)
        path.with_suffix(".launch").unlink(missing_ok=True)
        path.with_suffix(".tmp").unlink(missing_ok=True)

    @contextmanager
    def registration(self, options=None):
        """Register before input hashing. A surviving producer retains its own lease."""
        # Registering precedes the runner's own analysis_session. Acquire the
        # shared lease first so an updater never races a new registration.
        try:
            with analysis_reservation(home=self.home, backend=self.backend), self._register(options):
                yield
        finally:
            # Release the queue file lock and owner lease before waking peers.
            self._notify_waiters()

    @contextmanager
    def _register(self, options):
        owner = self.path.with_suffix(".owner")
        if self.directory.parent.is_symlink() or self.directory.is_symlink():
            raise ValidationError("Cartella di coordinamento non valida.")
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            with resource_file_lock(owner, exclusive=True):
                with settings_file_lock(self.guard):
                    if self.path.exists() or (
                            self._identity_suffix and self.path.with_suffix(self._identity_suffix).exists()):
                        raise ValidationError("Identificativo di esperimento già registrato.")
                    if self.backend == "native":
                        self._write(self.directory / ".native", True)
                    ticket = {"state": "preparing"}
                    if options is not None:
                        ticket.update(requested_cpus=options.cpus, requested_memory_mib=options.memory_mb)
                    if self.wsl_distro:
                        # WSL distributions share a queue. Retain the original
                        # daemon identity even if the ticket becomes unreadable.
                        self._write(self.path.with_suffix(".wsl"), self.wsl_distro)
                    self._write(self.path, ticket)
                try:
                    yield
                finally:
                    with settings_file_lock(self.guard):
                        if not self.unconfirmed_cleanup:
                            self.path.unlink(missing_ok=True)
                            if self._identity_suffix:
                                self.path.with_suffix(self._identity_suffix).unlink(missing_ok=True)
        finally:
            # Owner filenames are unique. Without a registration no other
            # client will ever open this file again.
            if not self.path.exists():
                owner.unlink(missing_ok=True)
                self.path.with_suffix(".launch").unlink(missing_ok=True)

    @staticmethod
    def _has_owner(path):
        try:
            with resource_file_lock(path.with_suffix(".owner"), exclusive=True):
                return producer_active(path.with_suffix(".launch"))
        except ResourceLockBusy:
            return True

    def _peer_ticket(self, path, orphans, *, require_unowned=False):
        contents = _config_bytes(path)
        backup = _config_bytes(path.with_suffix(self._identity_suffix)) if self._identity_suffix else None
        if contents is None and backup is None:
            return None
        row = _parse_ticket(contents) if contents is not None else None
        # A durable grant cannot become a harmless preparation merely by
        # losing its state field, even when the owner process has exited.
        if self.backend == "native" and backup is not None and row is not None and row["state"] != "running":
            row = None
        distro = None
        if self.wsl_distro and (backup is not None or row is None or row["state"] == "running"):
            distro = _wsl_ticket_distro(contents, backup)
        if self._has_owner(path):
            if require_unowned:
                raise ResourceLockBusy("Prenotazione attiva.")
            if row is None:
                raise RuntimeExecutionError("Prenotazione attiva non leggibile.", code="admission_failed")
            if self.backend == "native" and backup is not None:
                row["docker_daemon_id"] = _native_ticket_daemon(contents, backup)
            return row
        if row is not None and row["state"] != "running":
            self._remove(path)
            return None
        daemon = _native_ticket_daemon(contents, backup) if self.backend == "native" else None
        orphans.append(_Orphan(path, contents, distro, row is None, daemon, backup))
        return row or {"state": "running", "cpus": None, "memory_mib": None}

    def _check_orphans(self, paths, recent, runtime_idle):
        # Only probe after both client and producer have released their leases.
        # Two spaced idle observations then cover late runtime state changes.
        observed = {}
        retired = 0
        for ticket in paths:
            if recent and ticket in self._orphan_checks:
                continue
            previously_idle = self._orphan_checks.pop(ticket, False)
            path = ticket.path
            if ticket.daemon_id:
                idle = runtime_idle(path.stem, daemon_id=ticket.daemon_id)
            elif ticket.distro:
                idle = runtime_idle(path.stem, wsl_distro=ticket.distro)
            else:
                idle = runtime_idle(path.stem)
            if previously_idle and idle:
                with settings_file_lock(self.guard):
                    # Another client could have replaced or reclaimed it during
                    # the two runtime probes. Only retire what we observed.
                    if _config_bytes(path) != ticket.contents or self._has_owner(path):
                        continue
                    if (self._identity_suffix and
                            _config_bytes(path.with_suffix(self._identity_suffix)) != ticket.identity_backup):
                        continue
                    self._remove(path, quarantine=ticket.damaged and ticket.contents is not None)
                    retired += 1
            else:
                observed[ticket] = idle
        if observed:
            # Start the quiet interval after all slow probes finish. Otherwise
            # the first result may already have expired before the next poll.
            self._orphan_checks.update(observed)
            self._last_orphan_check = time.monotonic()
        return retired

    def _require_idle(self, runtime_idle):
        """Under the exclusive resource lease, reconcile without claiming capacity."""
        orphans = []
        with settings_file_lock(self.guard):
            for path in list(self._ticket_paths()):
                self._peer_ticket(path, orphans, require_unowned=True)
        if not orphans:
            return

        self._check_orphans(orphans, False, runtime_idle)
        # Multiple native contexts can leave orphans on separate daemons.
        # Reclaim the verified subset, while retaining the veto of all others.
        candidates = [ticket for ticket in orphans if self._orphan_checks.get(ticket)]
        if not candidates:
            raise ResourceLockBusy("Analisi precedente ancora attiva.")
        time.sleep(_ORPHAN_INTERVAL)
        # A second busy observation, a new owner or a changed/missing
        # ticket must veto this attempt, even if the directory is now empty.
        if self._check_orphans(candidates, False, runtime_idle) != len(orphans):
            raise ResourceLockBusy("Impossibile confermare la fine delle analisi precedenti.")
        with settings_file_lock(self.guard):
            if any(self._ticket_paths()):
                raise ResourceLockBusy("Prenotazioni ancora presenti.")

    def acquire(self, cpus, memory, options, runtime_idle, *, queue_snapshot, wait, daemon_id=None):
        """Recheck FIFO order, reservations and capacity on every wake-up."""
        attempts = 0
        started = time.monotonic()
        with self._watch_queue():
            while True:
                self.wakeup.clear()
                # Never take the desktop manager lock under the file lock.
                queued, limits = queue_snapshot(cpus)
                attempts += 1
                allocation = self.try_admit(cpus, memory, options, runtime_idle,
                                            queued=queued, queued_limits=limits, daemon_id=daemon_id)
                if allocation is not None:
                    return allocation, attempts, time.monotonic() - started
                wait(attempts == 1)

    def try_admit(self, cpus, memory, options, runtime_idle, *, queued=0, queued_limits=None, daemon_id=None):
        orphans = []
        local = dict(queued_limits or {})
        with settings_file_lock(self.guard):
            running, waiting, earlier = [], [], False
            mine = json.loads(self.path.read_text(encoding="utf-8"))
            if mine["state"] == "running":
                return Allocation(mine["cpus"], mine["memory_mib"], mine["participants"])
            if mine["state"] == "preparing":
                mine = {"state": "ready", "since": time.monotonic_ns(),
                        "requested_cpus": options.cpus, "requested_memory_mib": options.memory_mb}
                if self.backend == "native" and daemon_id:
                    mine["docker_daemon_id"] = daemon_id
                self._write(self.path, mine)
            for path in self._ticket_paths():
                if path == self.path:
                    continue
                row = self._peer_ticket(path, orphans)
                if row is None:
                    continue
                # A queued GUI submission may have registered between the
                # manager snapshot and this scan. Its real ticket wins.
                local.pop(path.stem, None)
                if self.backend == "native":
                    peer = row.get("docker_daemon_id")
                    if daemon_id and peer and daemon_id != peer:
                        continue
                    if path.parent != self.directory and not peer and row["state"] != "running":
                        # Do not let an unprobed context block another runtime.
                        continue
                if row["state"] == "running":
                    running.append(row)
                else:
                    waiting.append(row)
                    if row["state"] == "ready" and (row["since"], path) < (mine["since"], self.path):
                        earlier = True
            waiting.extend({"requested_cpus": option.cpus, "requested_memory_mib": option.memory_mb}
                           for option in local.values())
            pending = 1 + len(waiting) + queued
            allocation = None if earlier else _allocate(cpus, memory, options, running, pending, waiting)
            recent = (self._last_orphan_check is not None
                      and time.monotonic() - self._last_orphan_check < _ORPHAN_INTERVAL)
            # Reconcile even a partial stale reservation: otherwise solitary
            # future jobs could each inherit the same permanently reduced quota.
            pending_probe = any(not recent or self._orphan_checks.get(ticket, True) for ticket in orphans)
            admitted = allocation is not None and not pending_probe
            if admitted:
                record = {"state": "running", "cpus": allocation.cpus,
                          "memory_mib": allocation.memory_mib, "participants": allocation.participants}
                if self.wsl_distro:
                    record["wsl_distro"] = self.wsl_distro
                elif self.backend == "native" and daemon_id:
                    record["docker_daemon_id"] = daemon_id
                    # Publish identity first, under the same queue lock.
                    self._write(self.path.with_suffix(".daemon"), daemon_id)
                self._write(self.path, record)
        if admitted:
            # The next ready ticket may now be first and fit the remainder.
            self._notify_waiters()
            return allocation
        if self._check_orphans(orphans, recent, runtime_idle):
            self._notify_waiters()
        return None


def _project_idle(transport, job_id, *, wsl_distro=None, daemon_id=None, language="it"):
    # Docker Compose labels scientific containers with our unique project.
    # Exited containers no longer consume the running quota.
    command = ["docker", "ps", "--all", "--quiet", "--filter",
               "label=com.docker.compose.project=newpat-" + job_id]
    for status in ("created", "running", "restarting", "paused", "removing"):
        command.extend(["--filter", "status=" + status])
    try:
        if transport.backend == "wsl":
            if not isinstance(wsl_distro, str):
                raise ValidationError("Distribuzione WSL non identificata.")
            transport = WslDockerTransport(wsl_distro)
            # Never start a stopped distribution just to inspect a stale ticket.
            if not ResourceManager(transport).wsl_distribution_running():
                return True
        # docker ps needs no client paths, especially inside a different distribution.
        def probe(args):
            return subprocess.run(transport.command(args, {}), stdin=subprocess.DEVNULL,
                                  capture_output=True, check=True, timeout=8,
                                  **background_process_options()).stdout.strip()

        # An empty listing from a different daemon is not an idle observation.
        # Check both times, including after a named context was repointed.
        if probe(command):
            return False
        return daemon_id is None or probe(["docker", "info", "--format", "{{.ID}}"]) == daemon_id.encode()
    except (OSError, subprocess.SubprocessError, ValidationError, RuntimeExecutionError) as exc:
        message = ("Cannot confirm that the previous experiment has stopped. Check the runtime and retry."
                   if language == "en" else
                   "Impossibile verificare l’arresto dell’esperimento precedente. Controlla il runtime e riprova.")
        raise RuntimeExecutionError(message) from exc


def require_idle_queue(home: Path, backend: str):
    """Inspect the same pool and original daemon used for admission."""
    transport = DockerTransport() if backend == "native" else DockerTransport.from_environment()
    queue = DesktopAdmission(transport.metadata, "update", home=home)
    if queue.directory.parent.is_symlink() or queue.directory.is_symlink():
        raise ValidationError("Cartella di coordinamento non valida.")
    queue._require_idle(partial(_project_idle, transport))


class CoordinatedComposeRunner(DockerComposeRunner):
    """Register CLI and GUI experiments in the same per-runtime admission queue."""

    def __init__(self, *args, queued_siblings=lambda: 0, after_admission=lambda: None,
                 language="it", **kwargs):
        super().__init__(*args, **kwargs)
        self._admission = None
        self._queued_siblings = queued_siblings
        self._after_admission = after_admission
        self._scheduling_language = language

    def _project_idle(self, job_id, *, wsl_distro=None, daemon_id=None):
        return _project_idle(self._transport, job_id, wsl_distro=wsl_distro, daemon_id=daemon_id,
                             language=self._scheduling_language)

    def _base_command(self):
        command = super()._base_command()
        if self._admission is not None:
            command.extend(["--project-name", "newpat-" + self._admission.id])
        return command

    @contextmanager
    def record_run(self, *args, **kwargs):
        if self._record is not None:
            raise RuntimeExecutionError("Questo runner sta già registrando un’esecuzione.")
        requested = self.options
        previous = self._admission
        if previous is None and not self.dry_run:
            self._admission = DesktopAdmission(self._transport.metadata, uuid.uuid4().hex)
        self.admission_warning = False
        registration = ExitStack()
        try:
            if not self.dry_run:
                try:
                    registration.enter_context(self._admission.registration(requested))
                except (OSError, ValidationError, ResourceLockBusy) as exc:
                    raise RuntimeExecutionError(str(exc), code="admission_failed") from exc
            with super().record_run(*args, **kwargs) as record:
                yield record
        finally:
            # A wizard can reuse this runner for several experiments. A prior
            # allocation must not become a user limit or an orphan's identity.
            self.options = requested
            self._admission = previous
            # Stale tickets still go through normal orphan checks.
            self._release_resources(registration)

    def _queue_snapshot(self, cpus):
        return self._queued_siblings(), {}

    def _wait_for_admission(self, first_wait):
        if first_wait:
            self._write("In attesa delle risorse condivise con gli altri esperimenti.\n")
        self._admission.wait_for_change()

    def _prepare_runtime(self):
        result = super()._prepare_runtime()
        if (self._transport.backend == "native" and self._record is not None
                and not self._record.data["runtime"].get("docker_daemon_id", "").strip()):
            raise RuntimeExecutionError("Identità del motore Docker non disponibile.", code="runtime_check_failed")
        return result

    def _check_native_target(self, measured=None):
        if self._transport.backend == "native" and self._record is not None:
            daemon = self._record.data.get("runtime", {}).get("docker_daemon_id")
            if daemon and (measured != daemon if measured is not None else not _native_daemon_matches(self, daemon)):
                raise RuntimeExecutionError(
                    "Il motore Docker non corrisponde a quello verificato. Controllare il contesto e riprovare.",
                    code="runtime_check_failed")

    def _verify_inputs(self, phase):
        super()._verify_inputs(phase)
        if phase == "before_execution":
            # Admission and input hashing can both outlive a context switch.
            self._check_native_target()

    def _record_resource_snapshot(self):
        super()._record_resource_snapshot()
        if self.dry_run or self._record is None:
            return

        data = self._record.data
        snapshot = data["resource_snapshot"]
        self._check_native_target(snapshot.get("runtime", {}).get("docker_daemon_id"))
        capacity = fixed_execution_budget(snapshot)
        cpu, memory = capacity["cpu_limit"], capacity["memory_capacity_mib"]
        requested = self.options
        allocation, attempts, elapsed = self._admission.acquire(
            cpu, memory, requested, self._project_idle, queue_snapshot=self._queue_snapshot,
            wait=self._wait_for_admission, daemon_id=(data.get("runtime") or {}).get("docker_daemon_id"))
        self.options = allocation.apply_to(requested)
        data["concurrent_execution"] = {"policy": "fixed-at-admission",
                                        "reservation_id": self._admission.id,
                                        "participants_at_admission": allocation.participants,
                                        "requested_options": requested.as_dict(),
                                        "assigned_cpus": allocation.cpus,
                                        "assigned_memory_mib": allocation.memory_mib,
                                        "waited": attempts > 1,
                                        "admission_attempts": attempts,
                                        "admission_seconds": elapsed}
        self._after_admission()
        data["execution_options"] = self.options.as_dict()
        snapshot["container"] = {"memory_mib": self.options.memory_mb, "cpus": self.options.cpus}
        data["resource_budget"] = fixed_execution_budget(snapshot, self.options)
        if allocation.participants > 1:
            message = ("Assigned to this experiment" if self._scheduling_language == "en"
                       else "Risorse assegnate a questo esperimento")
            self._write(f"{message}: {allocation.cpus:g} CPU, {allocation.memory_mib} MiB.\n")
        self._record.save()

    def run(self, *args, **kwargs):
        try:
            if self._admission is None or self.dry_run:
                return super().run(*args, **kwargs)
            # Acquire before publishing the running command in run.json.
            with producer_lease(self._admission.path.with_suffix(".launch")) as options:
                self._producer_options = options
                return super().run(*args, **kwargs)
        finally:
            self._producer_options = {}
            if self._admission is not None and self._record is not None and self._record.data.get("commands"):
                stage = self._record.data["commands"][-1]
                cleanup = stage.get("container_cleanup", {}).get("status")
                daemon = self._record.data.get("runtime", {}).get("docker_daemon_id")
                unverified_absence = cleanup == "absent" and daemon and not _native_daemon_matches(self, daemon)
                if stage.get("started_at") and ("client_cleanup_error" in stage or unverified_absence
                        or cleanup not in {"removed", "stopped", "absent"}):
                    self._admission.unconfirmed_cleanup = True
                    self.admission_warning = True
