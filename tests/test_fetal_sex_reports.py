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
def test_legacy_archive_and_pdf_show_the_recorded_classification(tmp_path, example, expected, means):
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


@pytest.mark.parametrize("markers", [("DNP", "SNP", "SNP"), ("SNP", "DNP", "DNP"), ("SNP", "SNP", "SNP")])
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
    if markers == ("SNP", "SNP", "SNP"):
        assert "no fetal fraction thresholds" in report["explanation"]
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


_AUTOSOMES = "output/Autosomal_informative_sites.txt"


def _autosomal_counts(run, marker, counts):
    from test_gui_results import table

    coords = ["pos"] if marker == "SNP" else ["pos1", "pos2"]
    table(run / _AUTOSOMES,
          ["chr", *coords, "N_REF", "N_ALT", "fetal_reads", "fetal_percent", "N_Other", "total_count"],
          [["chr1", *range(2 * i, 2 * i + len(coords)), ref, alt, fetal, "0.00", 9, ref + alt + 9]
           for i, (ref, alt, fetal) in enumerate(counts, 1)])
    return {"relative_path": _AUTOSOMES, "recorded_sha256": artifact(run, _AUTOSOMES)["sha256"]}


def _record_fetal_settings(run, **overrides):
    from newpat_scientific.settings import normalize_settings

    settings = "output/scientific-settings.json"
    write_json(run / settings, {"schema_version": 1, "workflow": "fetal-sex",
                                "parameters": normalize_settings("fetal-sex", overrides)})
    validation(run, "fetal-sex", {"summary": artifact(run, "output/Fetal_sex_summary.txt"),
                                  "scientific-settings": artifact(run, settings),
                                  "fetal-sex-sites": {"autosomes": artifact(run, _AUTOSOMES)}})
    return run / settings


@pytest.mark.parametrize(("example", "native", "x_sites", "means", "label"), [
    ("Female_fetus", "F", 6, [20, 20, 0], "female"),
    ("Male_fetus", "M", 4, [20, 2.5, 30], "male"),
])
def test_new_report_checks_informative_counts_and_included_y_without_rewriting_native_result(
        tmp_path, example, native, x_sites, means, label):
    run = make_run(tmp_path, "fetal-sex")
    copytree(EXAMPLES / example, run / "output", dirs_exist_ok=True)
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
    assert f"Autosomes 16 (minimum 30), X {x_sites} (minimum 10)" in detail["explanation"]
    assert "Y included" not in detail["explanation"]  # Both have ten retained Y sites.
    assert [point["y"] for point in detail["charts"][0]["points"]] == means
    entry, = store.overview("example")["modules"][0]["entries"]
    assert entry["row"]["Fetal_sex"] == entry["metrics"][0]["raw_value"] == native
    assert entry["metrics"][0]["value"] == entry["summary"]["metrics"][0]["value"] == "Not assessable"

    settings = _record_fetal_settings(run, min_autosomal_sites=16, min_x_sites=x_sites)
    detail = report()
    assert detail["headline"] == "Estimated fetal sex: " + label
    assert "4 % ≥ 0.5 %" in detail["explanation"]
    assert detail["facts"][0] == {"label": "Autosomal fetal fraction", "value": "4 %"}
    assert "200 × non-maternal reads / (N_REF + N_ALT)" in detail["result_basis"]
    settings.write_text("{}")
    detail = report()
    assert detail["outcome_category"] == "nonassessable"
    assert "verified" in detail["explanation"]
    assert (run / "output/Fetal_sex_summary.txt").read_bytes() == original


