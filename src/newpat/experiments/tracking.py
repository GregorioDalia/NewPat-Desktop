"""Persistent, run-level execution evidence (not scientific validation)."""

from __future__ import annotations

import hashlib
import json
import platform
import stat
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator

from newpat import __version__
from newpat.errors import InputValidationError, ValidationError
from newpat.processes import background_process_options

HASH_LIMIT_BYTES = 16 * 1024 * 1024
MAX_RUN_METADATA_BYTES = 32 * 1024 * 1024
WORKFLOW_STEPS = {
    "dnp-contamination": {"dnp": "dnp-call", "contamination": "contamination"},
    "dnp-cpi": {"dnp": "dnp-call", "cpi": "cpi"},
    "dnp-contamination-cpi": {"dnp": "dnp-call", "contamination": "contamination", "cpi": "cpi"},
    "snp-batch": {},
    "analysis": {},
}
_RUN_STATUSES = {"preparing", "planned", "running", "succeeded", "failed", "interrupted", "cancelled"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def input_stat_snapshot(stat) -> dict[str, int]:
    """Record the file identity and change indicators from one stat call."""
    return {"size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns,
            "ctime_ns": stat.st_ctime_ns, "device": stat.st_dev, "inode": stat.st_ino}


def _unavailable_input(path: Path, error: OSError) -> InputValidationError:
    return InputValidationError("input_unavailable", f"Input non accessibile: {path} ({error})",
                                filename=path.name)


def _input_snapshot(path: Path) -> dict[str, int]:
    try:
        return input_stat_snapshot(path.stat())
    except OSError as exc:
        raise _unavailable_input(path, exc) from exc


def _input_blocks(path: Path) -> Iterator[bytes]:
    # Keep errors from the progress callback (e.g. a full log disk) distinct
    # from failures to open or read the input itself.
    try:
        with path.open("rb") as handle:
            while block := handle.read(1024 * 1024):
                yield block
    except OSError as exc:
        raise _unavailable_input(path, exc) from exc


def file_evidence(
    path: Path, *, mode: str = "auto",
    progress: Callable[[Path, int, int], None] | None = None,
) -> dict[str, Any]:
    try:
        path = path.resolve()
    except OSError as exc:
        raise _unavailable_input(path, exc) from exc
    snapshot = _input_snapshot(path)
    size = snapshot["size_bytes"]
    evidence: dict[str, Any] = {
        "path": str(path), **snapshot, "recorded_at": utc_now(),
    }
    if mode not in {"auto", "full"}:
        raise ValidationError("Modalita di checksum degli input non valida.")
    if mode == "full" or size <= HASH_LIMIT_BYTES:
        digest = hashlib.sha256()
        completed = 0
        if progress:
            progress(path, 0, size)
        for block in _input_blocks(path):
            digest.update(block)
            completed += len(block)
            if progress:
                progress(path, completed, size)
        evidence["sha256"] = digest.hexdigest()
        evidence["hash_method"] = "sha256-full-content"
    else:
        evidence["sha256"] = None
        evidence["hash_note"] = (
            "Not hashed: input exceeds 16 MiB; size/mtime are metadata, not content identity."
        )
    if _input_snapshot(path) != snapshot:
        raise InputValidationError("input_changed", f"Input modificato durante la raccolta della provenienza: {path}",
                                   filename=path.name)
    return evidence


def verify_input_evidence(
    evidence: dict[str, Any], *, progress: Callable[[Path, int, int], None] | None = None,
) -> None:
    """Re-read hashed inputs; metadata-only records cannot prove content identity."""
    path = Path(evidence["path"])
    current = _input_snapshot(path)
    if any(current[key] != evidence.get(key) for key in current):
        raise InputValidationError("input_changed", f"Input modificato dopo la preparazione: {path}",
                                   filename=path.name)
    if evidence.get("sha256") is not None:
        observed = file_evidence(path, mode="full", progress=progress)
        if observed["sha256"] != evidence["sha256"]:
            raise InputValidationError("input_changed", f"Contenuto dell'input modificato dopo la preparazione: {path}",
                                       filename=path.name)


def recorded_client_version(source: object) -> str | None:
    """Read the NewPat version recorded for this experiment."""
    if not isinstance(source, dict):
        return None
    return source.get("newpat_version")


def project_evidence(project: Path) -> dict[str, Any]:
    files = list((project / "src").rglob("*.py"))
    files += list((project / "scientific").rglob("*.R"))
    files += [project / name for name in (
        "scientific/SHA256SUMS", "compose.yaml", "pyproject.toml",
        "docker/scientific-runtime/index-fingerprint.c",
        "docker/scientific-runtime/index-fingerprint.mk",
        "docker/scientific-runtime/check-index-fingerprint.py",
        "docker/scientific-runtime/Dockerfile",
    )]
    hashes = {}
    for path in sorted(set(files)):
        if path.is_file():
            with path.open("rb") as handle:
                hashes[path.relative_to(project).as_posix()] = hashlib.file_digest(
                    handle, "sha256"
                ).hexdigest()
    result: dict[str, Any] = {
        "newpat_version": __version__,
        "file_sha256": hashes, "git": None, "release": None,
    }
    # Do not accidentally report a parent workspace's repository as this project.
    if (project / ".git").exists():
        try:
            head = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=project, check=True,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                **background_process_options(),
            ).stdout.strip()
            status = subprocess.run(
                ["git", "status", "--porcelain"], cwd=project, check=True,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                **background_process_options(),
            ).stdout
            result["git"] = {"commit": head, "dirty": bool(status.strip())}
        except (OSError, subprocess.SubprocessError):
            result["git_note"] = "Git metadata unavailable; use file hashes."
    release = project / "release.json"
    if release.is_file():
        try:
            result["release"] = json.loads(release.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result["release_note"] = "release.json could not be read."
    return result


def run_owned_path(run_dir: Path, relative: str) -> Path:
    """Resolve only fixed, run-owned locations; do not follow linked entries."""
    run_dir = run_dir.expanduser().resolve()
    path = run_dir
    for component in Path(relative).parts:
        path = path / component
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"Percorso collegato non consultabile: {relative}")
    if not path.resolve().is_relative_to(run_dir):
        raise ValueError(f"Percorso esterno alla cartella del run: {relative}")
    return path


