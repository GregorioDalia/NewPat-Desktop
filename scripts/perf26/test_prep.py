"""Private preparation checks for PERF-26 on synthetic inputs only."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from newpat_scientific import scratch
from newpat_scientific.dnp_pileup import PileupError
from newpat_scientific.errors import ValidationError

import prep
from prep_fixture import fixture


@pytest.fixture
def case(tmp_path):
    if not os.getenv("PERF26_TOOLS"):
        pytest.skip("requires a checked BAI companion and matching samtools")
    tools = Path(os.environ["PERF26_TOOLS"]).resolve()
    timing = Path(__file__).resolve().parents[2] / "examples/synthetic-trio/timing"
    source, root, output = (tmp_path / name for name in ("source", "fixture", "output"))
    source.mkdir()
    output.mkdir()
    (source / "sample_0001.bam").symlink_to(timing / "timing.bam")
    (source / "reference.fa").symlink_to(timing / "reference.fa")
    fixture(source, root, repeats=2)
    return tools, root, output


def test_preparation_fresh_checks_and_independent_digests(case, tmp_path):
    tools, root, output = case
    index = tmp_path / "independent.bai"
    bam = root / "sample_0001.bam"
    subprocess.run([tools / "samtools", "index", "-b", "-o", index, bam], check=True)
    unused = bam.with_suffix(".bam.bai")
    unused.write_bytes(b"invalid")
    for mode in ("ordinary", "parallel"):
        dest = output / mode
        dest.mkdir()
        prep.run(root, dest, tools, mode)
        report = dest / "result.json"
        assert list(dest.iterdir()) == [report]
        result = json.loads(report.read_text())
        ref = (root / "reference.fa").read_bytes()
        assert result["evidence"] == dict(
            fasta_sha256=hashlib.sha256(ref).hexdigest(), fasta_bytes=len(ref), fasta_readers=1,
            bai_sha256=hashlib.sha256(index.read_bytes()).hexdigest(), bai_bytes=index.stat().st_size,
            m5_checked=4, screen="clear")
        phases = result["phases"]
        assert max(phases["bai"], phases["engine_fasta"]) <= phases["pair"]
        assert 0 <= phases["overlap"] <= min(phases["bai"], phases["engine_fasta"])
        if mode == "ordinary":
            assert phases["overlap"] == 0
    assert unused.read_bytes() == b"invalid"


@pytest.mark.parametrize("defect", ["layout", "m5", "engine", "bam"])
def test_failed_preparation_leaves_no_private_result(case, defect, monkeypatch):
    tools, root, output = case
    expected = ValidationError
    if defect == "layout":
        fai = root / "reference.fa.fai"
        fai.write_bytes(fai.read_bytes().replace(b"\t13\t", b"\t14\t", 1))
    elif defect == "m5":
        # Same valid FAI geometry, different sequence.
        with (root / "reference.fa").open("r+b") as handle:
            handle.seek(13)
            handle.write(b"T")
    elif defect == "engine":
        verify = scratch.verify_reference_indexes

        def disagree(*args, **kwargs):
            result = verify(*args, **kwargs)
            marker, = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"]).glob("*.verified-fasta")
            marker.write_text("0" * 64)
            return result

        monkeypatch.setattr(scratch, "verify_reference_indexes", disagree)
        expected = ValueError
    else:
        bam = root / "sample_0001.bam"
        data = bytearray(bam.read_bytes())
        data[-36] ^= 1  # final data block CRC before the intact BGZF EOF marker
        bam.write_bytes(data)
        expected = PileupError
    with pytest.raises(expected):
        prep.run(root, output, tools, "parallel")
    assert not list(output.iterdir())


def test_stop_reaps_index_process_and_removes_cache(case, tmp_path):
    tools, root, output = case
    for name in ("samtools", "samtools.sha256"):
        (tmp_path / name).symlink_to(tools / name)
    pidfile = tmp_path / "ready"
    fake = tmp_path / "checked-bai"
    fake.write_text('#!/bin/sh\necho "$$" > "$READY"\nexec sleep 60\n')
    fake.chmod(0o700)
    env = dict(os.environ, READY=str(pidfile), PERF26_TOOLS=str(tmp_path))
    command = [sys.executable, prep.__file__, root, output, "parallel"]
    with subprocess.Popen(command, env=env, start_new_session=True) as process:
        try:
            deadline = time.monotonic() + 10
            while not pidfile.exists() or not pidfile.stat().st_size:
                assert time.monotonic() < deadline and process.poll() is None
                time.sleep(0.02)
            process.terminate()
            assert process.wait(timeout=8) != 0
            assert not Path("/proc", pidfile.read_text().strip()).exists()
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
    assert not list(output.iterdir())