@pytest.mark.parametrize(("ratios", "expected"), [
    (("0.5", "0.1", "0.1"), "F"),
    (("0.49", "1", "2"), "M"),
    (("0", "1", "Inf"), "M"),
    (("0.5", "1", "2"), "Undetermined"),
    (("0.5", "0.100001", "0.1"), "Undetermined"),
    (("0.5", "0.1", "0.100001"), "Undetermined"),
    (("0.49", "1", "1.999"), "Undetermined"),
    (("0.49", "0.999", "2"), "Undetermined"),
])
def test_ratio_thresholds_independently(ratios, expected):
    from decimal import Decimal
    from newpat.desktop.fetal_interpretation import _ratio_pattern
    from newpat_scientific.settings import normalize_settings

    pattern = _ratio_pattern(tuple(map(Decimal, ratios)), normalize_settings("fetal-sex"))
    assert {"female": "F", "male": "M"}.get(pattern, "Undetermined") == expected


@pytest.mark.parametrize("markers", [(), ("SNP", "SNP", "SNP")])
@pytest.mark.parametrize(("x", "y", "ratios", "expected"), [
    (10, 1, ("0.5", "0.05", "0.1"), "F"),
    (8, 20, ("0.4", "1", "2.5"), "M"),
    (0, 20, ("0", "1", "Inf"), "M"),
    (10, 20, ("0.5", "1", "2"), "Undetermined"),
    (8, 20, ("NA", "1", "2.5"), "Undetermined"),
    (0, 0, ("0", "0", "NA"), "Undetermined"),
    (0, 0, ("0", "0", "Inf"), "Undetermined"),
    (20, 0, ("1", "0", "NA"), "Undetermined"),
    (20, 0, ("1", "0", "1e-9999"), "Undetermined"),
    (20, 0, ("1", "0.05", "0.05"), "Undetermined"),
    (1, "9e308", ("0.05", "4.5e307", "9e308"), "Undetermined"),
    (None, 0, ("1", "0", "0"), "Undetermined"),
    (None, None, ("1", "0", "0"), "Undetermined"),
])
def test_both_marker_sets_use_the_same_recorded_ratio_bounds(tmp_path, markers, x, y, ratios, expected):
    from newpat.desktop.fetal_interpretation import interpret_fetal
    from newpat_scientific.settings import normalize_settings

    params = normalize_settings("fetal-sex")
    row = {"N_A_sites": "30", "N_X_sites": "10", "N_Y_sites_used": "10", "MFF_A": "2",
           **dict(zip(("Ratio_A", "Ratio_B", "Ratio_C"), ratios, strict=True))}
    if y is not None:
        row.update(Fetal_reads_A="60", Reads_Y=str(y))
    if x is not None:
        row["Fetal_reads_X"] = str(x)
    if markers:
        row.update(Marker_autosomes=markers[0], Marker_x=markers[1], Marker_y=markers[2], Fetal_sex="Not classified")
    counts = [(198, 2, 2)] if markers else [(2, 798, 2)]
    sites = _autosomal_counts(tmp_path, markers[0] if markers else "DNP", counts * 30)
    verdict = interpret_fetal(row, params, "it", run=tmp_path, sites=sites)
    assert verdict["fraction_percent"] == ("2" if markers else "0.5")
    assert verdict["value"] == expected
    if expected == "Undetermined":
        assert verdict["title"] == "Sesso fetale indeterminato"
    else:
        assert "solo rapporti" not in verdict["title"]
        assert "Frazione fetale autosomica" in verdict["explanation"]
    row.update(N_Y_sites_used="9", N_Y_covered_sites="9", N_Y_sites="99")
    blocked = interpret_fetal(row, params, "it", run=tmp_path, sites=sites)
    assert blocked["title"] == "Sesso fetale non valutabile"
    assert "Y inclusi 9 (minimo 10)" in blocked["explanation"]


