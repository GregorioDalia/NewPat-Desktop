import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from newpat.desktop.analysis_report import report_case_options
from newpat.desktop.report_bundle import build_bundle
from newpat.desktop.results import ResultsStore
from newpat.errors import RuntimeExecutionError, ValidationError
from newpat.experiments.result_receipts import check_receipt, receipt_database, record_receipt
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.transport import DockerTransport
from test_gui_results import artifact, make_run, table, validation, write_json


def sealed_run(tmp_path):
    run = make_run(tmp_path / "runs", "contamination")
    summary = "output/contamination_summary.txt"
    details = "output/contamination_one.txt"
    table(run / summary, ["individuo", "informative_sites", "mean_contamination", "sd_contamination"],
          [["one", "2", "0.025", "0.001"]])
    table(run / details, ["chr", "pos", "contamination"], [["chr1", "10", "0.025"]])
    validation(run, "contamination", {"summary": artifact(run, summary), "sites": artifact(run, details)})
    metadata = json.loads((run / "run.json").read_text())
    metadata["run_id"] = "94f1e5396c5e40d69889d46abe329865"
    runner = DockerComposeRunner(SimpleNamespace(data_dir=tmp_path / "data"), dry_run=True,
                                 transport=DockerTransport(dry_run=True))
    runner._bundled_workflow = "contamination"
    runner._finalize_status(SimpleNamespace(data=metadata, run_dir=run), "succeeded")
    write_json(run / "run.json", metadata)
    return run, ResultsStore(run.parent, language="en", data_dir=tmp_path / "data"), summary, details


@pytest.mark.parametrize("damage", ["detail", "missing", "substituted", "identity", "inputs", "downgrade", "receipt"])
def test_report_rechecks_the_completed_inventory(tmp_path, damage):
    run, store, summary, details = sealed_run(tmp_path)
    case, = report_case_options(store, "example")["cases"]
    assert build_bundle(store, "example", [case["id"]], "summary")["results"]
    if damage == "missing":
        (run / details).unlink()
    elif damage == "receipt":
        store.receipts.unlink()
    elif damage in {"identity", "inputs", "downgrade"}:
        metadata = json.loads((run / "run.json").read_text())
        if damage == "identity":
            metadata["parameters"]["sample_mapping"] = []
        elif damage == "inputs":
            metadata["inputs"] = [{"path": "unrelated.bam"}]
        else:
            del metadata["result_receipt"]
            del metadata["run_id"]
        write_json(run / "run.json", metadata)
    else:
        (run / details).write_text("chr\tpos\tcontamination\nchr1\t10\t0.999\n")
        if damage == "substituted":
            validation(run, "contamination", {"summary": artifact(run, summary), "sites": artifact(run, details)})
    assert any(w["code"] == "archive.integrity" for w in store.get_run("example")["warnings"])
    overview = store.overview("example")
    group, = overview["modules"]
    assert group["entries"] == [] and group["files"]
    assert any("original files" in message for message in group["warnings"])
    assert any(w["code"] == "archive.integrity" for w in overview["warnings"])
    options = report_case_options(store, "example")
    assert options["cases"] == [] and any("Report blocked" in m for m in options["notes"])
    with pytest.raises(ValidationError, match="rerun"):
        build_bundle(store, "example", [case["id"]], "detailed")


def test_copied_archive_uses_original_receipt_and_reports_missing_receipt_elsewhere(tmp_path):
    run, store, _, _ = sealed_run(tmp_path)
    target = tmp_path / "moved" / "copy"
    shutil.copytree(run, target)
    local = ResultsStore(target.parent, data_dir=tmp_path / "data")
    assert report_case_options(local, target.name)["cases"]
    foreign = ResultsStore(target.parent, data_dir=tmp_path / "other-installation")
    assert not report_case_options(foreign, target.name)["cases"]


