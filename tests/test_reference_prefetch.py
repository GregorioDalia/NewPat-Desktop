"""Ordered FASTA reads must retain the serial byte, geometry and lifetime contract."""
import hashlib
import json
import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from newpat_scientific import reference_index as ref, scratch
from newpat_scientific.errors import ValidationError

pytestmark = pytest.mark.skipif(not hasattr(os, "pread"), reason="POSIX read window")


@pytest.fixture
def managed(tmp_path, monkeypatch):
    monkeypatch.delenv("NEWPAT_SCRATCH_ROOT", raising=False)
    for name in ("PARALLEL_CHILD", "MAX_WORKERS", "DNP_PILEUP_WORKERS", "DNP_R_WORKERS", "EXECUTION_MODE"):
        monkeypatch.delenv("NEWPAT_" + name, raising=False)
    grant = dict(schema_version=1, interface="newpat-fixed-resources-v1", basis="assigned-capacity-at-run-start",
                 worker_ceiling=4, cpu_limit=4, memory_capacity_mib=2048, memory_reserve_fraction=.25,
                 memory_budget_mib=1536)
    monkeypatch.setenv("NEWPAT_FIXED_RESOURCE_BUDGET", json.dumps(grant))
    monkeypatch.setattr(os, "uname", lambda: SimpleNamespace(release="6.6-microsoft-standard-WSL2"))
    monkeypatch.setattr(ref, "_BLOCK", 4096)
    return grant


def _write(root, sep=b"\n", lines=1000):
    path = root / "test.fa"
    index = Path(str(path) + ".fai")
    header = b">a space" + sep
    data = header + (b"ACGT" * 15 + sep) * lines + b">b" + sep + b"TTG"
    index.write_bytes(f"a\t{60 * lines}\t{len(header)}\t60\t{60 + len(sep)}\nb\t3\t{len(data)-3}\t3\t4\n".encode())
    path.write_bytes(data)
    return path, index


@pytest.mark.parametrize("sep", [b"\n", b"\r\n"])
def test_out_of_order_completion_and_short_reads_preserve_hash_and_geometry(managed, tmp_path, sep):
    path, index = _write(tmp_path, sep)
    expected = hashlib.sha256(path.read_bytes()).hexdigest()
    assert ref.verify_layout(path, index, False, "en") == expected
    original = os.pread
    second = Event()

    def stagger(fd, size, offset):
        if offset == 0:
            assert second.wait(5)
        elif offset == ref._BLOCK:
            second.set()
        return original(fd, min(size, 211), offset)

    with patch.object(os, "pread", side_effect=stagger):
        metrics = {}
        assert ref.verify_layout(path, index, False, "en", prefetch=True, metrics=metrics) == expected
        assert second.is_set() and metrics["readers"] == 2
        assert metrics["bytes_read"] == path.stat().st_size
        assert metrics["read_seconds"] >= 0 and metrics["reader_cpu_seconds"] >= 0


@pytest.mark.parametrize("failure", ["early-eof", "read-error", "growth", "bad-symbol", "bad-separator", "fai", "tail"])
def test_failed_window_never_publishes_a_verification(managed, tmp_path, failure):
    path, index = _write(tmp_path)
    original = os.pread

    def read(fd, size, offset):
        if offset == ref._BLOCK * 2:
            if failure == "early-eof":
                return b""
            if failure == "read-error":
                raise OSError("test read")
            if failure == "growth":
                with path.open("ab") as stream:
                    stream.write(b"\n")
        return original(fd, size, offset)

    if failure in ("bad-symbol", "bad-separator", "tail"):
        data = bytearray(path.read_bytes())
        if failure == "tail":
            data.extend(b"\nX")
        elif failure == "bad-symbol":
            data[ref._BLOCK - 1] = ord(">")
        else:
            data[9 + 61 * 200 - 1] = ord("A")
        path.write_bytes(data)
    if failure == "fai":
        index.write_bytes(index.read_bytes().replace(b"\t60\t61", b"\t60\t62"))
    with scratch.shared_input_indexes(tmp_path):
        directory = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
        with patch.object(os, "pread", side_effect=read), pytest.raises(ValidationError):
            scratch.verify_reference_indexes(path, index)
        assert not list(directory.glob("*.verified-fasta"))
        path, index = _write(tmp_path)
        check = scratch.verify_reference_indexes(path, index)
        assert not check["reused"] and check["readers"] == 2


