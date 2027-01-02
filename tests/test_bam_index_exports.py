"""The host owns the export folder, after the engine has stopped."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from newpat.cli import build_parser
from newpat.errors import ValidationError
from newpat.experiments.analysis_plan import build_analysis_plan
from newpat.experiments.bam_indexes import finish_indexes
from newpat.experiments.tracking import file_evidence
from newpat.experiments.workflows import _expected_steps
from newpat.paths import ProjectLayout


@pytest.fixture
def inputs(tmp_path):
    layout = ProjectLayout.discover(runs_dir=tmp_path / "runs", data_dir=tmp_path / "data")
    panel = tmp_path / "DNP.tsv"
    panel.write_text("chr1\t2\t3\tCG\tAT\n")
    ref = tmp_path / "reference.fa"
    ref.write_text(">chr1\nACGT\n")
    (tmp_path / "reference.fa.fai").write_text("chr1\t4\t6\t4\t5\n")
    bam = tmp_path / "sample with spaces.bam"
    shutil.copyfile(Path(__file__).parents[1] / "examples/synthetic-trio/alignments/child.bam", bam)
    return dict(layout=layout, caller="dnp", analyses=[], samples=[("Z", bam)], reference=ref, dnp_panel=panel)


def test_cli_and_plan_only_mount_the_explicit_choice(inputs, tmp_path):
    bam = inputs["samples"][0][1]
    stale = Path(str(bam) + ".bai")
    stale.write_bytes(b"stale")
    plan, mounts, files, _, _ = build_analysis_plan(**inputs)
    assert stale not in files and "index" not in plan["samples"][0]
    selected = tmp_path / "other.bai"
    selected.write_bytes(b"BAI\1" + bytes(8))
    choice = {"Z": {"mode": "external", "path": str(selected)}}
    args = build_parser().parse_args(["workflow", "analyze", "--caller", "dnp", "--sample", "Z", str(bam),
                                      "--use-bai", "Z", str(selected), "--confirm-external-bai"])
    assert args.confirm_external_bai and args.use_bai == [["Z", str(selected)]]
    plan, mounts, files, _, _ = build_analysis_plan(**inputs, bam_indexes=choice)
    assert stale not in files and selected in files
    index = plan["samples"][0]["index"]
    assert index["sha256"] == file_evidence(selected)["sha256"]
    assert index["path"] == "/workspace/inputs/selected/0.bai"
    assert all(mount["read_only"] for mount in mounts.mappings)
    selected.unlink()
    with pytest.raises(ValidationError, match="Z .*BAI"):
        build_analysis_plan(**inputs, bam_indexes=choice)
    with pytest.raises(ValidationError, match="Z .*cartella"):
        build_analysis_plan(**inputs, bam_indexes={"Z": {"mode": "export", "path": tmp_path}})
    assert stale.read_bytes() == b"stale"
    destination = tmp_path / "readonly"
    destination.mkdir()
    with patch("newpat.experiments.bam_indexes.os.access", return_value=False):
        with pytest.raises(ValidationError, match="Z .*cartella"):
            build_analysis_plan(**inputs, bam_indexes={"Z": {"mode": "export", "path": destination}})


def test_reject_duplicate_export_destinations(inputs, tmp_path):
    second = tmp_path / "elsewhere"
    second.mkdir()
    bam = inputs["samples"][0][1]
    inputs["samples"].append(("A", Path(shutil.copyfile(bam, second / bam.name))))
    options = {sid: {"mode": "export", "path": tmp_path} for sid in ("A", "Z")}
    with pytest.raises(ValidationError, match="A .*cartella"):
        build_analysis_plan(**inputs, bam_indexes=options)
    options["A"]["path"] = second
    plan, mounts, files, _, _ = build_analysis_plan(**inputs, bam_indexes=options)
    assert all(s["index"] == {"mode": "export"} for s in plan["samples"])
    assert all(Path(m["host_path"]).is_file() for m in mounts.mappings)


@pytest.mark.parametrize("event", ["ok", "collision", "truncated", "no-space", "cancel", "changed"])
def test_publish_complete_exclusive_copy_or_keep_analysis_separate(inputs, tmp_path, event):
    if not shutil.which("samtools"):
        pytest.skip("samtools required for the regional oracle")
    bam = inputs["samples"][0][1]
    plan, mounts, files, _, _ = build_analysis_plan(**inputs,
        bam_indexes={"Z": {"mode": "export", "path": tmp_path}})
    row, = mounts.alignment_indexes
    record = SimpleNamespace(run_dir=tmp_path / "runs/run", data={
        "parameters": {"plan": plan, "alignment_indexes": [row]}, "inputs": [file_evidence(bam)]})
    copy = record.run_dir / "output/workflow/index-exports/0.bai"
    copy.parent.mkdir(parents=True)
    subprocess.run(["samtools", "index", "-b", "-o", copy, bam], check=True)
    saved = Path(str(bam) + ".bai")
    result = {"alignment_indexes": {"Z": {"format": "BAI", "bytes": copy.stat().st_size,
              "export": "staged", "effective": "generated", "sha256": hashlib.sha256(copy.read_bytes()).hexdigest()}}}
    if event == "collision":
        saved.write_bytes(b"preserve")
    if event == "truncated":
        copy.write_bytes(copy.read_bytes()[:-1])
    if event == "changed":
        bam.write_bytes(b"modified")
    log = []
    with patch("newpat.experiments.bam_indexes.read_workflow_state", return_value=result):
        if event == "changed":
            with pytest.raises(ValidationError):
                finish_indexes(record, log.append, success=True)
            finish_indexes(record, log.append, success=False)
        elif event == "no-space":
            with patch("os.fsync", side_effect=OSError("disk full")):
                finish_indexes(record, log.append, success=True)
        else:
            finish_indexes(record, log.append, success=event != "cancel")
    assert log and not list(tmp_path.glob(".newpat-*")) and not copy.exists()
    shutil.rmtree(record.run_dir)
    if event == "ok":
        assert row["export"] == "saved" and row["saved_path"] == str(saved)
        chrom = subprocess.check_output(["samtools", "view", bam]).splitlines()[0].split(b"\t")[2].decode()
        assert subprocess.check_output(["samtools", "view", bam, chrom]) == subprocess.check_output(["samtools", "view", bam])
        _, _, files, _, _ = build_analysis_plan(**inputs)
        assert saved not in files
    else:
        assert row["export"] in {"failed", "not-saved"} and "saved_path" not in row
        if event == "collision":
            assert saved.read_bytes() == b"preserve"
        else:
            assert not saved.exists()


def test_read_mixed_workflow_state_and_export_csi_by_normalized_sample_position(inputs, tmp_path):
    if not shutil.which("samtools"):
        pytest.skip("samtools required for the regional oracle")
    first = inputs["samples"][0][1]
    second = Path(shutil.copyfile(first, tmp_path / "another.bam"))
    inputs["samples"].append(("A", second))
    bai = tmp_path / "original.bai"
    subprocess.run(["samtools", "index", "-b", "-o", bai, first], check=True)
    plan, mounts, files, mapping, _ = build_analysis_plan(**inputs, bam_indexes={
        "Z": {"mode": "external", "path": bai}, "A": {"mode": "export", "path": tmp_path}})
    rows = {r["sample_id"]: r for r in mounts.alignment_indexes}
    steps = _expected_steps(plan)
    record = SimpleNamespace(run_dir=tmp_path / "runs/run", data={
        "workflow": "analysis", "parameters": {
            "plan": plan, "alignment_indexes": list(rows.values()), "sample_mapping": mapping,
            "expected_steps": steps}, "inputs": [file_evidence(path) for path in files]})
    number = next(i for i, sample in enumerate(plan["samples"]) if sample["id"] == "A")
    folder = record.run_dir / "output/workflow"
    staged = folder / "index-exports" / f"{number}.csi"
    staged.parent.mkdir(parents=True)
    subprocess.run(["samtools", "index", "-c", "-o", staged, second], check=True)
    state = {"schema_version": 1, "interface": "workflow-plan-execution-v2", "status": "succeeded",
             "steps": [{**step, "status": "succeeded"} for step in steps], "alignment_indexes": {
                 "Z": {"effective": "external", "verification": "whole-bam", "sha256": rows["Z"]["sha256"]},
                 "A": {"effective": "generated", "format": "CSI", "export": "staged",
                       "sha256": hashlib.sha256(staged.read_bytes()).hexdigest(), "bytes": staged.stat().st_size}}}
    (folder / "workflow-state.json").write_text(json.dumps(state), encoding="utf-8")
    messages = []
    finish_indexes(record, messages.append, success=True)
    assert len(messages) == 2 and rows["Z"]["effective"] == "external"
    assert not staged.parent.exists() and rows["A"]["export"] == "saved"
    saved = Path(rows["A"]["saved_path"])
    assert saved == tmp_path / "another.bam.csi" and not Path(str(second) + ".bai").exists()
    shutil.rmtree(record.run_dir)
    original = subprocess.check_output(["samtools", "view", second])
    chrom = original.splitlines()[0].split(b"\t")[2].decode()
    assert subprocess.check_output(["samtools", "view", "-X", second, saved, chrom]) == original
