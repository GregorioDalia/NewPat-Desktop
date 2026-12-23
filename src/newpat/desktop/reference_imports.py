"""Decode a locally selected sequence archive into a private, bounded FASTA."""
from __future__ import annotations

from contextlib import ExitStack
import gzip
import io
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import zipfile
import zlib

from newpat.errors import ValidationError


_FASTA = {".fa", ".fas", ".fasta", ".fna"}
_GZIP = {".gz", ".bgz", ".bgzf"}
_CHUNK = 1024 * 1024


def _message(language, it, en):
    return en if language == "en" else it


def reference_format(path):
    """Distinguish ordinary gzip and BGZF even when both use the .fa.gz suffix."""
    with path.open("rb") as stream:
        header = stream.read(12)
        if header[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
            return "zip"
        if header[:3] != b"\x1f\x8b\x08":
            # A ZIP may have a self-extracting prefix. ZipFile locates its
            # directory at the end and will also reject a damaged archive.
            return "zip" if path.suffix.lower() == ".zip" else "plain"
        if len(header) == 12 and header[3] & 4:
            extra = stream.read(int.from_bytes(header[10:12], "little"))
            pos = 0
            while pos + 4 <= len(extra):
                length = int.from_bytes(extra[pos + 2:pos + 4], "little")
                if pos + 4 + length > len(extra):
                    break
                if extra[pos:pos + 4] == b"BC\x02\x00":
                    return "bgzf"
                pos += 4 + length
        return "gzip"


class _ArchiveReader(io.BufferedReader):
    # ZipFile reads its central directory in one allocation. Sequence data
    # are streamed separately. Apply this bound before allocating the directory.
    def read(self, size=-1):
        remaining = os.fstat(self.fileno()).st_size - self.tell() if size < 0 else size
        if remaining > 4 * _CHUNK:
            raise zipfile.BadZipFile("Oversized ZIP directory or field")
        return super().read(size)


def _select_member(archive, language):
    matches = []
    for item in archive.infolist():
        path = PurePosixPath(item.filename)
        if item.is_dir() or any(p.startswith(".") or p == "__MACOSX" for p in path.parts):
            continue
        name = path.with_suffix("") if path.suffix.lower() in _GZIP else path
        if name.suffix.lower() in _FASTA:
            matches.append(item)
    if len(matches) != 1:
        raise ValidationError(_message(language,
            f"Lo ZIP deve contenere un solo FASTA. File candidati: {len(matches)}.",
            f"The ZIP must contain exactly one FASTA. Candidates: {len(matches)}."))
    item = matches[0]
    name = PurePosixPath(item.filename)
    mode = stat.S_IFMT(item.external_attr >> 16)
    if (name.is_absolute() or ".." in name.parts or "\\" in item.filename or ":" in item.filename
            or mode not in (0, stat.S_IFREG) or item.flag_bits & 1
            or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
        raise ValidationError(_message(language,
            "Seleziona uno ZIP con un FASTA ordinario, non cifrato, archiviato o compresso con Deflate.",
            "Select a ZIP with a regular, unencrypted FASTA stored or compressed using Deflate."))
    return item


def unpack_reference(source: Path, kind: str, fasta: Path, language: str):
    """Write only to the caller's staging file. Archive names never select a destination."""
    free = shutil.disk_usage(fasta.parent).free
    available = free - max(16 * _CHUNK, free // 20)
    space_error = _message(language, "Spazio libero insufficiente per preparare il riferimento.",
                           "Not enough free disk space to prepare the reference.")
    member = None
    size = 0
    try:
        with ExitStack() as stack:
            if kind == "zip":
                raw = stack.enter_context(_ArchiveReader(io.FileIO(source, "rb")))
                archive = stack.enter_context(zipfile.ZipFile(raw))
                item = _select_member(archive, language)
                member = item.filename
                stream = stack.enter_context(archive.open(item))
                if PurePosixPath(member).suffix.lower() in _GZIP:
                    stream = stack.enter_context(gzip.GzipFile(fileobj=stream))
                elif item.file_size > available:
                    raise ValidationError(space_error)
            else:
                stream = stack.enter_context(gzip.open(source, "rb"))
            out = stack.enter_context(fasta.open("xb"))
            while block := stream.read(_CHUNK):
                if not size and not block.startswith(b">"):
                    raise ValidationError(_message(language, "L’archivio selezionato non contiene una sequenza FASTA.",
                                                   "The selected archive does not contain a FASTA sequence."))
                size += len(block)
                if size > available:
                    raise ValidationError(space_error)
                out.write(block)
    except (OSError, EOFError, zipfile.BadZipFile, zlib.error, NotImplementedError) as exc:
        raise ValidationError(_message(language, f"Impossibile preparare il riferimento da {source.name}: {exc}",
                                       f"Cannot prepare the reference from {source.name}: {exc}")) from exc
    return member