@pytest.mark.parametrize("event", ["removed", "replaced"])
def test_inventory_change_inside_receipt_transaction_rolls_back(tmp_path, monkeypatch, event):
    run, store, _, _ = sealed_run(tmp_path)
    original = json.loads((run / "run.json").read_bytes())
    second = tmp_path / "second"
    shutil.copytree(run, second)
    metadata = dict(original, run_id="different-experiment")
    write_json(second / "run.json", metadata)
    inventory = second / "work/scientific-validation.json"
    saved = inventory.read_bytes()
    connect = sqlite3.connect

    class ConcurrentChange(sqlite3.Connection):
        def execute(self, sql, *args):
            cursor = super().execute(sql, *args)
            if self.in_transaction and cursor.rowcount == 1:
                # Inject the exact interleaving, without relying on process timing.
                if event == "removed":
                    inventory.unlink()
                else:
                    replacement = inventory.with_suffix(".new")
                    replacement.write_bytes(saved + b"\n")
                    replacement.replace(inventory)
            return cursor

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", lambda path: connect(path, factory=ConcurrentChange))
        with pytest.raises(RuntimeExecutionError) as error:
            record_receipt(store.receipts, second, metadata)
        assert error.value.code == "unverified"
    with closing(connect(store.receipts)) as db:
        assert db.execute("SELECT id FROM receipts").fetchall() == [(original["run_id"],)]
    assert check_receipt(store.receipts, run, original) == (True, None)
    assert check_receipt(store.receipts, second, metadata) == (True, "receipt")
    inventory.write_bytes(saved)
    record_receipt(store.receipts, second, metadata)
    assert check_receipt(store.receipts, second, metadata) == (True, None)


@pytest.mark.parametrize("change", ["mount", "status", "input_error", "corrupt_db"])
def test_gui_rechecks_integrity_when_exporting_an_already_selected_report(tmp_path, change):
    run, store, _, _ = sealed_run(tmp_path)
    case, = report_case_options(store, "example")["cases"]
    selection = [case["id"]]
    assert build_bundle(store, "example", selection, "summary")["results"]
    if change == "corrupt_db":
        store.receipts.write_bytes(b"damaged")
    else:
        metadata = json.loads((run / "run.json").read_bytes())
        if change == "mount":
            metadata["input_mounts"] = {"/workspace/inputs/sample.bam": "/unrelated.bam"}
        elif change == "status":
            metadata["status"] = "failed"
        else:
            metadata["input_verification_error"] = {"code": "input_changed"}
        write_json(run / "run.json", metadata)
    assert not report_case_options(store, "example")["cases"]
    with pytest.raises(ValidationError):
        build_bundle(store, "example", selection, "summary")


@pytest.mark.parametrize("version", [1, 2])
def test_legacy_receipts_accept_original_bytes_but_never_a_contradictory_outcome(tmp_path, version):
    run, store, _, _ = sealed_run(tmp_path)
    metadata = json.loads((run / "run.json").read_bytes())
    # Construct the historical record independently of the current identity helper.
    fields = ["run_id", "workflow", "started_at", "parameters", "source", "inputs"]
    if version == 2:
        fields.extend(["status", "error"])
    raw = json.dumps({k: metadata.get(k) for k in fields}, ensure_ascii=False,
                     sort_keys=True, separators=(",", ":")).encode()
    identity = ("" if version == 1 else "v2:") + hashlib.sha256(raw).hexdigest()
    with closing(sqlite3.connect(store.receipts)) as db, db:
        db.execute("UPDATE receipts SET identity=? WHERE id=?", (identity, metadata["run_id"]))
    inventory = "work/scientific-validation.json"
    verified = {}
    assert check_receipt(store.receipts, run, metadata, verified=verified) == (True, None)
    assert verified == {inventory: hashlib.sha256((run / inventory).read_bytes()).hexdigest()}
    inconsistent = dict(metadata, error={"code": "interrupted"})
    assert check_receipt(store.receipts, run, inconsistent) == (True, "run.json")
    with pytest.raises(RuntimeExecutionError) as error:
        record_receipt(store.receipts, run, inconsistent)
    assert error.value.code == "unverified"
    assert report_case_options(store, "example")["cases"]