def read_run_metadata(run_dir: Path, relative: str = "run.json", *,
                      max_bytes: int = MAX_RUN_METADATA_BYTES) -> dict:
    return _metadata_snapshot(run_dir, relative, max_bytes)[0]


def _metadata_snapshot(run_dir: Path, relative: str, max_bytes: int) -> tuple[dict, bytes]:
    path = run_owned_path(run_dir, relative)
    if not path.is_file():
        raise ValueError(f"File non disponibile: {relative}")
    # Bound the actual read as well as its reported size, including a file
    # replaced or extended between the size check and open.
    if path.stat().st_size > max_bytes:
        raise ValueError(f"{relative} supera il limite di lettura ({max_bytes // (1024 * 1024)} MiB)")
    with path.open("rb") as stream:
        content = stream.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise ValueError(f"{relative} supera il limite di lettura ({max_bytes // (1024 * 1024)} MiB)")
    try:
        metadata = json.loads(content.decode("utf-8-sig"))
    except RecursionError as exc:
        raise ValueError(f"Struttura JSON troppo complessa: {relative}") from exc
    if (not isinstance(metadata, dict) or type(metadata.get("schema_version")) is not int
            or metadata["schema_version"] != 1):
        raise ValueError(f"Formato di {relative} non supportato")
    return metadata, content


