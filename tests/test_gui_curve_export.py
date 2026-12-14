"""Portable CPI charts are built from the selected archived table, never client markup."""
import base64
import hashlib
import json
import re
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from newpat.desktop.app import DesktopApplication
from newpat.desktop.curve_export import curve_html
from newpat.desktop.results import ResultsStore
from newpat.errors import ValidationError
from newpat.experiments.result_receipts import receipt_database, record_receipt
from test_gui_results import artifact, file_named, make_run, table, validation, write_json


def _prenatal(tmp_path, *, sealed=True):
    run = make_run(tmp_path / "archive", "cpi")
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    relative = "output/curves/private-name_panel_1.tsv"
    headers = ["Iteration", "log_CPI", "CPI", "NotMismatch", "Mismatch", "Cutoff", "Extra",
               "N_sites_HET_child", "N_sites_HOM_child", "Log10_CPI_HOM_child"]
    rows = [[str(i), "0.1234567890123456789", "1.33", "10", "0", "Private-panel", "</script><img src=x>",
             "8", "2", "-0.4567890123456789"]
            for i in range(2, 1007)]
    rows[-1][1:3] = ["NA", "Inf"]
    table(run / relative, headers, rows)
    curve = artifact(run, relative, cutoff="Private-panel", prenatal_support={"median_fetal_reads": 1003})
    validation(run, "cpi", {"cpi-pairs": [{"pair": "Family", "native_pair": "private-name", "curves": [curve]}]})
    if sealed:
        meta.update(result_receipt=1, run_id="verified-run")
        write_json(run / "run.json", meta)
        record_receipt(receipt_database(tmp_path), run, meta)
    return run / relative


def _chart(path):
    html = path.read_text(encoding="utf-8")
    script, = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert f"default-src 'none'; script-src 'sha256-{digest}'" in html
    assert "<script src=" not in html and "fetch(" not in html and "../api" not in html
    payload, = re.findall(r'<script type="application/json" id="curve-data">(.*?)</script>', html)
    return json.loads(payload)


@pytest.fixture
def application(tmp_path):
    store = ResultsStore(tmp_path / "archive", data_dir=tmp_path, language="en")
    host = SimpleNamespace(save_file=Mock(return_value=tmp_path / "chart.html"))
    app = DesktopApplication(host=host, service=SimpleNamespace(_results=lambda: store))
    yield app, store
    app.server.close()


def test_export_prenatal_curve_saves_all_pages_without_names_or_paths(application, tmp_path):
    app, store = application
    source = _prenatal(tmp_path)
    original = source.read_bytes()
    file_id = file_named(store, source.name)["id"]
    result = app.call("curves.export", {"run_id": "example", "file_id": file_id})
    destination = tmp_path / "chart.html"
    assert result == {"path": str(destination.resolve()), "name": destination.name}
    assert app.host.save_file.call_args.args[1] == f"NewPat_CPI_{file_id[:12]}.html"
    assert source.read_bytes() == original
    html = destination.read_text(encoding="utf-8")
    assert '<html lang="en">' in html and "Prenatal CPI · DNP" in html
    assert all(s not in html for s in ("private-name", "Private-panel", "<img src=x>", str(tmp_path), app.server.token))
    data = _chart(destination)
    assert not data["legacy"]
    assert data["table"]["file"] == {"id": "chart", "median_fetal_reads": 1003}
    rows = data["table"]["rows"]
    assert len(rows) == 1005 and rows[-1]["Iteration"] == "1006"
    assert rows[-1]["log_CPI"] == "NA" and rows[-1]["CPI"] == "Inf"
    assert rows[0]["log_CPI"] == "0.1234567890123456789"
    assert rows[0]["N_sites_HET_child"] == "8" and rows[0]["N_sites_HOM_child"] == "2"
    assert rows[0]["Log10_CPI_HOM_child"] == "-0.4567890123456789"


@pytest.mark.parametrize("language,expected", [("it", "solo per le curve del CPI prenatale"),
                                                ("en", "only for prenatal CPI curves")])
def test_legacy_postnatal_intervals_are_tables_only(application, tmp_path, language, expected):
    app, store = application
    store.language = language
    run = make_run(store.root, "cpin", marker="SNP")
    source = run / "output/curves/family_curve.tsv"
    columns = ["Min_child_reads", "Through_min_child_reads", "Log10_CPI", "Matching_sites", "Mismatching_sites"]
    row = ["2", "10000", "-3.33278849686833", "3", "1"]
    table(source, columns, [row])
    file_id = file_named(store, source.name)["id"]
    with pytest.raises(ValidationError, match=expected):
        app.call("curves.export", {"run_id": "example", "file_id": file_id})
    app.host.save_file.assert_not_called()
    with pytest.raises(ValidationError, match=expected):
        curve_html(store, "example", file_id)
    assert not (tmp_path / "chart.html").exists()
    assert store.table("example", file_id)["rows"] == [dict(zip(columns, row))]


def test_unverified_legacy_median_is_omitted_in_desktop_and_html(application, tmp_path):
    app, store = application
    source = _prenatal(tmp_path, sealed=False)
    record = store.root / "example/work/scientific-validation.json"
    content = json.loads(record.read_text(encoding="utf-8"))
    del content["artifacts"]["cpi-pairs"][0]["curves"][0]["sha256"]
    write_json(record, content)
    params = {"run_id": "example", "file_id": file_named(store, source.name)["id"]}
    assert "median_fetal_reads" not in store.curve(**params)["file"]
    app.call("curves.export", params)
    chart = _chart(tmp_path / "chart.html")
    assert chart["legacy"] and "median_fetal_reads" not in chart["table"]["file"]


def test_export_rejects_changes_during_dialog_and_protects_destinations(application, tmp_path):
    app, store = application
    source = _prenatal(tmp_path)
    params = {"run_id": "example", "file_id": file_named(store, source.name)["id"]}
    save = app.host.save_file
    with pytest.raises(ValidationError):
        app.call("curves.export", {**params, "html": "<script>alert(1)</script>"})
    save.assert_not_called()
    save.return_value = None
    assert app.call("curves.export", params) == {"cancelled": True}
    for path in (tmp_path / "wrong.cmd", store.root / "other.html", source.with_suffix(".html")):
        save.return_value = path
        with pytest.raises(ValidationError):
            app.call("curves.export", params)
        assert not path.exists()
    destination = tmp_path / "chart.html"
    destination.write_text("before")

    def change_file(*_):
        source.write_bytes(source.read_bytes().replace(b"1.33", b"2.55"))
        return destination

    save.side_effect = change_file
    with pytest.raises(ValidationError, match="Integrity"):
        app.call("curves.export", params)
    with pytest.raises(ValueError, match="changed"):
        store.curve(**params)
    assert destination.read_text() == "before"


def test_incomplete_or_unexpected_table_cannot_be_exported(application, tmp_path):
    app, store = application
    source = _prenatal(tmp_path, sealed=False)
    (store.root / "example/work/scientific-validation.json").unlink()
    params = {"run_id": "example", "file_id": file_named(store, source.name)["id"]}
    table(source, ["Iteration", "log_CPI"], [["1", "3"]])
    with pytest.raises(ValidationError, match="both site counts"):
        app.call("curves.export", params)
    table(source, ["Iteration", "log_CPI", "NotMismatch", "Mismatch"], [["1", "</script><img src=x>", "3", "0"]])
    with pytest.raises(ValidationError, match="non-numeric"):
        app.call("curves.export", params)
    assert not (tmp_path / "chart.html").exists()
