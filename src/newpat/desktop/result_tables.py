"""Read native CSV/TSV records and index validated table views in memory."""
from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
from contextlib import contextmanager
import csv
from dataclasses import dataclass
import hashlib
import io
from operator import itemgetter
import os
from threading import Lock


_MAX_LINE = 8 * 1024 * 1024
_INITIAL_ROW_STRIDE = 256
_MAX_CHECKPOINTS = 1024
_MAX_VIEWS = 8


class _TableChanged(ValueError):
    """The selected table changed during a read or after archival verification."""


def stat_signature(info):
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_dev, info.st_ino


def table_version(info):
    """Opaque change token for historical files without a recorded digest."""
    return hashlib.sha256(repr(stat_signature(info)).encode("ascii")).hexdigest()


def _lines(stream):
    while line := stream.readline(_MAX_LINE + 1):
        if len(line) > _MAX_LINE:
            raise ValueError("Una riga del risultato supera il limite di lettura.")
        yield line


def _checked_records(reader, width):
    number = 1
    for fields in reader:
        if not fields:  # Skip empty logical records, including between quoted records.
            continue
        number += 1
        if len(fields) != width:
            raise ValueError(f"La riga {number} della tabella non è completa.")
        yield fields


def _records(path, stream):
    reader = csv.reader(_lines(stream), delimiter="," if path.suffix.lower() == ".csv" else "\t", strict=True)
    columns = next(reader, [])
    if not columns or len(columns) != len(set(columns)) or any(not key for key in columns):
        raise ValueError("La tabella ha colonne mancanti o duplicate.")
    return columns, _checked_records(reader, len(columns))


class _DigestReader(io.RawIOBase):
    """Hash the original bytes passed to the CSV decoder, including BOM and line endings."""

    def __init__(self, source):
        self.source = source
        self.digest = hashlib.sha256()

    def readable(self):
        return True

    def seekable(self):
        # TextIOWrapper needs this for tell(). The digest pass is forward-only:
        # consumers receive a record iterator, never the underlying stream.
        return self.source.seekable()

    def tell(self):
        return self.source.tell()

    def readinto(self, buffer):
        count = self.source.readinto(buffer)
        self.digest.update(memoryview(buffer)[:count])
        return count


@contextmanager
def _table_stream(path, digest, mismatch):
    with path.open("rb") as source:
        hashing = _DigestReader(source) if digest is not None else None
        raw = io.BufferedReader(hashing) if hashing is not None else source
        with io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as stream:
            try:
                yield stream, source
            except (UnicodeError, csv.Error) as exc:
                raise ValueError("Il formato della tabella non è leggibile.") from exc
            finally:
                # Bytes read ahead by the decoder already belong to this digest.
                if hashing is not None and hashlib.file_digest(source, lambda: hashing.digest).hexdigest() != digest:
                    raise _TableChanged(mismatch)


@dataclass(frozen=True, slots=True)
class _Index:
    total: int
    matched: int
    # Each entry holds matches consumed, logical rows consumed and a TextIO seek cookie.
    checkpoints: tuple[tuple[int, int, int], ...]
    from_summary: bool = False


class _Checkpoints:
    """Record seek positions after complete logical rows, within a fixed budget."""

    def __init__(self, stream):
        self.stride = _INITIAL_ROW_STRIDE
        self.next_row = self.stride
        self.marks = [(0, 0, stream.tell())]

    def add(self, stream, matched, total):
        self.marks.append((matched, total, stream.tell()))
        if len(self.marks) > _MAX_CHECKPOINTS:
            del self.marks[1::2]
            self.stride *= 2
        self.next_row = self.marks[-1][1] + self.stride


@contextmanager
def open_table(path, *, digest, mismatch, indexes=None):
    """Verify the same file even when the consumer reads only a prefix."""
    completed = None
    with _table_stream(path, digest, mismatch) as (stream, source):
        columns, records = _records(path, stream)
        if indexes is None:
            yield columns, records
            return
        opened = os.fstat(source.fileno())
        if not (opened.st_ino and opened.st_ctime_ns and stream.seekable()):
            yield columns, records
            return
        stamp = stat_signature(opened)

        def indexed_records():
            nonlocal completed
            marks = _Checkpoints(stream)
            total = 0
            for total, fields in enumerate(records, 1):
                if total == marks.next_row:
                    marks.add(stream, total, total)
                yield fields
            completed = _Index(total, total, tuple(marks.marks), from_summary=True)

        yield columns, indexed_records()
        if stat_signature(os.fstat(source.fileno())) != stamp:
            raise _TableChanged(mismatch)
    # Publish only after EOF and a successful digest check. The first page
    # still verifies its own open file before using these positions.
    if completed is not None:
        indexes.put((path, stamp, digest, "", ()), completed)


