"""Exercise report selection and archived results using Letizia's two upstream examples."""
import json
from pathlib import Path
from shutil import copytree

import pytest

from newpat.desktop.analysis_report import report_cases
from newpat.desktop.report_bundle import build_bundle
from newpat.desktop.results import ResultsStore
from test_gui_results import artifact, make_run, validation, write_json


EXAMPLES = Path(__file__).parent / "fixtures/fetal_sex/outputs"


@pytest.mark.parametrize(("example", "expected", "means"), [
    ("Female_fetus", "Female", [20, 20, 0]), ("Male_fetus", "Male", [20, 2.5, 30]),
])
def test_archive_and_pdf_show_the_recorded_classification(tmp_path, example, expected, means):
    mapping = [{"sample_id": role, "biological_id": "maternal", "original_path": role + ".txt"}
               for role in ("autosomes", "x", "y")]
    run = make_run(tmp_path, "fetal-sex", mapping=mapping)
    copytree(EXAMPLES / example, run / "output", dirs_exist_ok=True)
    metadata = json.loads((run / "run.json").read_text())
    metadata["parameters"]["fetal_sex"] = {"sample_id": "maternal"}
    write_json(run / "run.json", metadata)
    store = ResultsStore(tmp_path, language="en")
    for marker in ("DNP", "SNP"):
        assert store.list_runs(marker=marker)["runs"][0]["sample_count"] == 1
        group, = store.overview("example", marker=marker)["modules"]
        assert group["marker"] == "DNP+SNP"
    case, = report_cases(store, "example")
    bundle = build_bundle(store, "example", [case["id"]], "combined")
    short, = bundle["summary_results"]
    detail, = bundle["results"]
    assert short["subject"] == "maternal"
    assert short["headline"] == "Estimated fetal sex: " + expected.lower()
    assert short["headline"] == detail["headline"]
    assert short["facts"][-1]["value"] == "10"
    assert "patern" not in json.dumps(bundle).lower()
    assert [p["y"] for p in detail["charts"][0]["points"]] == means
    assert [table["title"] for table in detail["tables"]] == [
        "Informative autosomal sites", "Informative X sites", "Chromosome Y sites"]
    assert "same maternal cell-free DNA sample" in detail["result_basis"]


@pytest.mark.parametrize("markers", [("DNP", "SNP", "SNP"), ("SNP", "DNP", "DNP")])
def test_detailed_report_uses_each_regions_coordinate_schema_and_keeps_other_regions(tmp_path, markers):
    from test_gui_results import table

    run = make_run(tmp_path, "fetal-sex")
    table(run / "output/Fetal_sex_summary.txt",
          ["Sample", "Fetal_sex", "N_A_sites", "N_X_sites", "N_Y_sites_used", "MFF_A", "MFF_X", "MFF_Y",
           "Marker_autosomes", "Marker_x", "Marker_y", "Classification_status"],
          [["Plasma", "Not classified", 1, 1, 1, 6, 2, 12, *markers, "unqualified_marker_combination"]])
    filenames = ["Autosomal_informative_sites.txt", "X_informative_sites.txt", "Y_sites.txt"]
    for name, marker, chrom in zip(filenames, markers, ("chr1", "chrX", "chrY"), strict=True):
        coords, pos = (["pos"], [14]) if marker == "SNP" else (["pos1", "pos2"], [14, 15])
        fields, reads = (["Y_reads", "Included"], [12, "TRUE"]) if chrom == "chrY" else (["fetal_reads"], [2])
        table(run / "output" / name, ["chr", *coords, *fields], [[chrom, *pos, *reads]])

    store = ResultsStore(tmp_path, language="en")
    case, = report_cases(store, "example")
    def detailed():
        result, = build_bundle(store, "example", [case["id"]], "detailed")["results"]
        return result

    report = detailed()
    assert [t["title"] for t in report["tables"]] == [
        "Informative autosomal sites", "Informative X sites", "Chromosome Y sites"]
    for panel, marker, chrom in zip(report["tables"], markers, ("chr1", "chrX", "chrY"), strict=True):
        positions = ["14"] if marker == "SNP" else ["14", "15"]
        assert panel["rows"][0][:len(positions) + 1] == [chrom, *positions]
    assert "thresholds" not in report["result_basis"]
    assert "Not classified" in report["metrics"][0]["value"]
    assert [point["y"] for point in report["charts"][0]["points"]] == [6, 2, 12]

    table(run / "output" / filenames[1], ["chr", "pos1", "fetal_reads"], [["chrX", 14, 2]])
    partial = detailed()
    assert [t["title"] for t in partial["tables"]] == ["Informative autosomal sites", "Chromosome Y sites"]
    assert any("X_informative_sites.txt" in note for note in partial["notes"])
    assert partial["charts"] == report["charts"]


