"""DNP frequency alerts must follow a single archived CPI result, even in a batch."""
import json

import pytest

from newpat.desktop.analysis_report import build_report, report_cases
from newpat.desktop.report_bundle import build_bundle
from newpat.desktop.results import ResultsStore
from newpat.errors import ValidationError
from newpat.experiments.result_receipts import receipt_database, record_receipt
from test_gui_results import artifact, make_run, table, validation, write_json


def _frequencies(run, stem, *, prenatal=False):
    name = f"output/{stem}_DNP_frequency_usage.tsv"
    headers = ["chr", "pos1", "pos2", "Ref_f.pop", "Alt_f.pop", "Frequency_delta"]
    rows = [["chr9", 126643926, 126643927, "0,93084760", "0,10332050", "+0.03416810"],
            ["chr1", 10, 11, "0.49999999", "0.50000000", "-0.00000001"]]
    if prenatal:
        headers.append("Used_at_median")
        rows[0].append("TRUE")
        rows[1].append("FALSE")
    table(run / name, headers, rows)
    return artifact(run, name, count=len(rows), **({"count_at_median": 1} if prenatal else {}))


def _settings(run, module):
    path = "output/scientific-settings.json"
    write_json(run / path, {"schema_version": 1, "workflow": module,
                            "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4}})
    return artifact(run, path)


def _prenatal_archive(root):
    run = make_run(root, "cpi")
    summary = "output/Summary_FetalFraction_CPI.csv"
    pairs, rows = [], []
    for family in ("one", "two"):
        curves = []
        for i, cutoff in enumerate(("main", "other"), 1):
            rows.append([family, cutoff, "DNP", "2", "2", 5, 5, 3, "FALSE", 2, 0])
            stem = f"{family}_panel_{i}"
            relative = f"output/curves/{stem}.tsv"
            table(run / relative, ["Iteration", "log_CPI", "N_sites_HET_child", "N_sites_HOM_child"],
                  [[1, "0", 3, 0], [2, "2", 2, 0]])
            curve = artifact(run, relative, cutoff=cutoff, prenatal_support={"median_fetal_reads": 2})
            if family == "one" and cutoff == "main":
                curve["dnp_frequency_usage"] = _frequencies(run, stem, prenatal=True)
            curves.append(curve)
        pairs.append({"pair": family, "native_pair": family, "curves": curves})
    table(run / summary, ["Pair", "Cutoff", "Marker_type", "CPI_medianFF", "Log10_CPI_medianFF",
                          "Median_fetal_fraction_percent", "N_sites_mother", "N_sites_father",
                          "Include_homozygous_child", "N_sites_HET_child", "N_sites_HOM_child"], rows)
    validation(run, "cpi", {"summary": artifact(run, summary), "settings": _settings(run, "cpi"),
                            "cpi-pairs": pairs})
    return run


@pytest.mark.parametrize("language", ["en", "it"])
def test_alert_is_limited_to_the_selected_pair_and_panel_in_both_pdf_formats(tmp_path, language):
    _prenatal_archive(tmp_path)
    store = ResultsStore(tmp_path, language=language)
    entries = store.overview("example")["modules"][0]["entries"]
    assert ["dnp_frequency_usage" in e for e in entries] == [True, False, False, False]
    recorded = entries[0]["dnp_frequency_usage"]
    assert store.table("example", recorded["file_id"])["rows"][0]["Frequency_delta"] == "+0.03416810"
    cases = report_cases(store, "example")
    ids = [case["id"] for case in cases]
    assert ids == [case["id"] for case in report_cases(ResultsStore(tmp_path, language="en"), "example")]
    batch = build_bundle(store, "example", ids, "combined")
    short, *others = batch["summary_results"]
    detail, *other_details = batch["results"]
    assert not any("REF + ALT" in json.dumps(case) for case in [*others, *other_details])
    assert short["table"] is None and "tables" not in short
    alert = short["facts"][-1]
    assert "REF + ALT ≠ 1" in alert["label"] and alert in detail["metrics"]
    assert alert["value"] == ("1 alla mediana · 1 solo ad altre soglie" if language == "it" else
                              "1 at median · 1 only at other thresholds")
    assert detail["tables"][0] == detail["table"]  # Keep the existing curve.
    audit = detail["tables"][-1]
    assert audit["rows"][0][:3] == ["chr9", "126643926", "126643927"]
    assert audit["rows"][0][3:] == (["0,93084760", "0,10332050", "+0,03416810", "Alla mediana"]
                                   if language == "it" else
                                   ["0.93084760", "0.10332050", "+0.03416810", "At median"])
    assert audit["rows"][1][-2:] == (["-0,00000001", "Solo ad altre soglie"] if language == "it" else
                                     ["-0.00000001", "Only at other thresholds"])


@pytest.mark.parametrize("marker", ["DNP", "SNP"])
def test_postnatal_alert_belongs_only_to_the_affected_dnp_trio(tmp_path, marker):
    run = make_run(tmp_path, "cpin", marker=marker)
    summary = "output/Summary_Postnatal_CPI.txt"
    table(run / summary, ["Trio", "Marker_type", "CPI", "Log10_CPI", "N_sites", "Mismatch_probability"],
          [[name, marker, 1, 0, 2, "0.001"] for name in ("first", "second")])
    trios = []
    for name in ("first", "second"):
        site = f"output/{name}_sites.txt"
        positions = ["pos1", "pos2"] if marker == "DNP" else ["pos"]
        table(run / site, ["chr", *positions, "Status", "Paternity_Index"],
              [["chr9", 126643926, *([126643927] if marker == "DNP" else []), "eligible", 1],
               ["chr1", 10, *([11] if marker == "DNP" else []), "eligible", 1]])
        trios.append({"trio": name, "native_trio": name, "sites": artifact(run, site)})
    trios[0]["dnp_frequency_usage"] = _frequencies(run, "first")
    validation(run, "cpin", {"summary": artifact(run, summary), "settings": _settings(run, "cpin"),
                             "cpin-trios": trios})
    store = ResultsStore(tmp_path, language="en")
    first, second = report_cases(store, "example")
    for detailed in (False, True):
        report = build_report(store, "example", first["id"], detailed=detailed)
        assert "REF + ALT" not in json.dumps(build_report(store, "example", second["id"], detailed=detailed))
        if marker == "SNP":
            assert "REF + ALT" not in json.dumps(report)
            continue
        assert report["facts"][-1] == {"label": "Loci used with REF + ALT ≠ 1", "value": "2"}
        if detailed:
            sites, audit = report["tables"]
            assert sites["columns"][-1] == "Site Paternity Index"
            assert len(audit["columns"]) == 6 and len(audit["rows"]) == 2
            assert audit["rows"][-1][-1] == "-0.00000001"


def test_frequency_audit_is_never_partial_or_silently_read_after_changes(tmp_path, monkeypatch):
    run = _prenatal_archive(tmp_path / "runs")
    metadata = json.loads((run / "run.json").read_bytes())
    metadata.update(result_receipt=1, run_id="sealed-usage")
    write_json(run / "run.json", metadata)
    record_receipt(receipt_database(tmp_path), run, metadata)
    store = ResultsStore(run.parent, language="en", data_dir=tmp_path)
    case = report_cases(store, "example")[0]["id"]
    monkeypatch.setattr("newpat.desktop.analysis_report._MAX_FREQUENCY_ROWS", 1)
    with pytest.raises(ValidationError, match="frequency differences"):
        build_report(store, "example", case, detailed=True)
    assert "REF + ALT" in build_report(store, "example", case)["facts"][-1]["label"]
    audit = next((run / "output").glob("*_DNP_frequency_usage.tsv"))
    audit.write_text(audit.read_text().replace("+0.03416810", "+0.13416810"))
    for detailed in (False, True):
        with pytest.raises(ValueError, match="Integrity verification failed"):
            build_report(store, "example", case, detailed=detailed)
