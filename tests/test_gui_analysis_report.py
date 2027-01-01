"""Case selection and printed values through the normal archived ResultsStore."""
import json
import math

import pytest

from newpat.desktop.analysis_report import build_report, report_case_options, report_cases
from newpat.desktop.results import ResultsStore
from newpat.experiments.result_receipts import receipt_database, record_receipt
from test_gui_results import artifact, make_run, table, validation, write_json


def test_contamination_separates_missing_and_zero_and_refuses_reordered_case(tmp_path):
    run = make_run(tmp_path)
    path = run / "output/contamination_summary.txt"
    headers = ["individuo", "informative_sites", "mean_contamination", "sd_contamination"]
    rows = [["first", "0", "NA", "NA"], ["second", "2", "0", "0"]]
    table(path, headers, rows)
    native = "output/contamination_second.txt"
    table(run / native, ["chr", "pos", "contamination"], [["chr1", "1", "0.03"], ["chr1", "2", "NA"]])
    validation(run, "contamination", {"tables": [artifact(run, native, sample="A", native_name="second")]})
    store = ResultsStore(tmp_path, language="en")
    first, second = report_cases(store, "example")
    unavailable = build_report(store, "example", first["id"])
    assert unavailable["headline"] == "Result unavailable"
    assert {"result_basis", "archive_entry"}.isdisjoint(unavailable)
    zero = build_report(store, "example", first["id"], detailed=True)
    assert "No site in the sample met the criteria" in zero["result_basis"]
    report = build_report(store, "example", second["id"], detailed=True)
    assert report["case_id"] == second["id"]
    assert report["subject"] == "Campione è.txt" and "D:\\" not in json.dumps(report)
    assert report["facts"][0]["value"] == "0 %" and "0 %" in report["headline"]
    assert "across 2 informative sites" in report["result_basis"] and "reference or the alternative allele" in report["result_basis"]
    assert report["archive_entry"] == report["subject"] and "provenance" not in report
    assert report["table"]["rows"] == [["chr1", "1", "3 %"], ["chr1", "2", "Unavailable"]]
    assert [p["y"] for p in report["chart"]["points"]] == [3]
    table(path, headers, list(reversed(rows)))
    with pytest.raises(ValueError, match="Refresh the list"):
        build_report(store, "example", second["id"])


@pytest.mark.parametrize("with_identity", [False, True])
def test_archived_exclusions_are_counted_once_and_details_are_scoped_to_the_result(tmp_path, with_identity):
    from test_workflow_five_modules import plan_for
    from newpat_scientific.plan import validate_plan

    root = tmp_path / "runs"
    run = make_run(root, "analysis")
    metadata = json.loads((run / "run.json").read_bytes())
    metadata.update(result_receipt=1, run_id="reviewed-run")
    source = plan_for("SNP", called=False)
    source["steps"].pop(1)
    source["steps"][0]["inputs"]["samples"].pop()  # The two reported parents.
    source["steps"][-1]["id"] = "snp_cpin_Family"
    del source["presentation"]
    plan = validate_plan(source)["plan"]
    metadata["parameters"] = {"plan": plan,
        "expected_steps": [{"id": s["id"], "workflow": s["workflow"]} for s in plan["steps"]],
        "sample_mapping": [{"sample_id": s["id"], "original_path": s["id"] + ".tsv", "container_path": s["path"]}
                           for s in plan["samples"]]}
    write_json(run / "run.json", metadata)
    workflow_root = run / "output/workflow"
    summary = "steps/contamination/output/contamination_summary.txt"
    table(workflow_root / summary, ["individuo", "informative_sites", "mean_contamination", "sd_contamination"],
          [["mother", 2, "0.01", 0], ["father", 2, 0, 0]])
    tables = []
    for role in ("mother", "father"):
        relative = f"steps/contamination/output/contamination_{role}.txt"
        table(workflow_root / relative, ["chr", "pos", "contamination"], [["chr1", 1, 0], ["chr1", 2, 0]])
        tables.append(artifact(workflow_root, relative, sample=role, native_name=role))
    cpin = "steps/snp_cpin_Family/output/Summary_Postnatal_CPI.txt"
    table(workflow_root / cpin, ["Trio", "Marker_type", "CPI", "Log10_CPI", "N_sites",
                                 "Matching_sites", "Mismatching_sites", "Mismatch_probability"],
          [["native-trio", "SNP", "8", "0.903089986991944", "3", "3", "0", "0.001"]])
    audit = {"source_sha256": "a" * 64, "filtered_sha256": "b" * 64, "total": 3, "retained": 2}
    sites = "steps/snp_cpin_Family/output/trio_sites.txt"
    table(workflow_root / sites, ["chr", "pos"], [["chr1", i] for i in range(1, 4)])
    trio = {"trio": "trio_family", "native_trio": "native-trio", "sites": artifact(workflow_root, sites),
            **{role: {"sample": role} for role in ("mother", "father", "child")}}
    state = {"schema_version": 1, "interface": "workflow-plan-execution-v2", "status": "succeeded", "exit_code": 0, "steps": [
        {"id": "contamination", "workflow": "contamination", "status": "succeeded", "exit_code": 0,
         "locus_reviews": {"mother": {**audit, "loci": [["chr1", 10]], "reasons": ["Low coverage"]}},
         "artifacts": {"summary": artifact(workflow_root, summary), "contamination-tables": tables}},
        {"id": "snp_cpin_Family", "workflow": "cpin", "status": "succeeded", "exit_code": 0,
         "locus_reviews": {sid: {**audit, "loci": [["1" if sid == "father" else "chr1", 15]]}
                           for sid in ("mother", "father", "child")},
         "artifacts": {"summary": artifact(workflow_root, cpin), "cpin-trios": [trio]}}]}
    if with_identity:
        for step in state["steps"]:
            relative = f"steps/{step['id']}/output/read_identity.tsv"
            table(workflow_root / relative, ["sample", "chr", "pos1", "pos2", "position", "reason", "action"],
                  [["mother", "chr1", 25, 25, 24, "repeated_qname", "exclude_marker"]])
            step["artifacts"]["read-identity"] = artifact(workflow_root, relative)
    write_json(workflow_root / "workflow-state.json", state)
    record_receipt(receipt_database(tmp_path), run, metadata)
    store = ResultsStore(root, language="en", data_dir=tmp_path)
    first, second, family = report_cases(store, "example")
    count = {"label": "Manually excluded loci", "value": "1"}
    short = build_report(store, "example", first["id"])
    assert count in short["facts"] and "Low coverage" not in json.dumps(short)
    report = build_report(store, "example", first["id"], detailed=True)
    assert report["tables"][-1]["columns"] == ["Coordinates", "Marker", "Sample", "Reason"]
    assert report["tables"][-1]["rows"] == [["chr1:10", "SNP", report["subject"], "Low coverage"]]
    other = build_report(store, "example", second["id"], detailed=True)
    assert count not in other["facts"] and "Low coverage" not in json.dumps(other)
    reviewed = build_report(store, "example", family["id"], detailed=True)
    assert count in reviewed["facts"] and count in reviewed["metrics"]
    assert reviewed["tables"][-1]["columns"] == ["Coordinates", "Marker", "Family"]
    assert reviewed["tables"][-1]["rows"] == [["chr1:15", "SNP", "trio_family"]]
    if with_identity:
        assert "Read identity" not in json.dumps(other)
        for selected in (report, reviewed):
            decision = selected["tables"][-2]
            assert decision["title"] == "Read identity"
            assert decision["rows"][0][:4] == ["mother", "SNP", "chr1:25", "24"]
            assert selected["facts"][-1] == short["facts"][-1]
            assert selected["facts"][-1]["value"] == "Unavailable sites 1 · other sites with groups omitted 0"


