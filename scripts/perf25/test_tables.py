"""Run both native R callers on a fresh synthetic BAM and the probe's output."""
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from fixture import fixture
from probe import acquire, CALLERS


HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
HELPERS = PROJECT / "src/newpat_scientific"


def run_engine(folder, root, caller, trial=None):
    """Use the native SNP import and the existing DNP helper boundary."""
    folder.mkdir()
    workflow = caller + "-call"
    request = folder / "request.json"
    bam = str(root / "sample_0001.bam")
    ref = str(root / "reference.fa")
    if caller == "dnp":
        fields = dict(samples=[dict(sample_id="sample_0001", path=bam)], parallel=False, reference=ref)
    elif trial is None:
        fields = dict(mode="bam", bam=bam, reference=ref, pileup=None)
    else:
        fields = dict(mode="pileup", bam=None, reference=None, pileup=str(trial / "snp.pileup"))
    request.write_text(json.dumps(dict(schema_version=1, workflow=workflow,
                                       panel=str(root / f"{caller}.tsv"), **fields,
                                       work_dir=str(folder / "work"), out_dir=str(folder / "output"))))
    helper = HERE / "replay.py" if trial else HELPERS / "dnp_pileup.py"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NEWPAT_", "PERF25_"))}
    env.update(NEWPAT_EXECUTION_MODE="serial", NEWPAT_DNP_KEEP_PILEUP="1",
               NEWPAT_DNP_PILEUP_HELPER=str(helper), NEWPAT_DNP_STREAM_INDEX="0",
               NEWPAT_DNP_BLOCKS_HELPER=str(HELPERS / "dnp_blocks.R"),
               NEWPAT_PARALLEL_HELPER=str(HELPERS / "parallel.R"),
               NEWPAT_SETTINGS_HELPER=str(HELPERS / "settings.R"),
               NEWPAT_SETTINGS_REGISTRY=str(HELPERS / "settings_data.json"),
               NEWPAT_PLOTS_HELPER=str(HELPERS / "plots.R"))
    if trial:
        env["PERF25_REPLAY"] = str(trial)
    result = subprocess.run([sys.executable, PROJECT / "engine/main.py", "execute", workflow,
                             "--request", request], cwd=folder, env=env, timeout=240,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]


@pytest.mark.skipif(not os.getenv("PERF25_TOOLS"), reason="requires the private Linux probe")
def test_final_tables(tmp_path):
    root, trial = tmp_path / "input", tmp_path / "acquired"
    fixture(root, padding=0)
    acquire(root, Path(os.environ["PERF25_TOOLS"]).resolve() / "plain", CALLERS["both"], "fused", trial)
    expected = json.loads((PROJECT / "docs/validation/0.9.10-apple-silicon-timing.json").read_text())
    for caller, table, retained in (
        ("dnp", "individual_outputs/full_output_sample_0001.txt", "mpileup.txt"),
        ("snp", "SNPcall_output.txt", "work/pileup.txt"),
    ):
        control, replay = tmp_path / (caller + "-control"), tmp_path / (caller + "-replay")
        run_engine(control, root, caller)
        assert (control / retained).read_bytes() == (trial / f"{caller}.pileup").read_bytes()
        run_engine(replay, root, caller, trial)
        name = "output_AllGenotypes.txt" if caller == "dnp" else "SNPcall_AllGenotypes.txt"
        summary = Path("output/summary") / name
        assert (control / summary).read_bytes() == (replay / summary).read_bytes()
        actual = replay / "output" / table
        assert actual.read_bytes() == (control / "output" / table).read_bytes()
        assert hashlib.sha256(actual.read_bytes()).hexdigest() == expected["table_sha256"][caller]
        with actual.open() as handle:
            rows = list(csv.DictReader(handle, delimiter="\t"))
        assert len(rows) == 128
        assert {(r["N_REF"], r["N_ALT"], r["N_Other"], r["GT"]) for r in rows} == {
            ("600", "400", "0", "0/1")}