def workflow_steps(metadata: dict, *, include_markers: bool = False) -> list[dict]:
    """Accept only preset-owned IDs and complete, ordered per-sample SNP mappings."""
    workflow = metadata["workflow"]
    expected = [{"id": step_id, "workflow": kind}
                for step_id, kind in WORKFLOW_STEPS[workflow].items()]
    parameters = metadata.get("parameters")
    parameters = parameters if isinstance(parameters, dict) else {}
    supplied = parameters.get("expected_steps")
    if workflow == "analysis":
        from newpat_scientific.plan import validate_plan
        from newpat_scientific.errors import ValidationError
        try:
            plan = validate_plan(parameters.get("plan"))["plan"]
        except ValidationError as exc:
            raise ValueError("Piano registrato non valido") from exc
        expected = [{"id": step["id"], "workflow": step["workflow"],
                     **({"sample": step["inputs"]["sample"], "mode": step["parameters"]["mode"]}
                        if step["workflow"] == "snp-call" else {})} for step in plan["steps"]]
        if supplied != expected:
            raise ValueError("Elenco dei passaggi e piano registrato non coerenti")
        mapping = parameters.get("sample_mapping")
        if not isinstance(mapping, list) or any(not isinstance(item, dict) for item in mapping):
            raise ValueError("Associazioni dei campioni non valide")
        sources = {item.get("sample_id"): item for item in mapping if isinstance(item.get("sample_id"), str)}
        if len(sources) != len(mapping) or set(sources) != {item["id"] for item in plan["samples"]}:
            raise ValueError("Campioni registrati non coerenti con il piano")
        for sample in plan["samples"]:
            source = sources[sample["id"]]
            if source.get("container_path") != sample["path"] or not isinstance(source.get("original_path"), str):
                raise ValueError("Percorsi registrati non coerenti con il piano")
        if include_markers:
            for item, step in zip(expected, plan["steps"]):
                # Normalization infers downstream marker types from typed table
                # references, including archived plans without an explicit type.
                item["marker"] = step["parameters"].get("marker_type")
                if step["workflow"] == "fetal-sex" and "region_markers" in step["parameters"]:
                    item["region_markers"] = step["parameters"]["region_markers"]
        return expected
    has_snp = workflow == "snp-batch" or parameters.get("snp_panel") is not None
    if supplied is None and not has_snp:
        # Runs produced before the per-sample extension had only fixed steps.
        return expected
    if has_snp:
        if workflow != "snp-batch" and (
            not isinstance(parameters.get("snp_panel"), str) or not parameters["snp_panel"]
        ):
            raise ValueError("Pannello SNP registrato non valido")
        mode = parameters.get("mode") if workflow == "snp-batch" else "bam"
        samples = parameters.get("sample_mapping")
        if mode not in ("bam", "pileup") or not isinstance(samples, list) or not samples:
            raise ValueError("Associazioni dei campioni SNP non valide")
        snp_steps = []
        for number, sample in enumerate(samples, 1):
            identifier = f"sample_{number:04d}"
            if (not isinstance(sample, dict) or sample.get("sample_id") != identifier
                    or not isinstance(sample.get("original_path"), str) or not sample["original_path"]
                    or not isinstance(sample.get("container_path"), str) or not sample["container_path"]):
                raise ValueError("Associazioni dei campioni SNP non valide")
            snp_steps.append({"id": f"snp_{number:04d}", "workflow": "snp-call",
                              "sample": identifier, "mode": mode})
        expected.extend(sorted(snp_steps, key=lambda step: step["id"]))
    if supplied != expected:
        raise ValueError("Elenco dei passaggi attesi non valido")
    return expected


def read_workflow_state(run_dir: Path, workflow: str, metadata: dict | None = None) -> dict:
    metadata = read_run_metadata(run_dir) if metadata is None else metadata
    if metadata.get("workflow") != workflow:
        raise ValueError("Workflow e metadati non coerenti")
    return _workflow_snapshot(run_dir, metadata)[0]


def _verify_artifacts(run_dir: Path, value, *, output="output/", work="work/", snapshots=None) -> bool:
    """Verify each declared file once, including nested and repeated references."""
    checked = {}
    scopes = (output, work) if work else (output,)

    def visit(entry, depth=0):
        if depth > 32:
            raise ValueError("Struttura dell’inventario troppo complessa")
        if isinstance(entry, dict):
            if "path" in entry or "sha256" in entry:
                relative = entry.get("path")
                if (not isinstance(relative, str) or not relative.startswith(scopes)
                        or "\\" in relative or ":" in relative
                        or any(part in ("", ".", "..") for part in relative.split("/"))):
                    raise ValueError("Percorso di risultato non valido")
                if relative not in checked:
                    path = run_owned_path(run_dir, relative)
                    try:
                        info = path.stat()
                    except FileNotFoundError as exc:
                        raise ValueError(f"Risultato non disponibile: {relative}") from exc
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError(f"Risultato non disponibile: {relative}")
                    if snapshots is not None:
                        snapshots[path] = input_stat_snapshot(info)
                    with path.open("rb") as stream:
                        checked[relative] = hashlib.file_digest(stream, "sha256").hexdigest()
                if checked[relative] != entry.get("sha256"):
                    raise ValueError(f"Impronta del risultato non coerente: {relative}")
            for key, child in entry.items():
                # Warning locations describe source rows, not output files.
                if depth or key != "quality_warnings":
                    visit(child, depth + 1)
        elif isinstance(entry, list):
            for child in entry:
                visit(child, depth + 1)

    visit(value)
    return any(relative.startswith(output) for relative in checked)


