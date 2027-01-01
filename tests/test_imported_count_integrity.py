"""Reusing imported counts must preserve their identity across the calling pause."""
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import test_calling_review
from test_fetal_sex_gui import maternal_draft
from newpat.desktop.plan import prepare_analysis
from newpat.errors import InputValidationError, ValidationError
from newpat.experiments import tracking
from newpat.experiments.result_receipts import receipt_database, record_receipt
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.transport import DockerTransport
from newpat.experiments.workflows import Workflows


@pytest.fixture
def case():
    fixture = test_calling_review.CallingReviewTests()
    fixture.setUp()
    try:
        yield fixture
    finally:
        fixture.doCleanups()


def mixed(case, marker="DNP"):
    draft = case.draft(marker.lower(), **{marker.lower(): ["cpi"]})
    imported = next(row for row in case.tables[marker] if row["id"] == "Father")
    draft["samples"] = [s for s in draft["samples"] if s["id"] != "Father"] + [imported]
    return draft, Path(imported["path"])


@pytest.mark.parametrize("marker", ["DNP", "SNP"])
def test_counts_above_auto_limit_hashed_and_rechecked_without_hashing_large_bam(case, marker):
    draft, table = mixed(case, marker)
    bam = Path(draft["samples"][0]["path"])
    bam.write_bytes(b"synthetic alignment" * 10)
    # Exercise the same limit on small fixtures, including end-of-run verification.
    with patch.object(tracking, "HASH_LIMIT_BYTES", 32):
        run = case.stage(draft)
    data = json.loads((run / "run.json").read_bytes())
    inputs = {Path(item["path"]): item for item in data["inputs"]}
    original = table.read_bytes()
    assert inputs[table]["sha256"] == hashlib.sha256(original).hexdigest()
    assert inputs[bam]["sha256"] is None
    checked = data["input_verifications"][-1]
    assert checked["phase"] == "after_execution"
    assert checked["hashed_inputs"] == sum(row["sha256"] is not None for row in inputs.values())

    service = case.service()
    resume = service.review_calling(run.name)
    assert service.plan_preview(resume)["steps"][0]["workflow"] == "cpi"
    table.write_bytes(original.replace(b"50\t50", b"49\t51"))
    assert table.stat().st_size == len(original) and table.read_bytes() != original
    with pytest.raises(ValueError, match=table.name):
        service.plan_preview(resume)


def test_tables_only_analysis_also_records_full_counts_for_later_reuse(case):
    draft = case.draft("tables", dnp=["cpi"], snp=["cpi"])
    prepared = prepare_analysis(draft, case.layout)
    runner = DockerComposeRunner(case.layout, dry_run=True, transport=DockerTransport(dry_run=True))
    with patch.object(tracking, "HASH_LIMIT_BYTES", 32):
        run = Workflows(case.layout, runner).analyze(caller="tables", analyses=[], **prepared.inputs)
    inputs = {Path(item["path"]): item for item in json.loads((run / "run.json").read_bytes())["inputs"]}
    for row in draft["samples"]:
        table = Path(row["path"])
        assert inputs[table]["sha256"] == hashlib.sha256(table.read_bytes()).hexdigest()


def test_end_of_execution_detects_changed_counts_even_with_stale_file_metadata(case):
    draft, table = mixed(case)
    prepared = prepare_analysis(draft, case.layout)
    runner = DockerComposeRunner(case.layout, dry_run=True, transport=DockerTransport(dry_run=True))
    snapshot = tracking._input_snapshot
    before = snapshot(table)

    def stale_metadata(path):
        return before if path == table else snapshot(path)

    def change_during_execution(*args, **kwargs):
        table.write_bytes(table.read_bytes().replace(b"50\t50", b"49\t51"))

    with (patch.object(tracking, "HASH_LIMIT_BYTES", 32),
          patch.object(tracking, "_input_snapshot", stale_metadata),
          patch.object(runner, "run", change_during_execution),
          pytest.raises(InputValidationError, match=table.name)):
        Workflows(case.layout, runner).analyze(caller="dnp", analyses=[], **prepared.inputs)


@pytest.mark.parametrize("registered", [False, True])
def test_retargeted_table_rejected_even_with_identical_bytes(case, registered):
    draft, table = mixed(case)
    other = next(s for s in case.tables["DNP"] if s["id"] == "Mother")
    if registered:
        draft["samples"] = [s for s in draft["samples"] if s["id"] != "Mother"] + [other]
    link = case.root / "selected.tsv"
    try:
        link.symlink_to(table)
    except OSError as exc:
        pytest.skip(f"File symlinks unavailable: {exc}")
    next(s for s in draft["samples"] if s["id"] == "Father")["path"] = str(link)
    run = case.stage(draft)
    service = case.service()
    resumed = service.review_calling(run.name)
    assert service.plan_preview(resumed)["steps"]
    link.unlink()
    link.symlink_to(Path(other["path"]))
    assert link.read_bytes() == table.read_bytes()
    with pytest.raises(ValidationError, match=link.name):
        service.review_calling(run.name)


@pytest.mark.parametrize("missing", ["sha256", "input"])
def test_verified_pause_does_not_fall_back_to_size_or_filename(case, missing):
    draft, table = mixed(case)
    run = case.stage(draft)
    # Simulate the receipt of a prior version that recorded only metadata.
    metadata = json.loads((run / "run.json").read_bytes())
    metadata["run_id"] = "previous-version"
    evidence = next(row for row in metadata["inputs"] if Path(row["path"]) == table)
    if missing == "sha256":
        evidence["sha256"] = None
    else:
        metadata["inputs"].remove(evidence)
    (run / "run.json").write_text(json.dumps(metadata), encoding="utf-8")
    record_receipt(receipt_database(case.layout.data_dir), run, metadata)
    with pytest.raises(ValidationError, match=table.name):
        case.service().review_calling(run.name)


def test_resume_does_not_reintroduce_tables_from_an_inactive_branch(case):
    draft, _ = mixed(case)
    unused = case.tables["SNP"][0]
    draft["samples"].append(unused)
    run = case.stage(draft)
    Path(unused["path"]).unlink()
    resumed = case.service().review_calling(run.name)
    assert {row["kind"] for row in resumed["samples"]} == {"dnp-table"}


def test_imported_regional_tables_are_checked_even_without_sample_rows(case):
    draft = case.draft("dnp", ["cpi"])
    fetal = maternal_draft()["fetal_sex"]
    x = case.root / "maternal-x.txt"
    x.write_bytes(Path(fetal["x"]).read_bytes())
    draft["fetal_sex"] = {**fetal, "id": "Other", "x": str(x)}
    with patch.object(tracking, "HASH_LIMIT_BYTES", 32):
        run = case.stage(draft)
    service = case.service()
    assert service.review_calling(run.name)["fetal_sex"]["x"] == str(x)
    followup = service.run_prepare(run.name, "fetal-sex")
    assert not followup["samples"] and followup["calling_source"]["run_id"] == run.name
    assert service.plan_preview(followup)["steps"][0]["workflow"] == "fetal-sex"
    x.write_bytes(x.read_bytes() + b"\n")
    with pytest.raises(ValueError, match=x.name):
        service.review_calling(run.name)
    with pytest.raises(ValueError, match=x.name):
        service.plan_preview(followup)
