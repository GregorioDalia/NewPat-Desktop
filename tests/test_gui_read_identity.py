"""Read identity decisions belong to verified steps, samples and marker windows."""
from __future__ import annotations

import json
from types import SimpleNamespace
import zipfile

import pytest

from newpat.desktop import analysis_report
from newpat.desktop.analysis_report import build_report, report_cases
from newpat.desktop.app import DesktopApplication
from newpat.desktop.report_bundle import build_bundle
from newpat.desktop.results import ResultsStore
from newpat.errors import ValidationError
from test_gui_results import artifact, make_run, table, validation, write_json

COLUMNS = ["sample", "chr", "pos1", "pos2", "position", "reason", "action"]


def _evidence(run, rows):
    relative = "output/read_identity.tsv"
    table(run / relative, COLUMNS, rows)
    return artifact(run, relative)


def _events(sample="sample_0001", width=1):
    return [[sample, "01", first, first + width - 1, position, reason, action] for first, position, reason, action in (
        (10, 9, "repeated_qname", "exclude_marker"), (10, 10, "missing_qname", "exclude_marker"),
        (10, 11, "repeated_qname", "exclude_group"), (20, 19, "repeated_qname", "exclude_group"))]


@pytest.mark.parametrize("module,marker,width", [("dnp-call", "DNP", 2), ("snp-call", "SNP", 1)])
@pytest.mark.parametrize("lang", ["it", "en"])
def test_caller_reports_distinguish_ordinary_missing_and_excluded_markers(tmp_path, module, marker, width, lang):
    run = make_run(tmp_path, module, marker=marker)
    dnp = width == 2
    relative = "output/individual_outputs/full_output_sample_0001.txt" if dnp else "output/SNPcall_output.txt"
    table(run / relative, ["chr", *(["pos1", "pos2"] if dnp else ["pos"]), "GT", "total_count"],
          [["01", i, *([i + 1] if dnp else []), gt, depth] for i, gt, depth in (
              (10, "NA", "0"), (20, "0/0", "7"), (30, "NA", "0"))])
    count = artifact(run, relative, sample="A", **({"native_name": "sample_0001"} if dnp else {}))
    audit = _evidence(run, _events(width=width))
    validation(run, module, {"dnp-tables" if dnp else "snp-tables": [count], "read-identity": audit})
    store = ResultsStore(tmp_path, language=lang)
    case, = report_cases(store, "example")
    bundle = build_bundle(store, "example", [case["id"]], "combined")
    short, = bundle["summary_results"]
    report, = bundle["results"]
    assert case["id"][:12] in report["archive_entry"]
    assert short["facts"][-1] in report["metrics"]
    assert short["facts"][-1]["value"] == ("Siti non valutabili 1 · altri siti con gruppi omessi 1" if lang == "it"
                                             else "Unavailable sites 1 · other sites with groups omitted 1")
    assert short["table"] is None and "tables" not in short
    # A caller's zero for an excluded marker is a placeholder. A group
    # omission leaves a usable depth, and a real uncovered site stays zero.
    missing = "Non disponibile" if lang == "it" else "Unavailable"
    assert [r[-1] for r in report["table"]["rows"]] == [missing, "7", "0"]
    assert [(p["x"], p["y"]) for p in report["charts"][-1]["points"]] == [(1, 7), (2, 0)]
    assert {"label": "Osservazioni nei siti" if lang == "it" else "Read observations across sites",
            "value": missing} in report["metrics"]
    detail = report["tables"][-1]
    assert len(detail["rows"]) == 4
    assert {row[0] for row in detail["rows"]} == {"A"}
    assert detail["rows"][0][1:4] == [marker, "01:10–11" if dnp else "01:10", "9"]
    assert detail["rows"][1][4] == ("Identificativo mancante" if lang == "it" else "Missing read name")
    assert detail["rows"][-1][-1] == ("Gruppo incompleto omesso" if lang == "it" else "Incomplete group omitted")
    by_name = {f["name"]: f for f in store.files("example")}
    assert store.table("example", by_name[relative.split("/")[-1]]["id"])["rows"][0]["total_count"] == "0"
    view = store.table("example", by_name["read_identity.tsv"]["id"])
    assert view["file"]["is_read_identity"]
    assert view["columns"][0]["values"]["sample_0001"] == "A"
    assert view["columns"][-1]["values"]["exclude_group"] == detail["rows"][-1][-1]
    assert "sample_0001" not in json.dumps(detail)
    # A report prepared from an earlier decision table cannot silently change.
    _evidence(run, _events(width=width)[1:])
    with pytest.raises(ValidationError):
        build_report(store, "example", case["id"], detailed=True)
    validation(run, module, {"dnp-tables" if dnp else "snp-tables": [count],
                             "read-identity": artifact(run, audit["path"])})
    refreshed, = report_cases(store, "example")
    assert refreshed["id"] != case["id"]