@pytest.mark.parametrize("marker", ["DNP", "SNP"])
@pytest.mark.parametrize(("reads", "sites_x", "sites_y", "stored", "threshold", "expected"), [
    ((625, 250, 25), 12, 12, ("1", "0.1", "0.1"), 0.5, "F"),
    ((625, 250, 25), 12, 12, ("1", "0.10000000000000002", "0.10000000000000002"), 0.5, "F"),
    ((270, 30, 0), 10, 10, ("0.333333333333333", "0", "0"), 1 / 3, "F"),
    ((270, 30, 0), 10, 10, ("0.33333333333333331", "0", "0"), 1 / 3, "F"),
    # Neither a decimal rounded up to the limit nor its binary64 approximation is an exact tie.
    ((180, 50, 0), 10, 10, ("0.8333333333333334", "0", "0"), 0.8333333333333334, "Undetermined"),
    ((270, 30, 90), 10, 10, ("0.333333333333333", "1", "3"), 1 / 3, "Undetermined"),
    ((270, 30, 90), 10, 10, ("0.333333333333333", "1", "3"), 0.33333333333333337, "M"),
])
def test_ratio_decisions_are_independent_of_printed_precision(
        tmp_path, marker, reads, sites_x, sites_y, stored, threshold, expected):
    from newpat.desktop.fetal_interpretation import interpret_fetal
    from newpat_scientific.settings import normalize_settings

    autosomal, x, y = reads
    params = normalize_settings("fetal-sex", {"a_threshold": threshold})
    row = dict(zip(("Ratio_A", "Ratio_B", "Ratio_C"), stored, strict=True))
    row.update(N_A_sites="30", N_X_sites=str(sites_x), N_Y_sites_used=str(sites_y),
               Fetal_reads_A=str(autosomal), Fetal_reads_X=str(x), Reads_Y=str(y), Fetal_sex="Undetermined")
    if marker == "SNP":
        row.update(Marker_autosomes="SNP", Marker_x="SNP", Marker_y="SNP", Fetal_sex="Not classified")
    counts = [autosomal // 30 + (i < autosomal % 30) for i in range(30)]
    sites = _autosomal_counts(tmp_path, marker, [(400 - n, n, n) for n in counts])
    original = row.copy()
    for language, notice in [("en", "The native R result"), ("it", "Il risultato originale di R")]:
        verdict = interpret_fetal(row, params, language, run=tmp_path, sites=sites)
        assert verdict["value"] == expected
        assert (notice in verdict["explanation"]) == (marker == "DNP" and expected != row["Fetal_sex"])
        if notice in verdict["explanation"]:
            assert verdict["native_note"].startswith(notice)
            assert verdict["explanation"].startswith(verdict["native_note"])
        assert row == original


@pytest.mark.parametrize("language", ["it", "en"])
@pytest.mark.parametrize("marker", ["DNP", "SNP"])
@pytest.mark.parametrize(("sites", "reads", "limits", "key", "display", "native", "expected"), [
    # write.table rounds the exact ratio below the minimum, even though 1/3 passes.
    ((30, 10, 10), (270, 30, 0), {"a_threshold": 1 / 3}, "Ratio_A",
     "1/3 > 0.3333333333333333", "F", "F"),
    # The generic six-place UI formatter would make B appear equal to the maximum.
    ((180, 10, 53), (4483, 250, 132), {}, "Ratio_B", "≈ 0.100000420877192",
     "Undetermined", "Undetermined"),
    # Here rounding the other way would turn a failed minimum into a pass.
    ((30, 10, 10), (270, 30, 50), {"b_male_min": 0.5, "c_male_min": 5 / 3}, "Ratio_C",
     "5/3 < 1.6666666666666667", "M", "Undetermined"),
    # The binary64 quotient is above 0.1 but the ratio of counts is exactly 1/10.
    ((30, 12, 12), (625, 250, 25), {}, "Ratio_B", "0.1", "Undetermined", "F"),
])
def test_fetal_ratio_labels_preserve_bound_comparisons_in_desktop_and_pdf(
        tmp_path, language, marker, sites, reads, limits, key, display, native, expected):
    from test_gui_results import table

    run = make_run(tmp_path, "fetal-sex")
    a, x, y = [total / n for total, n in zip(reads, sites, strict=True)]
    precision = ".17g" if reads[0] == 625 else ".15g"
    row = {"Sample": "Plasma", "Fetal_sex": native if marker == "DNP" else "Not classified",
           "N_A_sites": sites[0], "N_X_sites": sites[1], "N_Y_sites_used": sites[2],
           "Fetal_reads_A": reads[0], "Fetal_reads_X": reads[1], "Reads_Y": reads[2],
           "Ratio_A": format(x / a, precision), "Ratio_B": format(y / a, precision),
           "Ratio_C": format(y / x, precision)}
    if marker == "SNP":
        row.update(Marker_autosomes="SNP", Marker_x="SNP", Marker_y="SNP")
    summary = run / "output/Fetal_sex_summary.txt"
    table(summary, list(row), [list(row.values())])
    original = summary.read_bytes()
    base, extra = divmod(reads[0], sites[0])
    counts = [base + (i < extra) for i in range(sites[0])]
    _autosomal_counts(run, marker, [(400 - n, n, n) for n in counts])
    _record_fetal_settings(run, **limits)
    store = ResultsStore(tmp_path, language=language)
    entry, = store.overview("example")["modules"][0]["entries"]
    assert entry["summary"]["conclusion"]["value"] == expected
    localized = display.replace(".", ",") if language == "it" else display
    for collection in (entry["summary"]["metrics"], entry["metrics"]):
        metric = next(m for m in collection if m["key"] == key)
        assert metric["value"] == metric["raw_value"] == row[key]
        assert metric["values"][row[key]] == localized
    case, = report_cases(store, "example")
    detail, = build_bundle(store, "example", [case["id"]], "combined")["results"]
    assert {"label": metric["label"], "value": localized} in detail["metrics"]
    assert summary.read_bytes() == original


def test_snp_summary_uses_customized_thresholds_only_with_verified_complete_policy(tmp_path):
    from test_gui_results import table

    run = make_run(tmp_path, "fetal-sex")
    table(run / "output/Fetal_sex_summary.txt",
          ["Sample", "Fetal_sex", "N_A_sites", "N_X_sites", "N_Y_sites_used", "Ratio_A", "Ratio_B", "Ratio_C",
           "Fetal_reads_A", "Fetal_reads_X", "Reads_Y", "Marker_autosomes", "Marker_x", "Marker_y", "Classification_status"],
          [["Plasma", "Not classified", 30, 10, 10, 0.6, 0.06, 0.1, 300, 60, 6, "SNP", "SNP", "SNP",
            "unqualified_marker_combination"]])
    store = ResultsStore(tmp_path, language="en")

    def conclusion():
        entry, = store.overview("example")["modules"][0]["entries"]
        assert entry["row"]["Fetal_sex"] == "Not classified"
        return entry["summary"]["conclusion"]["value"]

    _autosomal_counts(run, "SNP", [(990, 10, 10)] * 30)
    _record_fetal_settings(run)
    assert conclusion() == "F"
    case, = report_cases(store, "example")
    detail, = build_bundle(store, "example", [case["id"]], "detailed")["results"]
    assert detail["headline"] == "Estimated fetal sex: female"
    assert detail["facts"][0]["value"] == "2 %"
    assert detail["tables"][0]["rows"][0][-3:] == ["990", "10", "10"]
    report_metrics = {item["label"]: item["value"] for item in detail["metrics"]}
    assert "Classification status" not in report_metrics
    assert report_metrics["Ratio A threshold"] == "0.5"
    _record_fetal_settings(run, min_snp_fraction_percent=2.1, min_dnp_fraction_percent=0.1)
    assert conclusion() == "Not assessable"
    settings = _record_fetal_settings(run, b_female_max=0.05)
    assert conclusion() == "Undetermined"
    params = json.loads(settings.read_text())
    del params["parameters"]["min_y_sites"]
    write_json(settings, params)
    validation(run, "fetal-sex", {"summary": artifact(run, "output/Fetal_sex_summary.txt"),
                                  "scientific-settings": artifact(run, "output/scientific-settings.json")})
    assert conclusion() == "Not assessable"


def _fraction_result(tmp_path, counts, *, marker="DNP", minimum=None, summary=None):
    from newpat.desktop.fetal_interpretation import interpret_fetal
    from newpat_scientific.settings import normalize_settings

    sites = _autosomal_counts(tmp_path, marker, counts)
    overrides = {"min_autosomal_sites": 1}
    if minimum is not None:
        overrides[f"min_{marker.lower()}_fraction_percent"] = minimum
    params = normalize_settings("fetal-sex", overrides)
    total = sum(n for _, _, n in counts if isinstance(n, int))
    regional = str(max(10, len(counts) * 16))
    row = {"N_A_sites": str(len(counts)), "N_X_sites": regional, "N_Y_sites_used": regional,
           "Fetal_reads_A": str(total), "Fetal_reads_X": str(2 * total), "Reads_Y": str(24 * total),
           "Ratio_A": "0.125", "Ratio_B": "1.5", "Ratio_C": "12", **(summary or {})}
    if marker == "SNP":
        row.update(Marker_autosomes="SNP", Marker_x="SNP", Marker_y="SNP")
    return interpret_fetal(row, params, "en", run=tmp_path, sites=sites)


@pytest.mark.parametrize(("size", "median"), [(3, "0.6"), (4, "1.3")])
def test_fraction_is_median_of_doubled_site_percentages_not_pooled_reads_or_per_site_display(tmp_path, size, median):
    # Inputs intentionally have unequal depths, nonzero Other counts, alleles
    # in both orientations and a lossy zero in every fetal_percent cell.
    counts = [(198, 2, 2), (1998, 2, 2), (3, 997, 3), (196, 4, 4)][:size]
    result = _fraction_result(tmp_path, counts, minimum=float(median))
    assert result["fraction_percent"] == median
    assert result["value"] == "M"
    snp = _fraction_result(tmp_path, counts, marker="SNP")
    assert snp["fraction_percent"] == median
    assert snp["value"] == "Not assessable"
    assert f"{median} % < 2 % (SNP minimum)" in snp["explanation"]


@pytest.mark.parametrize(("marker", "depth", "minimum"), [("DNP", 800, "0.5"), ("SNP", 200, "2")])
def test_default_fraction_uses_inclusive_marker_specific_boundary(tmp_path, marker, depth, minimum):
    # Two non-maternal reads and N_REF + N_ALT chosen to hit the exact limit.
    at_limit = _fraction_result(tmp_path, [(depth - 2, 2, 2)] * 30, marker=marker)
    assert at_limit["fraction_percent"] == minimum
    assert at_limit["value"] == "M"
    below = _fraction_result(tmp_path, [(depth - 1, 2, 2)] * 30, marker=marker)
    assert below["value"] == "Not assessable"
    assert f"< {minimum} % ({marker} minimum)" in below["explanation"]


def test_median_just_below_threshold_does_not_round_to_pass(tmp_path):
    # The two signed distances from 0.5% are -1/(2*800000001) and
    # +1/(2*800000399), leaving a negative midpoint offset below 10^-15.
    result = _fraction_result(tmp_path, [(798000001, 2000000, 2000000), (798000398, 2000001, 2000001)])
    assert result["value"] == "Not assessable"
    assert result["fraction_percent"].startswith("0.49999999999")
    assert "0.5 % < 0.5 %" not in result["explanation"]


@pytest.mark.parametrize(("counts", "summary", "message"), [
    ([], {}, "no informative autosomal sites"),
    ([(0, 0, 0)], {}, "N_REF + N_ALT is zero"),
    ([(998, 2, 2), (998, 2, "NA")], {}, "site 2"),
    ([(998, 2, 998)], {}, "inconsistent read counts"),
    ([(998, 2, 2)], {"N_A_sites": "2"}, "do not match the summary"),
    ([(998, 2, 2)], {"Fetal_reads_A": "3"}, "do not match the summary"),
])
def test_missing_or_incoherent_autosomal_evidence_never_falls_back_to_ratios(tmp_path, counts, summary, message):
    result = _fraction_result(tmp_path, counts, summary=summary, minimum=0)
    assert result["value"] == "Not assessable"
    assert result["fraction_percent"] is None
    assert message in result["explanation"]


@pytest.mark.parametrize("damage", ["missing", "no_digest", "changed"])
def test_missing_or_changed_site_evidence_blocks_a_previously_valid_native_result(tmp_path, damage):
    run = make_run(tmp_path, "fetal-sex")
    copytree(EXAMPLES / "Male_fetus", run / "output", dirs_exist_ok=True)
    _record_fetal_settings(run, min_autosomal_sites=16, min_x_sites=4)
    store = ResultsStore(tmp_path, language="en")

    def report():
        case, = report_cases(store, "example")
        return build_bundle(store, "example", [case["id"]], "summary")["results"][0]

    assert report()["headline"] == "Estimated fetal sex: male"
    path = run / _AUTOSOMES
    if damage == "missing":
        path.unlink()
    elif damage == "no_digest":
        validation_path = run / "work/scientific-validation.json"
        doc = json.loads(validation_path.read_text())
        del doc["artifacts"]["fetal-sex-sites"]["autosomes"]["sha256"]
        write_json(validation_path, doc)
    else:
        path.write_bytes(path.read_bytes() + b"\n")
    result = report()
    assert result["headline"] == "Fetal sex cannot be assessed"
    assert "Autosomal fetal fraction unavailable" in result["explanation"]
    assert result["facts"][0]["value"] == "Unavailable"


def test_ratio_only_archive_does_not_gain_todays_fraction_defaults(tmp_path):
    run = make_run(tmp_path, "fetal-sex")
    copytree(EXAMPLES / "Female_fetus", run / "output", dirs_exist_ok=True)
    settings = _record_fetal_settings(run, min_autosomal_sites=16, min_x_sites=6)
    doc = json.loads(settings.read_text())
    for key in ("min_dnp_fraction_percent", "min_snp_fraction_percent"):
        del doc["parameters"][key]
    store = ResultsStore(tmp_path, language="en")

    def conclusion():
        write_json(settings, doc)
        validation(run, "fetal-sex", {"summary": artifact(run, "output/Fetal_sex_summary.txt"),
                                     "scientific-settings": artifact(run, "output/scientific-settings.json")})
        return store.overview("example")["modules"][0]["entries"][0]["summary"]["conclusion"]

    archived = conclusion()
    assert archived["title"] == "Female pattern (ratios only)"
    assert "fraction_percent" not in archived
    doc["parameters"]["min_dnp_fraction_percent"] = 0.5
    assert conclusion()["value"] == "Not assessable"


@pytest.mark.parametrize("language", ["en", "it"])
@pytest.mark.parametrize(("total", "used", "covered", "include"), [
    ("9", "10", "0", "TRUE"), ("10", "10", "11", "TRUE"), ("10", "n/a", "0", "TRUE"),
    ("11", "10", "0", "TRUE"), ("10", "10", "0", "FALSE"),
])
def test_inconsistent_archived_y_counts_block_classification(tmp_path, language, total, used, covered, include):
    from newpat.desktop.fetal_interpretation import interpret_fetal
    from newpat_scientific.settings import normalize_settings

    params = normalize_settings("fetal-sex")
    sites = _autosomal_counts(tmp_path, "DNP", [(198, 2, 2)] * 30)
    row = {"N_A_sites": "30", "N_X_sites": "10", "N_Y_sites": "10",
           "N_Y_sites_used": "10", "N_Y_covered_sites": "0", "Include_zero_coverage_Y": "TRUE", "Fetal_reads_A": "60",
           "Fetal_reads_X": "20", "Reads_Y": "0", "Ratio_A": "1", "Ratio_B": "0", "Ratio_C": "0"}
    assert interpret_fetal(row, params, language, run=tmp_path, sites=sites)["value"] == "F"
    row.update(N_Y_sites=total, N_Y_sites_used=used, N_Y_covered_sites=covered, Include_zero_coverage_Y=include)
    outcome = interpret_fetal(row, params, language, run=tmp_path, sites=sites)
    assert outcome["category"] == "nonassessable"
    assert ("incoerenti" if language == "it" else "inconsistent") in outcome["explanation"]
