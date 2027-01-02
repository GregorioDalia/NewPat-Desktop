"""Private Linux qualification of the scan, including late failures and cleanup."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import psutil
import pytest

import probe
from compare import coverage, evidence
from fixture import fixture
from probe import acquire, CALLERS


HERE = Path(__file__).resolve().parent


@pytest.fixture(scope="module")
def tools():
    if not os.getenv("PERF25_TOOLS"):
        pytest.skip("requires the private Linux probe")
    return Path(os.environ["PERF25_TOOLS"]).resolve() / "plain"


@pytest.fixture(scope="module")
def template(tmp_path_factory, tools):
    root = tmp_path_factory.mktemp("perf25") / "source"
    fixture(root, padding=0)
    # Reverse the panel order and use distinct contigs in the two callers.
    for name, first, second in (("dnp", 64, 0), ("snp", 33, 2)):
        path = root / f"{name}.tsv"
        lines = path.read_bytes().splitlines(keepends=True)
        path.write_bytes(b"".join(lines[:int(name == "snp")] + [lines[first], lines[second]]))
    return root


@pytest.fixture
def root(tmp_path, template):
    return shutil.copytree(template, tmp_path / "input")


def test_read_intervals(tmp_path):
    (tmp_path / "one.reads").write_text("6 10\n0 4\n1 2\n")
    with pytest.raises(ValueError, match="missing"):
        coverage(tmp_path, 10)
    (tmp_path / "two.reads").write_text("2 7\n0 4\n")
    assert coverage(tmp_path, 10) == dict(calls=5, source_bytes=18, unique_bytes=10, reread_bytes=8)
    (tmp_path / "bad.reads").write_text("1 11\n")
    with pytest.raises(ValueError, match="Invalid"):
        coverage(tmp_path, 10)


def test_same_index_and_order_in_single_and_combined_runs(tmp_path, tools, root):
    bam = root / "sample_0001.bam"
    sidecar = bam.with_suffix(".bam.bai")
    sidecar.write_bytes(b"unused")
    oracle = tmp_path / "oracle"
    acquire(root, tools, CALLERS["both"], "oracle", oracle)
    for name in CALLERS:
        selected = evidence(oracle, name)
        for mode in ("ordinary", "fused"):
            result = tmp_path / f"{name}-{mode}"
            acquire(root, tools, CALLERS[name], mode, result)
            assert evidence(result, name) == selected
    assert sidecar.read_bytes() == b"unused"
    assert "overlap_proof" not in json.loads((tmp_path / "both-ordinary/snp.json").read_text())
    result = tmp_path / "both-fused"
    rows = subprocess.check_output([tools / "samtools", "view", "-X", bam, result / "private.bai",
                                    "chrTiming04:4088-4096", "*"])
    assert [r.split(b"\t")[0] for r in rows.splitlines()] == [b"last", b"unplaced"]
    for caller, count in (("dnp", 8), ("snp", 6)):
        rows = (result / f"{caller}.pileup").read_text().splitlines()
        positions = [(r.split("\t")[0], int(r.split("\t")[1])) for r in rows]
        assert len(rows) == count
        assert positions == sorted(positions)


def test_ordinary_uses_dnp_proof_only_for_covered_snp_windows(tmp_path, tools, root):
    (root / "snp.tsv").write_text("pos\tref\talt\nchrTiming03:64\tT\tA\nchrTiming01:64\tT\tA\n")
    result = tmp_path / "result"
    acquire(root, tools, CALLERS["both"], "ordinary", result)
    stats = json.loads((result / "snp.json").read_text())
    assert stats["alignment_index"]["action"] == "reused"
    assert stats["overlap_proof"]
    assert not any(p["stage"] == "overlap-check" for p in stats["processes"])


def replace_records(tools, root, *records):
    bam = root / "sample_0001.bam"
    header = subprocess.check_output([tools / "samtools", "view", "--no-PG", "-H", bam])
    subprocess.run([tools / "samtools", "view", "-b", "--no-PG", "-o", bam, "-"],
                   input=header + b"".join(records), check=True)


def test_empty_bam(tmp_path, tools, root):
    replace_records(tools, root)
    for mode in ("oracle", "fused"):
        acquire(root, tools, CALLERS["both"], mode, tmp_path / mode)
    assert evidence(tmp_path / "oracle", "both") == evidence(tmp_path / "fused", "both")
    for caller in CALLERS["both"]:
        assert (tmp_path / "fused" / f"{caller}.pileup").stat().st_size == 0


def test_filtered_reads_are_still_indexed(tmp_path, tools, root):
    # All records overlap the DNP panel but none may enter its pileup.
    records = [f"flag{flag}\t{flag}\tchrTiming01\t63\t60\t4M\t*\t0\t0\tGTAC\tIIII\n".encode()
               for flag in (256, 512, 1024, 2048)]
    replace_records(tools, root, *records)
    for mode in ("oracle", "fused"):
        acquire(root, tools, CALLERS["both"], mode, tmp_path / mode)
    assert evidence(tmp_path / "oracle", "both") == evidence(tmp_path / "fused", "both")
    result = tmp_path / "fused"
    assert not (result / "dnp.pileup").read_bytes()
    rows = subprocess.check_output([tools / "samtools", "view", "-X", root / "sample_0001.bam",
                                    result / "private.bai", "chrTiming01:63-66"])
    assert rows.splitlines(keepends=True) == records


def test_memory_limit_failure_discards_outputs(tmp_path, tools, root, monkeypatch):
    monkeypatch.setattr(probe, "LIMIT", 1024**2)
    with pytest.raises(RuntimeError, match="Integrated acquisition failed"):
        acquire(root, tools, CALLERS["both"], "fused", tmp_path / "result")
    assert not (tmp_path / "result").exists()
    assert not list(tmp_path.glob(".trial-*"))


def test_changed_input_after_eof(tmp_path, tools, root, monkeypatch):
    replace_records(tools, root)
    original = probe.fused

    def change_panel(*args):
        original(*args)
        with (root / "snp.tsv").open("ab") as handle:
            handle.write(b"\n")

    monkeypatch.setattr(probe, "fused", change_panel)
    with pytest.raises(RuntimeError, match="Input changed"):
        acquire(root, tools, CALLERS["both"], "fused", tmp_path / "result")
    assert not (tmp_path / "result").exists()
    assert not list(tmp_path.glob(".trial-*"))


@pytest.mark.parametrize("defect", ["missing-eof", "truncated", "crc", "position", "dictionary", "unplaced"])
def test_bad_tail_discards_whole_group(tmp_path, tools, root, defect):
    bam = root / "sample_0001.bam"
    data = bytearray(bam.read_bytes())
    if defect == "missing-eof":
        bam.write_bytes(data[:-28])
    elif defect == "truncated":
        bam.write_bytes(data[:-50])
    elif defect == "crc":
        data[-36] ^= 1  # CRC of the last data block. Leave the BGZF EOF marker intact.
        bam.write_bytes(data)
    else:
        first = b"first\t0\tchrTiming01\t63\t60\t4M\t*\t0\t0\tGTAC\tIIII\n"
        last = b"last\t0\tchrTiming04\t4090\t60\t4M\t*\t0\t0\tCGTA\tIIII\n"
        earlier = last.replace(b"4090", b"4080")
        unplaced = b"none\t4\t*\t0\t0\t*\t*\t0\t0\tA\tI\n"
        records = {"position": (last, earlier), "dictionary": (last, first),
                   "unplaced": (unplaced, last)}
        replace_records(tools, root, first, *records[defect])
    with pytest.raises(RuntimeError, match="Integrated acquisition failed"):
        acquire(root, tools, CALLERS["both"], "fused", tmp_path / "result")
    assert not (tmp_path / "result").exists()
    assert not list(tmp_path.glob(".trial-*"))


def second_reader(tmp_path, tools, action):
    """Substitute only the second mpileup child. Keep the real BAM header check."""
    binary = tmp_path / "samtools"
    binary.write_text(f"""#!{sys.executable}