class PageIndexCache:
    """Share only complete, bounded indexes between requests to one ResultsStore."""

    def __init__(self):
        self._indexes = OrderedDict()
        self._lock = Lock()

    def get(self, key):
        with self._lock:
            index = self._indexes.get(key)
            if index is not None:
                self._indexes.move_to_end(key)
            return index

    def verified(self, path, stamp, digest):
        # Only successfully checked pages with a non-null digest can
        # establish identity. Diagnostic reads use a separate null key.
        with self._lock:
            return any(not index.from_summary and key[:3] == (path, stamp, digest)
                       for key, index in self._indexes.items())

    def put(self, key, index):
        with self._lock:
            self._indexes[key] = index
            self._indexes.move_to_end(key)
            if len(self._indexes) > _MAX_VIEWS:
                self._indexes.popitem(last=False)


def _column_filters(columns, filters):
    allowed = []
    for column, values in filters.items():
        if isinstance(values, str):
            values = [values]
        if (column not in columns or not isinstance(values, list) or len(values) > 100
                or any(not isinstance(value, str) for value in values)):
            raise ValueError("Filtro su una colonna non disponibile.")
        allowed.append((columns.index(column), frozenset(values)))
    return tuple(sorted(allowed))


def _matches(fields, needle, allowed):
    for column, values in allowed:
        if fields[column] not in values:
            return False
    if not needle:
        return True
    for value in fields:
        if needle in value.casefold():
            return True
    return False


def _scan_page(stream, columns, records, offset, limit, needle, allowed, build_index):
    rows, numbers = [], []
    matched = total = 0
    unfiltered = not needle and not allowed
    stop = offset + limit
    checkpoints = _Checkpoints(stream) if build_index else None
    for total, fields in enumerate(records, 1):
        if unfiltered or _matches(fields, needle, allowed):
            if offset <= matched < stop:
                rows.append(dict(zip(columns, fields)))
                numbers.append(total - 1)
            matched += 1
        if checkpoints and total == checkpoints.next_row:
            checkpoints.add(stream, matched, total)
    marks = tuple(checkpoints.marks) if checkpoints and matched else ()
    return _Index(total, matched, marks), rows, numbers


def _indexed_page(index, stream, columns, records, offset, limit, needle, allowed, changed):
    rows, numbers = [], []
    stop = min(offset + limit, index.matched)
    marks = index.checkpoints
    while offset < stop:
        # Equal match counts delimit empty blocks. Start after the last such block.
        block = bisect_right(marks, offset, key=itemgetter(0)) - 1
        matched, raw_row, cookie = marks[block]
        end = min(stop, marks[block + 1][0]) if block + 1 < len(marks) else stop
        stream.seek(cookie)
        for number, fields in enumerate(records, raw_row):
            if (needle or allowed) and not _matches(fields, needle, allowed):
                continue
            if matched >= offset:
                rows.append(dict(zip(columns, fields)))
                numbers.append(number)
            matched += 1
            if matched == end:
                break
        else:
            raise _TableChanged(changed)
        offset = end
    return rows, numbers


def read_table_page(path, offset, limit, query, filters, *, indexes, verify, recorded_digest, mismatch, changed,
                    expected_version=None):
    """Reports always rescan. Interactive pages reuse verification only for the same open-file identity."""
    expected = recorded_digest if verify else None
    with _table_stream(path, expected, mismatch) as (stream, source):
        opened = os.fstat(source.fileno())
        stamp = stat_signature(opened)
        cacheable = not verify and bool(opened.st_ino and opened.st_ctime_ns) and stream.seekable()
        if not verify and recorded_digest is not None and not (
                cacheable and indexes.verified(path, stamp, recorded_digest)):
            if hashlib.file_digest(source, "sha256").hexdigest() != recorded_digest:
                raise _TableChanged(mismatch)
            stream.seek(0)
        columns, records = _records(path, stream)
        needle, allowed = query.casefold(), _column_filters(columns, filters)
        key = (path, stamp, recorded_digest, needle, allowed)
        cached = indexes.get(key) if cacheable else None
        if cached is None:
            index, rows, numbers = _scan_page(stream, columns, records, offset, limit, needle, allowed, cacheable)
        else:
            index = _Index(cached.total, cached.matched, cached.checkpoints) if cached.from_summary else cached
            rows, numbers = _indexed_page(index, stream, columns, records, offset, limit, needle, allowed, changed)
        named = path.stat()
        # Compare change times on the same handle. On Windows stat(path) and
        # fstat(fd) can report different kinds of change time for the same file.
        if (expected_version is not None and expected_version != (recorded_digest or table_version(named))):
            raise _TableChanged(mismatch)
        if (stat_signature(os.fstat(source.fileno())) != stamp or not os.path.samestat(opened, named)
                or (named.st_size, named.st_mtime_ns) != (opened.st_size, opened.st_mtime_ns)):
            raise _TableChanged(changed)
    if cacheable and (cached is None or cached.from_summary):
        indexes.put(key, index)
    return columns, rows, numbers, index.total, index.matched
