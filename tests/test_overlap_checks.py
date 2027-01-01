"""One private experiment may share only a complete, matching negative scan."""

from collections import Counter
from itertools import combinations, product
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

from newpat_scientific import dnp_pileup as pool, overlap
from newpat_scientific.errors import ValidationError
from newpat_scientific.overlap import OverlapCheck, _covers, _regions
from newpat_scientific.scratch import shared_input_indexes


REGIONS = b"chr2\t19\t23\nchr1\t100\t104\nchr2\t9\t13\n"
SUBSET = b"chr2\t9\t12\nchr1\t100\t103\n"


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    monkeypatch.delenv("NEWPAT_SCRATCH_ROOT", raising=False)
    bam = tmp_path / "input.bam"
    bam.write_bytes(b"bam")
    bed = tmp_path / "targets.bed"
    bed.write_bytes(REGIONS)
    with shared_input_indexes(tmp_path):
        index = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"]) / "private.bai"
        index.write_bytes(b"index")
        yield bam, index, bed
    assert not index.parent.exists()


def prepare(inputs):
    return OverlapCheck.prepare(*inputs, [sys.executable, "view", "-c", "-f", "3"])


@pytest.mark.parametrize("data", [
    b"", b"chr1\t2\t2\n", b"chr1\t11\t2\n", b"chr1\t1_2\t33\n", b"chr1\t1\t3\textra\n",
    b"chr1\t1\t3\r\n", b"chr1\t2\t2147483648\n", b".\t1\t3\n", b"*\t1\t4\n", b"#\t1\t3\n",
    b"chr1\t1\t3\n\nchr1\t5\t8\n", b"chr1\t1\t3\x00\n",
])
def test_ambiguous_intervals_disable_optimization(data):
    assert _regions(data) is None


def test_exact_contig_coordinates_and_boundaries():
    checked = _regions(REGIONS + b"chr1\t80\t130\nchr1\t80\t90\n")
    assert _covers(checked, _regions(SUBSET))
    assert _covers(checked, _regions(b"chr1\t80\t130\nchr1\t120\t127\n"))
    for data in (b"1\t100\t103", b"chr2\t8\t12", b"chr2\t10\t14", b"chr2\t10\t22"):
        assert not _covers(checked, _regions(data))


def test_every_pair_of_windows_against_independent_containment_oracle():
    # Include both coordinate limits. Orders, duplicates, gaps, touching and
    # overlapping windows all occur in this small exhaustive domain.
    windows = list(combinations((0, 1, 2, 2**31 - 2, 2**31 - 1), 2))
    pairs = list(product(windows, repeat=2))
    for checked, requested in product(pairs, repeat=2):
        expected = all(any(a <= left and right <= b for a, b in checked)
                       for left, right in requested)
        # A full match on another contig must never rescue an uncovered interval.
        actual = _covers({b"1": checked, b"chr1": [(0, 2**31 - 1)]}, {b"1": requested})
        assert actual == expected, (checked, requested)


def test_bed_limit_is_inclusive_and_never_treats_a_prefix_as_complete(inputs, monkeypatch):
    _, index, bed = inputs
    monkeypatch.setattr(overlap, "_MAX_BED", len(REGIONS))
    proof = prepare(inputs).publish_zero(pool.Cancellation())
    assert proof
    assert prepare(inputs).covered_by_dnp() == proof
    bed.write_bytes(REGIONS + b"chr3\t0\t1\n")
    assert prepare(inputs) is None
    bed.write_bytes(SUBSET)
    with index.with_suffix(".overlap").open("ab") as stream:
        stream.write(b"x")
    assert prepare(inputs).covered_by_dnp() is None


@pytest.mark.parametrize("change", ["removed", "grew", "truncated"])
def test_bed_change_between_stat_and_read_disables_sharing(inputs, monkeypatch, change):
    bed = inputs[2]
    original = overlap.file_identity

    def replace_after_stat(path):
        stamp = original(path)
        if path == bed:
            if change == "removed":
                bed.unlink()
            else:
                bed.write_bytes(REGIONS + SUBSET if change == "grew" else SUBSET)
        return stamp

    monkeypatch.setattr(overlap, "file_identity", replace_after_stat)
    assert prepare(inputs) is None


@pytest.mark.parametrize("change", ["tool", "tool-missing", "predicate", "contig", "gap"])
def test_matching_paths_alone_cannot_authorize_snp(inputs, monkeypatch, change):
    bam, index, bed = inputs
    tool = bam.parent / "samtools"
    tool.write_bytes(b"first")
    monkeypatch.setattr(overlap.shutil, "which", lambda _: str(tool))
    command = ["samtools", "view", "-c", "-f", "3"]
    proof = OverlapCheck.prepare(bam, index, bed, command).publish_zero(pool.Cancellation())
    assert proof
    bed.write_bytes(SUBSET)
    if change == "tool":
        replacement = tool.with_suffix(".next")
        replacement.write_bytes(b"other")
        stamp = tool.stat()
        os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        replacement.replace(tool)
    elif change == "tool-missing":
        monkeypatch.setattr(overlap.shutil, "which", lambda _: None)
    elif change == "predicate":
        command[-1] = "1"
    elif change == "contig":
        bed.write_bytes(SUBSET.replace(b"chr2", b"2"))
    else:
        bed.write_bytes(b"chr2\t10\t20\n")
    current = OverlapCheck.prepare(bam, index, bed, command)
    assert current is None or current.covered_by_dnp() is None