def test_window_scoped_to_one_experiment_and_unchanged_sources(managed, tmp_path):
    path, index = _write(tmp_path)
    for _ in range(2):
        with scratch.shared_input_indexes(tmp_path):
            check = scratch.verify_reference_indexes(path, index)
            assert not check["reused"] and check["readers"] == 2
            again = scratch.verify_reference_indexes(path, index)
            assert again["reused"] and "readers" not in again
            path.write_bytes(path.read_bytes() + b"\n")
            assert not scratch.verify_reference_indexes(path, index)["reused"]


def test_conservative_admission(managed, tmp_path, monkeypatch):
    path, index = _write(tmp_path, lines=10)
    with scratch.shared_input_indexes(tmp_path):
        assert scratch.verify_reference_indexes(path, index)["readers"] == 1
    assert scratch._prefetch_reference()
    for variable, value in (("EXECUTION_MODE", "serial"), ("PARALLEL_CHILD", "1"), ("MAX_WORKERS", "1"),
                            ("DNP_PILEUP_WORKERS", "1"), ("DNP_R_WORKERS", "1"), ("FIXED_RESOURCE_BUDGET", "{}")):
        with patch.dict(os.environ, {"NEWPAT_" + variable: value}):
            assert not scratch._prefetch_reference()
    for change in ({"worker_ceiling": 2}, {"memory_capacity_mib": 1024, "memory_budget_mib": 768}):
        with patch.dict(os.environ, {"NEWPAT_FIXED_RESOURCE_BUDGET": json.dumps({**managed, **change})}):
            assert not scratch._prefetch_reference()
    monkeypatch.setattr(os, "uname", lambda: SimpleNamespace(release="6.6-linux"))
    assert not scratch._prefetch_reference()


def test_reader_start_failure_restarts_cleanly_in_serial(managed, tmp_path):
    path, index = _write(tmp_path)
    expected = hashlib.sha256(path.read_bytes()).hexdigest()
    metrics = {}
    with patch.object(ref.ThreadPoolExecutor, "submit", side_effect=RuntimeError("thread unavailable")):
        assert ref.verify_layout(path, index, False, "en", prefetch=True, metrics=metrics) == expected
    assert metrics["readers"] == 1 and metrics["bytes_read"] == path.stat().st_size


def test_compressed_references_keep_gzi_and_serial_validation(managed, tmp_path):
    path, index = _write(tmp_path)
    gzi = tmp_path / "test.fa.gzi"
    gzi.write_bytes(b"bad")
    with patch.object(ref, "_verify_gzi", wraps=ref._verify_gzi) as verify, \
            patch.object(ref, "_OrderedInput", side_effect=AssertionError), pytest.raises(ValidationError):
        ref.verify_layout(path, index, True, "en", gzi, prefetch=True)
    verify.assert_called_once()


@pytest.mark.parametrize("prefetch", [False, True])
def test_stop_during_fasta_scan_discards_verification_and_joins_readers(managed, tmp_path, prefetch):
    path, index = _write(tmp_path)
    stopped = Event()
    readinto = ref._HashedReader.readinto
    bytes_seen = []

    def cancel_after_first_block(reader, buffer):
        count = readinto(reader, buffer)
        bytes_seen.append(count)
        stopped.set()
        return count

    with scratch.shared_input_indexes(tmp_path), patch.object(scratch, "_prefetch_reference", return_value=prefetch):
        directory = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
        with patch.object(ref._HashedReader, "readinto", cancel_after_first_block), pytest.raises(KeyboardInterrupt):
            scratch.verify_reference_indexes(path, index, cancelled=stopped.is_set)
        assert 0 < sum(bytes_seen) < path.stat().st_size
        assert not list(directory.glob("*.verified-fasta"))
        assert not any(item.is_dir() for item in directory.iterdir())
        fresh = scratch.verify_reference_indexes(path, index)
        assert not fresh["reused"] and fresh["bytes_read"] == path.stat().st_size
        assert fresh["readers"] == (2 if prefetch else 1)
    assert not directory.exists()


def test_cancelled_prefetch_fallback_never_restarts_validation(managed, tmp_path):
    path, index = _write(tmp_path)
    stopped = Event()

    def cannot_start(*args):
        stopped.set()
        raise RuntimeError("thread unavailable")

    with patch.object(ref.ThreadPoolExecutor, "submit", side_effect=cannot_start), \
            patch.object(ref, "_verify_indexed_rows") as scan, pytest.raises(KeyboardInterrupt):
        ref.verify_layout(path, index, False, "en", prefetch=True, cancelled=stopped.is_set)
    scan.assert_not_called()