@pytest.mark.parametrize("module", ["cpi", "cpin"])
def test_standalone_reports_resolve_role_prefix_before_matching_another_sample_id(tmp_path, module):
    sample_ids = ["M01", "01"] + (["C04"] if module == "cpin" else [])
    mapping = [{"sample_id": sid, "original_path": f"{sid}.txt"} for sid in sample_ids]
    run = make_run(tmp_path, module, marker="SNP", mapping=mapping)
    metadata = json.loads((run / "run.json").read_bytes())
    metadata["parameters"].update(mother_prefix="M", father_prefix="", child_prefix="C")
    write_json(run / "run.json", metadata)
    parents = {"mother": {"sample": "01"}, "father": {"sample": "01"}}
    if module == "cpi":
        table(run / "output/Summary_FetalFraction_CPI.csv",
              ["Pair", "CPI_medianFF", "N_sites_mother", "N_sites_father"], [["pair", "2", 5, 3]])
        artifacts = {"cpi-pairs": [{"pair": "01:01", "native_pair": "pair", **parents}]}
    else:
        table(run / "output/Summary_Postnatal_CPI.txt",
              ["Trio", "Marker_type", "CPI", "Log10_CPI", "N_sites", "Matching_sites",
               "Mismatching_sites", "Mismatch_probability"], [["trio", "SNP", 100, 2, 3, 3, 0, "0.001"]])
        artifacts = {"cpin-trios": [{"trio": "01:01:04", "native_trio": "trio",
                                     **parents, "child": {"sample": "04"}}]}
    relative = "output/read_identity.tsv"
    table(run / relative, ["sample", "chr", "pos1", "pos2", "position", "reason", "action"],
          [[sid, "chr1", 25, 25, 24, "missing_qname", "exclude_marker"] for sid in sample_ids])
    artifacts["read-identity"] = artifact(run, relative)
    validation(run, module, artifacts)
    store = ResultsStore(tmp_path, language="en")
    entry, = store.overview("example")["modules"][0]["entries"]
    assert entry["family_label"] == " / ".join(f"{sid}.txt" for sid in sample_ids)
    case, = report_cases(store, "example")
    assert entry["family_label"] in case["label"]
    for detailed in (False, True):
        report = build_report(store, "example", case["id"], detailed=detailed)
        assert [s["value"] for s in report["subjects"]] == [f"{sid} · {sid}.txt" for sid in sample_ids]
        if detailed:
            assert [row[0] for row in report["tables"][-1]["rows"]] == sample_ids


def test_workflow_family_already_uses_full_sample_ids():
    from newpat.desktop.result_files import index_artifacts

    step = {"id": "standalone", "workflow": "cpi"}
    pair = {"pair": "one", "native_pair": "pair", "mother": {"sample": "M"}, "father": {"sample": "F"}}
    context = {"steps": [step], "samples": [{"id": name} for name in ("M", "MotherM", "F", "FatherF")],
               "parameters": {}, "documents": [({"steps": [{**step, "artifacts": [pair]}]}, "output/workflow/", None)]}
    _, (family,) = index_artifacts(context)
    assert (family["mother"], family["father"]) == ("M", "F")


@pytest.mark.parametrize("language", ["en", "it"])
def test_cpi_labels_are_identifiers_even_when_they_resemble_paths_or_missing_numbers(tmp_path, language):
    names = ["A:Test", "B:Test", "NA", "null", "NaN", "nan"]
    run = make_run(tmp_path, "cpi")
    table(run / "output/Summary_FetalFraction_CPI.csv",
          ["Pair", "Cutoff", "CPI_medianFF", "N_sites_mother", "N_sites_father"],
          [["family", panel, index, 5, 3] for index, panel in enumerate(names)])
    validation(run, "cpi", {"cpi-pairs": [{"pair": "M:F", "native_pair": "family",
                                            "mother": {"sample": "M"}, "father": {"sample": "F"}}]})
    store = ResultsStore(tmp_path, language=language)
    cases = report_cases(store, "example")
    assert len(cases) == len(names)
    for case, name in zip(cases, names, strict=True):
        expected = ("Panel " if language == "en" else "Pannello ") + name
        assert "M:F" in case["label"] and case["label"].endswith(expected)
        for detailed in (False, True):
            report = build_report(store, "example", case["id"], detailed=detailed)
            assert report["selection"] == expected
            assert report["subject"] == "M:F"
            if detailed:
                assert report["archive_entry"].endswith(" · " + name)
                assert ("pair and panel" if language == "en" else "coppia e il pannello") in report["result_basis"]


@pytest.mark.parametrize("path", [r"C:\private\test", "C:/private/test", "C:private/test", "/private/test"])
def test_portable_report_still_removes_path_components(path):
    from newpat.desktop.analysis_report import _public_label

    assert _public_label(path) == "test"


def test_prenatal_case_has_its_own_guides_and_curve(tmp_path):
    run = make_run(tmp_path, "cpi")
    names = ["Selected", "Another"]
    table(run / "output/Summary_FetalFraction_CPI.csv",
          ["Pair", "Cutoff", "CPI_medianFF", "Log10_CPI_medianFF", "Median_fetal_fraction_percent", "N_sites_mother", "N_sites_father"],
          [["family", panel, "2", "2", "5", "5", "3"] for panel in names])
    settings = "output/scientific-settings.json"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpi",
                                "parameters": {"log_cpi_lower": -2, "log_cpi_upper": 2}})
    curves = []
    for index, name in enumerate(names, 1):
        relative = f"output/curves/family_panel_{index}.tsv"
        table(run / relative, ["Iteration", "log_CPI"], [["1", "0"], ["2", "2" if index == 1 else "NA"]])
        curves.append(artifact(run, relative, cutoff=name, prenatal_support={"median_fetal_reads": 2}))
    validation(run, "cpi", {"cpi-pairs": [{"pair": "pair1", "native_pair": "family", "curves": curves}],
                            "summary": artifact(run, "output/Summary_FetalFraction_CPI.csv"), "settings": artifact(run, settings)})
    store = ResultsStore(tmp_path)
    first, second = report_cases(store, "example")
    assert first["id"] != second["id"] and "Selected" in first["label"]
    short = build_report(store, "example", first["id"])
    assert short["headline"] == "INCONCLUSIVO"
    assert "permette di confermare o escludere" in short["explanation"] and short["chart"] is None
    extended = build_report(store, "example", first["id"], detailed=True)
    assert "estremi inclusi" in extended["explanation"]
    assert extended["chart"]["kind"] == "line"
    assert [p["y"] for p in extended["chart"]["points"]] == [0.0, 2.0]
    assert extended["table"]["rows"] == [["1", "0"], ["2", "2"]]
    assert extended["archive_entry"].endswith(" · Selected")
    assert "5 siti informativi" in extended["result_basis"] and "3 siti paterni candidati" in extended["result_basis"]
    assert "non specifica quanti siti" in extended["result_basis"]
    incomplete_curve = build_report(store, "example", second["id"], detailed=True)
    assert incomplete_curve["chart"] is None and incomplete_curve["notes"]


def test_postnatal_scalar_and_its_contributing_sites(tmp_path):
    run = make_run(tmp_path, "cpin", marker="SNP")
    name = "native-family"
    headers = ["Trio", "Marker_type", "CPI", "Log10_CPI", "N_sites", "Matching_sites", "Mismatching_sites"]
    row = [name, "SNP", "8", "0.903089986991944", "3", "3", "0"]
    settings = "output/scientific-settings.json"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpin",
                                "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4}})
    headers.extend(["Mismatch_probability", "No_obligatory_allele_sites"])
    rows = [row + ["0.001", "0"]]
    table(run / "output/Summary_Postnatal_CPI.txt", headers, rows)
    site = f"output/{name}_sites.txt"
    table(run / site, ["chr", "pos", "Status", "Paternity_Index"], [["chr1", "35", "eligible", "2"]])
    validation(run, "cpin", {"summary": artifact(run, "output/Summary_Postnatal_CPI.txt"),
                            "cpin-trios": [{"trio": "trio1", "native_trio": name,
                                            "sites": artifact(run, site), "mother": {"sample": "A"}}],
                            "settings": artifact(run, settings)})
    store = ResultsStore(tmp_path, language="en")
    cases = report_cases(store, "example")
    assert len(cases) == 1
    report = build_report(store, "example", cases[0]["id"], detailed=True)
    assert report["facts"][0]["value"] == "8"
    assert report["headline"] == "INCONCLUSIVE"
    assert report["table"]["rows"][0][-1] == "2"
    assert report["charts"][-1]["title"] == "Contribution of individual sites to the CPI"
    assert report["charts"][-1]["points"][0]["y"] == 2
    assert report["subject"] == "trio1"
    assert "from 3 sites" in report["result_basis"] and "allele frequencies" in report["result_basis"]
    assert report["subjects"] == [{"label": "Maternal sample", "value": "A · Campione è.txt"}]
    assert report["date"] == "2026-11-15T10:01:00Z" and report["version"] == "0.8.99"
    # Subset rows do not identify which per-site observations belong in the report.
    table(run / "output/Summary_Postnatal_CPI.txt", ["Trio", "Analysis", "CPI", "Log10_CPI"],
          [[name, "heterozygous_child_sites", "8", "0.903089986991944"]])
    assert report_cases(store, "example") == []


