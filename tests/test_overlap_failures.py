"""Exercise the actual overlap supervisor with controlled child processes."""

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys

import pytest

from newpat_scientific import dnp_pileup as pool
from newpat_scientific import snp
from newpat_scientific.overlap import OverlapCheck
from newpat_scientific.scratch import prepare_alignment_index, shared_input_indexes


@pytest.fixture
def managed(tmp_path, monkeypatch):
    bam = tmp_path / "input.bam"
    bam.write_bytes(b"input")
    bed = tmp_path / "targets.bed"
    bed.write_bytes(b"chr1\t1\t4\nchr2\t8\t11\n")
    monkeypatch.delenv("NEWPAT_SCRATCH_ROOT", raising=False)
    monkeypatch.setattr(pool, "_SCAN_MIN_BYTES", 0)

    def build(command):
        Path(command[command.index("-o") + 1]).write_bytes(b"private")

    with shared_input_indexes(tmp_path):
        index = prepare_alignment_index(bam, {"chr1": 100, "chr2": 100}, build)
        yield bam, bed, index
    assert not Path(index["path"]).parent.exists()


@pytest.mark.parametrize("stage", ["verify", "write"])
def test_cancellation_before_publishing_a_complete_zero_check(managed, monkeypatch, stage):
    bam, bed, index = managed
    private = Path(index["path"]).parent
    original = set(private.iterdir())
    stop = pool.Cancellation()
    document = {"processes": []}

    def zero(command, output, cancellation, doc, record):
        doc["processes"].append(record)
        output.write(b"0\n")

    monkeypatch.setattr(pool, "_tracked_execute", zero)
    if stage == "verify":
        verify = OverlapCheck.verify

        def interrupt_verification(check):
            verify(check)
            stop.receive(signal.SIGTERM, None)

        monkeypatch.setattr(OverlapCheck, "verify", interrupt_verification)
    else:
        write = Path.write_bytes

        def interrupt_write(path, data):
            size = write(path, data)
            if path.parent.parent == private:
                stop.receive(signal.SIGTERM, None)
            return size

        monkeypatch.setattr(Path, "write_bytes", interrupt_write)

    with pytest.raises(pool.Cancelled) as caught:
        pool.chromosome_overlap_reason(bam, [], sys.executable, stop, document, "sample",
                                       index=index["path"], bed=bed, scratch=bam.parent)
    assert caught.value.signum == signal.SIGTERM
    assert set(private.iterdir()) == original
    assert document["processes"][0]["potential_overlap_records"] == 0
    assert "overlap_proof" not in document["processes"][0]