def test_no_reported_depth_if_all_markers_are_excluded(tmp_path):
    run = make_run(tmp_path, "snp-call", marker="SNP")
    relative = "output/SNPcall_output.txt"
    table(run / relative, ["chr", "pos", "GT", "total_count", "read_identity"],
          [["01", "1e1", "NA", "0", "9:repeated_qname:exclude_marker|11:repeated_qname:exclude_group"]])
    decisions = _events()
    validation(run, "snp-call", {"snp-tables": [artifact(run, relative, sample="A")],
                                 "read-identity": _evidence(run, [decisions[0], decisions[2]])})
    store = ResultsStore(tmp_path, language="en")
    entry, = store.overview("example")["modules"][0]["entries"]
    assert entry["read_observations"] is None and entry["sites_with_missing_read_counts"] == 1
    case, = report_cases(store, "example")
    report = build_report(store, "example", case["id"], detailed=True)
    assert report["table"]["rows"][0][-1] == "Unavailable"
    assert report["charts"] == [report["chart"]]  # Keep the genotype chart only.
    assert "observations across sites is unavailable" in report["result_basis"]


def test_incomplete_group_alone_keeps_the_observed_depth_and_total(tmp_path):
    run = make_run(tmp_path, "snp-call", marker="SNP")
    relative = "output/SNPcall_output.txt"
    table(run / relative, ["chr", "pos", "GT", "total_count", "read_identity"],
          [["01", 20, "NA", 7, "19:repeated_qname:exclude_group"], ["01", 30, "NA", 0, "NA"]])
    validation(run, "snp-call", {"snp-tables": [artifact(run, relative, sample="A")],
                                 "read-identity": _evidence(run, _events()[-1:])})
    store = ResultsStore(tmp_path, language="en")
    case, = report_cases(store, "example")
    report = build_report(store, "example", case["id"], detailed=True)
    assert "7 observations in total" in report["result_basis"]
    assert [r[-1] for r in report["table"]["rows"]] == ["7", "0"]
    assert [p["y"] for p in report["charts"][-1]["points"]] == [7, 0]


def test_missing_dnp_binding_blocks_misattributed_decisions(tmp_path):
    run = make_run(tmp_path, "dnp-call")
    relative = "output/individual_outputs/full_output_sample_0001.txt"
    table(run / relative, ["chr", "pos1", "pos2", "GT", "total_count"], [["01", 10, 11, "NA", 0]])
    validation(run, "dnp-call", {"dnp-tables": [artifact(run, relative, sample="A")],
                                 "read-identity": _evidence(run, _events(width=2)[:1])})
    store = ResultsStore(tmp_path, language="en")
    case, = report_cases(store, "example")
    with pytest.raises(ValidationError, match="cannot be matched"):
        build_report(store, "example", case["id"])


@pytest.mark.parametrize("module", ["cpi", "cpin"])
def test_family_reports_bind_full_sample_ids_and_do_not_mix_families(tmp_path, module, monkeypatch):
    roles = ("mother", "father") if module == "cpi" else ("mother", "father", "child")
    mapping = [{"sample_id": role.title() + n, "original_path": role + n + ".txt"}
               for role in roles for n in ("1", "2")]
    run = make_run(tmp_path, module, marker="SNP", mapping=mapping)
    families = []
    code = "pair" if module == "cpi" else "trio"
    for number in ("1", "2"):
        families.append({code: f"family{number}", "native_" + code: code + number,
                         **{role: {"sample": number} for role in roles}})
    if module == "cpi":
        table(run / "output/Summary_FetalFraction_CPI.csv",
              ["Pair", "CPI_medianFF", "N_sites_mother", "N_sites_father"],
              [[code + n, 2, 5, 3] for n in ("1", "2")])
    else:
        table(run / "output/Summary_Postnatal_CPI.txt",
              ["Trio", "Marker_type", "CPI", "Log10_CPI", "N_sites", "Matching_sites",
               "Mismatching_sites", "Mismatch_probability"],
              [[code + n, "SNP", 100, 2, 3, 3, 0, "0.001"] for n in ("1", "2")])
    audit = _evidence(run, _events("Mother1") + _events("Father1")[:1])
    validation(run, module, {module + "-" + code + "s": families, "read-identity": audit})
    store = ResultsStore(tmp_path, language="en")
    cases = report_cases(store, "example")
    assert len(cases) == 2
    reads = []
    original = store.report_table

    def observe(*args, **kwargs):
        if args[1].get("is_read_identity"):
            reads.append(args[1]["id"])
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "report_table", observe)
    bundle = build_bundle(store, "example", [c["id"] for c in cases], "combined")
    one, two = bundle["results"]
    assert len(reads) == 1
    assert {r[0] for r in one["tables"][-1]["rows"]} == {"Mother1", "Father1"}
    assert one["facts"][-1]["value"] == "Unavailable sites 2 · other sites with groups omitted 1"
    assert "Read identity" not in json.dumps(two)
    monkeypatch.setattr(analysis_report, "_MAX_IDENTITY_ROWS", 4)
    with pytest.raises(ValidationError, match="20,000"):
        build_report(store, "example", cases[0]["id"], detailed=True)