@pytest.mark.parametrize("marker", ["DNP", "SNP"])
def test_detailed_postnatal_table_contains_all_loci_including_excluded_rows(tmp_path, marker):
    run = make_run(tmp_path, "cpin", marker=marker)
    summary, site = "output/Summary_Postnatal_CPI.txt", "output/native_sites.txt"
    settings = "output/scientific-settings.json"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpin",
                                "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4}})
    table(run / summary, ["Trio", "Marker_type", "CPI", "Log10_CPI", "N_sites", "Mismatch_probability"],
          [["native", marker, "2", "0.301029995663981", "800", "0.001"]])
    dnp = marker == "DNP"
    coordinates = ["pos1", "pos2"] if dnp else ["pos"]
    rows = [["chr1", *([i, i + 1] if dnp else [i]), "eligible", 1] for i in range(1, 1601, 2)]
    rows[-1][-1] = 2
    rows.insert(8, ["chr1", *([16, 17] if dnp else [16]), "quality_filter", "NA"])
    table(run / site, ["chr", *coordinates, "Status", "Paternity_Index"], rows)
    validation(run, "cpin", {"summary": artifact(run, summary), "settings": artifact(run, settings), "cpin-trios": [
        {"trio": "family", "native_trio": "native", "sites": artifact(run, site)}]})
    store = ResultsStore(tmp_path, language="en")
    (case,) = report_cases(store, "example")
    report = build_report(store, "example", case["id"], detailed=True)
    printed = report["table"]
    assert report["headline"] == "INCONCLUSIVE"
    assert printed["note"] == "Rows shown: 801 of 801."
    assert printed["columns"][-2:] == ["Site eligibility", "Site Paternity Index"]
    assert [r[1] for r in printed["rows"]] == [str(r[1]) for r in rows]
    assert printed["rows"][8][-1] == "Unavailable"
    assert printed["rows"][-1][-1] == "2"
    if dnp:
        assert [r[2] for r in printed["rows"]] == [str(r[2]) for r in rows]
    preview = report["charts"][-1]
    assert len(preview["points"]) == 8 and "the first 8 of 801" in preview["caption"]


@pytest.mark.parametrize("names", [("aligned.bam", "aligned.bam"), ("研究一.bam", "研究二.bam")])
def test_caller_identity_survives_duplicate_filenames_and_unsupported_pdf_glyphs(tmp_path, names):
    ids = ("CaseA", "CaseB")
    mapping = [{"sample_id": sid, "original_path": f"/private/{i}/{name}"}
               for i, (sid, name) in enumerate(zip(ids, names, strict=True))]
    run = make_run(tmp_path, "dnp-call", mapping=mapping)
    files = []
    for i, sid in enumerate(ids, 1):
        path = f"output/individual_outputs/full_output_sample_{i:04d}.txt"
        table(run / path, ["chr", "pos1", "pos2", "GT", "total_count"],
              [["chr1", 50, 51, "0/0" if i == 1 else "0/1", 50]])
        files.append(artifact(run, path, sample=sid, native_name=f"sample_{i:04d}"))
    table(run / "output/summary/output_AllGenotypes.txt",
          ["chr", "pos1", "pos2", "GT_sample_0001", "GT_sample_0002"], [["chr1", 50, 51, "0/0", "0/1"]])
    validation(run, "dnp-call", {"dnp-tables": files})
    for language in ("it", "en"):
        store = ResultsStore(tmp_path, language=language)
        group, = store.overview("example")["modules"]
        matrix = store.table("example", group["matrix_file_ids"][0])
        assert len({c["label"] for c in matrix["columns"][3:]}) == 2
        cases = report_cases(store, "example")
        assert len({case["id"][:12] for case in cases}) == 2
        for i, (entry, case) in enumerate(zip(group["entries"], cases, strict=True)):
            ref = case["id"][:12]
            assert all(value in entry["label"] for value in (ids[i], names[i], ref))
            assert all(value in case["label"] for value in (ids[i], ref))
            for detailed in (False, True):
                result = build_report(store, "example", case["id"], detailed=detailed)
                assert "private" not in json.dumps(result) and ids[i] in result["subject"]
                if names[0] != names[1]:
                    assert ("U+4E00" if i == 0 else "U+4E8C") in result["subject"]
                if detailed:
                    assert ref in result["archive_entry"] and ids[i] in result["archive_entry"]
                    assert result["table"]["rows"][0][-2] == ("0/0" if i == 0 else "0/1")


@pytest.mark.parametrize(("module", "file"), [("dnp-call", "full_output_sample_0001.txt"), ("snp-call", "SNPcall_output.txt")])
def test_callers_and_summaries_report_only_completed_steps(tmp_path, module, file):
    run = make_run(tmp_path, module, marker="DNP" if module.startswith("dnp") else "SNP")
    table(run / "output" / file, ["chr", "pos", "GT", "total_count"],
          [["chr1", "100", "0/0", "5"], ["chr1", "200", "NA", "0"]])
    store = ResultsStore(tmp_path, language="en")
    (case,) = report_cases(store, "example")
    report = build_report(store, "example", case["id"], detailed=True)
    assert "1 of 2 sites" in report["headline"]
    italian = ResultsStore(tmp_path, language="it")
    assert "1 sito su 2" in build_report(italian, "example", case["id"])["headline"]
    assert "5 observations in total" in report["result_basis"]
    assert ("pairs of bases" if module == "dnp-call" else "individual bases") in report["result_basis"]
    assert [p["y"] for p in report["chart"]["points"]] == [1, 0, 0, 1]
    assert report["table"]["rows"][1][-2:] == ["Unavailable", "0"]
    metadata = run / "run.json"
    write_json(metadata, {**json.loads(metadata.read_bytes()), "status": "interrupted"})
    assert not report_cases(store, "example")
    with pytest.raises(ValueError, match="Select a completed result"):
        build_report(store, "example", case["id"])


def test_report_does_not_infer_a_positive_result_with_no_sites_or_export_host_paths(tmp_path):
    run = make_run(tmp_path, "cpin", mapping=[{"sample_id": "A", "original_path": "/patients/secret/source.bam",
                                               "display_name": r"C:\private\patient\mother.bam"}])
    write_json(run / "gui.json", {"schema_version": 1, "name": "/private/people/Case X"})
    table(run / "output/Summary_Postnatal_CPI.txt",
          ["Trio", "Marker_type", "CPI", "Log10_CPI", "N_sites", "Matching_sites", "Mismatching_sites",
           "Mismatch_probability", "extra_unreviewed_source_path"],
          [["native", "DNP", "8888", "3.9", "0", "0", "0", "0.001", "/private/people/secret.txt"]])
    validation(run, "cpin", {"summary": artifact(run, "output/Summary_Postnatal_CPI.txt"),
                            "cpin-trios": [{"trio": "family", "native_trio": "native", "mother": {"sample": "A"}}]})
    store = ResultsStore(tmp_path, language="it")
    (case,) = report_cases(store, "example")
    assert "private" not in case["label"]
    report = build_report(store, "example", case["id"], detailed=True)
    assert "private" not in json.dumps(report) and "8888" not in json.dumps(report)
    assert report["run_name"] == "Case X" and "mother.bam" in report["subjects"][0]["value"]
    assert report["headline"] == "CPI NON CALCOLABILE"
    assert "Nessun sito del trio" in report["result_basis"]
    assert report["facts"][0]["value"] == "Non disponibile"
    assert report["facts"][2]["value"] == "0" and "Nessun sito del trio" in report["explanation"]


def test_unrecognized_genotypes_are_not_counted_as_zero(tmp_path):
    run = make_run(tmp_path, "snp-call", marker="SNP")
    table(run / "output/SNPcall_output.txt", ["chr", "pos", "GT"], [["foo", 1, "unrecognized"]])
    store = ResultsStore(tmp_path)
    (case,) = report_cases(store, "example")
    result = build_report(store, "example", case["id"], detailed=True)
    assert result["headline"] == "Risultato non disponibile" and result["chart"] is None
    assert result["facts"][0]["value"] == "Non disponibile" and result["facts"][1]["value"] == "1"
    assert "totale delle osservazioni sui siti non è disponibile" in result["result_basis"]