def verify_dnp_tables(parameters: dict, artifacts: dict, step_id: str | None, *, sealed=True) -> None:
    """Bind each DNP result to its own mounted alignment, including regional steps."""
    invalid = "Tabelle DNP non coerenti con i campioni e gli alias degli allineamenti"
    mapping = parameters.get("sample_mapping")
    tables = artifacts.get("dnp-tables") if isinstance(artifacts, dict) else None
    if not sealed and not tables:
        return  # Older runs may have no per-sample inventory.
    if (not isinstance(mapping, list) or not mapping
            or any(not isinstance(row, dict) or not isinstance(row.get("sample_id"), str) for row in mapping)
            or not isinstance(tables, list) or not tables or any(not isinstance(row, dict) for row in tables)):
        raise ValueError(invalid)
    mounts = {row["sample_id"]: row.get("container_path") for row in mapping}
    plan = parameters.get("plan")
    if step_id is not None and isinstance(plan, dict):
        step = next((s for s in plan["steps"] if s["id"] == step_id), None)
        if not step or step["workflow"] != "dnp-call":
            raise ValueError(invalid)
        expected = step["inputs"]["samples"]
    else:
        expected = list(mounts)
    expected_ids = set(expected)
    if len(mounts) != len(mapping) or (sealed and [row.get("sample") for row in tables] != expected):
        raise ValueError(invalid)
    prefix = f"steps/{step_id}/output/" if step_id is not None else "output/"
    aliases = set()
    for table in tables:
        sample = table.get("sample")
        if not isinstance(sample, str) or sample not in expected_ids or sample not in mounts:
            raise ValueError(invalid)
        mounted = mounts[sample]
        if isinstance(mounted, str) and mounted:
            # The engine uses the mounted BAM/CRAM stem, not the sample's
            # position within a step (X can select just sample_0003).
            alias = PurePosixPath(mounted).stem
        elif not sealed:
            alias = table.get("native_name")
            if not alias:
                continue  # No independent alias was recorded.
        else:
            raise ValueError(invalid)
        if (not isinstance(alias, str) or alias in aliases or table.get("native_name", alias) != alias
                or table.get("path") != f"{prefix}individual_outputs/full_output_{alias}.txt"
                or sealed and not table.get("sha256")):
            raise ValueError(invalid)
        aliases.add(alias)


def _verified_digest(content: bytes, snapshots: dict) -> str:
    """An early output may change while later files are still being hashed."""
    for path, before in snapshots.items():
        if input_stat_snapshot(path.stat()) != before:
            raise ValueError(f"Risultato modificato durante la verifica: {path.name}")
    return hashlib.sha256(content).hexdigest()


def completed_standalone_digest(run_dir: Path, metadata: dict) -> str:
    """Seal the bytes we validated, never a second read of a replaceable inventory."""
    validation, content = _metadata_snapshot(run_dir, "work/scientific-validation.json", MAX_RUN_METADATA_BYTES)
    artifacts = validation.get("artifacts")
    workflow = metadata["workflow"]
    snapshots = {}
    if (validation.get("workflow") != workflow or validation.get("status") != "validated"
            or not isinstance(artifacts, dict) or not _verify_artifacts(run_dir, artifacts, snapshots=snapshots)):
        raise ValueError("Inventario finale dei risultati non valido o incompleto")
    if workflow == "dnp-call":
        verify_dnp_tables(metadata["parameters"], artifacts, None)
    if workflow == "snp-call":
        tables = artifacts.get("snp-tables")
        if (not isinstance(tables, list) or len(tables) != 1
                or any(not isinstance(table, dict) or not table.get("path", "").startswith("output/")
                       for table in tables)):
            raise ValueError("Tabelle di risultato mancanti o non coerenti con il modulo")
    return _verified_digest(content, snapshots)


