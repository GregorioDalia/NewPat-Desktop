from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import BinaryIO

from newpat.errors import ValidationError


_READ_AHEAD_MINIMUM = 32 * 1024**2
_BLOCK_SIZE = 2 * 1024**2


def reference_sha256(stream: BinaryIO) -> str:
    """Hash a freshly opened reference file in order, reading at most one block ahead."""
    if os.fstat(stream.fileno()).st_size < _READ_AHEAD_MINIMUM:
        return hashlib.file_digest(stream, "sha256").hexdigest()

    from concurrent.futures import ThreadPoolExecutor

    digest = hashlib.sha256()
    with ThreadPoolExecutor(max_workers=1) as reader:
        block = stream.read(_BLOCK_SIZE)
        while block:
            try:
                following = reader.submit(stream.read, _BLOCK_SIZE)
            except RuntimeError:
                # If the host cannot start a thread, finish in the caller.
                digest.update(block)
                for tail in iter(lambda: stream.read(_BLOCK_SIZE), b""):
                    digest.update(tail)
                break
            digest.update(block)
            block = following.result()
    return digest.hexdigest()


def verify_sha256_manifest(manifest: Path) -> None:
    if not manifest.is_file():
        raise ValidationError(f"Manifest scientifico non trovato: {manifest}")
    base_dir = manifest.parent
    contents = manifest.read_text(encoding="utf-8")
    if not contents.strip():
        raise ValidationError(f"Manifest scientifico vuoto: {manifest}")
    for line_number, line in enumerate(contents.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            expected, relative_name = line.split(maxsplit=1)
        except ValueError as exc:
            raise ValidationError(
                f"Manifest SHA-256 non valido alla riga {line_number}."
            ) from exc
        target = (base_dir / relative_name).resolve()
        try:
            target.relative_to(base_dir.resolve())
        except ValueError as exc:
            raise ValidationError(
                f"Percorso non valido nel manifest alla riga {line_number}."
            ) from exc
        if not target.is_file():
            raise ValidationError(f"Sorgente scientifica non trovata: {target}")
        with target.open("rb") as handle:
            current = hashlib.file_digest(handle, "sha256").hexdigest()
        if current != expected.lower():
            raise ValidationError(
                f"La sorgente scientifica è stata modificata: {relative_name}"
            )