@pytest.mark.parametrize("lang", ["it", "en"])
def test_origin_uses_verified_prenatal_support_for_the_selected_panel_only(tmp_path, lang):
    run = make_run(tmp_path, "cpi")
    table(run / "output/Summary_FetalFraction_CPI.csv",
          ["Pair", "Cutoff", "CPI_medianFF", "N_sites_mother", "N_sites_father"],
          [["family", "Full", "0.903", "3", "3"], ["family", "First", "0.301", "1", "1"]])
    curves = []
    for index, (panel, used) in enumerate([("Full", 2), ("First", 1)], 1):
        path = f"output/curves/family_panel_{index}.tsv"
        table(run / path, ["Iteration", "log_CPI"], [[1, 2]])
        curves.append(artifact(run, path, cutoff=panel, prenatal_support={"paternal_used_at_median": used}))
    validation(run, "cpi", {"cpi-pairs": [{"pair": "pair1", "native_pair": "family", "curves": curves}]})
    store = ResultsStore(tmp_path, language=lang)
    full, first = [build_report(store, "example", c["id"], detailed=True) for c in report_cases(store, "example")]
    assert full["archive_entry"].endswith(" · Full") and first["archive_entry"].endswith(" · First")
    assert ("3 siti informativi" if lang == "it" else "3 informative sites") in full["result_basis"]
    assert ("utilizzato 2 siti" if lang == "it" else "used 2 sites") in full["result_basis"]
    assert ("utilizzato 1 sito" if lang == "it" else "used 1 site") in first["result_basis"]


@pytest.mark.parametrize("lang", ["it", "en"])
def test_origin_does_not_treat_missing_contamination_counts_as_zero_or_repeat_a_stale_mean(tmp_path, lang):
    run = make_run(tmp_path)
    table(run / "output/contamination_summary.txt", ["individuo", "informative_sites", "mean_contamination"],
          [["first", "NA", "0.95"], ["second", "1", "NA"], ["third", "1", "0.03"]])
    store = ResultsStore(tmp_path, language=lang)
    unknown, no_estimate, single = [build_report(store, "example", c["id"], detailed=True)["result_basis"]
                                    for c in report_cases(store, "example")]
    assert ("non riporta un conteggio" if lang == "it" else "no usable count") in unknown
    assert "95" not in unknown and "0" not in unknown
    assert ("1 sito informativo" if lang == "it" else "1 informative site") in no_estimate
    assert ("non è disponibile" if lang == "it" else "unavailable") in no_estimate
    assert ("in 1 sito informativo" if lang == "it" else "across 1 informative site") in single


def _dense_prenatal_report(tmp_path, language, values, median):
    run = make_run(tmp_path, "cpi")
    summary = "output/Summary_FetalFraction_CPI.csv"
    table(run / summary,
          ["Pair", "CPI_medianFF", "Log10_CPI_medianFF", "N_sites_mother", "N_sites_father"],
          [["family", values[median - 2], values[median - 2], 5, 3]])
    settings = "output/scientific-settings.json"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpi",
                                "parameters": {"log_cpi_lower": -3, "log_cpi_upper": 3}})
    path = "output/curves/family_panel_1.tsv"
    table(run / path, ["Iteration", "log_CPI", "InfSites_father"],
          [[i, value, 2] for i, value in enumerate(values, 2)])
    curve = artifact(run, path, cutoff=None, prenatal_support={"median_fetal_reads": median, "paternal_used_at_median": 2})
    validation(run, "cpi", {"cpi-pairs": [{"pair": "one", "native_pair": "family", "curves": [curve]}],
                            "summary": artifact(run, summary), "settings": artifact(run, settings)})
    store = ResultsStore(tmp_path, language=language)
    case, = report_cases(store, "example")
    return build_report(store, "example", case["id"], detailed=True)


@pytest.mark.parametrize("language", ["en", "it"])
def test_dense_cpi_chart_keeps_median_extremes_and_both_sides_of_guide_crossings(tmp_path, language):
    values = [5] * 2199
    values[1100] = -7
    values[42] = -9
    values[77] = 9
    values[137] = 3  # Exactly on the custom guide, not on the default guide.
    report = _dense_prenatal_report(tmp_path, language, values, 1102)
    assert report["facts"][0]["value"] == "-7"
    chart = report["chart"]
    assert chart["kind"] == "scatter" and chart["median_x"] == 1102
    assert "120" in chart["caption"] and "2199" in chart["caption"] and "1102" in chart["caption"]
    assert ("thresholds" if language == "en" else "soglie") in chart["caption"]
    shown = [p["x"] for p in chart["points"]]
    assert len(shown) == 120 and shown == sorted(set(shown))
    assert {2, 43, 44, 45, 79, 138, 139, 140, 1101, 1102, 1103, 2200} <= set(shown)
    assert all(p["y"] == values[int(p["x"]) - 2] for p in chart["points"])
    assert any(p["label"].endswith(" 1102") for p in report["charts"][1]["points"])


def test_dense_cpi_chart_keeps_median_even_on_a_flat_curve(tmp_path):
    chart = _dense_prenatal_report(tmp_path, "en", [5] * 2199, 1102)["chart"]
    assert chart["median_x"] == 1102
    assert any(p["x"] == 1102 for p in chart["points"])


def test_too_many_cpi_crossings_omit_chart_instead_of_hiding_changes(tmp_path):
    report = _dense_prenatal_report(tmp_path, "en", [4, -4] * 61, 55)
    assert report["chart"] is None
    assert any("thresholds" in note and "skipping" in note for note in report["notes"])
    assert report["table"]["rows"] and report["facts"][0]["value"] == "-4"


def test_prenatal_chart_does_not_interpolate_across_an_absent_threshold(tmp_path):
    run = make_run(tmp_path, "cpi")
    table(run / "output/Summary_FetalFraction_CPI.csv",
          ["Pair", "CPI_medianFF", "N_sites_mother", "N_sites_father"], [["family", "2", "5", "3"]])
    path = "output/curves/family_panel_1.tsv"
    table(run / path, ["Iteration", "log_CPI"], [[1, 2], [5, 3]])
    validation(run, "cpi", {"cpi-pairs": [{"pair": "one", "native_pair": "family",
                                         "curves": [artifact(run, path, cutoff=None)]}]})
    store = ResultsStore(tmp_path)
    (case,) = report_cases(store, "example")
    result = build_report(store, "example", case["id"], detailed=True)
    assert result["chart"] is None and result["table"]["rows"] == [["1", "2"], ["5", "3"]]


def test_large_summary_exposes_partial_list_without_blocking_visible_results(tmp_path, monkeypatch):
    from newpat.desktop import results

    run = make_run(tmp_path)
    table(run / "output/contamination_summary.txt", ["individuo", "informative_sites", "mean_contamination"],
          [["first", 2, "0.02"], ["second", 1, "0.05"]])
    monkeypatch.setattr(results, "_MAX_SUMMARY", 1)
    store = ResultsStore(tmp_path, language="en")
    options = report_case_options(store, "example")
    assert len(options["cases"]) == 1
    assert "Contamination · DNP" in options["notes"][0] and "original table" in options["notes"][0]
    result = build_report(store, "example", options["cases"][0]["id"])
    assert result["subject"] == "first" and result["facts"][0]["value"] == "2 %"


@pytest.mark.parametrize(("log_value", "category"), [
    ("0.903089986991944", "inconclusive"), ("3.9999998", "inconclusive"), ("4.0000002", "favorable"),
    ("-4.0000002", "unfavorable"), ("-4", "inconclusive"), ("4", "inconclusive"),
])
@pytest.mark.parametrize("lang", ["it", "en"])
@pytest.mark.parametrize("marker", ["DNP", "SNP"])
def test_postnatal_reports_show_exact_log_cpi_and_consistent_interpretation(tmp_path, log_value, category, lang, marker):
    run = make_run(tmp_path, "cpin", marker=marker)
    settings = "output/scientific-settings.json"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpin",
                                "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4}})
    table(run / "output/Summary_Postnatal_CPI.txt", ["Trio", "CPI", "Log10_CPI", "N_sites", "Mismatch_probability"],
          [["T", str(10 ** float(log_value)), log_value, "123456", "0.001"]])
    validation(run, "cpin", {"settings": artifact(run, settings), "summary": artifact(run, "output/Summary_Postnatal_CPI.txt")})
    store = ResultsStore(tmp_path, language=lang)
    (case,) = report_cases(store, "example")
    short = build_report(store, "example", case["id"])
    assert short["workflow"] == "cpin" and short["outcome_category"] == category
    displayed_log = log_value.replace(".", ",") if lang == "it" else log_value
    assert [m["value"] for m in short["facts"]] == [displayed_log, "123456"]
    assert short["facts"][0]["label"] == "log₁₀(CPI)"
    assert "CPI" not in short["headline"] + short["explanation"]
    labels = {"inconclusive": ("INCONCLUSIVO", "INCONCLUSIVE"), "favorable": ("ATTRIBUZIONE DI PATERNITÀ", "PATERNITY ATTRIBUTION"),
              "unfavorable": ("ESCLUSIONE DI PATERNITÀ", "PATERNITY EXCLUSION")}
    assert short["headline"] == labels[category][lang == "en"]
    summary = store.overview("example")["modules"][0]["entries"][0]["summary"]
    assert summary["conclusion"]["title"] == short["headline"]
    detail = build_report(store, "example", case["id"], detailed=True)
    assert detail["facts"][1]["value"] == displayed_log
    assert detail["headline"] == short["headline"] and "log₁₀" in detail["explanation"]


