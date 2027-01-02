"""Private indexes belong to one experiment, even across repeated calls in one process."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import runpy
import sys
from unittest.mock import Mock, patch

import pytest

from newpat_scientific import dnp_pileup
from newpat_scientific.errors import ValidationError
from newpat_scientific.scratch import existing_alignment_index, prepare_alignment_index, shared_input_indexes


LENGTHS = {"chr1": 5000}
# One reference with empty bin and interval lists and an unmapped read count.
BAI = b"BAI\x01" + (1).to_bytes(4, "little") + bytes(16)


@pytest.fixture
def bam(tmp_path, monkeypatch):
    monkeypatch.delenv("NEWPAT_INPUT_INDEX_DIR", raising=False)
    monkeypatch.delenv("NEWPAT_SCRATCH_ROOT", raising=False)
    source = tmp_path / "sample with spaces.bam"
    source.write_bytes(b"sample")
    return source


def build(command):
    assert command[:2] == ["samtools", "index"]
    Path(command[command.index("-o") + 1]).write_bytes(BAI)
    return 0


@pytest.mark.parametrize("populated", [False, True])
def test_repeated_invocations_ignore_legacy_transfers_and_adjacent_indexes(bam, monkeypatch, capsys, populated):
    # A sparse 16 MiB file met the old size threshold. Its four identical blocks
    # let us supply valid legacy evidence without relying on the retired module.
    block = 4 * 1024**2
    with bam.open("wb") as stream:
        stream.truncate(4 * block)
    adjacent = Path(str(bam) + ".bai")
    adjacent.write_bytes(b"untrusted")
    transfer = bam.parent / "previous"
    transfer.mkdir()
    slot = transfer / (hashlib.sha256(str(bam).encode()).hexdigest() + ".npbai")
    ticket = ""
    if populated:
        tag = b"NewPat-BAM-v1\0" + block.to_bytes(8, "big")
        leaves = hashlib.sha256(bytes(block)).digest() * 4
        key = hashlib.sha256(tag + leaves + bam.stat().st_size.to_bytes(8, "big")).digest()
        body = b"NPBAI1\0" + key + BAI
        payload = body + hashlib.sha256(body).digest()
        slot.write_bytes(payload)
        ticket = hashlib.sha256(payload).hexdigest()
    monkeypatch.setenv("NEWPAT_EXPERIMENTAL_INDEX_REUSE", "1")
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_DIR", str(transfer))
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_SLOTS", slot.name)
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_NONCE", "a" * 32)
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_TICKETS", ticket)
    monkeypatch.setenv("NEWPAT_INPUT_INDEX_DIR", str(transfer))
    runner = Mock(wraps=build)
    paths = []
    for _ in range(2):
        with shared_input_indexes(bam.parent):
            with existing_alignment_index(bam) as before:
                assert before is None
            first = prepare_alignment_index(bam, LENGTHS, runner, extra_threads=2)
            assert first["action"] == "generated"
            assert "cache" not in first and "fingerprint" not in first
            path = Path(first["path"])
            paths.append(path)
            assert path.parent == Path(os.environ["NEWPAT_INPUT_INDEX_DIR"]) != transfer
            assert path.read_bytes() == BAI
            assert prepare_alignment_index(bam, LENGTHS, runner) == {**first, "action": "reused"}
        assert not path.parent.exists()
        assert os.environ["NEWPAT_INPUT_INDEX_DIR"] == str(transfer)
        assert capsys.readouterr() == ("", "")
    assert paths[0] != paths[1]
    assert runner.call_count == 2
    assert adjacent.read_bytes() == b"untrusted"
    if populated:
        assert slot.read_bytes() == payload
    assert list(transfer.iterdir()) == ([slot] if populated else [])


@pytest.mark.skipif(os.name != "posix", reason="The scientific runtime uses POSIX file locks")
def test_concurrent_callers_build_one_private_index_per_experiment(bam):
    runner = Mock(wraps=build)
    with shared_input_indexes(bam.parent), ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(prepare_alignment_index, bam, LENGTHS, runner) for _ in range(2)]
        records = [job.result() for job in jobs]
        assert sorted(item["action"] for item in records) == ["generated", "reused"]
        with existing_alignment_index(bam) as index:
            assert index.read_bytes() == BAI
            assert {item["path"] for item in records} == {str(index)}
    runner.assert_called_once()
    assert not index.exists()


@pytest.mark.parametrize("case", ["cancel-before", "cancel-after", "mutated", "failed", "empty"])
def test_aborted_indexing_never_publishes_partial_results(bam, case):
    def interrupted(command):
        assert case != "cancel-before"
        build(command)
        if case == "mutated":
            with bam.open("ab") as stream:
                stream.write(b"changed")
        if case == "empty":
            Path(command[-2]).write_bytes(b"")
        return 17 if case == "failed" else 0

    runner = Mock(side_effect=interrupted)

    def cancelled():
        return case == "cancel-before" or (case == "cancel-after" and runner.called)

    with shared_input_indexes(bam.parent):
        directory = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
        with pytest.raises(KeyboardInterrupt if case.startswith("cancel") else ValidationError):
            prepare_alignment_index(bam, LENGTHS, runner, cancelled=cancelled)
        assert runner.call_count == int(case != "cancel-before")
        with existing_alignment_index(bam) as index:
            assert index is None
        assert not list(directory.rglob("*.bai"))
        assert prepare_alignment_index(bam, LENGTHS, build)["action"] == "generated"
    assert not directory.exists()


@pytest.mark.parametrize("error", [KeyboardInterrupt, ValidationError])
def test_later_step_failure_cleans_up_the_private_index(bam, error):
    with pytest.raises(error), shared_input_indexes(bam.parent):
        path = Path(prepare_alignment_index(bam, LENGTHS, build)["path"])
        assert path.is_file()
        raise error("later step failed")
    assert not path.parent.exists()
    assert "NEWPAT_INPUT_INDEX_DIR" not in os.environ


def test_dnp_rejects_replaced_bam_between_private_build_and_selection(bam):
    with shared_input_indexes(bam.parent):
        index = prepare_alignment_index(bam, LENGTHS, build)
        replacement = bam.with_suffix(".replacement")
        replacement.write_bytes(b"second")
        stamp = bam.stat()
        os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        replacement.replace(bam)
        with patch.object(dnp_pileup, "_tracked_execute") as execute:
            with pytest.raises(ValidationError, match="indice privato"):
                dnp_pileup._stage_target_bam(
                    bam, bam.parent / "targets.bed", bam.parent / "target.bam",
                    "samtools", dnp_pileup.Cancellation(), {}, {}, reference=None, index=index)
            execute.assert_not_called()


def test_direct_read_rejects_replaced_bam_before_or_during_use(bam):
    with shared_input_indexes(bam.parent):
        index = prepare_alignment_index(bam, LENGTHS, build)
        with pytest.raises(ValidationError, match="file modificato"):
            with dnp_pileup.direct_alignment_indexes([bam], [index]) as paths:
                assert paths == [index["path"]]
                replacement = bam.with_suffix(".replacement")
                replacement.write_bytes(b"second")
                replacement.replace(bam)
        with pytest.raises(ValidationError, match="indice privato"):
            with dnp_pileup.direct_alignment_indexes([bam], [index]):
                pytest.fail("stale index admitted")


def test_standalone_preparation_cannot_read_the_previous_directory(tmp_path, monkeypatch):
    # FASTA validation runs before the standalone request has its own work directory.
    engine = runpy.run_path(str(Path(__file__).resolve().parents[1] / "engine/main.py"))
    request = tmp_path / "request.json"
    request.write_text(json.dumps({"workflow": "dnp-call", "work_dir": str(tmp_path)}), encoding="utf-8")
    monkeypatch.setenv("NEWPAT_INPUT_INDEX_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "path", sys.path.copy())

    def prepare(_request, *, cancelled):
        assert not cancelled()
        assert "NEWPAT_INPUT_INDEX_DIR" not in os.environ
        raise ValidationError("stop after verifying isolation")

    with patch("newpat_scientific.dnp.prepare_dnp", side_effect=prepare) as adapter:
        assert engine["main"](["execute", "dnp-call", "--request", str(request)]) == 2
        adapter.assert_called_once()
    assert os.environ["NEWPAT_INPUT_INDEX_DIR"] == str(tmp_path)
