"""Validate the byte geometry of FASTA, FAI and BGZF indexes before calling."""
from __future__ import annotations

from contextlib import nullcontext
import gzip
import hashlib
import io
import os
from pathlib import Path
import struct
import zlib

from newpat_scientific.errors import ValidationError


class _HashedReader(io.RawIOBase):
    """Hash the on-disk representation while validating the FASTA sequence."""
    def __init__(self, source, digest):
        self.source = source
        self.digest = digest

    def readable(self):
        return True

    def readinto(self, buffer):
        count = self.source.readinto(buffer)
        self.digest.update(memoryview(buffer)[:count])
        return count


def gzi_blocks(source, error):
    """Yield the BGZF directory and flag an optional terminal empty block."""
    size = os.fstat(source.fileno()).st_size
    if not size:
        raise ValidationError(error)
    compressed = uncompressed = 0
    while compressed < size:
        source.seek(compressed)
        header = source.read(12)
        if len(header) != 12 or header[:4] != b"\x1f\x8b\x08\x04":
            raise ValidationError(error)
        extra = source.read(int.from_bytes(header[10:12], "little"))
        pos = 0
        while pos + 4 <= len(extra):
            length = int.from_bytes(extra[pos + 2:pos + 4], "little")
            if pos + 4 + length > len(extra):
                raise ValidationError(error)
            if extra[pos:pos + 4] == b"BC\x02\x00":
                break
            pos += 4 + length
        else:
            raise ValidationError(error)
        block_size = int.from_bytes(extra[pos + 4:pos + 6], "little") + 1
        end = compressed + block_size
        if block_size < 12 + len(extra) + 8 or end > size:
            raise ValidationError(error)
        source.seek(end - 4)
        length = int.from_bytes(source.read(4), "little")
        if length > 65536:
            raise ValidationError(error)
        if compressed:
            yield compressed, uncompressed, not length and end == size
        compressed = end
        uncompressed += length
    source.seek(0)


def _verify_gzi(source, gzi, error):
    with gzi.open("rb") as index:
        count = index.read(8)
        if (len(count) != 8 or gzi.stat().st_size > 32 * 1024 * 1024
                or gzi.stat().st_size != 8 + 16 * int.from_bytes(count, "little")):
            raise ValidationError(error)
        for compressed, uncompressed, terminal in gzi_blocks(source, error):
            entry = index.read(16)
            if (entry or not terminal) and entry != struct.pack("<QQ", compressed, uncompressed):
                raise ValidationError(error)
        if index.read(1):
            raise ValidationError(error)


# FAI describes byte geometry. Accept all printable, non-space ASCII bytes
# except the header marker. Alphabet restrictions belong to the consumers.
_SYMBOLS = bytes(c for c in range(33, 127) if c != ord(">"))


def _regular_rows(data, bases, sep, count):
    """Require each separator at its FAI offset and no other non-symbol bytes."""
    width = bases + len(sep)
    if len(data) != count * width:
        return False
    if data[bases::width] != sep[:1] * count:
        return False
    if len(sep) == 2 and data[bases + 1::width] != b"\n" * count:
        return False
    return data.translate(None, _SYMBOLS) == sep * count


def _verify_indexed_rows(sequences, index, error):
    """Read regular lines in batches, so a human genome needs no Python loop per line."""
    chunk = 1024 * 1024
    names = set()
    position = 0

    def read_bases(count):
        while count:
            length = min(chunk, count)
            data = sequences.read(length)
            if len(data) != length or data.translate(None, _SYMBOLS):
                raise ValidationError(error)
            count -= length

    while raw := index.readline(8193):
        row = raw.rstrip(b"\r\n").split(b"\t")
        if len(raw) > 8192 or len(row) != 5 or not all(part.isdigit() for part in row[1:]):
            raise ValidationError(error)
        name = row[0]
        total, offset, bases, width = map(int, row[1:])
        if (not name or name in names or len(names) >= 100_000 or not 1 <= bases <= total
                or width - bases not in (0, 1, 2)):
            raise ValidationError(error)
        header = sequences.readline(8193)
        while names and header in (b"\n", b"\r\n"):
            position += len(header)
            header = sequences.readline(8193)
        position += len(header)
        if (len(header) > 8192 or not header.startswith(b">") or not header.endswith(b"\n")
                or header[1:].split(maxsplit=1)[:1] != [name] or position != offset):
            raise ValidationError(error)
        names.add(name)
        complete, remaining = divmod(total - 1, bases)
        last = remaining + 1
        if complete:
            if width == bases:
                raise ValidationError(error)
            sep = b"\r\n" if width - bases == 2 else b"\n"
            if width <= chunk:
                while complete:
                    count = min(complete, chunk // width)
                    data = sequences.read(count * width)
                    if not _regular_rows(data, bases, sep, count):
                        raise ValidationError(error)
                    complete -= count
            else:
                for _ in range(complete):
                    read_bases(bases)
                    if sequences.read(len(sep)) != sep:
                        raise ValidationError(error)
        read_bases(last)
        ending = sequences.readline(3)
        # faidx reports an implicit LF for a single unterminated line. Its
        # stride is never used to cross a row in a one-line contig.
        if ending not in (b"", b"\n", b"\r\n") or (total == bases and ending and width != bases + len(ending)):
            raise ValidationError(error)
        position += ((total - 1) // bases) * width + last + len(ending)
    if not names:
        raise ValidationError(error)
    while data := sequences.read(chunk):
        if data.strip(b"\r\n"):
            raise ValidationError(error)


def verify_layout(fasta, fai, compressed, language, gzi=None):
    """Check every FASTA line and return the digest of the validated file."""
    error = ("The reference indexes do not match the FASTA. Select the matching indexes or regenerate them."
             if language == "en" else
             "Gli indici del riferimento non corrispondono al FASTA. Seleziona gli indici corretti o rigenerali.")
    digest = hashlib.sha256()
    try:
        with fasta.open("rb") as source, fai.open("rb") as index:
            if compressed:
                _verify_gzi(source, gzi or Path(str(fasta) + ".gzi"), error)
            with io.BufferedReader(_HashedReader(source, digest), buffer_size=1024 * 1024) as raw:
                decoder = gzip.GzipFile(fileobj=raw) if compressed else nullcontext(raw)
                with decoder as sequences:
                    _verify_indexed_rows(sequences, index, error)
    except (ValidationError, ValueError, OSError, EOFError, zlib.error) as exc:
        raise ValidationError(error) from exc
    return digest.hexdigest()