@pytest.mark.parametrize("language", ["en", "it"])
@pytest.mark.parametrize(("raw", "log_value", "category"), [
    ("0", "-350.8661", "unfavorable"), ("0.0", "-350.8661", "unfavorable"), ("Inf", "420.123", "favorable"),
])
def test_postnatal_out_of_range_cpi_uses_the_log_without_rewriting_the_original(tmp_path, language, raw, log_value, category):
    run = make_run(tmp_path, "cpin", marker="SNP")
    settings, summary = "output/scientific-settings.json", "output/Summary_Postnatal_CPI.txt"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpin",
                                "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4}})
    table(run / summary, ["Trio", "CPI", "Log10_CPI", "N_sites", "Mismatch_probability"],
          [["T", raw, log_value, 130, "0.001"]])
    validation(run, "cpin", {"summary": artifact(run, summary), "settings": artifact(run, settings)})
    before = (run / summary).read_bytes()
    store = ResultsStore(tmp_path, language=language)
    entry, = store.overview("example")["modules"][0]["entries"]
    assert entry["row"]["CPI"] == raw
    for data in (entry, entry["summary"]):
        cpi, logarithm = data["metrics"][:2]
        assert cpi["raw_value"] == raw and not cpi["available"] and cpi["value"] is None
        assert logarithm["value"] == log_value and logarithm["available"]
    case, = report_cases(store, "example")
    for detailed in (False, True):
        report = build_report(store, "example", case["id"], detailed=detailed)
        assert report["outcome_category"] == category and "log₁₀(CPI)" in report["explanation"]
        displayed = log_value.replace(".", ",") if language == "it" else log_value
        assert [m["value"] for m in report["facts"]] == [displayed, "130"]
        assert all(m["value"] != raw for m in report["metrics"])
    assert (run / summary).read_bytes() == before


@pytest.mark.parametrize(("bounds", "estimate", "expected"), [
    ((-4, 4), "4.001", "favorable"), ((-4, 4), "-4.001", "unfavorable"),
    ((-3, -2), "-1", "inconclusive"), ((2, 3), "1", "inconclusive"), ((-3, -2), "0", "inconclusive"),
    ((-7, 9), "6", "inconclusive"), ((-4, 4), "4.000", "nonassessable"),
])
def test_prenatal_plot_guides_never_reverse_the_direction_of_evidence_or_assert_parentage(tmp_path, bounds, estimate, expected):
    run = make_run(tmp_path, "cpi")
    settings = "output/scientific-settings.json"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpi",
                                "parameters": {"log_cpi_lower": bounds[0], "log_cpi_upper": bounds[1]}})
    table(run / "output/Summary_FetalFraction_CPI.csv",
          ["Pair", "CPI_medianFF", "N_sites_mother", "N_sites_father"], [["family", estimate, 2, 2]])
    validation(run, "cpi", {"settings": artifact(run, settings), "summary": artifact(run, "output/Summary_FetalFraction_CPI.csv")})
    store = ResultsStore(tmp_path, language="en")
    (case,) = report_cases(store, "example")
    report = build_report(store, "example", case["id"])
    assert report["outcome_category"] == expected
    assert "CPI" not in report["explanation"] and "confirmed" not in report["headline"]
    if estimate == "4.000":
        assert "rounded to three decimal places" in report["explanation"]
        assert report["headline"] == "Paternity conclusion unavailable"
    # Modifying a settings file whose digest was archived invalidates the comparison.
    write_json(run / settings, {"schema_version": 1, "workflow": "cpi",
                                "parameters": {"log_cpi_lower": -0.1, "log_cpi_upper": 0.1}})
    (new_case,) = report_cases(store, "example")
    assert build_report(store, "example", new_case["id"])["outcome_category"] == "nonassessable"


@pytest.mark.parametrize("marker", ["SNP", "DNP"])
@pytest.mark.parametrize(("exact", "rounded", "classification"), [
    ("4.0004", "4", "ATTRIBUZIONE DI PATERNITÀ"), ("4", "4", "INCONCLUSIVO"),
    ("3.9996", "4", "INCONCLUSIVO"), ("-4.0004", "-4", "ESCLUSIONE DI PATERNITÀ"),
    ("-4", "-4", "INCONCLUSIVO"), ("-3.9996", "-4", "INCONCLUSIVO"),
    ("NA", "NA", "CPI NON CALCOLABILE"),
])
def test_prenatal_desktop_and_both_reports_share_full_precision_verdict(tmp_path, marker, exact, rounded, classification):
    run = make_run(tmp_path, "cpi", marker=marker)
    settings, summary = "output/scientific-settings.json", "output/Summary_FetalFraction_CPI.csv"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpi",
                                "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4}})
    sites = 0 if exact == "NA" else 1
    table(run / summary, ["Pair", "Marker_type", "N_sites_mother", "N_sites_father", "CPI_medianFF", "Log10_CPI_medianFF"],
          [["family", marker, sites, sites, rounded, exact]])
    validation(run, "cpi", {"summary": artifact(run, summary), "settings": artifact(run, settings)})
    store = ResultsStore(tmp_path, language="it")
    displayed = store.overview("example")["modules"][0]["entries"][0]["summary"]
    assert displayed["conclusion"]["title"] == classification
    if exact == "NA":
        assert "Nessun sito materno" in displayed["conclusion"]["explanation"]
    else:
        assert float(displayed["metrics"][0]["value"]) == float(exact)
    case, = report_cases(store, "example")
    for detailed in (False, True):
        assert build_report(store, "example", case["id"], detailed=detailed)["headline"] == classification


def _archive_cpi_summary(run, module, settings, values):
    if module == "cpi":
        summary = "output/Summary_FetalFraction_CPI.csv"
        table(run / summary, ["Pair", "N_sites_mother", "N_sites_father", "CPI_medianFF", "Log10_CPI_medianFF"],
              [[f"pair{i}", 2, 1, round(float(value), 3), value] for i, value in enumerate(values)])
    else:
        summary = "output/Summary_Postnatal_CPI.txt"
        table(run / summary, ["Trio", "CPI", "Log10_CPI", "N_sites", "Mismatch_probability"],
              [[f"trio{i}", 10 ** float(value), value, 2, 0.001] for i, value in enumerate(values)])
    validation(run, module, {"summary": artifact(run, summary), "settings": artifact(run, settings)})


@pytest.mark.parametrize("module", ["cpi", "cpin"])
@pytest.mark.parametrize("lang", ["it", "en"])
@pytest.mark.parametrize("exclude,include", [(False, False), (True, False), (False, True), (True, True)])
def test_each_verified_cpi_bound_has_independent_membership_in_desktop_and_reports(tmp_path, module, lang, exclude, include):
    run = make_run(tmp_path, module)
    settings = "output/scientific-settings.json"
    parameters = {"log_cpi_lower": -3, "log_cpi_upper": 2,
                  "log_cpi_exclude_at_lower": exclude, "log_cpi_include_at_upper": include}
    write_json(run / settings, {"schema_version": 1, "workflow": module, "parameters": parameters})
    values = ("-3", "-2.9999", "1.9999", "2")
    _archive_cpi_summary(run, module, settings, values)
    store = ResultsStore(tmp_path, language=lang)
    entries = store.overview("example")["modules"][0]["entries"]
    expected = ["unfavorable" if exclude else "inconclusive", "inconclusive", "inconclusive",
                "favorable" if include else "inconclusive"]
    for entry, case, category in zip(entries, report_cases(store, "example"), expected, strict=True):
        assert entry["summary"]["conclusion"]["category"] == category
        short = build_report(store, "example", case["id"])
        detail = build_report(store, "example", case["id"], detailed=True)
        assert short["outcome_category"] == detail["outcome_category"] == category
        assert short["headline"] == detail["headline"] == entry["summary"]["conclusion"]["title"]
        if exclude or include:
            left, right = ("<" if exclude else "≤"), ("<" if include else "≤")
            assert f"-3 {left} log₁₀(CPI) {right} 2" in detail["explanation"]
        else:
            assert "[-3, 2]" in detail["explanation"]