def test_undetermined_missing_and_modified_results_remain_distinct(tmp_path):
    run = make_run(tmp_path, "fetal-sex")
    copytree(EXAMPLES / "Male_fetus", run / "output", dirs_exist_ok=True)
    path = run / "output/Fetal_sex_summary.txt"
    store = ResultsStore(tmp_path)
    for recorded, expected in [("Undetermined", "Sesso fetale indeterminato"), ("NA", "Risultato non disponibile")]:
        lines = path.read_text().splitlines()
        row = lines[1].split("\t")
        row[lines[0].split("\t").index("Fetal_sex")] = recorded
        path.write_text(lines[0] + "\n" + "\t".join(row) + "\n")
        case, = report_cases(store, "example")
        assert build_bundle(store, "example", [case["id"]], "summary")["results"][0]["headline"] == expected
    validation(run, "fetal-sex", {"summary": artifact(run, "output/Fetal_sex_summary.txt")})
    path.write_text(path.read_text().replace("\tNA\t", "\tM\t", 1))
    assert not report_cases(store, "example")


def test_combined_experiment_keeps_fetal_sex_and_contamination_in_one_ordered_bundle(tmp_path):
    from test_gui_results import table

    run = make_run(tmp_path, "analysis")
    roles = {"autosomes": "auto", "x": "chromX", "y": "chromY"}
    samples = [{"id": sid, "path": f"/input/{sid}.tsv", "kind": "snp-table" if role == "y" else "dnp-table"}
               for role, sid in roles.items()]
    plan_steps = [
        {"id": "cont", "workflow": "contamination",
         "inputs": {"samples": [{"sample": "auto"}], "panel": "/input/panel.tsv"}, "parameters": {}},
        {"id": "sex", "workflow": "fetal-sex", "inputs": roles, "parameters": {}},
    ]
    steps = [{"id": s["id"], "workflow": s["workflow"]} for s in plan_steps]
    metadata = json.loads((run / "run.json").read_text())
    metadata["parameters"] = {
        "plan": {"schema_version": 1, "samples": samples, "steps": plan_steps},
        "expected_steps": steps,
        "sample_mapping": [{"sample_id": s["id"], "container_path": s["path"], "original_path": s["path"],
                            "biological_id": "maternal"} for s in samples],
        "fetal_sex": {"sample_id": "maternal"},
    }
    write_json(run / "run.json", metadata)
    out = run / "output/workflow"
    write_json(out / "workflow-state.json", {"schema_version": 1, "interface": "workflow-plan-execution-v2",
               "status": "succeeded", "steps": [{**s, "status": "succeeded"} for s in steps]})
    copytree(EXAMPLES / "Male_fetus", out / "steps/sex/output")
    table(out / "steps/cont/output/contamination_summary.txt",
          ["individuo", "informative_sites", "mean_contamination"], [["auto", "2", "0.01"]])
    store = ResultsStore(tmp_path, language="en")
    cases = report_cases(store, "example")
    assert [case["module"] for case in cases] == ["contamination", "fetal-sex"]
    bundle = build_bundle(store, "example", [case["id"] for case in reversed(cases)], "combined")
    for key in ("results", "summary_results"):
        assert [row["headline"] for row in bundle[key]] == ["Estimated fetal sex: male", "Estimated mean contamination: 1 %"]


