"""Interleavings of index generation, readers and cancellation in one experiment."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import threading

import pytest

from newpat_scientific.errors import ValidationError
from newpat_scientific.scratch import existing_alignment_index, prepare_alignment_index, shared_input_indexes


@pytest.fixture
def bam(tmp_path, monkeypatch):
    monkeypatch.delenv("NEWPAT_SCRATCH_ROOT", raising=False)
    sample = tmp_path / "sample.bam"
    sample.write_bytes(b"source")
    sidecar = tmp_path / "sample.bam.bai"
    sidecar.write_bytes(b"foreign")
    yield sample
    assert sidecar.read_bytes() == b"foreign"
    assert set(tmp_path.iterdir()) == {sample, sidecar}


def build_index(command):
    Path(command[command.index("-o") + 1]).write_bytes(b"complete")
    return 0


@pytest.mark.parametrize("failure", ["cancel", "failed", "empty", "missing", "changed"])
def test_incomplete_index_cannot_be_borrowed_or_survive_retry(bam, failure):
    stopped = False

    def interrupt(command):
        nonlocal stopped
        out = Path(command[command.index("-o") + 1])
        if failure != "missing":
            out.write_bytes(b"" if failure == "empty" else b"incomplete")
        if failure == "changed":
            stat = bam.stat()
            replacement = bam.with_suffix(".new")
            replacement.write_bytes(b"second")
            os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            replacement.replace(bam)
        stopped = failure == "cancel"
        return int(failure == "failed")

    lengths = {"chr1": 100}
    with shared_input_indexes(bam.parent):
        private = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
        with pytest.raises(KeyboardInterrupt if failure == "cancel" else ValidationError):
            prepare_alignment_index(bam, lengths, interrupt, cancelled=lambda: stopped)
        assert all(item.suffix == ".lock" for item in private.iterdir())
        with existing_alignment_index(bam) as borrowed:
            assert borrowed is None
        retried = prepare_alignment_index(bam, lengths, build_index)
        assert retried["action"] == "generated"
        assert Path(retried["path"]).read_bytes() == b"complete"
    assert not private.exists()


@pytest.mark.skipif(os.name != "posix", reason="The scientific runtime uses POSIX file locks")
def test_waiter_can_cancel_without_interrupting_a_private_index_writer(bam):
    started, release = threading.Event(), threading.Event()
    lengths = {"chr1": 100}

    def writer(command):
        path = Path(command[command.index("-o") + 1])
        path.write_bytes(b"partial")
        started.set()
        assert release.wait(30), "test did not release the index writer"
        return build_index(command)

    def no_second_build(command):
        pytest.fail("another caller started a duplicate build")

    with shared_input_indexes(bam.parent), ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(prepare_alignment_index, bam, lengths, writer)
        try:
            assert started.wait(30), "index writer did not reach its temporary file"
            with existing_alignment_index(bam) as borrowed:
                assert borrowed is None
            with pytest.raises(KeyboardInterrupt):
                prepare_alignment_index(bam, lengths, no_second_build, cancelled=lambda: True)
            assert not task.done()
        finally:
            release.set()
        first = task.result(timeout=30)
        second = prepare_alignment_index(bam, lengths, no_second_build)
        assert [first["action"], second["action"]] == ["generated", "reused"]
        assert first["path"] == second["path"]
        with existing_alignment_index(bam) as borrowed:
            assert borrowed == Path(first["path"])
            assert borrowed.read_bytes() == b"complete"
    with shared_input_indexes(bam.parent):
        fresh = prepare_alignment_index(bam, lengths, build_index)
        assert fresh["action"] == "generated"
        assert fresh["path"] != first["path"]