@pytest.mark.parametrize("module", ["cpi", "cpin"])
@pytest.mark.parametrize("magnitude", [4.1, 4.2])
@pytest.mark.parametrize("decisive", [False, True, None], ids=["inconclusive", "decisive", "legacy"])
def test_cpi_native_decimals_and_adjacent_values_in_archive_and_reports(tmp_path, module, magnitude, decisive):
    run = make_run(tmp_path, module)
    settings = "output/scientific-settings.json"
    # Preserve the 17-digit numeric tokens produced by R, including the side of
    # the decimal value on which each binary64 threshold falls.
    flags = "" if decisive is None else (
        f', "log_cpi_exclude_at_lower": {json.dumps(decisive)}, "log_cpi_include_at_upper": {json.dumps(decisive)}'
    )
    (run / settings).write_text(
        f'{{"schema_version":1,"workflow":"{module}","parameters":{{'
        f'"log_cpi_lower":{-magnitude:.17g},"log_cpi_upper":{magnitude:.17g}{flags}}}}}', encoding="utf-8")
    values = [format(value, ".17g") for limit in (-magnitude, magnitude)
              for value in (math.nextafter(limit, -math.inf), limit, math.nextafter(limit, math.inf))]
    _archive_cpi_summary(run, module, settings, values)
    expected = ["unfavorable", "unfavorable" if decisive else "inconclusive", "inconclusive",
                "inconclusive", "favorable" if decisive else "inconclusive", "favorable"]
    positions = ["below", "at_lower", "between", "between", "at_upper", "above"]
    for language in ("it", "en"):
        store = ResultsStore(tmp_path, language=language)
        entries = store.overview("example")["modules"][0]["entries"]
        assert [e["summary"]["guide_band"]["position"] for e in entries] == positions
        assert [e["summary"]["conclusion"]["category"] for e in entries] == expected
        cases = report_cases(store, "example")
        for index, bound in ((1, "lower"), (4, "upper")):
            entry = entries[index]
            band = entry["summary"]["guide_band"]
            exact = str(float(values[index]))
            assert band[bound] == band["log_value"] == exact
            assert entry["summary"]["metrics"][int(module == "cpin")]["value"] == exact
            assert entry["row"]["Log10_CPI" if module == "cpin" else "Log10_CPI_medianFF"] == values[index]
            for detailed in (False, True):
                report = build_report(store, "example", cases[index]["id"], detailed=detailed)
                assert report["outcome_category"] == expected[index]
                assert report["headline"] == entry["summary"]["conclusion"]["title"]
                displayed = exact.replace(".", ",") if language == "it" else exact
                if detailed:
                    assert displayed in report["explanation"]
                if module == "cpin":
                    assert report["facts"][int(detailed)]["value"] == displayed


@pytest.mark.parametrize("lower,upper", [("-4", "1e309"), ("-4", "1e-500"), ("4", "4.0000000000000001")])
def test_unrepresentable_or_indistinguishable_cpi_bounds_cannot_classify(tmp_path, lower, upper):
    run = make_run(tmp_path, "cpin")
    settings = "output/scientific-settings.json"
    (run / settings).write_text(
        f'{{"schema_version":1,"workflow":"cpin","parameters":{{"log_cpi_lower":{lower},"log_cpi_upper":{upper}}}}}',
        encoding="utf-8")
    _archive_cpi_summary(run, "cpin", settings, ["5"])
    store = ResultsStore(tmp_path, language="en")
    entry, = store.overview("example")["modules"][0]["entries"]
    assert entry["summary"]["guide_band"] is None
    assert entry["summary"]["conclusion"]["category"] == "nonassessable"


@pytest.mark.parametrize("lower,upper,estimate", [(2, 3, 2), (-3, -2, -2), (0, 3, 0), (-3, 0, 0)])
def test_exact_cpi_bounds_cannot_reverse_evidence_or_classify_zero(tmp_path, lower, upper, estimate):
    run = make_run(tmp_path, "cpin")
    settings, summary = "output/scientific-settings.json", "output/Summary_Postnatal_CPI.txt"
    parameters = {"log_cpi_lower": lower, "log_cpi_upper": upper,
                  "log_cpi_exclude_at_lower": True, "log_cpi_include_at_upper": True}
    write_json(run / settings, {"schema_version": 1, "workflow": "cpin", "parameters": parameters})
    table(run / summary, ["Trio", "CPI", "Log10_CPI", "N_sites", "Mismatch_probability"],
          [["family", 10 ** estimate, estimate, 2, 0.001]])
    validation(run, "cpin", {"summary": artifact(run, summary), "settings": artifact(run, settings)})
    store = ResultsStore(tmp_path, language="en")
    outcome = store.overview("example")["modules"][0]["entries"][0]["summary"]
    assert outcome["conclusion"]["category"] == "inconclusive"
    assert outcome["guide_band"]["exclude_at_lower"] is (lower < 0)
    assert outcome["guide_band"]["include_at_upper"] is (upper > 0)
    case, = report_cases(store, "example")
    report = build_report(store, "example", case["id"], detailed=True)
    interval = "-3 < log₁₀(CPI) ≤ 0" if lower < 0 else "0 ≤ log₁₀(CPI) < 3"
    assert interval in report["explanation"]


@pytest.mark.parametrize("module", ["cpi", "cpin"])
@pytest.mark.parametrize("lower,upper,estimate,interval", [(2, 3, 1, "[0, 3]"), (-3, -2, -1, "[-3, 0]")])
def test_report_inconclusive_interval_includes_the_sign_rule(tmp_path, module, lower, upper, estimate, interval):
    run = make_run(tmp_path, module)
    settings = "output/scientific-settings.json"
    write_json(run / settings, {"schema_version": 1, "workflow": module, "parameters": {
        "log_cpi_lower": lower, "log_cpi_upper": upper,
        "log_cpi_exclude_at_lower": False, "log_cpi_include_at_upper": False}})
    if module == "cpi":
        summary = "output/Summary_FetalFraction_CPI.csv"
        table(run / summary, ["Pair", "N_sites_mother", "N_sites_father", "CPI_medianFF", "Log10_CPI_medianFF"],
              [["family", 2, 1, estimate, estimate]])
    else:
        summary = "output/Summary_Postnatal_CPI.txt"
        table(run / summary, ["Trio", "CPI", "Log10_CPI", "N_sites", "Mismatch_probability"],
              [["family", 10 ** estimate, estimate, 2, 0.001]])
    validation(run, module, {"summary": artifact(run, summary), "settings": artifact(run, settings)})
    for language in ("it", "en"):
        store = ResultsStore(tmp_path, language=language)
        case, = report_cases(store, "example")
        report = build_report(store, "example", case["id"], detailed=True)
        assert report["outcome_category"] == "inconclusive"
        assert interval in report["explanation"]


@pytest.mark.parametrize("flags", [
    {"log_cpi_exclude_at_lower": True},
    {"log_cpi_include_at_upper": False},
    {"log_cpi_exclude_at_lower": 0, "log_cpi_include_at_upper": True},
    {"log_cpi_exclude_at_lower": False, "log_cpi_include_at_upper": "false"},
])
def test_incomplete_or_mistyped_cpi_policy_blocks_classification(tmp_path, flags):
    run = make_run(tmp_path, "cpin")
    settings, summary = "output/scientific-settings.json", "output/Summary_Postnatal_CPI.txt"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpin",
                                "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4, **flags}})
    table(run / summary, ["Trio", "CPI", "Log10_CPI", "N_sites", "Mismatch_probability"],
          [["family", 10000, 4, 2, 0.001]])
    validation(run, "cpin", {"summary": artifact(run, summary), "settings": artifact(run, settings)})
    store = ResultsStore(tmp_path, language="en")
    summary = store.overview("example")["modules"][0]["entries"][0]["summary"]
    assert summary["guide_band"] is None
    assert summary["conclusion"]["category"] == "nonassessable"
    assert "failed verification" in summary["guide_note"]