def test_record_of_partial_output_does_not_authorize_a_promoted_success(tmp_path):
    run, store, _, _ = sealed_run(tmp_path)
    metadata = json.loads((run / "run.json").read_bytes())
    partial = dict(metadata, run_id="partial", status="failed", error={"code": "interrupted"})
    record_receipt(store.receipts, run, partial)
    assert check_receipt(store.receipts, run, partial) == (True, None)
    promoted = dict(partial, status="succeeded", error=None)
    assert check_receipt(store.receipts, run, promoted) == (True, "run.json")
    write_json(run / "run.json", promoted)
    assert not report_case_options(store, "example")["cases"]


def test_removing_an_input_warning_cannot_revalidate_a_partial_archive(tmp_path):
    run, store, _, _ = sealed_run(tmp_path)
    original = json.loads((run / "run.json").read_bytes())
    partial = dict(original, run_id="interrupted", status="failed", error={"code": "interrupted"},
                   input_verification_error={"code": "input_unavailable"})
    record_receipt(store.receipts, run, partial)
    assert check_receipt(store.receipts, run, partial) == (True, "inputs")
    del partial["input_verification_error"]
    assert check_receipt(store.receipts, run, partial) == (True, "run.json")
    assert check_receipt(store.receipts, run, original) == (True, None)


def test_corrupt_receipt_identity_never_supplies_an_export_digest(tmp_path):
    run, store, _, _ = sealed_run(tmp_path)
    metadata = json.loads((run / "run.json").read_bytes())
    with closing(sqlite3.connect(store.receipts)) as db, db:
        db.execute("UPDATE receipts SET identity=CAST(identity AS BLOB)")
    verified = {}
    assert check_receipt(store.receipts, run, metadata, verified=verified) == (True, "run.json")
    assert not verified
    assert not report_case_options(store, "example")["cases"]


def test_overview_rechecks_receipt_even_if_summary_and_inventory_were_replaced_together(tmp_path):
    run = make_run(tmp_path / "runs", "cpin", marker="SNP")
    settings, summary = "output/scientific-settings.json", "output/Summary_Postnatal_CPI.txt"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpin",
                                "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4}})

    def replace_results(value, log_value):
        table(run / summary, ["Trio", "CPI", "Log10_CPI", "N_sites", "Mismatch_probability"],
              [["family", value, log_value, 130, "0.001"]])
        validation(run, "cpin", {"summary": artifact(run, summary), "settings": artifact(run, settings)})

    replace_results("0.000001", "-6")
    metadata = json.loads((run / "run.json").read_bytes())
    metadata.update(result_receipt=1, run_id="sealed-CPIN")
    write_json(run / "run.json", metadata)
    record_receipt(receipt_database(tmp_path), run, metadata)
    store = ResultsStore(run.parent, language="en", data_dir=tmp_path)
    entry, = store.overview("example")["modules"][0]["entries"]
    assert entry["summary"]["conclusion"]["category"] == "unfavorable"
    replace_results("1000000", "6")
    overview = store.overview("example", "cpin", "SNP")
    group, = overview["modules"]
    assert not group["entries"] and group["warnings"]
    assert summary in {item["relative_path"] for item in group["files"]}
    assert "conclusion" not in json.dumps(overview) and "guide_band" not in json.dumps(overview)
    replace_results("0.000001", "-6")
    assert store.overview("example")["modules"][0]["entries"] == [entry]


def test_active_run_waits_for_receipt_before_reporting(tmp_path):
    run, store, _, _ = sealed_run(tmp_path)
    store.receipts.unlink()
    metadata = json.loads((run / "run.json").read_text())
    metadata["status"] = "running"
    write_json(run / "run.json", metadata)
    warning, = [item for item in store.get_run("example")["warnings"] if item["code"] == "archive.integrity"]
    assert warning["pending"] and "final result verification" in warning["message"]
    overview = store.overview("example")
    group, = overview["modules"]
    assert not group["entries"] and group["files"] and warning in overview["warnings"]
    assert not report_case_options(store, "example")["cases"]


