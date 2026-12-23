"""Verify private BAI transfers across distinct scientific invocations."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from newpat_scientific import index_reuse
from newpat_scientific.errors import ValidationError
from newpat_scientific.scratch import existing_alignment_index, prepare_alignment_index, shared_input_indexes


pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX scientific engine")
LARGE = 16 * 1024**2
LENGTHS = {"chr1": 5000}
# One reference with empty bin and interval lists and an unmapped read count.
BAI = b"BAI\x01" + (1).to_bytes(4, "little") + bytes(16)


@pytest.fixture
def transfer(tmp_path, monkeypatch):
    # Unit doubles for samtools must not pick up a host-installed companion.
    monkeypatch.setenv("PATH", str(tmp_path))
    source = tmp_path / "sample with spaces.bam"
    with source.open("wb") as stream:
        stream.truncate(LARGE + 123)
        for i in range(5):
            stream.seek(i * 4 * 1024**2)
            stream.write(bytes([i + 1]))
    directory = tmp_path / "transfer"
    directory.mkdir(mode=0o700)
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_DIR", str(directory))
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_TICKETS", "")
    monkeypatch.delenv("NEWPAT_INDEX_CACHE_NONCE", raising=False)
    monkeypatch.delenv("NEWPAT_INDEX_CACHE_SLOTS", raising=False)
    monkeypatch.setenv("NEWPAT_EXECUTION_MODE", "auto")
    monkeypatch.delenv("NEWPAT_PARALLEL_CHILD", raising=False)
    monkeypatch.delenv("NEWPAT_INPUT_INDEX_DIR", raising=False)
    monkeypatch.delenv("NEWPAT_SCRATCH_ROOT", raising=False)
    slot = directory / (hashlib.sha256(str(source).encode()).hexdigest() + ".npbai")
    assert slot.name == index_reuse.slot_name(source)
    return source, slot


def build(command):
    assert command[:2] == ["samtools", "index"]
    Path(command[command.index("-o") + 1]).write_bytes(BAI)
    return 0


def unexpected_build(command):
    pytest.fail(f"unexpected index command {command}")


def entry(source, index=BAI):
    # Independent reference for the ordered tree, including the final short block.
    block_size = 4 * 1024**2
    digest = hashlib.sha256(b"NewPat-BAM-v1\0" + block_size.to_bytes(8, "big"))
    with source.open("rb") as stream:
        while chunk := stream.read(block_size):
            digest.update(hashlib.sha256(chunk).digest())
    digest.update(source.stat().st_size.to_bytes(8, "big"))
    body = b"NPBAI1\0" + digest.digest() + index
    return body + hashlib.sha256(body).digest()


def test_transfer_restores_only_once_then_uses_the_ordinary_private_index(transfer, monkeypatch):
    source, slot = transfer
    adjacent = Path(str(source) + ".bai")
    adjacent.write_bytes(b"untrusted")
    with shared_input_indexes(source.parent):
        first = prepare_alignment_index(source, LENGTHS, build, extra_threads=2)
        assert (first["action"], first["cache"]) == ("generated", "miss")
        with patch.object(index_reuse, "fingerprint", side_effect=AssertionError("second BAM read")):
            local = prepare_alignment_index(source, LENGTHS, unexpected_build)
        assert (local["action"], local["path"]) == ("reused", first["path"])
    assert not Path(first["path"]).exists()
    data = slot.read_bytes()
    assert data == entry(source)
    assert index_reuse.valid_entry(data)
    ticket = hashlib.sha256(data).hexdigest()
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_TICKETS", "0" * 64 + "," + ticket)
    with shared_input_indexes(source.parent), ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(prepare_alignment_index, source, LENGTHS, unexpected_build) for _ in range(2)]
        records = {record["action"]: record for record in (job.result() for job in jobs)}
        assert set(records) == {"restored", "reused"}
        assert records["restored"]["cache"] == "hit"
        private = Path(records["restored"]["path"])
        assert private.parent == Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
        assert str(private) == records["reused"]["path"]
        slot.unlink()
        with existing_alignment_index(source) as published:
            assert published == private and published.read_bytes() == BAI
    assert not private.exists()
    assert adjacent.read_bytes() == b"untrusted"


def test_ticket_attests_the_original_bytes_even_if_the_transfer_is_replaced(transfer, monkeypatch, capsys):
    source, slot = transfer
    nonce = "0123456789abcdef" * 2
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_NONCE", nonce)
    with shared_input_indexes(source.parent):
        prepare_alignment_index(source, LENGTHS, build)
        original = slot.read_bytes()
        replacement = slot.with_suffix(".tmp")
        replacement.write_bytes(entry(source, BAI[:-1] + b"\x02"))
        replacement.replace(slot)
        assert slot.read_bytes() != original and index_reuse.valid_entry(slot.read_bytes())
        prepare_alignment_index(source, LENGTHS, unexpected_build)
        assert capsys.readouterr() == ("", "")
    expected = f"NewPat index ticket {nonce} {slot.name} {hashlib.sha256(original).hexdigest()}\n"
    assert capsys.readouterr() == ("", expected)


@pytest.mark.parametrize("nonce", ["", "a" * 31, "a" * 33, "g" * 32, "a" * 31 + "!", "é" * 32])
def test_invalid_nonce_never_emits_an_index_ticket(transfer, monkeypatch, capsys, nonce):
    source, _ = transfer
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_NONCE", nonce)
    with shared_input_indexes(source.parent):
        assert prepare_alignment_index(source, LENGTHS, build)["cache"] == "miss"
    assert capsys.readouterr() == ("", "")


def test_failed_invocation_discards_tickets_even_after_a_successful_build(transfer, monkeypatch, capsys):
    source, _ = transfer
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_NONCE", "a" * 32)
    with pytest.raises(ValidationError, match="later step failed"), shared_input_indexes(source.parent):
        assert prepare_alignment_index(source, LENGTHS, build)["cache"] == "miss"
        raise ValidationError("later step failed")
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("env", [{"NEWPAT_EXECUTION_MODE": "serial"},
                                 {"NEWPAT_PARALLEL_CHILD": "1", "NEWPAT_MAX_WORKERS": "1"}])
def test_single_worker_can_restore_without_spawning_samtools(transfer, monkeypatch, env):
    source, slot = transfer
    data = entry(source)
    slot.write_bytes(data)
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_TICKETS", hashlib.sha256(data).hexdigest())
    with patch.dict(os.environ, env), shared_input_indexes(source.parent), \
            patch.object(index_reuse, "ThreadPoolExecutor", side_effect=AssertionError("nested pool")):
        result = prepare_alignment_index(source, LENGTHS, unexpected_build, extra_threads=4)
        assert (result["action"], result["cache"]) == ("restored", "hit")
        assert Path(result["path"]).read_bytes() == BAI
        assert "extra_threads" not in result


@pytest.mark.parametrize("extra", [2, 4])
def test_parallel_hash_respects_the_index_slot_limit_and_preserves_block_order(transfer, extra):
    source, _ = transfer
    expected = entry(source)[7:39]
    with patch.object(index_reuse, "ThreadPoolExecutor", wraps=ThreadPoolExecutor) as pool:
        assert index_reuse.fingerprint(source, extra, None) == expected
    pool.assert_called_once()
    # HTSlib's decoder grant also includes main and I/O slots. Reserve one for reading.
    assert 1 <= pool.call_args.kwargs["max_workers"] <= extra + 1


@pytest.mark.parametrize("change", ["bam", "corrupt", "forged", "truncated", "no-ticket"])
def test_rebuilds_when_source_ticket_or_index_disagrees(transfer, monkeypatch, change):
    source, slot = transfer
    old_index = BAI[:-1] + b"\x01"
    data = entry(source, old_index)
    ticket = hashlib.sha256(data).hexdigest()
    if change == "bam":
        before = source.stat()
        with source.open("r+b") as stream:
            stream.seek(before.st_size // 2)
            stream.write(b"\xff")
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert source.stat().st_size == before.st_size
        assert source.stat().st_mtime_ns == before.st_mtime_ns
    elif change == "forged":
        # A self-consistent replacement cannot authorize itself.
        data = entry(source, BAI[:-1] + b"\x02")
        assert index_reuse.valid_entry(data)
    elif change == "no-ticket":
        ticket = ""
    else:
        data = data[:-1] if change == "truncated" else data[:-1] + bytes([data[-1] ^ 1])
        assert not index_reuse.valid_entry(data)
        ticket = hashlib.sha256(data).hexdigest()
    slot.write_bytes(data)
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_TICKETS", ticket)
    with shared_input_indexes(source.parent):
        result = prepare_alignment_index(source, LENGTHS, build)
        assert (result["action"], result["cache"]) == ("generated", "miss")
        assert Path(result["path"]).read_bytes() == BAI


@pytest.mark.parametrize("case", ["disabled", "not-requested", "no-tickets", "small", "csi", "cram"])
def test_ineligible_indexes_never_hash_the_source(transfer, monkeypatch, case):
    source, slot = transfer
    lengths = LENGTHS
    if case == "disabled":
        monkeypatch.delenv("NEWPAT_INDEX_CACHE_DIR")
    elif case == "not-requested":
        monkeypatch.setenv("NEWPAT_INDEX_CACHE_SLOTS", "another.npbai")
    elif case == "no-tickets":
        monkeypatch.delenv("NEWPAT_INDEX_CACHE_TICKETS")
    elif case == "small":
        source.write_bytes(b"tiny")
    elif case == "csi":
        lengths = {**LENGTHS, "long": 2**29 + 1}
    else:
        source = source.rename(source.with_suffix(".cram"))
    with patch.object(index_reuse, "fingerprint", side_effect=AssertionError("unexpected BAM read")):
        assert prepare_alignment_index(source, lengths, unexpected_build) is None
        with shared_input_indexes(source.parent):
            result = prepare_alignment_index(source, lengths, build)
            assert result["action"] == "generated"
    assert not list(slot.parent.iterdir())


@pytest.mark.parametrize("case", ["cancel", "mutated", "failed"])
def test_aborted_indexing_cannot_publish_local_or_transfer_files(transfer, case):
    source, slot = transfer
    polls = 0

    def cancelled():
        nonlocal polls
        polls += 1
        return case == "cancel" and polls >= 2

    def interrupted(command):
        assert case != "cancel"
        build(command)
        if case == "mutated":
            with source.open("ab") as stream:
                stream.write(b"changed")
            return 0
        return 17

    with shared_input_indexes(source.parent):
        with pytest.raises(KeyboardInterrupt if case == "cancel" else ValidationError):
            prepare_alignment_index(source, LENGTHS, interrupted, cancelled=cancelled)
        assert not list(Path(os.environ["NEWPAT_INPUT_INDEX_DIR"]).glob("*.bai"))
    assert not list(slot.parent.iterdir())


def test_source_changed_after_hashing_cannot_use_an_authenticated_entry(transfer, monkeypatch):
    source, slot = transfer
    data = entry(source)
    slot.write_bytes(data)
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_TICKETS", hashlib.sha256(data).hexdigest())
    fingerprint = index_reuse.fingerprint

    def replace_after_hash(*args):
        digest = fingerprint(*args)
        with source.open("ab") as stream:
            stream.write(b"changed")
        return digest

    with shared_input_indexes(source.parent), patch.object(index_reuse, "fingerprint", replace_after_hash):
        with pytest.raises(ValidationError):
            prepare_alignment_index(source, LENGTHS, unexpected_build)
        assert not list(Path(os.environ["NEWPAT_INPUT_INDEX_DIR"]).glob("*.bai"))
    assert slot.read_bytes() == data


@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_linked_slot_cannot_supply_or_overwrite_an_external_index(transfer, monkeypatch, link):
    source, slot = transfer
    external = source.with_suffix(".npbai")
    data = entry(source, BAI[:-1] + b"\x03")
    external.write_bytes(data)
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_TICKETS", hashlib.sha256(data).hexdigest())
    if link == "symlink":
        slot.symlink_to(external)
    else:
        slot.hardlink_to(external)
    with shared_input_indexes(source.parent):
        result = prepare_alignment_index(source, LENGTHS, build)
        assert result["action"] == "generated"
        assert Path(result["path"]).read_bytes() == BAI
    assert external.read_bytes() == data


def test_unwritable_cache_slot_does_not_prevent_a_private_build(transfer):
    source, slot = transfer
    slot.mkdir()
    with shared_input_indexes(source.parent):
        result = prepare_alignment_index(source, LENGTHS, build)
        assert result["action"] == "generated"
        assert Path(result["path"]).read_bytes() == BAI
    assert slot.is_dir()


def test_oversized_entry_is_rejected_even_with_a_valid_checksum(transfer):
    source, _ = transfer
    oversized = entry(source, BAI + bytes(index_reuse.MAX_ENTRY_BYTES))
    assert not index_reuse.valid_entry(oversized)


def test_dnp_rejects_replaced_bam_between_restore_and_selection(transfer, monkeypatch):
    from newpat_scientific import dnp_pileup

    source, slot = transfer
    slot.write_bytes(entry(source))
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_TICKETS", hashlib.sha256(slot.read_bytes()).hexdigest())
    with shared_input_indexes(source.parent):
        index = prepare_alignment_index(source, LENGTHS, unexpected_build)
        assert index["action"] == "restored"
        with source.open("ab") as stream:
            stream.write(b"different")
        with patch.object(dnp_pileup, "_tracked_execute") as execute:
            with pytest.raises(ValidationError, match="indice privato"):
                dnp_pileup._stage_target_bam(
                    source, source.parent / "targets.bed", source.parent / "target.bam",
                    "samtools", dnp_pileup.Cancellation(), {}, {}, reference=None, index=index)
            execute.assert_not_called()


@pytest.fixture
def companion(transfer, monkeypatch):
    source, slot = transfer
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_NONCE", "d" * 32)
    tool = source.parent / "samtools"
    helper = source.parent / "newpat-index-fingerprint"
    for executable in (tool, helper):
        executable.touch(mode=0o700)
    assert index_reuse.cold_builder(slot, "samtools") == str(helper)
    return source, slot, helper


@pytest.mark.parametrize("threads", [0, 2, 4])
def test_first_build_hashes_in_the_reader_and_restores_with_full_verification(companion, monkeypatch, threads):
    source, slot, helper = companion
    expected = entry(source)
    key = index_reuse.fingerprint(source, 0, None)
    commands = []

    def native(command):
        commands.append(command)
        flags = ["-@", str(threads)] if threads else []
        assert command[:-2] == [str(helper), "index", "-b", *flags, "-o"]
        assert command[-1] == str(source)
        Path(command[-2]).write_bytes(BAI)
        Path(command[-2] + ".sha256").write_bytes(key)
        return 0

    with shared_input_indexes(source.parent), patch.object(
            index_reuse, "fingerprint", side_effect=AssertionError("redundant input scan")):
        result = prepare_alignment_index(source, LENGTHS, native, extra_threads=threads)
        assert result["fingerprint"] == "during-index" and result["cache"] == "miss"
        assert not list(Path(os.environ["NEWPAT_INPUT_INDEX_DIR"]).rglob("*.sha256"))
        assert prepare_alignment_index(source, LENGTHS, native)["action"] == "reused"
    assert len(commands) == 1 and slot.read_bytes() == expected
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_TICKETS", hashlib.sha256(expected).hexdigest())
    with shared_input_indexes(source.parent), patch.object(
            index_reuse, "fingerprint", wraps=index_reuse.fingerprint) as verify:
        result = prepare_alignment_index(source, LENGTHS, unexpected_build, extra_threads=threads)
        assert result["action"] == "restored" and result["cache"] == "hit"
        verify.assert_called_once_with(source, threads, None)
    with source.open("ab") as stream:
        stream.write(b"changed")
    with shared_input_indexes(source.parent):
        result = prepare_alignment_index(source, LENGTHS, build)
        assert result["action"] == "generated" and result["cache"] == "miss"
        assert slot.read_bytes() == entry(source)


@pytest.mark.parametrize("failure", ["missing", "short", "extra", "symlink", "hardlink"])
def test_failed_digest_keeps_private_index_without_handoff(companion, failure, capsys):
    source, slot, _ = companion

    def incomplete(command):
        path = Path(command[-2])
        path.write_bytes(BAI)
        key = Path(str(path) + ".sha256")
        if failure in ("symlink", "hardlink"):
            other = source.parent / "other"
            other.write_bytes(b"x" * 32)
            if failure == "symlink":
                key.symlink_to(other)
            else:
                os.link(other, key)
        elif failure != "missing":
            key.write_bytes(b"x" * (31 if failure == "short" else 33))
        return 0

    with shared_input_indexes(source.parent):
        result = prepare_alignment_index(source, LENGTHS, incomplete)
        assert result["cache"] == "not-stored" and result["fingerprint"] == "unavailable"
        assert Path(result["path"]).read_bytes() == BAI
    assert not slot.exists() and capsys.readouterr() == ("", "")


@pytest.mark.parametrize("failure", ["cancel", "failed", "changed"])
def test_native_failure_never_admits_an_entry(companion, failure):
    source, slot, _ = companion
    ran = False

    def incomplete(command):
        nonlocal ran
        ran = True
        Path(command[-2]).write_bytes(BAI)
        Path(command[-2] + ".sha256").write_bytes(b"x" * 32)
        if failure == "changed":
            with source.open("ab") as stream:
                stream.write(b"x")
        return int(failure == "failed")

    with shared_input_indexes(source.parent):
        with pytest.raises(KeyboardInterrupt if failure == "cancel" else ValidationError):
            prepare_alignment_index(source, LENGTHS, incomplete, cancelled=lambda: ran and failure == "cancel")
        assert ran and not slot.exists()
        assert not list(Path(os.environ["NEWPAT_INPUT_INDEX_DIR"]).glob("*.ticket"))


def test_companion_must_be_executable_next_to_selected_samtools(companion, monkeypatch):
    source, slot, helper = companion
    helper.chmod(0o600)
    assert index_reuse.cold_builder(slot, "samtools") is None
    with shared_input_indexes(source.parent):
        assert prepare_alignment_index(source, LENGTHS, build)["cache"] == "miss"
        assert slot.read_bytes() == entry(source)
    helper.chmod(0o700)
    assert index_reuse.cold_builder(slot, "different-tool") is None
    monkeypatch.delenv("NEWPAT_INDEX_CACHE_NONCE")
    assert index_reuse.cold_builder(slot, "samtools") is None