def _require_step_outputs(step: dict, planned: dict | None, parameters: dict) -> None:
    """Require each planned result even if both the file and its entry disappeared."""
    module = step["workflow"]
    prefix = f"steps/{step['id']}/output/"
    artifacts = step.get("artifacts")
    if not isinstance(artifacts, dict):
        raise ValueError(f"Inventario mancante per il passaggio {step['id']}")
    inputs = planned["inputs"] if planned else {}
    used = set()

    def require_file(item):
        path = item.get("path") if isinstance(item, dict) else None
        if (not isinstance(path, str) or not path.startswith(prefix)
                or path.startswith(prefix + "presentation/") or path in used):
            raise ValueError(f"Risultato mancante o duplicato nel passaggio {step['id']}")
        used.add(path)

    def entries(key, field, expected):
        rows = artifacts.get(key)
        if (not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows)
                or [row.get(field) for row in rows] != expected):
            raise ValueError(f"Inventario {key} non coerente con il piano")
        return rows

    if module not in ("dnp-call", "snp-call"):
        require_file(artifacts.get("summary"))
    if module == "dnp-call":
        verify_dnp_tables(parameters, artifacts, step["id"])
    elif module in ("snp-call", "contamination"):
        if module == "snp-call":
            # _workflow_snapshot has already checked the SNP sample mapping.
            expected = [step["sample_mapping"]["sample"]]
        elif planned:
            expected = [ref["sample"] for ref in inputs["samples"]]
        else:
            expected = [row["sample_id"] for row in parameters["sample_mapping"]
                        if not parameters.get("include_contamination") or row.get("role") == "father"]
        key = module.removesuffix("-call") + "-tables"
        for table in entries(key, "sample", expected):
            require_file(table)
    elif module == "fetal-sex":
        sites = artifacts.get("fetal-sex-sites")
        if not isinstance(sites, dict) or set(sites) != {"autosomes", "x", "y"}:
            raise ValueError("Tabelle regionali incomplete")
        for table in sites.values():
            require_file(table)
    elif module == "cpin":
        for trio in entries("cpin-trios", "trio", [row["id"] for row in inputs["trios"]]):
            require_file(trio.get("sites"))
    elif module == "cpi":
        pairs = ([row["id"] for row in inputs["pairs"]] if planned else
                 [row["pair_id"] for row in parameters["pair_mapping"]])
        cutoffs = (inputs if planned else parameters)["cutoffs"]
        mode = (planned["parameters"] if planned else parameters)["cutoff_mode"]
        require_file(artifacts.get("combined-plot"))
        for pair in entries("cpi-pairs", "pair", pairs):
            require_file(pair.get("plot"))
            curves = pair.get("curves")
            if (not isinstance(curves, list) or len(curves) != max(1, len(cutoffs))
                    or any(not isinstance(curve, dict) for curve in curves)
                    or mode == "named" and [c.get("cutoff") for c in curves] != [c["label"] for c in cutoffs]):
                raise ValueError("Curve CPI non coerenti con i pannelli richiesti")
            for curve in curves:
                require_file(curve)
                require_file(curve.get("iterations"))
                require_file(curve.get("hom_sites"))
                require_file(curve.get("het_sites"))


def completed_workflow_digest(run_dir: Path, metadata: dict) -> str:
    """Verify output bytes at completion, without hashing them on every status poll."""
    state, content = _workflow_snapshot(run_dir, metadata)
    if state["status"] != "succeeded":
        raise ValueError(f"Stato finale del workflow: {state['status']}")
    for record in (state, *state["steps"]):
        if (type(record.get("exit_code")) is not int or record["exit_code"] != 0
                or record.get("error") is not None):
            raise ValueError("Esito del workflow non coerente con i codici di uscita")
    root = run_owned_path(run_dir, "output/workflow")
    snapshots = {}
    parameters = metadata["parameters"]
    plan = parameters["plan"] if metadata["workflow"] == "analysis" else {}
    planned = {step["id"]: step for step in plan.get("steps", [])}
    for step in state["steps"]:
        _require_step_outputs(step, planned.get(step["id"]), parameters)
        prefix = f"steps/{step['id']}/"
        if not _verify_artifacts(root, step["artifacts"], output=prefix + "output/",
                                 work=prefix + "work/", snapshots=snapshots):
            raise ValueError(f"Inventario incompleto per il passaggio {step['id']}")
    for section in ("snp_summary", "presentation"):
        if state.get(section) and not _verify_artifacts(
                root, state[section], output=section + "/", work=None, snapshots=snapshots):
            raise ValueError(f"Inventario incompleto per {section}")
    return _verified_digest(content, snapshots)