@pytest.mark.parametrize(("median_log", "category"), [
    ("4.0004", "favorable"), ("3.9996", "inconclusive"), ("4", "nonassessable"),
])
def test_legacy_rounded_prenatal_summary_recovers_only_a_decisive_verified_median_iteration(tmp_path, median_log, category):
    run = make_run(tmp_path, "cpi")
    settings, summary = "output/scientific-settings.json", "output/Summary_FetalFraction_CPI.csv"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpi",
                                "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4}})
    table(run / summary, ["Pair", "Cutoff", "CPI_medianFF", "N_sites_mother", "N_sites_father"],
          [["family", "Full", 4, 2, 1]])
    curve = "output/curves/family_panel_1.tsv"
    table(run / curve, ["Iteration", "log_CPI"], [[1, -8], [2, median_log]])
    descriptor = artifact(run, curve, cutoff="Full", prenatal_support={"median_fetal_reads": 2, "paternal_used_at_median": 1})
    validation(run, "cpi", {"summary": artifact(run, summary), "settings": artifact(run, settings),
                            "cpi-pairs": [{"pair": "chosen", "native_pair": "family", "curves": [descriptor]}]})
    store = ResultsStore(tmp_path, language="en")
    displayed = store.overview("example")["modules"][0]["entries"][0]["summary"]
    assert displayed["conclusion"]["category"] == category
    if category != "nonassessable":
        assert displayed["metrics"][0]["value"] == median_log
    case, = report_cases(store, "example")
    assert build_report(store, "example", case["id"])["outcome_category"] == category
    table(run / curve, ["Iteration", "log_CPI"], [[1, -8], [2, "4.0003"]])
    assert not report_cases(store, "example")


def test_legacy_corrupt_curve_does_not_hide_other_families_in_one_summary(tmp_path):
    run = make_run(tmp_path, "cpi")
    settings, summary = "output/scientific-settings.json", "output/Summary_FetalFraction_CPI.csv"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpi",
                                "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4}})
    families = ("alpha", "beta", "gamma")
    table(run / summary, ["Pair", "Cutoff", "CPI_medianFF", "N_sites_mother", "N_sites_father"],
          [[name, "Full", 4, 2, 1] for name in families])
    pairs = []
    for name in families:
        curve = f"output/curves/{name}_panel_1.tsv"
        table(run / curve, ["Iteration", "log_CPI"], [[1, -8], [2, "4.0004"]])
        descriptor = artifact(run, curve, cutoff="Full", prenatal_support={"median_fetal_reads": 2, "paternal_used_at_median": 1})
        pairs.append({"pair": name, "native_pair": name, "curves": [descriptor]})
    validation(run, "cpi", {"summary": artifact(run, summary), "settings": artifact(run, settings), "cpi-pairs": pairs})
    store = ResultsStore(tmp_path, language="en")
    first, _, last = report_cases(store, "example")
    table(run / "output/curves/beta_panel_1.tsv", ["Iteration", "log_CPI"], [[1, -8], [2, "4.0003"]])
    options = report_case_options(store, "example")
    assert options["cases"] == [first, last]
    assert any("beta_panel_1.tsv" in note for note in options["notes"])
    assert build_report(store, "example", last["id"])["outcome_category"] == "favorable"


@pytest.mark.parametrize("language,reason,basis", [
    ("it", "Nessun sito paterno utilizzabile", "Nessun sito dei gruppi HET e HOM"),
    ("en", "No usable paternal site", "No HET or HOM sites"),
])
def test_prenatal_zero_contributors_are_distinct_from_candidates_and_absent_median(tmp_path, language, reason, basis):
    run = make_run(tmp_path, "cpi", marker="SNP")
    summary = "output/Summary_FetalFraction_CPI.csv"
    settings = "output/scientific-settings.json"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpi",
                                "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4}})
    table(run / summary,
          ["Pair", "N_sites_mother", "N_sites_father", "CPI_medianFF", "Log10_CPI_medianFF",
           "Include_homozygous_child", "N_sites_HET_child", "N_sites_HOM_child"],
          [["no-contributor", 1, 1, "NA", "NA", "TRUE", 0, 0],
           ["no-median", 0, 0, "NA", "NA", "TRUE", 0, 1],
           ["missing-count", 1, 1, "NA", "NA", "TRUE", "NA", 0]])
    validation(run, "cpi", {"summary": artifact(run, summary), "settings": artifact(run, settings)})
    store = ResultsStore(tmp_path, language=language)
    zero, no_median, incomplete = store.overview("example")["modules"][0]["entries"]
    assert zero["row"]["N_sites_father"] == "1"
    assert zero["row"]["paternal_used_at_median"] == "0"
    assert reason in zero["summary"]["conclusion"]["explanation"]
    for entry in (no_median, incomplete):
        assert "paternal_used_at_median" not in entry["row"]
        assert reason not in entry["summary"]["conclusion"]["explanation"]
    case = report_cases(store, "example")[0]
    for detailed in (False, True):
        report = build_report(store, "example", case["id"], detailed=detailed)
        assert report["outcome_category"] == "nonassessable"
        assert reason in report["explanation"]
        assert any(metric["value"] == "0" for metric in report["facts"])
        if detailed:
            assert basis in report["result_basis"]


def test_revised_prenatal_pdf_uses_valid_sites_and_only_the_selected_hom_panel(tmp_path):
    run = make_run(tmp_path, "cpi", marker="SNP")
    settings = "output/scientific-settings.json"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpi",
                                "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4}})
    table(run / "output/Summary_FetalFraction_CPI.csv",
          ["Pair", "Cutoff", "N_sites_mother", "N_sites_father", "CPI_medianFF", "Include_homozygous_child",
           "Min_coverage", "N_sites_HET_child", "N_sites_HOM_child", "Log10_CPI_HET_child", "Log10_CPI_HOM_child"],
          [["pair", panel, 1, 0, "-5", "TRUE", "NA", 0, 1, 0, "-5"] for panel in ("First", "Second")])
    curves = []
    for i, panel in enumerate(("First", "Second"), 1):
        curve = f"output/curves/pair_panel_{i}.tsv"
        sites = f"output/pair_panel_{i}_HOM_child_sites.txt"
        table(run / curve, ["Iteration", "log_CPI", "InfSites_father", "NotMismatch", "Mismatch",
                            "N_sites_HET_child", "N_sites_HOM_child"], [[2, -5, 1, 0, 1, 0, 1]])
        table(run / sites, ["chr", "pos", "Paternal_allele", "Paternity_Index"], [["chr1", i * 10, "REF", "0.00001"]])
        curves.append(artifact(run, curve, cutoff=panel, hom_sites=artifact(run, sites)))
    validation(run, "cpi", {"summary": artifact(run, "output/Summary_FetalFraction_CPI.csv"),
                            "cpi-pairs": [{"pair": "selection", "native_pair": "pair", "curves": curves}],
                            "settings": artifact(run, settings)})
    store = ResultsStore(tmp_path, language="en")
    cases = report_cases(store, "example")
    assert len(cases) == 2
    for i, case in enumerate(cases, 1):
        report = build_report(store, "example", case["id"], detailed=True)
        assert report["outcome_category"] == "unfavorable"
        assert "1 site contributed" in report["result_basis"]
        assert report["tables"][1]["rows"] == [["chr1", str(i * 10), "REF", "0.00001"]]
        assert [p["y"] for p in report["charts"][-1]["points"]] == [0, -5]
        assert {"label": "Minimum coverage per individual", "value": "Off"} in report["metrics"]
        assert any("experimental" in note for note in report["notes"])
        short = build_report(store, "example", case["id"])
        assert short["facts"] == [{"label": "DNA positions compared", "value": "1"}]


@pytest.mark.parametrize("language,headline,description", [
    ("it", "Sesso fetale non classificato", "devono essere validati"),
    ("en", "Fetal sex not classified", "need validation"),
])
def test_unqualified_fetal_sex_combination_explains_why_classification_is_unavailable(
        tmp_path, language, headline, description):
    run = make_run(tmp_path, "fetal-sex")
    relative = "output/Fetal_sex_summary.txt"
    table(run / relative, ["Sample", "Fetal_sex", "N_A_sites", "N_X_sites", "N_Y_sites_used",
                          "Marker_autosomes", "Marker_x", "Marker_y", "Classification_status"],
          [["Plasma", "Not classified", 1, 1, 1, "SNP", "DNP", "DNP", "unqualified_marker_combination"]])
    validation(run, "fetal-sex", {"summary": artifact(run, relative)})
    store = ResultsStore(tmp_path, language=language)
    case, = report_cases(store, "example")
    for detailed in (False, True):
        report = build_report(store, "example", case["id"], detailed=detailed)
        assert report["headline"] == headline
        assert description in report["explanation"]
        assert all(marker in report["explanation"] for marker in ("(SNP)", "X (DNP)", "Y (DNP)"))


