"""Desktop and CLI entry points must expose the same identities to the engine."""

import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from newpat.desktop.plan import prepare_analysis
from newpat.errors import ValidationError
from newpat.experiments.workflows import Workflows
from newpat.paths import ProjectLayout
from test_dnp_workflow import RecordingRunner


@pytest.fixture
def experiment(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    layout = ProjectLayout(project, tmp_path, tmp_path / "data", tmp_path / "runs", project / "compose.yaml")
    paths = {}
    for key, name, data in (
        ("cram", "Plasma Alpha.CRAM", b"CRAM\x03\x00" + bytes(20)),
        ("bam", "Father A.bam", b"bam fixture"),
        ("ref", "local.fa", b">chr1\nACGT\n"),
        ("dnp", "dnp.tsv", b"chr1\t2\t3\tCG\tAT\n"),
        ("snp", "snp.tsv", b"chr\tpos\tref\talt\nchr1\t2\tC\tA\n"),
        ("pop", "freq.tsv", b"chr\tpos1\tpos2\tRef_f.pop\tAlt_f.pop\nchr1\t2\t3\t0.6\t0.4\n"),
    ):
        paths[key] = tmp_path / name
        paths[key].write_bytes(data)
    Path(str(paths["ref"]) + ".fai").write_bytes(b"chr1\t4\t6\t4\t5\n")
    return layout, paths


@pytest.mark.parametrize("entry", ["dnp-call", "snp-call", "dnp-contamination", "dnp-cpi", "snp-batch", "analyze"])
@pytest.mark.parametrize("index_name", ["long", "short", "missing"])
def test_cram_paths_and_optional_indexes_reach_request_or_plan(experiment, entry, index_name):
    layout, p = experiment
    runner = RecordingRunner()
    workflows = Workflows(layout, runner)
    cram, bam, reference = p["cram"], p["bam"], p["ref"]
    index = Path(str(cram) + ".crai") if index_name == "long" else cram.with_suffix(".crai")
    if index_name != "missing":
        index.write_text("index fixture")
    # A same-stem BAI cannot be mistaken for this CRAM's index.
    cram.with_suffix(".bai").write_text("unrelated BAI")
    paths = [cram, bam]
    common = dict(reference=reference, run_name=entry)
    if entry == "dnp-call":
        run = workflows.dnp_call(bams=paths, panel=p["dnp"], **common)
    elif entry == "snp-call":
        run = workflows.snp_call(bam=cram, panel=p["snp"], **common)
    elif entry == "snp-batch":
        bamlist = cram.parent / "list.txt"
        bamlist.write_text(f"{cram.name}\n{bam.name}\n")
        run = workflows.snp_batch(bamlist=bamlist, panel=p["snp"], **common)
    elif entry == "dnp-contamination":
        run = workflows.dnp_contamination(bams=paths, panel=p["dnp"], snp_panel=p["snp"], **common)
    elif entry == "dnp-cpi":
        run = workflows.dnp_cpi(pairs=[("family", cram, bam)], panel=p["dnp"], popfreq=p["pop"],
                                snp_panel=p["snp"], include_contamination=True, **common)
    else:
        draft = {"name": "mixed", "caller": "both",
                 "samples": [{"kind": "bam", "id": name, "path": str(path)} for name, path in zip(("P", "F"), paths)],
                 "reference": str(reference), "resources": {"DNP": {"panel": str(p["dnp"])},
                                                           "SNP": {"panel": str(p["snp"])}}}
        prepared = prepare_analysis(draft, layout)
        assert {row["sample_id"]: Path(row["container_path"]).suffix for row in prepared.preview["samples"]} == {
            "P": ".cram", "F": ".bam"}
        assert {file for file, _ in prepared.evidence} >= {reference, cram, bam}
        run = workflows.analyze(caller="both", analyses=[], **prepared.inputs, run_name=entry)
    record = runner.records[-1][1]
    mounts = {m["container_path"]: m["host_path"] for m in record["mounts"].mappings}
    cram_alias, = [name for name, path in mounts.items() if path == str(cram)]
    assert cram_alias.endswith(".cram")
    assert str(cram.with_suffix(".bai")) not in mounts.values()
    if index_name == "missing":
        assert cram_alias + ".crai" not in mounts
    else:
        assert mounts[cram_alias + ".crai"] == str(index)
        assert index in record["inputs"]
    request = next((run / "work").glob("engine-*.json"))
    document = json.loads(request.read_text())
    if entry == "snp-call":
        assert document["bam"] == cram_alias
    else:
        assert cram_alias in [row["path"] for row in document["samples"]]
    if entry not in ("dnp-call", "snp-call"):
        assert sorted(Path(s["path"]).suffix for s in document["samples"]) == [".bam", ".cram"]
    assert mounts["/workspace/inputs/reference/genome.fa"] == str(reference)


def test_wrong_cram_file_is_rejected_before_launch(experiment):
    layout, p = experiment
    p["cram"].write_bytes(b"wrong file")
    runner = RecordingRunner()
    with pytest.raises(ValidationError, match="intestazione CRAM"):
        Workflows(layout, runner).snp_call(bam=p["cram"], reference=p["ref"], panel=p["snp"])
    assert not runner.calls

def test_named_reference_keeps_cram_and_checks_panel_windows(experiment):
    layout, p = experiment
    ref = p["ref"]
    fai = Path(str(ref) + ".fai")
    catalog = Mock()
    catalog.resolve.return_value = {"id": "test-ref", "build": "grch38", "label": "Synthetic", "naming": "chr",
                                    "fasta": str(ref), "index": str(fai),
                                    "fasta_sha256": hashlib.sha256(ref.read_bytes()).hexdigest(),
                                    "index_sha256": hashlib.sha256(fai.read_bytes()).hexdigest()}
    draft = {"name": "mixed", "caller": "snp", "samples": [{"kind": "bam", "id": "P", "path": str(p["cram"])}],
             "reference": str(ref), "reference_id": "test-ref", "resources": {"SNP": {"panel": str(p["snp"])}}}
    preview = prepare_analysis(draft, layout, reference_catalog=catalog).preview
    assert preview["samples"][0]["container_path"].endswith(".cram")
    assert preview["reference_genome"]["build"] == "grch38"
    p["snp"].write_text("chr\tpos\tref\talt\nchr2\t2\tC\tA\n")
    with pytest.raises(ValidationError, match="chr2"):
        prepare_analysis(draft, layout, reference_catalog=catalog)