def _workflow_snapshot(run_dir: Path, metadata: dict) -> tuple[dict, bytes]:
    state, content = _metadata_snapshot(run_dir, "output/workflow/workflow-state.json", MAX_RUN_METADATA_BYTES)
    steps = state.get("steps")
    allowed = {"pending", "running", "succeeded", "failed", "cancelled", "blocked"}
    expected = {step["id"]: step for step in workflow_steps(metadata)}
    if (state.get("interface") != "workflow-plan-execution-v2"
            or not isinstance(state.get("status"), str)
            or state.get("status") not in {"running", "succeeded", "failed", "cancelled"}
            or not isinstance(steps, list) or len(steps) != len(expected)
            or any(not isinstance(step, dict) or not isinstance(step.get("id"), str)
                   or step.get("id") not in expected
                   or step.get("workflow") != expected[step["id"]]["workflow"]
                   or not isinstance(step.get("status"), str) or step["status"] not in allowed
                   for step in steps)
            or {step["id"] for step in steps} != set(expected)):
        raise ValueError("Stato del workflow automatico non valido")
    if state["status"] == "succeeded" and any(step["status"] != "succeeded" for step in steps):
        raise ValueError("Stato complessivo e stati dei passaggi non coerenti")
    parameters = metadata.get("parameters")
    mapping = parameters.get("sample_mapping", []) if isinstance(parameters, dict) else []
    # workflow_steps validates the complete mapping whenever a SNP step is present.
    samples = {row["sample_id"]: row for row in mapping} if any(
        step["workflow"] == "snp-call" for step in steps) else {}
    for step in steps:
        declared = expected[step["id"]]
        if declared["workflow"] != "snp-call":
            continue
        source = samples[declared["sample"]]
        observed = step.get("sample_mapping")
        if (observed is not None or step["status"] == "succeeded") and observed != {
            "sample": declared["sample"], "mode": declared["mode"], "path": source["container_path"],
        }:
            raise ValueError("Passaggio SNP e campione atteso non coerenti")
        if step["status"] != "succeeded":
            continue
        artifacts = step.get("artifacts")
        tables = artifacts.get("snp-tables") if isinstance(artifacts, dict) else None
        if (not isinstance(tables, list) or len(tables) != 1
                or not isinstance(tables[0], dict) or tables[0].get("sample") != declared["sample"]):
            raise ValueError("Risultato SNP e campione atteso non coerenti")
    return state, content


def read_run_status(run_dir: Path, metadata: dict | None = None) -> str:
    """Read the client outcome and confirm success against the workflow's steps."""
    try:
        metadata = read_run_metadata(run_dir) if metadata is None else metadata
        status = metadata.get("status")
        if not isinstance(status, str) or status not in _RUN_STATUSES:
            return "unreadable"
        if status == "succeeded" and metadata.get("error") is not None:
            return "unreadable"
        workflow = metadata.get("workflow")
        if isinstance(workflow, str) and workflow in WORKFLOW_STEPS and status == "succeeded":
            status = read_workflow_state(run_dir, workflow, metadata)["status"]
            if status == "running":
                return "unreadable"
        return status
    except (OSError, ValueError):
        return "unreadable"


@dataclass(frozen=True)
class RunOutcome:
    """Terminal outcome, including an explicit diagnostic if the record was not saved."""

    run_dir: Path
    run_id: str
    status: str
    persistence_error: str | None = None
    error: dict[str, str] | None = None
    log_error: str | None = None


class RunRecord:
    def __init__(self, run_dir: Path, workflow: str, parameters: dict[str, Any], *,
                 transport: dict[str, str]):
        self.run_dir = run_dir
        self.path = run_dir / "run.json"
        self.log_path = run_dir / "execution.log"
        if self.path.exists() or self.log_path.exists():
            raise FileExistsError(f"Run evidence already exists: {run_dir}")
        self.data: dict[str, Any] = {
            "schema_version": 1,
            "run_id": uuid.uuid4().hex,
            "run_name": run_dir.name,
            "workflow": workflow,
            "status": "preparing",
            "started_at": utc_now(),
            "finished_at": None,
            "parameters": parameters,
            # Recovery must identify the backend even if the client exits
            # during the initial input checks, before any container is created.
            "transport": transport,
            "inputs": [],
            "input_hash_limit_bytes": HASH_LIMIT_BYTES,
            "host": {"system": platform.platform(), "python": sys.version,
                     "python_executable": sys.executable},
            "source": {}, "runtime": {}, "checks": [], "commands": [],
            "error": None,
        }
        self.save()

    def save(self) -> None:
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        temporary.replace(self.path)