def test_valid_receipt_does_not_authorize_an_unlisted_summary(tmp_path):
    run = make_run(tmp_path / "runs", "contamination")
    detail, summary = "output/contamination_one.txt", "output/contamination_summary.txt"
    table(run / detail, ["chr", "pos", "contamination"], [["chr1", "10", "0.025"]])
    validation(run, "contamination", {"sites": artifact(run, detail)})
    metadata = json.loads((run / "run.json").read_bytes())
    metadata.update(result_receipt=1, run_id="sealed-without-summary")
    write_json(run / "run.json", metadata)
    record_receipt(receipt_database(tmp_path), run, metadata)
    table(run / summary, ["individuo", "informative_sites", "mean_contamination"], [["one", "2", "0.555"]])
    store = ResultsStore(run.parent, language="en", data_dir=tmp_path)
    group, = store.overview("example")["modules"]
    assert not group["entries"] and any("verified inventory" in warning for warning in group["warnings"])
    assert summary in {item["relative_path"] for item in group["files"]}


def test_caller_counts_respect_existing_archive_digest_on_every_view(tmp_path):
    run = make_run(tmp_path, "snp-call", marker="SNP")
    source = "output/SNPcall_output.txt"
    table(run / source, ["chr", "pos", "GT", "total_count"], [["chr1", "10", "0/0", "7"]])
    validation(run, "snp-call", {"snp-tables": [artifact(run, source)]})
    store = ResultsStore(tmp_path, language="en")
    assert report_case_options(store, "example")["cases"]
    table(run / source, ["chr", "pos", "GT", "total_count"], [["chr1", "10", "1/1", "7"]])
    assert not report_case_options(store, "example")["cases"]


@pytest.mark.parametrize("damage", ["missing", "truncated", "permission", "failed", "workflow", "schema",
                                    "empty", "no_table", "missing_output", "changed_output", "linked_path",
                                    "bad_digest", "nested", "control", "no_database"])
def test_standalone_inventory_checked_before_success_and_sealed_from_one_read(tmp_path, damage, monkeypatch):
    run = make_run(tmp_path / "runs", "snp-call", marker="SNP")
    source = "output/SNPcall_output.txt"
    table(run / source, ["chr", "pos", "GT", "total_count"], [["chr1", "10", "0/0", "7"]])
    entry = artifact(run, source)
    artifacts = {"snp-tables": [entry], "snp-summary": {"table": entry.copy()}}
    document = {"schema_version": 1, "workflow": "snp-call", "status": "validated", "artifacts": artifacts}
    inventory = run / "work/scientific-validation.json"
    if damage == "failed":
        document["status"] = "failed"
    elif damage == "workflow":
        document["workflow"] = "dnp-call"
    elif damage == "schema":
        document["schema_version"] = True
    elif damage == "empty":
        artifacts.clear()
    elif damage == "no_table":
        del artifacts["snp-tables"]
    elif damage == "missing_output":
        (run / source).unlink()
    elif damage == "changed_output":
        (run / source).write_bytes(b"changed")
    elif damage == "linked_path":
        entry["path"] = "output/../output/SNPcall_output.txt"
    elif damage == "bad_digest":
        del entry["sha256"]
    elif damage == "nested":
        artifacts["snp-summary"]["table"]["sha256"] = "0" * 64
    elif damage == "no_database":
        receipt_database(tmp_path).parent.write_bytes(b"block")
    write_json(inventory, document)
    if damage == "truncated":
        inventory.write_bytes(b"{")
    elif damage == "missing":
        inventory.unlink()

    metadata = json.loads((run / "run.json").read_bytes())
    metadata.update(run_id="standalone")
    runner = DockerComposeRunner(SimpleNamespace(data_dir=tmp_path), transport=DockerTransport())
    runner._bundled_workflow = "snp-call"
    record = SimpleNamespace(run_dir=run, data=metadata)
    reads = []
    original = Path.open

    def observe(path, *args, **kwargs):
        if path == inventory:
            if damage == "permission":
                raise PermissionError("offline")
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    db = receipt_database(tmp_path)
    if damage in ("control", "no_database"):
        runner._finalize_status(record, "succeeded")
        assert metadata["status"] == "succeeded" and reads == [inventory]
        assert check_receipt(db, run, metadata) == (True, None if damage == "control" else "receipt")
    else:
        with pytest.raises(RuntimeExecutionError) as failure:
            runner._finalize_status(record, "succeeded")
        assert failure.value.code == "unverified"
        metadata["error"] = {"code": failure.value.code}
        runner._finalize_status(record, "failed")
        assert metadata["status"] == "failed"
        assert check_receipt(db, run, metadata) == (True, "receipt")


