"""Bounded, explicit support bundles, never a recursive copy of genomic data.

Logs and provenance may contain local paths and sample names. Their inclusion is
intentional after the user's native Save dialog; this is not anonymisation.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from itertools import islice
import json
import math
import os
from pathlib import Path
import platform
import re
import stat
import sys
import tempfile
import zipfile

from newpat import __version__
from newpat.branding import PRODUCT_NAME
from newpat.distribution import UNIX_DIRECTORY
from newpat.errors import DesktopMessageError, ValidationError
from newpat.paths import inside_experiment
from .result_files import is_link, scoped_path


MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_FILES = 128
MAX_STEPS = 32
MAX_GRANT_ROWS = 256
GRANT_JOURNAL = "work/desktop-scheduling/grants.jsonl"
WORKSPACE_FILES = (
    "logs/gui.log", ".runtime/macos/setup.log", ".runtime/macos/runtime.json", ".runtime/macos/lima-lifecycle.json",
    ".runtime/linux/setup.log", ".runtime/linux/state.json",
    ".runtime/windows/setup.log", ".runtime/windows/runtime.json",
)
RUN_FILES = (
    "run.json", GRANT_JOURNAL, "execution.log", "performance/summary.json",
    "performance/engine/summary.json", "performance/engine/phases.jsonl",
    "output/workflow/workflow-state.json", "work/input-validation.json",
    "output/workflow/parallel/caller-admission/decision.json",
    "output/workflow/parallel/snp/budget.json", "output/workflow/parallel/snp/sample-estimates.json",
    "work/snp-acquisition.json",
    "work/dnp-blocks.json", "work/dnp-block-progress.json", "work/dnp-pileup.json", "work/dnp-acquisition-budget.json",
)
STEP_FILES = (
    "command.log", "work/input-validation.json", "work/dnp-blocks.json", "work/dnp-block-progress.json",
    "work/dnp-pileup.json", "work/dnp-acquisition-budget.json", "work/snp-acquisition.json",
)


@contextmanager
def _regular_stream(path: Path):
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("not a regular diagnostic file")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            yield stream
    finally:
        os.close(descriptor)


def _grant_metrics(record, *, offer):
    """Keep numeric limits and a join key for historical host/engine evidence."""
    if (not isinstance(record, dict) or not isinstance(record.get("token"), str)
            or not re.fullmatch("[0-9a-f]{32}", record["token"])):
        raise ValueError("invalid desktop grant token")
    budget = record
    fields = ("cpu_limit", "worker_ceiling", "memory_capacity_mib")
    if offer:
        budget = record.get("budget")
        if (record.get("interface") != "step-budget-v1" or not isinstance(budget, dict)
                or budget.get("interface") != "newpat-fixed-resources-v1"
                or type(budget.get("schema_version")) is not int or budget["schema_version"] != 1):
            raise ValueError("unrecognized desktop grant format")
        fields += ("memory_budget_mib", "memory_reserve_fraction", "memory_allocation_per_worker_mib")
    result = {"grant_id": hashlib.sha256(record["token"].encode("ascii")).hexdigest()}
    for field in fields:
        if field in budget:
            number = budget[field]
            if number is not None and not (type(number) is int or (type(number) is float and math.isfinite(number))):
                raise ValueError("invalid desktop grant metric")
            result[field] = number
    if not {"cpu_limit", "worker_ceiling", "memory_capacity_mib"} <= result.keys():
        raise ValueError("incomplete desktop grant metrics")
    return result


def _grant_journal(path: Path, limit: int, entry: dict) -> bytes:
    with _regular_stream(path) as stream:
        size = os.fstat(stream.fileno()).st_size
        start = max(0, size - limit)
        # Inspect the preceding byte to distinguish an exact line boundary.
        offset = max(0, start - 1)
        stream.seek(offset)
        raw = stream.read(size - offset)
    if start:
        raw = raw.partition(b"\n")[2]
    lines = raw.rstrip(b"\n").rsplit(b"\n", MAX_GRANT_ROWS) if raw else []
    entry["truncated"] = bool(start or len(lines) > MAX_GRANT_ROWS)
    remaining = limit
    kept = []
    invalid = 0
    for line in reversed(lines[-MAX_GRANT_ROWS:]):
        try:
            record = _grant_metrics(json.loads(line), offer=True)
        except (ValueError, RecursionError):
            invalid += 1
            continue
        row = (json.dumps(record, separators=(",", ":")) + "\n").encode("ascii")
        if len(row) > remaining:
            entry["truncated"] = True
            break
        kept.append(row)
        remaining -= len(row)
    entry.update(rows=len(kept), invalid_rows=invalid)
    if size and not kept:
        raise ValueError("no complete desktop grant within diagnostic limits")
    return b"".join(reversed(kept))


def _snapshot_json(path: Path, limit: int) -> bytes:
    """Reject oversized/non-object JSON instead of cutting a document mid-value."""
    with _regular_stream(path) as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("document exceeds diagnostic size limit")
    value = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("diagnostic metadata must be a JSON object")
    # Workflow aggregation is a result, not needed to diagnose the execution.
    if path.name == "workflow-state.json":
        value.pop("snp_summary", None)
        if "desktop_resource_grants" in value:
            grants = value.pop("desktop_resource_grants")
            if not isinstance(grants, list):
                raise ValueError("unrecognized applied desktop grant format")
            order = value.get("execution_order", [])
            steps = {step: i for i, step in enumerate(order, 1) if isinstance(step, str)} if isinstance(order, list) else {}
            applied = []
            for record in grants[-MAX_GRANT_ROWS:]:
                try:
                    grant = _grant_metrics(record, offer=False)
                except ValueError:
                    continue
                phase = record.get("next_phase")
                if phase in ("snp-batch", "snp-summary"):
                    grant["next_phase"] = phase
                elif isinstance(phase, str) and phase in steps:
                    grant["step_number"] = steps[phase]
                applied.append(grant)
            value["desktop_resource_grants"] = applied
            if len(applied) != len(grants):
                value["desktop_resource_grants_omitted"] = len(grants) - len(applied)
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")


def write_bundle(destination: Path, layout, *, resources: dict, run_dir: Path | None = None,
                 registered_roots: frozenset[Path] = frozenset()) -> dict:
    """Write one atomic ZIP, using only allowlisted metadata and log paths."""
    destination = Path(destination).expanduser()
    if is_link(destination):
        raise DesktopMessageError("diagnostics_link", "L’archivio diagnostico non può sostituire un collegamento.")
    destination = destination.resolve()
    if destination.suffix.lower() != ".zip":
        raise DesktopMessageError("diagnostics_zip", "Salva la diagnostica in un archivio .zip.")
    protected = [layout.project_dir, layout.data_dir, layout.runs_dir]
    if run_dir is not None:
        protected.append(run_dir)
    if (any(destination.is_relative_to(Path(root).resolve()) for root in protected)
            or inside_experiment(destination.parent)
            or any(parent in registered_roots for parent in destination.parents)):
        raise DesktopMessageError("diagnostics_folder", "Salva la diagnostica fuori dalle cartelle dell’applicazione, dei dati e dei risultati.")

    files: list[tuple[str, bytes]] = []
    observations: list[dict] = []
    total = 0

    def nested_run(root: Path, directory: Path) -> bool:
        # Imported experiments can occupy a step directory or an intermediate
        # folder. A desktop draft may exist before its run record is written.
        for component in directory.relative_to(root).parts:
            root /= component
            if (root in registered_roots or (root / "run.json").is_file()
                    or (root / "gui.json").is_file()):
                return True
        return False

    def collect(root: Path, relative: str, prefix: str):
        nonlocal total
        entry = {"path": prefix + "/" + relative}
        try:
            root = Path(root).absolute()
            if is_link(root) or root.resolve() != root:
                raise ValueError("linked diagnostic root")
            path = scoped_path(root, relative)
            if not path.exists() or nested_run(root, path.parent):
                return
            if not stat.S_ISREG(path.stat().st_mode):
                raise ValueError("not a regular file")
            remaining = MAX_TOTAL_BYTES - total
            limit = min(MAX_FILE_BYTES, remaining)
            if len(files) >= MAX_FILES or limit <= 0:
                raise ValueError("bundle size or file count limit reached")
            if relative == GRANT_JOURNAL:
                raw = _grant_journal(path, limit, entry)
            elif path.suffix == ".json":
                raw = _snapshot_json(path, limit)
                if len(raw) > limit:
                    raise ValueError("formatted metadata exceeds diagnostic size limit")
                entry["truncated"] = False
            else:
                # Keep the latest evidence if setup/gui/execution logs are large.
                with _regular_stream(path) as stream:
                    size = os.fstat(stream.fileno()).st_size
                    start = max(0, size - limit)
                    stream.seek(start)
                    raw = stream.read(limit)
                entry["truncated"] = start > 0
            if is_link(path) or path.resolve() != path:
                raise ValueError("diagnostic path changed to a link")
            files.append((entry["path"], raw))
            total += len(raw)
            entry.update(status="included", bytes=len(raw))
        except (OSError, ValueError, UnicodeError, RecursionError) as exc:
            entry.update(status="omitted", reason=str(exc))
        observations.append(entry)

    workspace = Path(layout.workspace_dir)
    for relative in WORKSPACE_FILES:
        collect(workspace, relative, "application")
    project = Path(layout.project_dir)
    for relative in (".distribution/macos-manifest.json", ".distribution/installer-manifest.json",
                     ".runtime/installer/setup.log"):
        collect(project, relative, "installation")
    # The packaged Linux launcher uses the standard per-user XDG state root.
    # Its suffix and filenames are fixed; no frontend-controlled path is read.
    if sys.platform == "linux":
        state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        if state_home.is_absolute():
            for relative in ("setup.log", "state.json"):
                collect(state_home / UNIX_DIRECTORY, relative, "runtime/linux")
    if run_dir is not None:
        run_dir = Path(run_dir).absolute()
        for relative in RUN_FILES:
            collect(run_dir, relative, "experiment")
        try:
            steps = scoped_path(run_dir, "output/workflow/steps")
            if steps.is_dir() and not nested_run(run_dir, steps):
                with os.scandir(steps) as stream:
                    candidates = list(islice(stream, MAX_STEPS + 1))
                for entry in sorted(candidates[:MAX_STEPS], key=lambda item: item.name):
                    if not entry.is_dir(follow_symlinks=False) or nested_run(run_dir, Path(entry.path)):
                        continue
                    for relative in STEP_FILES:
                        collect(run_dir, "output/workflow/steps/" + entry.name + "/" + relative, "experiment")
                if len(candidates) > MAX_STEPS:
                    observations.append({"path": "experiment/output/workflow/steps", "status": "omitted",
                                         "reason": "additional workflow steps exceed diagnostic count limit"})
        except (OSError, ValueError) as exc:
            observations.append({"path": "experiment/output/workflow/steps", "status": "omitted", "reason": str(exc)})

    manifest = {
        "schema_version": 1, "product": PRODUCT_NAME, "version": __version__,
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "system": {"platform": sys.platform, "release": platform.release(),
                   "machine": platform.machine(), "python": platform.python_version()},
        "installation": {"project_dir": str(layout.project_dir), "workspace_dir": str(workspace)},
        "resources": resources, "experiment": run_dir.name if run_dir else None,
        "scope": "Allowlisted logs and metadata only; no input BAM/FASTA or scientific result tables. Logs may contain local paths and sample names.",
        "limits": {"file_bytes": MAX_FILE_BYTES, "total_file_bytes": MAX_TOTAL_BYTES,
                   "files": MAX_FILES, "workflow_steps": MAX_STEPS, "grant_rows_per_source": MAX_GRANT_ROWS},
        "files": observations,
    }
    encoded_manifest = (json.dumps(manifest, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
    if len(encoded_manifest) > MAX_FILE_BYTES:
        raise DesktopMessageError("diagnostics_size", "Il riepilogo diagnostico supera il limite di dimensione.")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".zip", delete=False) as stream:
            temporary = Path(stream.name)
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("diagnostics.json", encoded_manifest)
            for name, raw in files:
                archive.writestr(name, raw)
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return {"path": str(destination), "files": len(files) + 1,
            "omitted": sum(item["status"] == "omitted" for item in observations)}


def open_directory(path: Path) -> None:
    """Open a validated directory in the native file manager, without a shell."""
    import subprocess

    path = Path(path)
    if not path.is_dir() or is_link(path) or path.resolve() != path:
        raise DesktopMessageError("folder_unavailable", "La cartella dell’esperimento non è disponibile.")
    try:
        if sys.platform == "win32":
            os.startfile(str(path))
        elif sys.platform == "darwin":
            subprocess.run(["/usr/bin/open", str(path)], check=True, timeout=15)
        elif sys.platform == "linux":
            subprocess.run(["xdg-open", str(path)], check=True, timeout=15,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        else:
            raise DesktopMessageError("folder_unsupported", "Apertura della cartella non disponibile su questo sistema.")
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValidationError(f"Impossibile aprire la cartella dell’esperimento: {path}") from exc