@pytest.mark.parametrize("workflow", ["fetal-sex", "analysis"])
@pytest.mark.parametrize(("markers", "label"), [
    (("SNP", "SNP", "SNP"), "SNP"),
    (("DNP", "DNP", "DNP"), "DNP"),
    (("SNP", "DNP", "SNP"), "DNP+SNP"),
    (None, "DNP+SNP"),
])
def test_archive_filters_fetal_sex_by_recorded_regional_types(tmp_path, workflow, markers, label):
    run = make_run(tmp_path, workflow)
    metadata = json.loads((run / "run.json").read_text())
    roles = ("autosomes", "x", "y")
    regional = {"region_markers": dict(zip(roles, markers, strict=True))} if markers else {}
    if workflow == "fetal-sex":
        metadata["parameters"]["fetal_sex"] = {"sample_id": "Plasma", **regional}
    else:
        samples = [{"id": role, "kind": marker.lower() + "-table", "path": f"/input/{role}.tsv"}
                   for role, marker in zip(roles, markers or ("DNP", "DNP", "SNP"), strict=True)]
        step = {"id": "sex", "workflow": "fetal-sex"}
        metadata["parameters"] = {
            "expected_steps": [step],
            "plan": {"schema_version": 1, "samples": samples,
                     "steps": [{**step, "inputs": {role: role for role in roles}, "parameters": regional}]},
            "sample_mapping": [{"sample_id": s["id"], "original_path": s["path"], "container_path": s["path"]}
                               for s in samples]}
        write_json(run / "output/workflow/workflow-state.json", {"schema_version": 1,
                   "interface": "workflow-plan-execution-v2", "status": "succeeded",
                   "steps": [{**step, "status": "succeeded"}]})
    write_json(run / "run.json", metadata)
    store = ResultsStore(tmp_path, language="en")
    record = store.get_run("example")
    assert record["markers"] == label.split("+")
    assert [s["marker"] for s in record["steps"]] == [label]
    for marker in ("DNP", "SNP"):
        assert store.list_runs(marker=marker)["total"] == int(marker in label)


def _record_fetal_settings(run, **overrides):
    from newpat_scientific.settings import normalize_settings

    settings = "output/scientific-settings.json"
    write_json(run / settings, {"schema_version": 1, "workflow": "fetal-sex",
                                "parameters": normalize_settings("fetal-sex", overrides)})
    validation(run, "fetal-sex", {"summary": artifact(run, "output/Fetal_sex_summary.txt"),
                                 "scientific-settings": artifact(run, settings)})
    return run / settings


def test_new_report_checks_informative_counts_and_included_y_without_rewriting_native_result(tmp_path):
    run = make_run(tmp_path, "fetal-sex")
    copytree(EXAMPLES / "Female_fetus", run / "output", dirs_exist_ok=True)
    original = (run / "output/Fetal_sex_summary.txt").read_bytes()
    _record_fetal_settings(run)
    store = ResultsStore(tmp_path, language="en")

    def report():
        case, = report_cases(store, "example")
        bundle = build_bundle(store, "example", [case["id"]], "combined")
        short, = bundle["summary_results"]
        detail, = bundle["results"]
        assert short["headline"] == detail["headline"]
        assert short["explanation"] == detail["explanation"]
        return detail

    detail = report()
    assert detail["headline"] == "Fetal sex cannot be assessed"
    assert "Autosomes 16 (minimum 30), X 6 (minimum 10)" in detail["explanation"]
    assert "Y included" not in detail["explanation"]  # Ten included sites, none covered.
    assert [point["y"] for point in detail["charts"][0]["points"]] == [20, 20, 0]
    entry, = store.overview("example")["modules"][0]["entries"]
    assert entry["row"]["Fetal_sex"] == entry["metrics"][0]["raw_value"] == "F"
    assert entry["metrics"][0]["value"] == entry["summary"]["metrics"][0]["value"] == "Not assessable"

    settings = _record_fetal_settings(run, min_autosomal_sites=16, min_x_sites=6)
    detail = report()
    assert detail["headline"] == "Female pattern (ratios only)"
    assert "fetal fraction percentage" in detail["explanation"]
    settings.write_text("{}")
    detail = report()
    assert detail["outcome_category"] == "nonassessable"
    assert "verified" in detail["explanation"]
    assert (run / "output/Fetal_sex_summary.txt").read_bytes() == original