def test_separate_maternal_regions_appear_in_fetal_report(tmp_path):
    run = make_run(tmp_path, "fetal-sex")
    relative = "output/Fetal_sex_summary.txt"
    table(run / relative, ["Sample", "Fetal_sex", "N_A_sites", "N_X_sites", "N_Y_sites_used",
                          "Marker_autosomes", "Marker_x", "Marker_y", "Classification_status"],
          [["Plasma", "Not classified", 1, 1, 0, "SNP", "DNP", "DNP", "unqualified_marker_combination"]])
    audit = _evidence(run, [["M_A", "1", 50, 50, 51, "repeated_qname", "exclude_marker"],
                            ["M_Y", "Y", 60, 61, 62, "missing_qname", "exclude_marker"]])
    validation(run, "fetal-sex", {"summary": artifact(run, relative), "read-identity": audit})
    store = ResultsStore(tmp_path, language="en")
    case, = report_cases(store, "example")
    detail = build_report(store, "example", case["id"], detailed=True)["tables"][-1]
    assert [r[:4] for r in detail["rows"]] == [["M_A", "SNP", "1:50", "51"], ["M_Y", "DNP", "Y:60–61", "62"]]


def test_contamination_decisions_survive_zip_and_reopen(tmp_path):
    root, restored = tmp_path / "runs", tmp_path / "restored"
    run = make_run(root)
    table(run / "output/contamination_summary.txt",
          ["individuo", "informative_sites", "mean_contamination", "sd_contamination"],
          [["native-A", 2, 0, 0], ["native-B", 2, 0, 0]])
    tables = []
    for sid in ("A", "B"):
        relative = f"output/contamination_native-{sid}.txt"
        table(run / relative, ["chr", "pos1", "pos2", "contamination"], [["chr1", 1, 2, 0]])
        tables.append(artifact(run, relative, sample=sid, native_name="native-" + sid))
    audit = _evidence(run, _events("native-B", 2))
    warning = {"code": "output.read_identity", "sample": "B", "marker": "DNP", "excluded_markers": 1,
               "partial_markers": 1, "missing_names": 1, "message": "Read identity"}
    validation(run, "contamination", {"contamination-tables": tables, "read-identity": audit}, [warning])
    store = ResultsStore(root, language="en")
    cases = report_cases(store, "example")
    assert "Read identity" not in json.dumps(build_report(store, "example", cases[0]["id"], detailed=True))
    expected = build_report(store, "example", cases[1]["id"], detailed=True)
    assert expected["tables"][-1]["rows"][0][0] == "B"
    destination = tmp_path / "export.zip"
    application = DesktopApplication.__new__(DesktopApplication)
    application.host = SimpleNamespace(save_file=lambda *_: destination)
    application.service = SimpleNamespace(_results=lambda: store)
    application.export_run({"run_id": "example"})
    with zipfile.ZipFile(destination) as exported:
        assert exported.read(audit["path"]) == (run / audit["path"]).read_bytes()
        exported.extractall(restored / "example")
    opened = ResultsStore(restored, language="en")
    assert build_report(opened, "example", cases[1]["id"], detailed=True) == expected
    assert opened.get_run("example")["warnings"][0]["code"] == "output.read_identity"
    # Register it from a different directory and confirm the warning, viewer
    # and report still identify the logical sample, despite the new run ID.
    store = ResultsStore(tmp_path / "new-runs", language="en", data_dir=tmp_path / "new-data")
    run_id, = store.register_run(restored)["imported"]
    assert run_id != "example"
    again = report_cases(store, run_id)
    selected = build_report(store, run_id, again[1]["id"], detailed=True)
    assert selected["tables"][-1] == expected["tables"][-1]
    decision, = [f for f in store.files(run_id) if f.get("is_read_identity")]
    assert store.table(run_id, decision["id"])["columns"][0]["values"]["native-B"] == "B"
    assert store.get_run(run_id)["warnings"][0]["code"] == "output.read_identity"