@pytest.mark.parametrize("damage", ["control", "changed_curve", "missing_curve", "wrong_label",
                                    "missing_pair", "missing_summary", "missing_sites", "missing_het",
                                    "missing_index", "changed_during_verification"])
def test_workflow_receipt_requires_planned_pairs_panels_and_nested_files(tmp_path, damage, monkeypatch):
    from newpat.experiments.tracking import read_run_status
    from test_workflow_five_modules import plan_for

    run = make_run(tmp_path / "runs", "analysis")
    root = run / "output/workflow"
    plan = plan_for("SNP", called=False)
    plan.pop("presentation")
    step = plan["steps"][1]
    plan["steps"] = [step]
    labels = ["First", "Second"]
    step["inputs"]["cutoffs"] = [{"label": label, "path": f"/input/{label}.txt"} for label in labels]
    step["parameters"]["cutoff_mode"] = "named"
    metadata = json.loads((run / "run.json").read_bytes())
    metadata.update(result_receipt=1, run_id="prenatal", parameters={"plan": plan,
        "expected_steps": [{"id": step["id"], "workflow": "cpi"}],
        "sample_mapping": [{"sample_id": s["id"], "container_path": s["path"], "original_path": s["path"]}
                           for s in plan["samples"]]})

    def output(name, scope="steps/prenatal/output"):
        relative = f"{scope}/{name}"
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
        return artifact(root, relative)

    curves = [dict(output(label + ".tsv"), cutoff=label, iterations=output(label + ".csv"),
                   hom_sites=output(label + ".txt"), het_sites=output(label + "-HET.txt")) for label in labels]
    pair = {"pair": "prenatal_family", "plot": output("pair.pdf"), "curves": curves}
    artifacts = {"summary": output("summary.txt"), "combined-plot": output("plots.pdf"),
                 "cpi-pairs": [pair], "quality_warnings": [{"path": "/input/source.tsv", "row": 1}]}
    state = {"schema_version": 1, "interface": "workflow-plan-execution-v2", "status": "succeeded", "exit_code": 0,
             "presentation": {"index": output("index.html", "presentation")},
             "steps": [{"id": "prenatal", "workflow": "cpi", "status": "succeeded", "exit_code": 0,
                        "artifacts": artifacts}]}
    if damage == "changed_curve":
        (root / curves[0]["path"]).write_bytes(b"changed")
    elif damage == "missing_curve":
        curves.pop()
    elif damage == "wrong_label":
        curves[1]["cutoff"] = labels[0]
    elif damage == "missing_pair":
        artifacts["cpi-pairs"].clear()
    elif damage == "missing_summary":
        del artifacts["summary"]
    elif damage == "missing_sites":
        del curves[1]["hom_sites"]
    elif damage == "missing_het":
        del curves[1]["het_sites"]
    elif damage == "missing_index":
        (root / state["presentation"]["index"]["path"]).unlink()
    elif damage == "changed_during_verification":
        original_open = Path.open

        def remove_first_when_hashing_last(path, *args, **kwargs):
            if path == root / state["presentation"]["index"]["path"]:
                (root / curves[0]["path"]).unlink()
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", remove_first_when_hashing_last)
    inventory = root / "workflow-state.json"
    write_json(inventory, state)
    db = receipt_database(tmp_path)
    if damage != "control":
        with pytest.raises(RuntimeExecutionError) as failure:
            record_receipt(db, run, metadata)
        assert failure.value.code == "unverified"
        assert not db.exists()
        return

    reads = []
    original = Path.open

    def observe(path, *args, **kwargs):
        if path.is_relative_to(root):
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    record_receipt(db, run, metadata)
    assert len(set(reads)) == len(reads) and inventory in reads
    assert root / curves[-1]["path"] in reads
    reads.clear()
    assert read_run_status(run, metadata) == "succeeded"
    assert reads == [inventory]
