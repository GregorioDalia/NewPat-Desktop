"""Checks on the external observer and the independent reference boundary."""
import shutil
import subprocess

import pytest

from scripts.perf26 import compare


def test_working_set_skips_links_and_counts_each_inode_once(tmp_path):
    path = tmp_path / "data"
    path.write_bytes(b"a" * 1234)
    (tmp_path / "hard").hardlink_to(path)
    (tmp_path / "sym").symlink_to(path)
    assert compare.workspace(tmp_path) == (1234, path.stat().st_blocks * 512)


def test_io_includes_reaped_children(tmp_path):
    script = tmp_path / "trial.py"
    script.write_text("""import subprocess, sys
subprocess.run([sys.executable, "-c",
    'from pathlib import Path; p=Path("data"); p.write_bytes(b"x"*4000000); p.read_bytes()'],
    check=True)
""")
    output = tmp_path / "out"
    output.mkdir()
    stats = compare.measure([script], output)
    assert stats["cpu"] > 0 and stats["wall"] > 0
    assert stats["peak_pss_mib"] > 0
    assert stats["io"]["rchar"] >= 4000000
    assert stats["io"]["wchar"] >= 4000000
    assert stats["peak_workspace_bytes"] >= stats["final_workspace_bytes"] == 4000000


def test_failed_or_timed_out_workers_do_not_report_success(tmp_path):
    script = tmp_path / "trial.py"
    output = tmp_path / "out"
    output.mkdir()
    script.write_text("raise SystemExit(4)")
    with pytest.raises(subprocess.CalledProcessError):
        compare.measure([script], output)
    script.write_text("import time; time.sleep(20)")
    with pytest.raises(TimeoutError):
        compare.measure([script], output, timeout=0.15)
    assert not (tmp_path / "io").exists()


@pytest.mark.skipif(not shutil.which("samtools"), reason="requires stock samtools")
def test_truncated_header_fails_before_threaded_index(tmp_path, monkeypatch):
    bam = tmp_path / "sample_0001.bam"
    subprocess.run(["samtools", "view", "-b", "--no-PG", "-o", bam, "-"], check=True,
                   input=b"@HD\tVN:1.6\tSO:coordinate\n@SQ\tSN:chr1\tLN:1000\n")
    bam.write_bytes(bam.read_bytes()[:70])
    monkeypatch.setattr(compare, "trial", lambda *args: pytest.fail("Started a threaded trial"))
    with pytest.raises(subprocess.CalledProcessError):
        compare.compare("hash", tmp_path, tmp_path, 2)
    assert list(tmp_path.iterdir()) == [bam]


def test_balanced_pairs_and_warmup(tmp_path, monkeypatch):
    monkeypatch.setattr(compare, "reference", lambda *args: {})
    monkeypatch.setattr(compare, "trial", lambda case, root, mode, *_: ({"ok": True}, dict(mode=mode, wall=1)))
    data = compare.compare("snp", tmp_path, tmp_path, 2)
    assert [(r["pair"], r["mode"]) for r in data["trials"]] == [
        (0, "ordinary"), (0, "profile"), (1, "profile"), (1, "ordinary"),
        (2, "ordinary"), (2, "profile")]


def test_reject_inconsistent_result(tmp_path, monkeypatch):
    monkeypatch.setattr(compare, "reference", lambda *args: {})
    monkeypatch.setattr(compare, "trial", lambda case, root, mode, *_: ({"output": mode}, {"wall": 1}))
    with pytest.raises(ValueError, match="Result mismatch"):
        compare.compare("hash", tmp_path, tmp_path, 2)
