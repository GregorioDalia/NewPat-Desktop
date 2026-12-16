"""Keep the digest of the engine's artifact inventory outside the result archive."""
from __future__ import annotations

import hashlib
import json
from contextlib import closing
from pathlib import Path
import sqlite3

from newpat.errors import RuntimeExecutionError
from newpat.experiments.tracking import (
    WORKFLOW_STEPS, completed_standalone_digest, completed_workflow_digest, input_stat_snapshot, run_owned_path,
)


def receipt_database(data_dir: Path) -> Path:
    return data_dir / "result-integrity" / "receipts.sqlite3"


def _identity(metadata: dict, *, version=3) -> str:
    """Version the digest in place so restored databases need no migration."""
    fields = ("run_id", "workflow", "started_at", "parameters", "source", "inputs")
    if version >= 2:
        fields += ("status", "error")
    if version >= 3:
        # A restore without gui.json resolves plan resources through these aliases.
        fields += ("input_mounts",)
    # Removing a failed provenance check must also invalidate the receipt.
    if "input_verification_error" in metadata:
        fields += ("input_verification_error",)
    content = json.dumps({key: metadata.get(key) for key in fields}, ensure_ascii=False,
                         sort_keys=True, separators=(",", ":")).encode()
    return ("" if version == 1 else f"v{version}:") + hashlib.sha256(content).hexdigest()


def _inventory_path(metadata: dict) -> str:
    return ("output/workflow/workflow-state.json" if metadata["workflow"] in WORKFLOW_STEPS
            else "work/scientific-validation.json")


def _digest(run: Path, relative: str) -> str:
    with run_owned_path(run, relative).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _confirm_inventory(run: Path, relative: str, before: dict) -> None:
    """Treat loss of the validated inventory separately from a database I/O failure."""
    try:
        if input_stat_snapshot(run_owned_path(run, relative).stat()) == before:
            return
    except (OSError, ValueError) as exc:
        raise RuntimeExecutionError(f"Inventario finale non più disponibile: {relative}", code="unverified") from exc
    raise RuntimeExecutionError(f"Inventario modificato durante la verifica: {relative}", code="unverified")


def record_receipt(db: Path, run: Path, metadata: dict) -> None:
    relative = _inventory_path(metadata)
    before = None
    if metadata.get("status") == "succeeded":
        verify = completed_workflow_digest if metadata["workflow"] in WORKFLOW_STEPS else completed_standalone_digest
        try:
            if metadata.get("error") is not None:
                raise ValueError("Esito positivo incompatibile con un errore di esecuzione")
            before = input_stat_snapshot(run_owned_path(run, relative).stat())
            digest = verify(run, metadata)
        except (OSError, ValueError) as exc:
            raise RuntimeExecutionError(
                f"Il motore ha terminato il calcolo, ma l’esito finale non è verificabile: {exc}",
                code="unverified",
            ) from exc
        _confirm_inventory(run, relative, before)
    else:
        digest = _digest(run, relative)
    db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.execute("CREATE TABLE IF NOT EXISTS receipts "
                           "(id TEXT PRIMARY KEY, location TEXT NOT NULL, identity TEXT NOT NULL, digest TEXT NOT NULL)")
        connection.execute("CREATE INDEX IF NOT EXISTS receipt_location ON receipts(location)")
        connection.execute("INSERT INTO receipts VALUES (?, ?, ?, ?)",
                           (metadata["run_id"], str(run.resolve()), _identity(metadata), digest))
        # Lock acquisition can block behind a concurrent writer. Roll back
        # rather than certify an inventory replaced while we were waiting.
        if before is not None:
            _confirm_inventory(run, relative, before)


def check_receipt(db: Path | None, run: Path, metadata: dict, *,
                  verified: dict[str, str] | None = None) -> tuple[bool, str | None]:
    """Check identity and inventory, optionally retaining its verified digest for export."""
    error = metadata.get("error")
    if "input_verification_error" in metadata or (
            isinstance(error, dict) and error.get("code") in ("input_changed", "input_unavailable")):
        return True, "inputs"
    expected = metadata.get("result_receipt") == 1
    try:
        if db is None or not db.is_file():
            return expected, "receipt" if expected else None
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            row = connection.execute("SELECT identity, digest FROM receipts WHERE id = ?",
                                     (metadata.get("run_id"),)).fetchone()
            if row is None:
                # A changed or removed id must not turn a known local archive into a legacy run.
                known = connection.execute("SELECT 1 FROM receipts WHERE location = ? LIMIT 1",
                                           (str(run.resolve()),)).fetchone()
                expected = expected or bool(known)
                return expected, "receipt" if expected else None
        # Version 1 receipts did not bind the terminal outcome. Even for
        # those runs, an interruption or failure cannot coexist with success.
        if metadata.get("status") == "succeeded" and error is not None:
            return True, "run.json"
        identity = row[0]
        if not isinstance(identity, str):
            return True, "run.json"
        version = 1 if len(identity) == 64 else 2 if identity.startswith("v2:") else 3
        if _identity(metadata, version=version) != identity or not expected:
            return True, "run.json"
        relative = _inventory_path(metadata)
        if _digest(run, relative) != row[1]:
            return True, relative
        if verified is not None:
            verified[relative] = row[1]
        return True, None
    except (OSError, sqlite3.Error, ValueError):
        return True, "receipt"
