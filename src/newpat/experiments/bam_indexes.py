"""Explicit per-sample alignment choices. Only the host knows export destinations."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile

from newpat.errors import ValidationError
from newpat.experiments.mounts import INPUT_ROOT
from newpat.experiments.tracking import file_evidence, read_workflow_state, verify_input_evidence
from newpat_scientific.errors import LocalizedValidationError


def invalid_bai(sid, language):
    return LocalizedValidationError(
        "alignment.unverified_bai", language,
        it=f"{sid} · BAI assente, modificato o incompatibile. Scegli un altro BAI o crea un nuovo indice.",
        en=f"{sid} · BAI missing, changed or incompatible. Choose another BAI or create a new index.")


def bind_indexes(inputs, choices):
    """Enrich just the relevant BAM entries in the plan. Never mount a directory."""
    choices = dict(choices or {})
    destinations = set()
    originals = {item["sample_id"]: Path(item["original_path"]) for item in inputs.mapping}
    for number, sample in enumerate(inputs.samples):
        if sample["kind"] != "bam" or sample["path"].endswith(".cram"):
            continue
        sid = sample["id"]
        bam = originals[sid]
        row = {"sample_id": sid, "bam": str(bam), "requested": "generate", "effective": None}
        inputs.mounts.alignment_indexes.append(row)
        if sid not in choices:
            continue
        choice = choices.pop(sid)
        if (not isinstance(choice, dict) or set(choice) != {"mode", "path"}
                or choice["mode"] not in ("external", "export") or not choice["path"]):
            raise invalid_bai(sid, inputs.language)
        path = Path(choice["path"]).expanduser().resolve()
        if choice["mode"] == "external":
            try:
                if path.suffix.lower() != ".bai" or not path.is_file():
                    raise invalid_bai(sid, inputs.language)
                with path.open("rb") as stream:
                    if stream.read(4) != b"BAI\1":
                        raise invalid_bai(sid, inputs.language)
                digest = file_evidence(path, mode="full")["sha256"]
            except (OSError, ValidationError) as exc:
                raise invalid_bai(sid, inputs.language) from exc
            alias = inputs.mounts.bind_file(path, target=INPUT_ROOT / "selected" / f"{number}.bai")
            inputs.files.append(path)
            row.update(requested="external", bai=str(path), sha256=digest)
            sample["index"] = {"mode": "external", "path": str(alias), "sha256": digest}
        else:
            base = path / bam.name
            key = str(base).casefold()
            if (not path.is_dir() or path.is_relative_to(inputs.mounts.layout.runs_dir.resolve())
                    or key in destinations or not os.access(path, os.W_OK)
                    or any(os.path.lexists(str(base) + suffix) for suffix in (".bai", ".csi"))):
                raise LocalizedValidationError(
                    "alignment.destination", inputs.language,
                    it=f"{sid} · Per {bam.name} scegli un’altra cartella scrivibile fuori dall’archivio. "
                       "Non si possono sostituire indici esistenti o salvare due indici con lo stesso nome.",
                    en=f"{sid} · Choose another writable folder outside the archive for {bam.name}. "
                       "Existing indexes and duplicate output names cannot be overwritten.")
            destinations.add(key)
            row.update(folder=str(path), export="requested")
            sample["index"] = {"mode": "export"}
    if choices:
        raise ValidationError("Select a BAM sample for each index." if inputs.language == "en"
                              else "Associa ogni indice a un campione BAM.")


def _publish(source, target, digest, evidence):
    """Publish a complete file exclusively, even if a name is taken after review."""
    if source.is_symlink() or not source.is_file() or source.parent.is_symlink():
        raise OSError("missing staged index")
    temporary = tempfile.NamedTemporaryFile(dir=target.parent, prefix=".newpat-", delete=False)
    try:
        actual = hashlib.sha256()
        with temporary, source.open("rb") as src:
            while block := src.read(1024 * 1024):
                actual.update(block)
                temporary.write(block)
            temporary.flush()
            os.fsync(temporary.fileno())
        if actual.hexdigest() != digest:
            raise OSError("incomplete staged index")
        verify_input_evidence(evidence)
        if os.name == "nt":
            os.rename(temporary.name, target)  # Windows refuses an existing destination.
        else:
            os.link(temporary.name, target)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def finish_indexes(record, log, *, success):
    """Publish only after input checks and a successful command. Never trust a returned path."""
    parameters = record.data["parameters"]
    rows = parameters.get("alignment_indexes")
    if not rows:
        return
    by_id = {row["sample_id"]: row for row in rows}
    evidence = {entry["path"]: entry for entry in record.data["inputs"]}
    folder = record.run_dir / "output/workflow/index-exports"
    try:
        state = read_workflow_state(record.run_dir, "analysis", record.data)
        results = state.get("alignment_indexes", {})
    except (OSError, ValueError):
        results = {}
    for number, sample in enumerate(parameters["plan"]["samples"]):
        sid = sample["id"]
        if sid not in by_id:
            continue
        row = by_id[sid]
        result = results.get(sid, {})
        if row["requested"] == "external":
            verified = (result.get("effective") == "external" and result.get("verification") == "whole-bam"
                        and result.get("sha256") == row["sha256"])
            row["verification"] = "whole-bam" if verified else result.get("verification", "unconfirmed")
            if verified:
                row["effective"] = "external"
            elif success:
                raise invalid_bai(sid, "it")
        elif success or result.get("effective") == "generated":
            row["effective"] = "generated"
        if "folder" in row and row.get("export") != "saved":
            row["export"] = "failed" if success else "not-saved"
            suffix = {"BAI": ".bai", "CSI": ".csi"}.get(result.get("format"))
            if success and suffix and result.get("export") == "staged":
                target = Path(row["folder"]) / (Path(row["bam"]).name + suffix)
                try:
                    if target.parent.resolve() != target.parent:
                        raise OSError("changed export folder")
                    _publish(folder / (str(number) + suffix), target, result.get("sha256"), evidence[row["bam"]])
                except OSError as exc:
                    row["export_error"] = type(exc).__name__
                else:
                    row.update(export="saved", saved_path=str(target), sha256=result["sha256"], bytes=result["bytes"])
            if not folder.is_symlink():
                for ext in (".bai", ".csi"):
                    try:
                        (folder / (str(number) + ext)).unlink(missing_ok=True)
                    except OSError:
                        row["cleanup_failed"] = True
        log("BAM " + json.dumps(row, ensure_ascii=False) + "\n")
    if any("folder" in row for row in rows):
        try:
            folder.rmdir()
        except OSError:
            pass
