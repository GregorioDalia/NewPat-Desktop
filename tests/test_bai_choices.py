"""Whole-file, independent checks for opt-in BAI use and experiment isolation."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
from unittest.mock import Mock, patch

import pytest

from newpat_scientific.bai import verify_bai
from newpat_scientific.errors import ValidationError
from newpat_scientific.executor import _finish_indexes, _prepare_indexes
from newpat_scientific.parallel import Cancellation
from newpat_scientific.plan import validate_plan
from newpat_scientific.scratch import existing_alignment_index, prepare_alignment_index, shared_input_indexes
from newpat_scientific.snp_parallel import _ProbeWindow, _sample_estimate
from test_workflow_plan import example_plan


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _external(bai):
    return {"mode": "external", "path": str(bai), "sha256": _digest(bai)}


@pytest.fixture
def pair(tmp_path):
    if not shutil.which("samtools"):
        pytest.skip("samtools is required to construct the independent BAM oracle")
    bam = tmp_path / "sample_0001.bam"
    header = "@HD\tVN:1.6\tSO:coordinate\n" + "".join(f"@SQ\tSN:{c}\tLN:1000000\n" for c in "1X2")
    records = "".join(f"r{i}\t0\t1\t{i + 1}\t60\t10M\t*\t0\t0\tAAAAAAAAAA\tIIIIIIIIII\n"
                      for i in range(3000))
    records += "span\t0\t1\t16382\t60\t5M90000N5M\t*\t0\t0\tAAAAAAAAAA\tIIIIIIIIII\n"

    def write(n, index):
        extra = "".join(f"x{i}\t0\tX\t100\t60\t10M\t*\t0\t0\tAAAAAAAAAA\tIIIIIIIIII\n" for i in range(n))
        subprocess.run(["samtools", "view", "--no-PG", "-b", "-o", bam, "-"], check=True,
                       input=(header + records + extra + "none\t4\t*\t0\t0\t*\t*\t0\t0\tA\tI\n").encode())
        subprocess.run(["samtools", "index", "-b", "-o", index, bam], check=True)

    stale, good = tmp_path / "old.bai", tmp_path / "selected separately.bai"
    write(0, stale)
    write(10, good)
    os.utime(stale, ns=(bam.stat().st_atime_ns, bam.stat().st_mtime_ns))
    return bam, good, stale


def test_readable_old_index_and_wrong_offsets_fail_before_admission(pair, tmp_path):
    bam, good, stale = pair
    verify_bai(bam, good, "A")
    # Same reference dictionary and timestamp, successful seek, silently wrong result.
    assert subprocess.check_output(["samtools", "view", "-c", "-X", bam, stale, "X:100"]) == b"0\n"
    assert subprocess.check_output(["samtools", "view", "-c", "-X", bam, good, "X:100"]) == b"10\n"
    changed = tmp_path / "wrong.bai"
    data = bytearray(good.read_bytes())
    # Change a linear seek while keeping reference counts, bins, chunks and file length.
    offset = 12
    for _ in range(struct.unpack_from("<I", data, 8)[0]):
        offset += 8 + 16 * struct.unpack_from("<I", data, offset + 4)[0]
    data[offset + 4] ^= 1
    changed.write_bytes(data)
    for path in (stale, changed):
        with shared_input_indexes(tmp_path), pytest.raises(ValidationError, match="A: cannot verify"):
            _prepare_indexes({"A": {"path": str(bam), "index": _external(path)}}, {}, Cancellation())
    for content in (b"", b"BAI\1", good.read_bytes()[:-1], good.read_bytes() + b"x"):
        changed.write_bytes(content)
        with pytest.raises(ValidationError, match="A .*Impossibile"):
            verify_bai(bam, changed, "A")
    with pytest.raises(KeyboardInterrupt):
        verify_bai(bam, good, "A", cancelled=lambda: True)


def test_no_generation_or_integrated_pair_screen_for_external_index(pair, tmp_path):
    bam, good, stale = pair
    original = _digest(good)
    run = Mock(side_effect=AssertionError("unexpected index generator"))
    with shared_input_indexes(tmp_path):
        samples = {"A": {"path": str(bam), "index": _external(good)}}
        state, stop = {}, Cancellation()
        events = tmp_path / "progress"
        with patch.dict(os.environ, {"NEWPAT_PROGRESS_DIR": str(events)}):
            identities = _prepare_indexes(samples, state, stop)
        checks = [json.loads(line) for log in events.glob("*.jsonl") for line in log.read_text().splitlines()]
        assert [e["event"] for e in checks] == ["start", "end"]
        assert all(e["phase"] == "verify-bai" and e["sample_ids"] == ["A"] and e["step_id"] is None for e in checks)
        for _ in range(2):
            entry = prepare_alignment_index(bam, {"1": 1000000}, run, screen_pairs=True, extra_threads=3)
            assert entry["action"] == "external" and "pair_screen" not in entry
            with existing_alignment_index(bam) as private:
                assert private == Path(entry["path"]) and private != good and _digest(private) == original
        _finish_indexes(samples, state, tmp_path, identities, stop)
        assert not (tmp_path / "index-exports").exists()
        good.write_bytes(stale.read_bytes())
        with pytest.raises(ValidationError, match="changed"):
            _finish_indexes(samples, state, tmp_path, identities, stop)
        private.unlink()
        with pytest.raises(ValidationError, match="changed"):
            prepare_alignment_index(bam, {"1": 1000000}, run)
    assert not private.parent.exists()
    with shared_input_indexes(tmp_path), pytest.raises(ValidationError):
        _prepare_indexes(samples, {}, stop)


def test_snp_coverage_probe_uses_the_verified_bai_even_beside_a_stale_one(pair, tmp_path):
    bam, good, stale = pair
    shutil.copyfile(stale, str(bam) + ".bai")
    ref = tmp_path / "ref.fa"
    ref.write_text("".join(f">{name}\n" + "A" * 1000000 + "\n" for name in "1X2"))
    subprocess.run(["samtools", "faidx", ref], check=True)
    panel = tmp_path / "markers.tsv"
    panel.write_text("chr\tpos\tref\talt\nX\t101\tA\tG\n")
    step = {"id": "probe", "inputs": {"reference": str(ref), "panel": str(panel)},
            "parameters": {"mode": "bam", "scientific_settings": {"max_depth": 0}}}
    with shared_input_indexes(tmp_path), patch("newpat_scientific.snp_parallel._small_bam_records", return_value=None):
        stop = Cancellation()
        _prepare_indexes({"A": {"path": str(bam), "index": _external(good)}}, {}, stop)
        with patch.object(_ProbeWindow, "prepare_required_index", side_effect=AssertionError("unexpected rebuild")):
            _, evidence = _sample_estimate(step, bam, tmp_path, _ProbeWindow(stop), admission_indexes={})
        assert evidence["index_action"] == "external" and evidence["probe_status"] == "measured"
        assert (evidence["observations"], evidence["peak_depth_bound"]) == (30, 10)
        assert not (tmp_path / "coverage-probe-selection.log").exists()


def test_export_once_after_both_callers_and_cleanup(pair, tmp_path):
    bam, good, _ = pair
    samples = {"A": {"path": str(bam), "index": {"mode": "export"}}}
    run = Mock(side_effect=lambda cmd: subprocess.call(cmd))
    for failure in (False, True):
        state, stop = {}, Cancellation()
        with shared_input_indexes(tmp_path):
            identities = _prepare_indexes(samples, state, stop)
            for expected in ("generated", "reused"):
                entry = prepare_alignment_index(bam, {"1": 1000000}, run)
                assert entry["action"] == expected
            if failure:
                with patch("shutil.copyfileobj", side_effect=OSError("disk full")):
                    _finish_indexes(samples, state, tmp_path, identities, stop)
                assert state["alignment_indexes"]["A"]["export"] == "failed"
            else:
                _finish_indexes(samples, state, tmp_path, identities, stop)
        assert not Path(entry["path"]).exists()
        copy = tmp_path / "index-exports/0.bai"
        if not failure:
            assert _digest(copy) == _digest(good)
            observed = subprocess.check_output(["samtools", "view", "-X", bam, copy, "X:100"])
            sequential = subprocess.check_output(["samtools", "view", bam])
            assert observed.splitlines() == [line for line in sequential.splitlines() if line.split(b"\t")[2] == b"X"]
            copy.unlink()
    assert run.call_count == 2


def test_plan_requires_a_single_explicit_binding():
    plan = example_plan()
    sample = plan["samples"][0]
    external = {"mode": "external", "path": "/input/b.bai", "sha256": "a" * 64}
    for choice in ({"mode": "export"}, external):
        sample["index"] = choice
        result = validate_plan(plan)["plan"]
        assert validate_plan(result)["plan"] == result
    for choice in (None, {}, {"mode": "external"}, {**external, "export": True},
                   {**external, "path": "/input/b.csi"}, {**external, "sha256": ""}):
        sample["index"] = choice
        with pytest.raises(ValidationError):
            validate_plan(plan)
    sample.update(index=external, path="/inputs/mother.cram")
    with pytest.raises(ValidationError):
        validate_plan(plan)
