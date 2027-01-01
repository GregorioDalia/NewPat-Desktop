"""Interleavings of index generation, readers and cancellation in one experiment."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import threading
from unittest.mock import patch

import pytest

from newpat_scientific.errors import ValidationError
from newpat_scientific.scratch import (
    existing_alignment_index, prepare_alignment_index, shared_input_indexes, verify_reference_md5,
)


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


def test_input_replaced_as_index_becomes_visible_must_be_indexed_again(bam, monkeypatch):
    replace = Path.replace

    def switch_source(path, target):
        published = replace(path, target)
        if published.suffix == ".bai":
            bam.write_bytes(b"new source")
        return published

    with shared_input_indexes(bam.parent):
        with monkeypatch.context() as patch:
            patch.setattr(Path, "replace", switch_source)
            with pytest.raises(ValidationError, match="modificato"):
                prepare_alignment_index(bam, {"chr1": 100}, build_index)
        with existing_alignment_index(bam) as borrowed:
            assert borrowed is None
        assert prepare_alignment_index(bam, {"chr1": 100}, build_index)["action"] == "generated"


def test_failed_reference_dictionary_is_never_used_even_when_output_looks_valid(tmp_path):
    reference = tmp_path / "genome.fa"
    reference.write_bytes(b">chr1\nAAAA\n")
    expected = {"chr1": "098890dde069e9abad63f19a0d9e1f32"}
    calls = []

    def dictionary(command):
        output = Path(command[command.index("-o") + 1])
        output.write_text(f"@SQ\tSN:chr1\tLN:4\tM5:{expected['chr1']}\n")
        calls.append(output)
        return 1 if len(calls) == 1 else 0

    with shared_input_indexes(tmp_path):
        with pytest.raises(ValidationError, match="MD5"):
            verify_reference_md5(tmp_path / "one.bam", expected, reference, tmp_path, dictionary)
        assert not calls[0].exists()
        verify_reference_md5(tmp_path / "two.bam", expected, reference, tmp_path, dictionary)
        assert len(calls) == 2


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


@pytest.mark.parametrize("failure", ["cancel", "failed", "empty", "no-report", "version", "partial", "suffix",
                                     "result", "changed"])
def test_index_screen_and_index_must_commit_together(bam, monkeypatch, failure):
    from newpat_scientific import scratch

    monkeypatch.setattr(scratch, "_matching_tool", lambda _: scratch.file_identity(bam))
    stopped = False

    def interrupt(command):
        nonlocal stopped
        assert command[1:3] == ["index", "2"]
        Path(command[3]).write_bytes(b"" if failure == "empty" else b"incomplete")
        if failure != "no-report":
            report = {"version": b"checked-bai-v2 clear 4 5\n", "partial": b"checked-bai-v1 clear 4",
                      "suffix": b"checked-bai-v1 clear 4 5\njunk", "result": b"checked-bai-v1 unknown 4 5\n"}
            Path(command[4]).write_bytes(report.get(failure, b"checked-bai-v1 clear 4 5\n"))
        if failure == "changed":
            bam.write_bytes(b"changed")
        stopped = failure == "cancel"
        return int(failure == "failed")

    with shared_input_indexes(bam.parent):
        private = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
        with pytest.raises(KeyboardInterrupt if failure == "cancel" else ValidationError):
            prepare_alignment_index(bam, {"1": 10}, interrupt, cancelled=lambda: stopped,
                                    screen_pairs=True, extra_threads=2)
        assert all(item.suffix == ".lock" for item in private.iterdir())
        with existing_alignment_index(bam) as borrowed:
            assert borrowed is None


def test_reference_verification_is_fresh_per_experiment_and_shared_only_on_posix(tmp_path, monkeypatch):
    from newpat_scientific import reference_index, scratch

    monkeypatch.delenv("NEWPAT_SCRATCH_ROOT", raising=False)
    reference = tmp_path / "reference.fa"
    reference.write_bytes(b">chr1\nAAAA\n")
    fai = tmp_path / "reference.fa.fai"
    fai.write_bytes(b"chr1\t4\t6\t4\t5\n")
    for _ in range(2):
        with shared_input_indexes(tmp_path), patch.object(
            reference_index, "verify_layout", wraps=reference_index.verify_layout
        ) as verify:
            first = scratch.verify_reference_indexes(reference, fai)
            assert first["reused"] is False
            assert verify.call_count == 1
            second = scratch.verify_reference_indexes(reference, fai)
            assert second["reused"] is (os.name == "posix")
            assert verify.call_count == (1 if os.name == "posix" else 2)
            for result in (first, second):
                assert result["elapsed_seconds"] >= 0 and result["cpu_seconds"] >= 0


def test_fresh_experiment_builds_new_index_with_its_own_screen(bam, monkeypatch):
    from newpat_scientific import scratch

    monkeypatch.setattr(scratch, "_matching_tool", lambda _: scratch.file_identity(bam))
    calls = []

    def builder(command):
        calls.append(command[3])
        Path(command[3]).write_bytes(b"complete")
        Path(command[4]).write_bytes(b"checked-bai-v1 clear 400 850\n")
        return 0

    bindings = set()
    for _ in range(2):
        with shared_input_indexes(bam.parent):
            for expected in [False, True]:
                index = prepare_alignment_index(bam, {"chr1": 4}, builder, screen_pairs=True, extra_threads=3)
                assert (index["action"] == "reused") is expected
                if expected:
                    assert "pair_screen" not in index
                else:
                    bindings.add(index["pair_screen"]["binding"])
                    assert index["pair_screen"]["elapsed_seconds"] == .0004
                    assert index["pair_screen"]["cpu_seconds"] == .00085
        assert not Path(index["path"]).exists()
    assert len(calls) == len(bindings) == 2


def test_wrong_samtools_digest_uses_the_original_index_command(bam, monkeypatch):
    from newpat_scientific import scratch

    with shared_input_indexes(bam.parent):
        directory = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
        helper = directory / "checked-bai"
        helper.write_bytes(b"companion")
        monkeypatch.setattr(scratch, "_CHECKED_BAI", helper)
        monkeypatch.setattr(scratch.shutil, "which", lambda _: str(bam))
        helper.with_name("samtools.sha256").write_text("0" * 64)

        def regular(command):
            assert command[:6] == ["samtools", "index", "-b", "-@", "4", "-o"]
            return build_index(command)

        index = prepare_alignment_index(bam, {"1": 10}, regular, screen_pairs=True, extra_threads=4)
        assert "pair_screen" not in index


def test_optional_process_read_counters_are_atomic_and_strict(tmp_path):
    from newpat_scientific import scratch

    report = tmp_path / "report"
    first = b"checked-bai-v1 clear 400 850\n"
    report.write_bytes(first + b"read-counters-v1 34 30124000\nmain-cpu-v1 250\n")
    result = scratch._screen_report(report)
    assert result["read_calls"] == 34 and result["read_bytes"] == 30124000
    assert result["main_cpu_seconds"] == .00025 and result["worker_cpu_seconds"] == .0006
    report.write_bytes(first + b"main-cpu-v1 851\n")
    with pytest.raises(ValidationError):
        scratch._screen_report(report)
    for tail in (b"34", b"34 -2\n", b"34 12345", b"34 12345\nmore", b"3 " + b"1" * 140 + b"\n"):
        report.write_bytes(first + b"read-counters-v1 " + tail)
        with pytest.raises(ValidationError):
            scratch._screen_report(report)