@pytest.mark.parametrize(("module", "filename", "headers", "cells", "replacement"), [
    ("cpin", "Summary_Postnatal_CPI.txt",
     ["Trio", "Marker_type", "CPI", "Log10_CPI", "N_sites", "Mismatch_probability"],
     ["Family", "SNP", "1", "0", "3", "0.001"], ["Family", "SNP", "100000", "5", "3", "0.001"]),
    ("cpi", "Summary_FetalFraction_CPI.csv", ["Pair", "CPI_medianFF", "N_sites_mother", "N_sites_father"],
     ["Family", "0", "3", "3"], ["Family", "5", "3", "3"]),
    ("contamination", "contamination_summary.txt", ["individuo", "mean_contamination", "informative_sites"],
     ["Father", "0", "2"], ["Father", "0.5", "2"]),
    ("fetal-sex", "Fetal_sex_summary.txt", ["Sample", "Fetal_sex", "N_A_sites", "N_X_sites", "N_Y_sites_used"],
     ["Plasma", "F", "16", "4", "10"], ["Plasma", "M", "16", "4", "10"]),
])
def test_archive_checks_summary_at_selection_and_export(tmp_path, module, filename, headers, cells, replacement):
    from newpat.desktop.report_bundle import build_bundle
    from newpat.errors import ValidationError

    run = make_run(tmp_path, module, marker="SNP")
    relative = "output/" + filename
    path = run / relative
    table(path, headers, [cells])
    evidence = {"summary": artifact(run, relative)}
    validation(run, module, evidence)
    store = ResultsStore(tmp_path, language="en")
    case, = report_cases(store, "example")
    selected = [case["id"]]
    report = build_bundle(store, "example", selected, "summary")["results"][0]
    assert not any("verify this summary" in note for note in report["notes"])

    table(path, headers, [replacement])
    for reason in ("has changed", "unavailable"):
        if reason == "unavailable":
            path.unlink()
        fresh = report_case_options(ResultsStore(tmp_path, language="en"), "example")
        assert fresh["cases"] == []
        assert any(filename in note and reason in note for note in fresh["notes"])
        with pytest.raises(ValidationError, match=filename):
            build_bundle(store, "example", selected, "combined")
        with pytest.raises(ValueError, match=filename):
            build_report(store, "example", selected[0])

    table(path, headers, [cells])
    assert report_cases(store, "example")[0]["id"] == selected[0]
    validation(run, module, {"summary": {"path": relative, "sha256": 4}})
    assert not report_case_options(store, "example")["cases"]
    validation(run, module, {"summary": {"path": relative}})
    legacy = report_case_options(store, "example")
    assert len(legacy["cases"]) == 1 and any(filename in note and "no SHA-256" in note for note in legacy["notes"])
    with pytest.raises(ValidationError, match=filename):
        build_bundle(store, "example", selected, "summary")
    bundle = build_bundle(store, "example", [legacy["cases"][0]["id"]], "combined")
    for model in (bundle["results"][0], bundle["summary_results"][0]):
        assert model["headline"] == report["headline"]
        assert sum("no SHA-256" in note for note in model["notes"]) == 1


@pytest.mark.parametrize(("module", "filename", "headers", "cells"), [
    ("cpin", "Summary_Postnatal_CPI.txt", ["Trio", "CPI", "Log10_CPI", "N_sites", "Mismatch_probability"],
     ["Family", "1000", "3", "7", "0.001"]),
    ("cpi", "Summary_FetalFraction_CPI.csv", ["Pair", "CPI_medianFF", "N_sites_mother", "N_sites_father"],
     ["Family", "3", "7", "2"]),
])
@pytest.mark.parametrize(("state", "reason"), [
    ("changed", "failed verification"), ("missing", "is missing"), ("legacy", "no SHA-256"),
    ("invalid_contents", "failed verification"), ("invalid_digest", "failed verification"),
])
def test_unverifiable_settings_preserve_cpi_and_withhold_interpretation(tmp_path, module, filename, headers, cells, state, reason):
    from newpat.desktop.report_bundle import build_bundle
    from newpat.errors import ValidationError

    run = make_run(tmp_path, module, marker="SNP")
    relative = "output/" + filename
    settings = "output/scientific-settings.json"
    table(run / relative, headers, [cells])
    document = {"schema_version": 1, "workflow": module, "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4}}
    write_json(run / settings, document)
    evidence = {"summary": artifact(run, relative), "scientific-settings": artifact(run, settings)}
    validation(run, module, evidence)
    store = ResultsStore(tmp_path, language="en")
    original, = report_cases(store, "example")
    assert build_report(store, "example", original["id"])["outcome_category"] == "inconclusive"
    if state == "missing":
        (run / settings).unlink()
    else:
        # A log CPI of 3 would favor paternity if the unverified upper limit of 2 were used.
        document["parameters"]["log_cpi_upper"] = 2
        write_json(run / settings, document)
        if state == "legacy":
            del evidence["scientific-settings"]["sha256"]
        elif state == "invalid_contents":
            (run / settings).write_text("{", encoding="utf-8")
            evidence["scientific-settings"] = artifact(run, settings)
        elif state == "invalid_digest":
            evidence["scientific-settings"]["sha256"] = 4
        validation(run, module, evidence)
    entry, = store.overview("example")["modules"][0]["entries"]
    note = entry["summary"]["guide_note"]
    assert "scientific-settings.json" in note and reason in note
    assert entry["summary"]["guide_band"] is None
    options = report_case_options(store, "example")
    replacement, = options["cases"]
    assert any(note in warning for warning in options["notes"])
    with pytest.raises(ValidationError, match="scientific-settings.json"):
        build_bundle(store, "example", [original["id"]], "combined")
    bundle = build_bundle(store, "example", [replacement["id"]], "combined")
    for model in (bundle["results"][0], bundle["summary_results"][0]):
        assert model["outcome_category"] == "nonassessable" and note in model["notes"]
        assert "3" in [fact["value"] for fact in model["facts"]]
        if module == "cpin":
            assert "1000" in [fact["value"] for fact in model["facts"]]


def test_archived_summary_digest_covers_undisplayed_rows_and_exact_csv_bytes(tmp_path, monkeypatch):
    from newpat.desktop import results

    run = make_run(tmp_path, "contamination")
    relative = "output/contamination_summary.txt"
    path = run / relative
    # Match the underlying CRLF bytes, including BOM and a quoted multiline identifier.
    raw = b'\xef\xbb\xbfindividuo\tmean_contamination\tinformative_sites\r\n"first\r\nrow"\t0.2\t3\r\n'
    path.write_bytes(raw + b"second\t0.1\t2\r\n" * 10000)
    validation(run, "contamination", {"summary": artifact(run, relative)})
    monkeypatch.setattr(results, "_MAX_SUMMARY", 1)
    store = ResultsStore(tmp_path, language="en")
    assert len(report_cases(store, "example")) == 1
    with path.open("ab") as stream:
        stream.write(b"last\t0.3\t2\r\n")
    assert report_cases(store, "example") == []


@pytest.mark.parametrize("language", ["en", "it"])
def test_cpi_portable_panel_names_distinguish_private_and_unprintable_labels(tmp_path, language):
    names = [r"Nord\Test", r"Sud\Test", "A:X/Y", "B:X/Y", "研究一", "研究二",
             "Very long panel identifier " * 2 + "A", "Very long panel identifier " * 2 + "B"]
    run = make_run(tmp_path, "cpi")
    table(run / "output/Summary_FetalFraction_CPI.csv",
          ["Pair", "Cutoff", "CPI_medianFF", "N_sites_mother", "N_sites_father"],
          [["family", panel, index, 5, 3] for index, panel in enumerate(names)])
    validation(run, "cpi", {"cpi-pairs": [{"pair": "M:F", "native_pair": "family",
                                            "mother": {"sample": "M"}, "father": {"sample": "F"}}]})
    store = ResultsStore(tmp_path, language=language)
    cases = report_cases(store, "example")
    selections = set()
    for number, case in enumerate(cases, 1):
        report = build_report(store, "example", case["id"], detailed=True)
        text = report["selection"]
        ref = f"[{'row' if language == 'en' else 'riga'} {number}]"
        assert ref in text and ref in case["label"] and ref in report["archive_entry"]
        assert not any(part in json.dumps(report) for part in ("Nord", "Sud", "A:X", "B:X"))
        if number in (5, 6):
            assert "U+7814 U+7A76" in text
        selections.add(text[:41])
    assert len(selections) == len(names)
