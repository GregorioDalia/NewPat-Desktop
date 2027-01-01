"""A selection from one experiment stays ordered, complete and in a single export."""
import base64
import http.client
import io
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from newpat.errors import ValidationError
from newpat.desktop.analysis_report import report_cases
from newpat.desktop.report_bundle import build_bundle, selected_ids
from newpat.desktop.results import ResultsStore
from newpat.experiments.result_receipts import receipt_database, record_receipt
from test_gui_app import app
from test_gui_results import artifact, make_run, table, validation, write_json


def test_bundle_resolves_selection_once_and_keeps_the_same_case_order_in_both_formats(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    table(run / "output/contamination_summary.txt",
          ["individuo", "informative_sites", "mean_contamination"],
          [["first", "3", "0"], ["second", "0", "NA"]])
    store = ResultsStore(tmp_path, language="en")
    ids = [case["id"] for case in reversed(report_cases(store, "example"))]
    calls = Mock(wraps=store.report_snapshot)
    monkeypatch.setattr(store, "report_snapshot", calls)
    bundle = build_bundle(store, "example", ids, "combined")
    calls.assert_called_once_with("example")
    for name in ("results", "summary_results"):
        assert [row["case_id"] for row in bundle[name]] == ids
        assert [row["outcome_category"] for row in bundle[name]] == ["nonassessable", "descriptive"]
    assert bundle["results"][0]["result_basis"] and "result_basis" not in bundle["summary_results"][0]
    with pytest.raises(ValidationError, match="selection changed"):
        build_bundle(store, "example", [ids[1], "0" * 64], "detailed")


@pytest.mark.parametrize("language", ["en", "it"])
@pytest.mark.parametrize("limit", ["rows", "bytes"])
def test_detailed_pdf_rejects_partial_postnatal_tables_across_trios_but_summary_remains_available(
        tmp_path, monkeypatch, language, limit):
    from newpat.desktop import analysis_report

    run = make_run(tmp_path, "cpin", marker="SNP")
    summary = "output/Summary_Postnatal_CPI.txt"
    table(run / summary, ["Trio", "Marker_type", "CPI", "Log10_CPI", "N_sites", "Mismatch_probability"],
          [[name, "SNP", 1, 0, 5, "0.001"] for name in ("first", "second")])
    trios = []
    for name in ("first", "second"):
        site = f"output/{name}_sites.txt"
        table(run / site, ["chr", "pos", "Status", "Paternity_Index"],
              [["chr1", i, "eligible", 1] for i in range(1, 6)])
        trios.append({"trio": name, "native_trio": name, "sites": artifact(run, site)})
    validation(run, "cpin", {"summary": artifact(run, summary), "cpin-trios": trios})
    store = ResultsStore(tmp_path, language=language)
    ids = [case["id"] for case in report_cases(store, "example")]
    assert len(ids) == 2
    if limit == "rows":
        monkeypatch.setattr(analysis_report, "_MAX_POSTNATAL_ROWS", 9)
    else:
        monkeypatch.setattr(analysis_report, "_MAX_POSTNATAL_BYTES", (run / site).stat().st_size)
    for kind in ("detailed", "combined"):
        with pytest.raises(ValidationError, match="summary PDF" if language == "en" else "PDF sintetico"):
            build_bundle(store, "example", ids, kind)
        single = build_bundle(store, "example", ids[:1], kind)
        assert len(single["results"][0]["table"]["rows"]) == 5
    monkeypatch.setattr(store, "report_table", Mock(side_effect=AssertionError("Summary read a site table")))
    summary = build_bundle(store, "example", ids, "summary")
    assert len(summary["results"]) == 2 and all(r["table"] is None for r in summary["results"])


@pytest.mark.parametrize("ids", [[], ["0" * 64] * 2, ["not a case"], None, ["a" * 64, []]])
def test_invalid_selection_is_rejected_before_rendering(ids):
    with pytest.raises(ValidationError):
        selected_ids({"case_ids": ids}, english=True)


def contamination_archive(tmp_path, *, sealed=True, record_site_digest=True):
    run = make_run(tmp_path / "runs", marker="SNP")
    summary = "output/contamination_summary.txt"
    detail = "output/contamination_A.txt"
    table(run / summary, ["individuo", "informative_sites", "mean_contamination"], [["A", 600, "0.02"]])
    table(run / detail, ["chr", "pos", "contamination", "note"],
          (["chr1", i, "0.02", "two lines\nwith a tab\there"] for i in range(1, 601)))
    site_file = artifact(run, detail, sample="A", native_name="A")
    if not record_site_digest:
        del site_file["sha256"]
    validation(run, "contamination", {"summary": artifact(run, summary), "tables": [site_file]})
    if sealed:
        metadata = json.loads((run / "run.json").read_bytes())
        metadata.update(result_receipt=1, run_id="sealed-contamination")
        write_json(run / "run.json", metadata)
        record_receipt(receipt_database(tmp_path), run, metadata)
    store = ResultsStore(run.parent, language="en", data_dir=tmp_path)
    (case,) = report_cases(store, "example")
    return store, case["id"], run / detail


def test_detailed_export_reads_sites_once_after_the_archive_integrity_check(tmp_path, monkeypatch):
    store, case_id, detail = contamination_archive(tmp_path)
    reads = []
    original_open = Path.open

    def observe(path, mode="r", *args, **kwargs):
        if path == detail:
            reads.append(mode)
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    (report,) = build_bundle(store, "example", [case_id], "detailed")["results"]
    assert reads == ["rb", "rb"]
    assert report["table"]["rows"] == [["chr1", str(i), "2 %"] for i in range(1, 9)]
    assert report["table"]["note"] == "Rows shown: 8 of 600."


@pytest.mark.parametrize("change", ["last row", "incomplete last row", "removed"])
def test_sealed_detail_change_after_case_selection_blocks_export(tmp_path, monkeypatch, change):
    store, case_id, detail = contamination_archive(tmp_path)
    file_id = next(item["id"] for item in store.files("example") if item["name"] == detail.name)
    store.table("example", file_id, limit=8)
    read_selected = store.report_table

    def after_selection(*args, **kwargs):
        if change == "removed":
            detail.unlink()
        else:
            prefix, last = detail.read_bytes().rsplit(b"chr1\t600\t", 1)
            detail.write_bytes(prefix + b"chr1\t600\t" +
                               (last.replace(b"0.02", b"0.03") if change == "last row" else b"0.02\r\n"))
            # A newly written inventory cannot replace the digest selected for this export.
            run = detail.parents[1]
            inventory = run / "work/scientific-validation.json"
            doc = json.loads(inventory.read_bytes())
            doc["artifacts"]["tables"][0].update(artifact(run, detail.relative_to(run).as_posix()))
            write_json(inventory, doc)
        return read_selected(*args, **kwargs)

    monkeypatch.setattr(store, "report_table", after_selection)
    with pytest.raises(ValidationError, match="unavailable" if change == "removed" else "has changed"):
        build_bundle(store, "example", [case_id], "detailed")


@pytest.mark.parametrize("sealed", [False, True])
def test_site_digest_requirement_follows_the_archive_receipt(tmp_path, sealed, monkeypatch):
    # Recreate an old receipt produced before missing per-file digests were rejected at completion.
    monkeypatch.setattr("newpat.experiments.result_receipts.completed_standalone_digest",
                        lambda run, _: hashlib.sha256((run / "work/scientific-validation.json").read_bytes()).hexdigest())
    store, case_id, _ = contamination_archive(tmp_path, sealed=sealed, record_site_digest=False)
    if sealed:
        with pytest.raises(ValidationError, match="verified digest"):
            build_bundle(store, "example", [case_id], "detailed")
    else:
        (report,) = build_bundle(store, "example", [case_id], "detailed")["results"]
        assert report["table"]["rows"][0] == ["chr1", "1", "2 %"]


@pytest.mark.parametrize("damage", ["summary", "summary_inventory", "detail", "missing_detail", "old_client"])
def test_legacy_pdf_rechecks_sources_after_the_dialog_before_replacing_an_existing_file(app, tmp_path, damage):
    store, case_id, detail = contamination_archive(tmp_path, sealed=False)
    app.service._results = lambda: store
    run = detail.parents[1]
    target = tmp_path / "report.pdf"
    target.write_bytes(b"previous PDF")
    previous_files = set(tmp_path.iterdir())

    def restore_different_files(*args):
        if damage == "missing_detail":
            detail.unlink()
        else:
            path = detail if damage == "detail" else run / "output/contamination_summary.txt"
            path.write_bytes(path.read_bytes().replace(b"0.02", b"0.03"))
            if damage == "summary_inventory":
                validation(run, "contamination", {"summary": artifact(run, "output/contamination_summary.txt")})
        return target

    app.host.save_file = restore_different_files
    params = {"run_id": "example", "case_ids": [case_id], "kind": "combined", "language": "en"}
    model = app.prepare_report(params)
    if damage == "old_client":
        params.pop("case_ids")
        params["case_id"] = case_id
    else:
        params["verification"] = model["verification"]
    with pytest.raises(ValidationError, match="changed"):
        app.save_report({**params, "data_base64": base64.b64encode(b"%PDF-1.6\n%%EOF").decode()})
    assert target.read_bytes() == b"previous PDF"
    assert set(tmp_path.iterdir()) == previous_files


@pytest.mark.parametrize("damage", [False, True])
def test_legacy_multicase_stream_binds_the_original_selection_without_requiring_archived_hashes(app, tmp_path, damage):
    run = make_run(tmp_path / "runs")
    path = run / "output/contamination_summary.txt"
    table(path, ["individuo", "informative_sites", "mean_contamination"],
          [["first", 3, "0.01"], ["second", 2, "0.02"], ["third", 1, "0.03"]])
    store = ResultsStore(run.parent, language="en")
    app.service._results = lambda: store
    first, second, third = [case["id"] for case in report_cases(store, "example")]
    params = {"run_id": "example", "kind": "summary", "language": "en"}
    model = app.prepare_report({**params, "case_ids": [second, first]})
    assert all(any("no SHA-256" in note for note in row["notes"]) for row in model["results"])
    # Another chooser must not overwrite the selection of the PDF being saved.
    app.prepare_report({**params, "case_ids": [first, third]})
    target = tmp_path / "report.pdf"

    def restore_one_row(*args):
        old = b"0.02" if damage else b"0.03"
        path.write_bytes(path.read_bytes().replace(old, b"0.04"))
        return target

    app.host.save_file = restore_one_row
    request = {**params, "selection": "combined", "verification": model["verification"]}
    pdf = b"%PDF-1.6\n%%EOF"
    if damage:
        with pytest.raises(ValidationError, match="selection changed"):
            app.save_report_stream(request, io.BytesIO(pdf))
        assert not target.exists()
    else:
        app.save_report_stream(request, io.BytesIO(pdf))
        assert target.read_bytes() == pdf


def test_large_combined_pdf_streams_through_one_native_dialog(app, tmp_path):
    app.server.start()
    pdf = b"%PDF-1.7\n" + b"x" * (3 * 1024 * 1024) + b"\n%%EOF\n"
    target = tmp_path / "selected.pdf"
    app.host.save_file = Mock(return_value=target)
    metadata = {"selection": "combined", "run_id": "run", "kind": "combined", "language": "en"}
    headers = {"Content-Type": "application/pdf", "Origin": app.server.origin,
               "X-NewPat-Report": base64.b64encode(json.dumps(metadata).encode()).decode()}

    def post(body, update=None, route="report-pdf"):
        client = http.client.HTTPConnection("127.0.0.1", app.server.httpd.server_port, timeout=8)
        try:
            client.request("POST", f"/{app.server.token}/{route}", body, {**headers, **(update or {})})
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    assert post(pdf) == (200, {"result": {"path": str(target), "name": target.name}})
    assert target.read_bytes() == pdf
    assert app.host.save_file.call_count == 1
    for body, update, status, code in (
        (b"%PDF-1.7\ntruncated", {}, 400, "pdf_incomplete"),
        (b"invalid\n%%EOF", {}, 400, "pdf_incomplete"),
        (b"x", {"Content-Type": "text/plain"}, 415, "pdf_required"),
        (b"x", {"X-NewPat-Report": "abc"}, 400, "pdf_metadata"),
        (b"x", {"X-NewPat-Report": base64.b64encode(b"{}").decode()}, 400, "pdf_metadata"),
    ):
        actual, response = post(body, update)
        assert actual == status and response["error"]["code"] == code
    # The small-report RPC shares PDF validation with the binary upload. Its
    # envelope carries application errors in a successful HTTP response.
    for encoded in (None, "invalid!", base64.b64encode(b"%PDF-1.7\ntruncated").decode()):
        request = {"id": 7, "method": "reports.save", "params": {
            "run_id": "run", "case_id": "a" * 64, "kind": "summary", "data_base64": encoded}}
        status, response = post(json.dumps(request), {"Content-Type": "application/json"}, route="api")
        assert status == 200 and response["id"] == 7 and response["error"]["code"] == "pdf_incomplete"
    assert post(b"x", {"Origin": "https://example.test"})[0] == 403
    assert target.read_bytes() == pdf and app.host.save_file.call_count == 1