def test_failed_publication_leaves_no_evidence_and_snp_does_its_own_check(inputs, monkeypatch):
    bam, index, bed = inputs
    scans = []

    def scan(command, handle, cancellation, document, record):
        scans.append(bed.read_bytes())
        document["processes"].append(record)
        handle.write(b"0\n" if len(scans) == 1 else b"1\n")

    def check(snp):
        document = {"processes": []}
        reason = pool.chromosome_overlap_reason(
            bam, [], sys.executable, pool.Cancellation(), document, "sample",
            index=index, bed=bed, scratch=bam.parent, snp=snp)
        assert "overlap_proof" not in document
        assert all("overlap_proof" not in record for record in document["processes"])
        return reason

    monkeypatch.setattr(pool, "_tracked_execute", scan)
    with patch.object(Path, "replace", side_effect=OSError("cannot publish")) as replace:
        assert check(False) is None
        replace.assert_called_once()
    assert list(index.parent.iterdir()) == [index]
    bed.write_bytes(SUBSET)
    assert check(True) == "paired-read-overlap"
    assert scans == [REGIONS, SUBSET]


def test_disjoint_partition_preserves_every_window(inputs):
    rows = [f"ctg{i}\t{j}\t{j+3}\n".encode() for i in range(22) for j in range(i+1)]
    inputs[2].write_bytes(b"".join(rows))
    check = prepare(inputs)
    for n in (1, 2, 4):
        groups = check.partitions(n)
        assert len(groups) == n
        assert Counter(line for group in groups for line in bytes(group).splitlines(keepends=True)) == Counter(rows)
        assert sum(len(_regions(bytes(group))) for group in groups) == 22


@pytest.mark.parametrize("case", ["changed-bam", "changed-index", "broken", "missing", "foreign", "different-run"])
def test_derivation_requires_the_same_private_files(inputs, case):
    bam, index, bed = inputs
    check = prepare(inputs)
    digest = check.publish_zero(pool.Cancellation())
    assert digest
    bed.write_bytes(SUBSET)
    assert prepare(inputs).covered_by_dnp() == digest
    proof = index.with_suffix(".overlap")
    if case == "different-run":
        with shared_input_indexes(bam.parent):
            other = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"]) / index.name
            other.write_bytes(index.read_bytes())
            assert prepare(inputs) is None
            other.with_suffix(".overlap").write_bytes(proof.read_bytes())
            assert prepare((bam, other, bed)).covered_by_dnp() is None
        return
    if case == "foreign":
        sibling = index.with_name("second.bai")
        sibling.write_bytes(index.read_bytes())
        sibling.with_suffix(".overlap").write_bytes(proof.read_bytes())
        assert prepare((bam, sibling, bed)).covered_by_dnp() is None
        return
    if case == "broken":
        proof.write_bytes(proof.read_bytes()[:-2])
    elif case == "missing":
        proof.unlink()
    else:
        source = bam if case == "changed-bam" else index
        current = prepare(inputs)
        source.write_bytes(b"replacement")
        with pytest.raises(ValidationError):
            current.verify()
    assert prepare(inputs).covered_by_dnp() is None


@pytest.mark.parametrize("case", ["missing", "malformed", "positive", "error", "cancelled", "changed"])
def test_incomplete_positive_or_cancelled_batch_cannot_certify_any_snp(inputs, case):
    bam, index, bed = inputs
    plan = pool._budget({"mode": "auto", "workers": 8, "max_workers": 2})
    doc = {"parallel": plan, "processes": []}
    cancel = pool.Cancellation()

    def run(tasks, cancellation, document, metadata, *, monitor, retry_limited):
        assert not retry_limited
        assert len(tasks) == 2
        for n, (command, output, details) in enumerate(tasks):
            assert command[-3:] == ["-X", str(bam), str(index)]
            document["processes"].append({**details, "task_index": n+1})
            if n == 1 and case == "error":
                raise pool.PileupError("injected failure")
            if n == 1 and case == "cancelled":
                cancel.receive(15, None)
            if n == 1 and case == "changed":
                bed.write_bytes(SUBSET)
            if n != 1 or case != "missing":
                output.write_bytes({"positive": b"1\n", "malformed": b"0\n?"}.get(case, b"0\n") if n else b"0\n")

    def check():
        return pool.chromosome_overlap_reason(bam, [], sys.executable, cancel, doc, "sample", index=index,
                                             bed=bed, scratch=bam.parent, metadata=bam.parent / "meta")

    with patch.object(pool, "_SCAN_MIN_BYTES", 0), patch.object(pool, "_run_pileup_tasks", run):
        if case in ("cancelled", "changed"):
            with pytest.raises(pool.Cancelled if case == "cancelled" else ValidationError):
                check()
        else:
            assert check() == ("paired-read-overlap" if case == "positive" else "overlap-check-unavailable")
    assert not index.with_suffix(".overlap").exists()
    assert not any("overlap_proof" in p for p in doc["processes"])


