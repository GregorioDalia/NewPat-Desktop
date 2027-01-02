"""Check an explicitly selected BAI against a sequential read of the entire BAM.

No random access, index generator or adjacent files. Require the complete
samtools-style metadata and gap-filled linear offsets. A conservative rejection
is preferable to accepting a seek that could drop even one alignment.
"""
from __future__ import annotations

import os
from pathlib import Path
import struct
import zlib

from newpat_scientific.errors import LocalizedValidationError


def _check(condition):
    if not condition:
        raise ValueError("unverified BAM/BAI association")


class _BGZF:
    """Expose record boundaries as BAM virtual offsets, including block transitions."""

    def __init__(self, stream, cancelled):
        self.stream = stream
        self.cancelled = cancelled
        self.block = b""
        self.start = self.pos = 0

    def tell(self):
        if self.pos == len(self.block):
            return self.stream.tell() << 16
        return (self.start << 16) | self.pos

    def _next(self):
        if self.cancelled and self.cancelled():
            raise KeyboardInterrupt
        self.start = self.stream.tell()
        head = self.stream.read(18)
        _check(head[:4] == b"\x1f\x8b\x08\x04" and head[10:16] == b"\x06\0BC\x02\0")
        size = struct.unpack_from("<H", head, 16)[0] + 1
        _check(size >= 26)
        decoder = zlib.decompressobj(31)
        self.block = decoder.decompress(head + self.stream.read(size - 18), 65537)
        _check(decoder.eof and not decoder.unused_data and len(self.block) <= 65536)
        self.pos = 0
        if not self.block:
            _check(not self.stream.read(1))
            return False
        return True

    def take(self, n, *, eof=False):
        _check(0 <= n <= 64 * 1024**2)
        if self.pos == len(self.block) and n and not self._next():
            _check(eof)
            return None
        if self.pos + n <= len(self.block):
            self.pos += n
            return self.block[self.pos - n:self.pos]
        parts = []
        while n:
            if self.pos == len(self.block):
                _check(self._next())
            length = min(n, len(self.block) - self.pos)
            parts.append(self.block[self.pos:self.pos + length])
            self.pos += length
            n -= length
        return b"".join(parts)

    def number(self):
        return struct.unpack("<i", self.take(4))[0]