import os, signal, sys, time
if sys.argv[1] != "mpileup":
    os.execv({str(tools / "samtools")!r}, sys.argv)
{action}
""")
    binary.chmod(0o700)
    (tmp_path / "scan").symlink_to(tools / "scan")


def test_late_second_reader_failure(tmp_path, tools, root):
    second_reader(tmp_path, tools, "while sys.stdin.buffer.read(65536): pass\nsys.exit(23)")
    with pytest.raises(RuntimeError, match="failed .*23"):
        acquire(root, tmp_path, CALLERS["both"], "fused", tmp_path / "result")
    assert not (tmp_path / "result").exists()
    assert not list(tmp_path.glob(".trial-*"))


def test_cancel_blocked_pipe_reaps_both_children(tmp_path, tools, root):
    ready = tmp_path / "ready"
    second_reader(tmp_path, tools, f"""signal.signal(signal.SIGTERM, signal.SIG_IGN)
open({str(ready)!r}, "x").close()
time.sleep(60)""")
    command = [sys.executable, HERE / "probe.py", root, tmp_path, "both", "fused", tmp_path / "result"]
    with subprocess.Popen(command, start_new_session=True) as process:
        try:
            parent = psutil.Process(process.pid)
            deadline = time.monotonic() + 10
            while not ready.exists() or len(parent.children()) != 2:
                assert time.monotonic() < deadline and process.poll() is None
                time.sleep(0.02)
            children = parent.children()
            process.terminate()
            assert process.wait(timeout=8) == 128 + signal.SIGTERM
            assert not any(child.is_running() for child in children)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
    assert not (tmp_path / "result").exists()
    assert not list(tmp_path.glob(".trial-*"))


def test_preserve_existing_destination(tmp_path, tools, root):
    result = tmp_path / "existing"
    result.write_text("untouched")
    with pytest.raises(FileExistsError):
        acquire(root, tools, CALLERS["both"], "fused", result)
    assert result.read_text() == "untouched"