@pytest.mark.parametrize("markers", [(), ("SNP", "SNP", "SNP")])
@pytest.mark.parametrize(("ratios", "expected"), [
    (("0.5", "0.1", "0.1"), "female_ratios"),
    (("0.49", "1", "2"), "male_ratios"),
    (("0", "1", "Inf"), "male_ratios"),
    (("0.5", "1", "2"), "Undetermined"),
    (("0.5", "0.100001", "0.1"), "Undetermined"),
    (("0.5", "0.1", "0.100001"), "Undetermined"),
    (("0.49", "1", "1.999"), "Undetermined"),
    (("0.49", "0.999", "2"), "Undetermined"),
    (("NA", "1", "2"), "Undetermined"),
    (("1", "0", "NA"), "Undetermined"),
])
def test_both_marker_sets_use_the_same_recorded_ratio_bounds(markers, ratios, expected):
    from newpat.desktop.fetal_interpretation import interpret_fetal
    from newpat_scientific.settings import normalize_settings

    params = normalize_settings("fetal-sex")
    row = {"N_A_sites": "30", "N_X_sites": "10", "N_Y_sites_used": "10", "MFF_A": "0.01",
           **dict(zip(("Ratio_A", "Ratio_B", "Ratio_C"), ratios, strict=True))}
    if markers:
        row.update(Marker_autosomes=markers[0], Marker_x=markers[1], Marker_y=markers[2], Fetal_sex="Not classified")
    verdict = interpret_fetal(row, params, "it")
    assert verdict["value"] == expected
    if expected == "Undetermined":
        assert verdict["title"] == "Sesso fetale indeterminato"
    else:
        assert "solo rapporti" in verdict["title"]
        assert "frazione fetale percentuale" in verdict["explanation"]
    row.update(N_Y_sites_used="9", N_Y_covered_sites="9", N_Y_sites="99")
    blocked = interpret_fetal(row, params, "it")
    assert blocked["title"] == "Sesso fetale non valutabile"
    assert "Y inclusi 9 (minimo 10)" in blocked["explanation"]


def test_snp_summary_uses_customized_thresholds_only_with_verified_complete_policy(tmp_path):
    from test_gui_results import table

    run = make_run(tmp_path, "fetal-sex")
    table(run / "output/Fetal_sex_summary.txt",
          ["Sample", "Fetal_sex", "N_A_sites", "N_X_sites", "N_Y_sites_used", "Ratio_A", "Ratio_B", "Ratio_C",
           "Marker_autosomes", "Marker_x", "Marker_y", "Classification_status"],
          [["Plasma", "Not classified", 30, 10, 10, 0.6, 0.06, 0.1, "SNP", "SNP", "SNP",
            "unqualified_marker_combination"]])
    store = ResultsStore(tmp_path, language="en")

    def conclusion():
        entry, = store.overview("example")["modules"][0]["entries"]
        assert entry["row"]["Fetal_sex"] == "Not classified"
        return entry["summary"]["conclusion"]["value"]

    _record_fetal_settings(run)
    assert conclusion() == "female_ratios"
    settings = _record_fetal_settings(run, b_female_max=0.05)
    assert conclusion() == "Undetermined"
    params = json.loads(settings.read_text())
    del params["parameters"]["min_y_sites"]
    write_json(settings, params)
    validation(run, "fetal-sex", {"summary": artifact(run, "output/Fetal_sex_summary.txt"),
                                  "scientific-settings": artifact(run, "output/scientific-settings.json")})
    assert conclusion() == "Not assessable"