def test_guarded_check_failure_does_not_retry_without_memory_limit(inputs, monkeypatch):
    bam, index, bed = inputs
    plan = pool._budget({"mode": "auto", "workers": 2})
    plan["worker_address_limit_bytes"] = 1024**3
    doc = {"parallel": plan, "processes": []}
    monkeypatch.setattr(pool, "_SCAN_MIN_BYTES", 0)
    # First task fails under the guard. Both must be reaped, with no second
    # invocation of the failed command and no clearance for the next caller.
    with patch.object(pool.subprocess, "Popen") as start, patch.object(pool, "_tracked_execute") as retry:
        start.return_value.poll.return_value = 1
        start.return_value.pid = 333
        why = pool.chromosome_overlap_reason(bam, [], sys.executable, pool.Cancellation(), doc, "sample",
                                            index=index, bed=bed, scratch=bam.parent, metadata=bam.parent / "meta")
        assert why == "overlap-check-unavailable"
        assert start.call_count == 2
        retry.assert_not_called()
        assert "serial_retry" not in plan
        assert not index.with_suffix(".overlap").exists()


def integrated(inputs):
    check = prepare(inputs)
    return dict(action="generated", format="BAI", path=str(inputs[1]),
                pair_screen=dict(result="clear", binding=overlap.screen_identity(inputs[1], check.stamps[:3])))


@pytest.mark.parametrize("change", ["bam", "index", "tool", "action", "path", "proof", "result", "type",
                                     "mapq", "orphans", "excluded"])
def test_changed_identity_or_policy_forces_exact_panel_check(inputs, monkeypatch, change):
    bam, index, bed = inputs
    alignment = integrated(inputs)
    options = []
    if change == "bam":
        bam.write_bytes(b"new bam")
    elif change == "index":
        index.write_bytes(b"new index")
    elif change == "tool":
        monkeypatch.setattr(overlap.shutil, "which", lambda _: str(bed))
    elif change == "action":
        alignment["action"] = "reused"
    elif change == "path":
        alignment["path"] = str(index.parent / "other.bai")
    elif change == "proof":
        alignment["pair_screen"].pop("binding")
    elif change == "result":
        alignment["pair_screen"]["result"] = "review"
    elif change == "type":
        alignment["format"] = "CSI"
    else:
        options = {"mapq": ["-q", "2"], "orphans": ["-A"], "excluded": ["--ff", "0x604"]}[change]
    doc = {"processes": []}

    def scan(command, handle, cancellation, document, record):
        assert command[1:3] == ["view", "-c"]
        document["processes"].append(record)
        handle.write(b"1\n")

    monkeypatch.setattr(pool, "_tracked_execute", scan)
    reason = pool.chromosome_overlap_reason(bam, options, sys.executable, pool.Cancellation(), doc, "sample",
                                            index=index, bed=bed, scratch=bam.parent, alignment=alignment)
    assert reason == "paired-read-overlap" and "overlap_checked_at_index" not in doc
    assert len(doc["processes"]) == 1 and not index.with_suffix(".overlap").exists()


def test_index_screen_publishes_only_scoped_panel_evidence_to_the_next_caller(inputs, monkeypatch):
    bam, index, bed = inputs
    alignment = integrated(inputs)
    evidence = {"processes": []}
    assert pool.chromosome_overlap_reason(bam, [], sys.executable, pool.Cancellation(), evidence, "sample",
                                          index=index, bed=bed, alignment=alignment) is None
    assert evidence == {"processes": [], "overlap_checked_at_index": True}
    for target, covered in ((SUBSET, True), (b"chr2\t8\t12\n", False)):
        bed.write_bytes(target)
        second = {"processes": []}

        def scan(command, handle, cancellation, document, record):
            document["processes"].append(record)
            handle.write(b"0\n")

        monkeypatch.setattr(pool, "_tracked_execute", scan)
        assert pool.chromosome_overlap_reason(bam, [], sys.executable, pool.Cancellation(), second, "sample",
                                              index=index, bed=bed, snp=True, scratch=bam.parent,
                                              alignment=dict(alignment, action="reused")) is None
        assert (second.get("overlap_proof") == alignment["panel_proof"]) is covered
        assert len(second["processes"]) == int(not covered)
        assert "overlap_checked_at_index" not in second