def _alignments(reader, refs):
    """Yield the actual reference span, independently of the stored BAM bin."""
    previous = (-1, -1)
    while True:
        offset = reader.tell()
        size = reader.take(4, eof=True)
        if size is None:
            return
        record = reader.take(struct.unpack("<i", size)[0])
        tid, pos, name_size, n_ops, flags, bases = struct.unpack_from("<iiB3xHHi", record)
        _check(-1 <= tid < refs and name_size and bases >= 0)
        if tid == -1:
            tid = refs  # unplaced records must be last
        _check((tid, pos) >= previous)
        previous = (tid, pos)
        first = 32 + name_size
        last = first + 4 * n_ops
        _check(last + bases + (bases + 1) // 2 <= len(record) and record[first - 1] == 0)
        unmapped = bool(flags & 4)
        span = 0
        if not unmapped:
            for op, in struct.iter_unpack("<I", record[first:last]):
                _check((op & 15) <= 8)
                if (op & 15) in (0, 2, 3, 7, 8):  # M D N = X
                    span += op >> 4
        end = pos + max(1, span)
        _check(unmapped if tid == refs else 0 <= pos < end <= 2**29)
        yield tid, offset, reader.tell(), pos, end, unmapped


# BAI covers 2**29 reference bases, with eight children per bin.
_LEVELS = ((4681, 14), (585, 17), (73, 20), (9, 23), (1, 26), (0, 29))


def _bounds(number):
    _check(0 <= number < 37449)
    for first, shift in _LEVELS:
        if number >= first:
            return (number - first) << shift, (number - first + 1) << shift


def _uint(stream):
    return struct.unpack("<I", stream.read(4))[0]


def _directory(index):
    """Retain only one reference's chunk events, bounded even for malformed inputs."""
    count = _uint(index)
    _check(count <= 37450)
    bins, starts, ends, stats = set(), {}, set(), None
    for _ in range(count):
        number, chunks = struct.unpack("<II", index.read(8))
        _check(number not in bins)
        bins.add(number)
        if number == 37450:
            _check(chunks == 2)
            stats = struct.unpack("<QQQQ", index.read(32))
            continue
        limits = _bounds(number)
        _check(0 < chunks <= 500000 - len(starts))
        previous = -1
        for _ in range(chunks):
            begin, end = struct.unpack("<QQ", index.read(16))
            _check(previous < begin < end and begin not in starts)
            starts[begin] = (end, limits)
            ends.add(end)
            previous = end
    windows = _uint(index)
    _check(windows <= 32768)
    linear = struct.unpack(f"<{windows}Q", index.read(8 * windows))
    return starts, ends, stats, linear


def _compare(reader, index):
    _check(reader.take(4) == b"BAM\x01" and index.read(4) == b"BAI\x01")
    reader.take(reader.number())
    refs = reader.number()
    _check(0 < refs == _uint(index) <= 1000000)
    for _ in range(refs):
        _check(reader.take(reader.number()).endswith(b"\0") and 0 < reader.number() <= 2**29)
    records = _alignments(reader, refs)
    row = next(records, None)
    for tid in range(refs):
        starts, ends, stats, linear = _directory(index)
        first = row[1] if row else None
        active = {}
        mapped = unmapped = window = 0
        while row and row[0] == tid:
            _, offset, after, pos, end, flag = row
            # A merged chunk may also span other bins. Its first record
            # must belong to it (right-hand pruning), and all boundaries
            # must coincide with records. Every read needs a covering bin.
            if offset in starts:
                stop, limits = starts.pop(offset)
                _check(limits[0] <= pos and end <= limits[1] and limits not in active)
                active[limits] = stop
            for (lo, hi), stop in active.items():
                if lo <= pos and end <= hi and after <= stop:
                    break
            else:
                raise ValueError("alignment missing from BAI chunks")
            if after in ends:
                ends.remove(after)
                active = {limits: stop for limits, stop in active.items() if stop != after}
            # HTSlib fills gaps backwards from the next populated window.
            # A long/spliced read may supply the first offset for many windows.
            while window <= (end - 1) >> 14:
                _check(window < len(linear) and linear[window] == offset)
                window += 1
            if flag:
                unmapped += 1
            else:
                mapped += 1
            row = next(records, None)
        _check(not starts and not ends and not active and window == len(linear))
        if mapped or unmapped:
            _check(stats == (first, after, mapped, unmapped))
        else:
            _check(stats is None)
    unplaced = 0 if row is None else 1 + sum(1 for _ in records)
    _check(index.read(9) == struct.pack("<Q", unplaced))


def verify_bai(bam: Path, bai: Path, sample: str, language="it", *, cancelled=None):
    """Verify coverage, not the historical origin or identity of a donor."""
    try:
        with bam.open("rb") as source, bai.open("rb") as index:
            def identity(stat):
                return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

            before = [identity(os.fstat(f.fileno())) for f in (source, index)]
            _compare(_BGZF(source, cancelled), index)
            _check(before == [identity(os.fstat(f.fileno())) for f in (source, index)]
                   == [identity(p.stat()) for p in (bam, bai)])
    except (OSError, ValueError, struct.error, zlib.error, OverflowError) as exc:
        raise LocalizedValidationError(
            "alignment.unverified_bai", language,
            it=f"{sample} · Impossibile verificare il BAI per {bam.name}. Scegli un altro BAI o crea un nuovo indice.",
            en=f"{sample} · Cannot verify the BAI for {bam.name}. Choose another BAI or create a new index.",
        ) from exc