@pytest.mark.parametrize(("limits", "parts"), [
    ({}, 4),
    ({"max_workers": 2}, 2),
    ({"cpu_limit": 3.8}, 3),
    ({"memory_worker_limit": 2}, 2),
])
def test_overlap_children_respect_the_grant_and_are_reaped(managed, monkeypatch, limits, parts):
    bam, bed, index = managed
    bed.write_bytes(b"".join(f"chr{i}\t1\t4\n".encode() for i in range(1, 9)))
    plan = pool._budget(dict(mode="auto", workers=8, **limits))
    doc = {"parallel": plan, "processes": []}
    children, shards = [], []
    spawn = subprocess.Popen

    def launch(command, **kwargs):
        assert command[-3:] == ["-X", str(bam), index["path"]]
        shards.append(Path(command[command.index("-L") + 1]))
        child = spawn([sys.executable, "-I", "-S", "-c", "print(0)"], **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", launch)
    assert pool.chromosome_overlap_reason(
        bam, [], sys.executable, pool.Cancellation(), doc, "sample",
        index=index["path"], bed=bed, scratch=bam.parent, metadata=bam.parent / "meta.json",
    ) is None
    assert len(children) == len(doc["processes"]) == parts
    assert plan["observed_max_processes"] <= parts
    assert all(p.returncode == 0 for p in children)
    assert all(p["overlap_parts"] == parts and p["outcome"] == "succeeded" for p in doc["processes"])
    assert all(not part.parent.exists() for part in shards)


@pytest.mark.parametrize(("event", "reason"), [
    ("spawn", "overlap-check-unavailable"),
    ("snapshot", "overlap-check-unavailable"),
    ("exit", "overlap-check-unavailable"),
    ("malformed", "overlap-check-unavailable"),
    ("positive", "paired-read-overlap"),
    ("rss", "memory-budget"),
    (signal.SIGINT, None),
    (signal.SIGTERM, None),
])
def test_snp_supervisor_stops_siblings_before_fallback_or_cancellation(
        managed, monkeypatch, event, reason):
    bam, bed, index = managed
    output = bam.parent / "result"
    metadata = bam.parent / "snp-acquisition.json"
    output.write_bytes(b"original")
    metadata.write_text(json.dumps({
        "strategy": "planning", "contigs": ["chr1", "chr2"], "largest_target_length": 100,
        "alignment_index": index, "processes": [],
        "parallel": {"budget": {"mode": "auto", "workers": 2, "memory_budget_mib": 2048}},
    }))
    command = ["-l", str(bed), "-o", str(output), str(bam)]
    spawn = subprocess.Popen
    children, scans, shards = [], [], []
    # Resolve the tool identity on hosts without samtools. Popen below replaces
    # only the executable and its arguments, keeping the supervisor's real I/O.
    which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name: sys.executable if name == "samtools" else which(name))

    def launch(argv, **kwargs):
        if argv[1] == "mpileup":
            assert argv == ["samtools", "mpileup", "-l", str(bed), str(bam)]
            assert all(p.returncode is not None for p in children)
            assert all(not p.parent.exists() for p in shards)
            assert output.read_bytes() == b"original"
            scans.append(argv)
            return spawn([sys.executable, "-I", "-S", "-c", "print('ordered')"], **kwargs)
        assert argv[:3] == ["samtools", "view", "-c"]
        assert argv[-3:] == ["-X", str(bam), index["path"]]
        shards.append(Path(argv[argv.index("-L") + 1]))
        # Keep a sibling alive until the supervisor terminates it. The timeout
        # bounds the test if that cleanup regresses, it never triggers the event.
        program = "import time; time.sleep(10)"
        if event in ("malformed", "positive"):
            program = "print(0)" if not children else ("print('?')" if event == "malformed" else "print(1)")
        elif children and event == "spawn":
            raise OSError("second child unavailable")
        elif children and event == "exit":
            program = "print(0); raise SystemExit(4)"
        child = spawn([sys.executable, "-I", "-S", "-c", program], **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", launch)
    if event == "snapshot":
        write = pool._write_json

        def fail_in_progress(path, doc):
            if len(doc["processes"]) == 2 and doc["processes"][-1]["outcome"] == "running":
                raise OSError("metadata write failure")
            write(path, doc)

        monkeypatch.setattr(pool, "_write_json", fail_in_progress)
    if event == "rss" or reason is None:
        def interrupt(live, limit):
            assert list(live) == children and len(children) == 2
            assert limit == 1024
            if event == "rss":
                raise snp._PoolMemoryLimit("injected pressure")
            handler = signal.getsignal(event)
            assert isinstance(handler.__self__, pool.Cancellation)
            if os.name == "posix":
                signal.raise_signal(event)
            else:
                handler(event, None)

        monkeypatch.setattr(snp, "_check_pool_rss", interrupt)

    if reason is None:
        prior = signal.getsignal(event)
        with pytest.raises(pool.Cancelled) as caught:
            snp._run_acquisition(metadata, command)
        assert caught.value.signum == event
        assert signal.getsignal(event) == prior
        assert not scans and output.read_bytes() == b"original"
    else:
        snp._run_acquisition(metadata, command)
        assert len(scans) == 1 and output.read_bytes().strip() == b"ordered"

    doc = json.loads(metadata.read_text())
    assert len(shards) == 2 and all(not p.parent.exists() for p in shards)
    assert not list(bam.parent.glob(".snp-acquisition-*"))
    assert all(p.returncode is not None for p in children)
    assert all(p["outcome"] != "running" for p in doc["processes"])
    assert "overlap_proof" not in doc and not Path(index["path"]).with_suffix(".overlap").exists()
    if event in ("spawn", "snapshot", "exit", "rss"):
        assert children[0].returncode != 0
    if reason is None:
        assert doc["status"] == "cancelled"
        assert all(p["outcome"] == "cancelled" for p in doc["processes"])
    else:
        assert doc["status"] == "completed" and doc["strategy"] == "sequential-scan"
        assert doc["parallel"]["workers"] == 1 and doc["parallel"]["reason"] == reason


def test_guarded_zero_with_memory_warning_falls_back_without_unlimited_retry(managed, monkeypatch):
    bam, bed, index = managed
    plan = pool._budget({"mode": "auto", "workers": 2})
    plan["worker_address_limit_bytes"] = 1024**3
    doc = {"parallel": plan, "processes": []}
    children = []
    spawn = subprocess.Popen

    def launch(argv, **kwargs):
        assert argv[:4] == ["prlimit", "--as=1073741824", "--core=0", "--"]
        child = spawn([sys.executable, "-I", "-S", "-c", "print(0)"], **kwargs)
        children.append(child)
        return child

    def warned(active, parallel):
        # The child can exit normally between a high VmPeak reading and the
        # supervisor's attempt to terminate it. A zero exit is insufficient.
        child, _, record = active[0]
        record["retry_reason"] = "near-address-space-limit"
        assert child.wait(timeout=10) == 0

    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setattr(pool, "_watch_guarded_pool", warned)
    why = pool.chromosome_overlap_reason(
        bam, [], sys.executable, pool.Cancellation(), doc, "sample",
        index=index["path"], bed=bed, scratch=bam.parent, metadata=bam.parent / "meta.json",
    )
    assert why == "overlap-check-unavailable" and "serial_retry" not in plan
    assert len(children) == 2 and all(p.returncode is not None for p in children)
    assert not Path(index["path"]).with_suffix(".overlap").exists()
