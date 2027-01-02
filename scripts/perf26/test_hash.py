"""Cross-check raw BAM hashes, index completeness and read range accounting."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

import pytest

from hash import run


pytestmark = pytest.mark.skipif(not os.getenv("PERF26_TOOLS"), reason="requires the private hash probe")


def make_bam(root, count):
    header = b"@HD\tVN:1.6\tSO:coordinate\n@SQ\tSN:chr1\tLN:1000\n"
    record = (b"\t0\tchr1\t10\t60\t100M\t*\t0\t0\t" + b"A" * 100 + b"\t" + b"I" * 100 + b"\n")
    data = b"".join(str(i).encode() + record for i in range(count))
    bam = root / "sample_0001.bam"
    subprocess.run(["samtools", "view", "-u", "--no-PG", "-o", bam, "-"],
                   input=header + data, check=True)
    return bam


def compare(bam, screen="clear"):
    expected = hashlib.sha256(bam.read_bytes()).hexdigest()
    bai = bam.parent / "reference.bai"
    subprocess.run(["samtools", "index", "-b", "-o", bai, bam], check=True)
    for mode in ("ordinary", "integrated"):
        with tempfile.TemporaryDirectory(dir=bam.parent) as tmp:
            output = Path(tmp)
            run(bam.parent, output, mode)
            result = json.loads((output / "result.json").read_text())
        assert result["evidence"] == dict(bam_sha256=expected, screen=screen,
                                          bai_sha256=hashlib.sha256(bai.read_bytes()).hexdigest(),
                                          bai_bytes=bai.stat().st_size)
        io = result["source_io"]
        size = bam.stat().st_size
        assert io["separate_bytes"] == (size if mode == "ordinary" else 0)
        assert io["index_bytes"] == size + io["eof_probe_bytes"] + io["overlap_bytes"]
        if size > 1024**2:
            assert io["index_reads"] >= 4
            assert io["eof_probe_bytes"] == 28
            assert io["overlap_bytes"] > 0
    return result["evidence"]


def test_compressed_header_is_part_of_fingerprint(tmp_path):
    bam = make_bam(tmp_path, 12000)
    assert bam.stat().st_size > 1024**2
    before = compare(bam)
    data = bytearray(bam.read_bytes())
    data[4] ^= 1  # gzip MTIME changes the source bytes without affecting BAM offsets.
    bam.write_bytes(data)
    after = compare(bam)
    assert before["bai_sha256"] == after["bai_sha256"]
    assert before["bam_sha256"] != after["bam_sha256"]


def test_header_only_and_missing_bgzf_marker(tmp_path):
    bam = make_bam(tmp_path, 0)
    compare(bam)
    # The production helper permits complete legacy files and requests review.
    bam.write_bytes(bam.read_bytes()[:-28])
    compare(bam, "review")


@pytest.mark.parametrize("damage", ["truncation", "crc"])
def test_damaged_final_block_has_no_fingerprint(tmp_path, damage):
    bam = make_bam(tmp_path, 12000)
    data = bytearray(bam.read_bytes())
    if damage == "truncation":
        del data[-50:]
    else:
        data[-36] ^= 1
    bam.write_bytes(data)
    for mode in ("ordinary", "integrated"):
        with tempfile.TemporaryDirectory(dir=tmp_path) as tmp:
            with pytest.raises(subprocess.CalledProcessError):
                run(tmp_path, Path(tmp), mode)
            assert not list(Path(tmp).iterdir())


def test_changed_source_before_publication(tmp_path, monkeypatch):
    bam = make_bam(tmp_path, 1)
    original = subprocess.check_output

    def change_file(*args, **kwargs):
        result = original(*args, **kwargs)
        bam.write_bytes(bam.read_bytes()[:-28])
        return result

    monkeypatch.setattr(subprocess, "check_output", change_file)
    output = tmp_path / "output"
    output.mkdir()
    with pytest.raises(RuntimeError, match="BAM changed"):
        run(tmp_path, output, "integrated")
    assert not list(output.iterdir())
