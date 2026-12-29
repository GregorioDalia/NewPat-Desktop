"""Desktop result contracts: native identity, units, paging and scoped access."""
import csv
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from newpat.desktop.results import ResultsStore, column_description
from newpat.desktop.app import DesktopApplication


@pytest.fixture
def archive(tmp_path):
    root = tmp_path / "runs"
    root.mkdir()
    return root


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def table(path, columns, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out, delimiter="," if path.suffix == ".csv" else "\t")
        writer.writerow(columns)
        writer.writerows(rows)


def make_run(root, module="contamination", name="example", marker="DNP", mapping=None):
    run = root / name
    run.mkdir(parents=True)
    write_json(run / "run.json", {"schema_version": 1, "workflow": module, "status": "succeeded",
               "run_name": "Esperimento è", "started_at": "2026-11-15T10:00:00Z", "finished_at": "2026-11-15T10:01:00Z",
               "source": {"newpat_version": "0.8.99"}, "parameters": {"marker_type": marker, "sample_mapping": mapping or [
                   {"sample_id": "A", "original_path": r"D:\campioni\Campione è.txt"}]}})
    (run / "output").mkdir()
    return run


def test_archived_experiment_keeps_logging_failure_separate_from_run_status(archive):
    run = make_run(archive)
    metadata = json.loads((run / "run.json").read_bytes())
    store = ResultsStore(archive)
    for reason in ("disk full", "", None, {"error": 1}):
        write_json(run / "run.json", {**metadata, "log_error": reason})
        record = store.get_run("example")
        assert record["status"] == "succeeded" and record["error"] is None
        assert record.get("log_error") == ("disk full" if reason == "disk full" else None)


def test_archived_experiment_only_recovers_a_matching_terminal_diagnosis(archive):
    run = make_run(archive)
    store = ResultsStore(archive)
    metadata = json.loads((run / "run.json").read_bytes())
    failure = {"type": "RuntimeExecutionError", "message": "old diagnostic"}
    command = {"status": "failed", "returncode": 137,
               "container_diagnostics": {"diagnosis": {"kind": "sigkill_unconfirmed"}}}

    def reopen(error, commands, status="failed"):
        write_json(run / "run.json", {**metadata, "status": status, "commands": commands, "error": error})
        original = (run / "run.json").read_bytes()
        observed = store.get_run("example")["error"]
        assert (run / "run.json").read_bytes() == original
        return observed

    assert reopen(failure, [command]) == {**failure, "code": "sigkill_unconfirmed"}
    cancelled = {"type": "KeyboardInterrupt", "message": ""}
    assert reopen(cancelled, [command], "interrupted") == {**cancelled, "code": "interrupted"}
    for error in ("old text", {**failure, "code": "runtime_timeout"}, {**failure, "type": "ValidationError"}):
        assert reopen(error, [command]) == error
    for last in (None, {}, {**command, "returncode": 0}, {**command, "status": "succeeded"},
                 {**command, "container_diagnostics": {"diagnosis": "unknown"}}):
        assert reopen(failure, [command, last]) == failure


def test_archive_dnp_access_requires_an_actual_dispatch(archive):
    run = make_run(archive, "dnp-call")
    store = ResultsStore(archive)
    diagnostic = run / "work/dnp-pileup.json"
    assert store.get_run("example")["dnp_acquisitions"] == []
    write_json(diagnostic, {"schema_version": 1, "strategy": "indexed-chromosomes",
                            "parallel": {"workers": 1, "reason": "stale-index"}})
    assert store.get_run("example")["dnp_acquisitions"] == []
    for method in ("private-alignment-index", "private-target-index", ["unknown"]):
        parallel = {"workers": 2, "planned_workers": 2, "reason": "indexed-chromosomes"}
        write_json(diagnostic, {"schema_version": 1, "index_access": method, "parallel": parallel})
        expected = [{"method": method, **parallel}] if isinstance(method, str) else []
        assert store.get_run("example")["dnp_acquisitions"] == expected


def test_archived_dnp_phase_override_uses_assigned_workers_and_recorded_limit(archive):
    run = make_run(archive, "dnp-call")
    store = ResultsStore(archive)
    meta = json.loads((run / "run.json").read_bytes())
    # Counts and decisions from the native synthetic DNP distributed-timing run.
    access = {"schema_version": 1, "index_access": "private-target-index",
              "parallel": {"workers": 3, "planned_workers": 3, "reason": "indexed-chromosomes"}}
    budget = {"schema_version": 1, "interface": "newpat-parallel-v1", "tasks": 4,
              "workers": 3, "reason": "acquisition-memory-budget", "max_workers": 4}
    blocks = {"schema_version": 1, "status": "succeeded", "scheduling_strategy": "global-sample-blocks",
              "workers": 2, "observed_workers": 2, "task_count": 2}
    work = run / "work"
    write_json(work / "dnp-pileup.json", access)
    write_json(work / "dnp-acquisition-budget.json", budget)
    write_json(work / "dnp-blocks.json", blocks)
    assert store.get_run("example")["dnp_worker_reductions"] == []
    meta["execution_options"] = {"max_workers": 4}
    meta["concurrent_execution"] = {"requested_options": {"dnp_pileup_workers": 4, "dnp_r_workers": 4}}
    write_json(run / "run.json", meta)
    pileup, r = store.get_run("example")["dnp_worker_reductions"]
    assert pileup == {"phase": "pileup", "requested": 4, "planned": 3, "assigned": 3,
                      "reason": "acquisition-memory-budget"}
    assert r == {"phase": "r", "requested": 4, "assigned": 2, "reason": "task-count"}

    # A full allocation with a lower observed peak is not an allocation reduction.
    write_json(work / "dnp-blocks.json", {**blocks, "workers": 4, "task_count": 6})
    assert store.get_run("example")["dnp_worker_reductions"] == [pileup]
    for partial in ({"observed_workers": 1}, {**blocks, "status": "started"}, {**blocks, "workers": True}):
        write_json(work / "dnp-blocks.json", partial)
        assert store.get_run("example")["dnp_worker_reductions"] == [pileup]
    write_json(work / "dnp-pileup.json", {"schema_version": 1, "index_access": "sequential-scan"})
    assert store.get_run("example")["dnp_worker_reductions"] == []


def validation(run, module, artifacts, warnings=None):
    write_json(run / "work/scientific-validation.json", {"schema_version": 1, "workflow": module,
               "status": "validated", "artifacts": artifacts, "quality_warnings": warnings or []})


def artifact(run, relative, **kw):
    return {"path": relative, "sha256": hashlib.sha256((run / relative).read_bytes()).hexdigest(), **kw}


def file_named(store, name, run="example"):
    return next(f for f in store.files(run) if f["name"] == name)


def summary_metrics(entry):
    return {metric["key"]: metric["value"] for metric in entry["summary"]["metrics"]}


def test_original_precision_zero_and_na_survive_table_and_summary(archive):
    run = make_run(archive)
    table(run / "output/contamination_summary.txt", ["individuo", "informative_sites", "mean_contamination", "sd_contamination"],
          [["native-A", "2", "0", "0.0353553390593274"], ["native-B", "0", "NA", "NA"]])
    table(run / "output/contamination_native-A.txt", ["chr", "pos1", "pos2", "contamination"], [["chr1", "1", "2", "0.1234567890123456789"]])
    validation(run, "contamination", {"contamination-tables": [artifact(run, "output/contamination_native-A.txt", sample="A", native_name="native-A")]})
    store = ResultsStore(archive)
    f = file_named(store, "contamination_summary.txt")
    page = store.table("example", f["id"])
    assert page["rows"][0]["sd_contamination"] == "0.0353553390593274"
    entries = store.overview("example")["modules"][0]["entries"]
    zero, missing = [e["metrics"][0] for e in entries]
    assert zero["value"] == "0" and zero["available"] and zero["scale"] == 100
    assert missing["value"] is None and not missing["available"] and missing["raw_value"] == "NA"
    assert entries[0]["sample_id"] == "A" and entries[0]["sample_label"] == "Campione è.txt"
    assert entries[0]["metrics"][1]["unit"] == "punti %"
    assert entries[0]["summary"]["kind"] == "contamination"
    assert summary_metrics(entries[0]) == {"mean_contamination": "0", "sd_contamination": "0.0353553390593274", "informative_sites": "2"}
    assert summary_metrics(entries[1]) == {"mean_contamination": None, "sd_contamination": None, "informative_sites": "0"}
    assert store.file_path("example", f["id"]).read_bytes() == (run / "output/contamination_summary.txt").read_bytes()


def test_large_table_pagination_filters_and_original_row_numbers(archive):
    run = make_run(archive, "snp-call", marker="SNP")
    table(run / "output/SNPcall_output.txt", ["chr", "pos", "GT", "total_count"],
          [["chr1" if i % 2 else "chr2", i + 1, "NA" if i % 3 == 0 else "0/1", "100"] for i in range(1201)])
    store = ResultsStore(archive)
    f = file_named(store, "SNPcall_output.txt")
    page = store.table("example", f["id"], offset=20, limit=10, query="chr1", filters={"GT": ["NA"]})
    assert page["total"] == 1201 and page["matched"] == 200 and page["has_more"]
    assert len(page["rows"]) == 10 and page["row_numbers"][0] == 123
    assert page["rows"][0] == {"chr": "chr1", "pos": "124", "GT": "NA", "total_count": "100"}
    stats = store.overview("example")["modules"][0]["entries"][0]
    assert stats["site_count"] == 1201 and stats["unassigned"] == 401 and stats["read_observations"] == 120100
    assert stats["summary"]["kind"] == "genotypes"
    assert summary_metrics(stats) == {"site_count": "1201", "assigned": "800", "unassigned": "401",
                                     "hom_ref": "0", "heterozygous": "800", "hom_alt": "0"}
    with pytest.raises(ValueError):
        store.table("example", f["id"], limit=1001)
    with pytest.raises(ValueError):
        store.table("example", f["id"], filters={"not-a-column": "x"})


@pytest.mark.parametrize(("extension", "delimiter"), [("csv", ","), ("tsv", "\t")])
def test_table_filters_count_logical_records_and_preserve_quoted_cells(archive, extension, delimiter):
    run = make_run(archive)
    path = run / f"output/quoted.{extension}"
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=delimiter)
        writer.writerows([["note", "value"], ["unrelated", "NA"], [],
                          ["Straße\r\nquoted" + delimiter + ' "item"', "0"], ["Straße", "NA"]])
    store = ResultsStore(archive)
    file_id = file_named(store, path.name)["id"]
    page = store.table("example", file_id, limit=1, query="STRASSE", filters={"value": ["0", "NA"]})
    assert page["rows"] == [{"note": "Straße\r\nquoted" + delimiter + ' "item"', "value": "0"}]
    assert (page["total"], page["matched"], page["row_numbers"], page["has_more"]) == (3, 2, [1], True)
    assert store.table("example", file_id, offset=1, query="STRASSE")["rows"] == [{"note": "Straße", "value": "NA"}]
    assert store.table("example", file_id, filters={"value": []})["matched"] == 0
    with path.open("ab") as stream:
        stream.write(b"incomplete\r\n")
    with pytest.raises(ValueError, match="riga 5"):
        store.table("example", file_id, limit=1)


def test_invalid_tables_and_mid_read_mutation_are_rejected(archive, monkeypatch):
    run = make_run(archive)
    target = run / "output/bad.tsv"
    target.write_text("a\ta\n1\t2\n")
    store = ResultsStore(archive)
    f = file_named(store, "bad.tsv")
    with pytest.raises(ValueError, match="duplicate"):
        store.table("example", f["id"])
    target.write_text("a\tb\n1\n")
    with pytest.raises(ValueError, match="completa"):
        store.table("example", f["id"])
    target.write_text("a\tb\n1\t2\n")
    from newpat.desktop import result_tables
    original = result_tables._checked_records
    def changed(reader, width):
        yield from original(reader, width)
        target.write_text("a\tb\n3\t4\nextra\trow\n")
    monkeypatch.setattr(result_tables, "_checked_records", changed)
    with pytest.raises(ValueError, match="cambiato"):
        store.table("example", f["id"])


def test_native_dnp_aliases_map_to_recorded_samples_not_list_position(archive):
    mapping = [{"sample_id": "paternal", "original_path": "Father.bam"},
               {"sample_id": "maternal", "original_path": "Mother.bam"}]
    run = make_run(archive, "dnp-call", mapping=mapping)
    for num, gt in [(1, "0/0"), (2, "1/1")]:
        table(run / f"output/individual_outputs/full_output_sample_{num:04d}.txt", ["chr", "pos1", "pos2", "GT", "total_count"], [["chr1", 1, 2, gt, 25]])
        path = run / f"output/plots/sample_{num:04d}/plot.pdf"
        path.parent.mkdir(parents=True); path.write_bytes(b"%PDF-test")
    table(run / "output/summary/output_AllGenotypes.txt", ["chr", "pos1", "pos2", "GT_sample_0001", "GT_sample_0002"], [["chr1", 1, 2, "0/0", "1/1"]])
    validation(run, "dnp-call", {"dnp-tables": [
        artifact(run, "output/individual_outputs/full_output_sample_0001.txt", sample="maternal", native_name="sample_0001"),
        artifact(run, "output/individual_outputs/full_output_sample_0002.txt", sample="paternal", native_name="sample_0002")]})
    store = ResultsStore(archive)
    first, second = store.overview("example")["modules"][0]["entries"]
    assert first["sample_id"] == "maternal" and first["sample_label"] == "Mother.bam"
    assert first["label"].startswith("maternal · Mother.bam · ")
    assert summary_metrics(first)["hom_ref"] == "1" and summary_metrics(second)["hom_alt"] == "1"
    plots = [f for f in store.files("example") if f["kind"] == "pdf"]
    assert [p["sample_id"] for p in plots] == ["maternal", "paternal"]
    assert first["plot_file_ids"] == [plots[0]["id"]]
    # Shared plots must retain their position and may not bring in another sample's plot.
    for shared in ("all.pdf", "totals.pdf"):
        (run / "output" / shared).write_bytes(b"%PDF-test")
    group, = store.overview("example")["modules"]
    shared_files = {f["name"]: f["id"] for f in group["files"] if f["name"] in ("all.pdf", "totals.pdf")}
    for entry, plot in zip(group["entries"], plots, strict=True):
        assert entry["plot_file_ids"] == [shared_files["all.pdf"], plot["id"], shared_files["totals.pdf"]]
    matrix = file_named(store, "output_AllGenotypes.txt")
    columns = store.table("example", matrix["id"])["columns"]
    assert columns[3]["label"] == "Genotipo · Mother.bam"


@pytest.mark.parametrize("ids", [("CaseA", "sample_0001"), ("sample_0002", "sample_0001")])
@pytest.mark.parametrize("reverse", [False, True])
def test_dnp_matrix_resolves_aliases_from_original_ids_only(archive, ids, reverse):
    names = ("mother.bam", "father.bam")
    mapping = [{"sample_id": sid, "original_path": name} for sid, name in zip(ids, names, strict=True)]
    run = make_run(archive, "dnp-call", mapping=mapping)
    artifacts = []
    for i, sid in enumerate(ids, 1):
        alias = f"sample_{i:04d}"
        path = f"output/individual_outputs/full_output_{alias}.txt"
        table(run / path, ["chr", "pos1", "pos2", "GT"], [["chr1", 1, 2, "0/0" if i == 1 else "0/1"]])
        artifacts.append(artifact(run, path, sample=sid, native_name=alias))
    table(run / "output/summary/output_AllGenotypes.txt", ["chr", "pos1", "pos2", "GT_sample_0001", "GT_sample_0002"],
          [["chr1", 1, 2, "0/0", "0/1"]])
    validation(run, "dnp-call", {"dnp-tables": artifacts[::-1] if reverse else artifacts})
    store = ResultsStore(archive, language="en")
    matrix = store.table("example", file_named(store, "output_AllGenotypes.txt")["id"])
    assert [(c["label"], matrix["rows"][0][c["key"]]) for c in matrix["columns"][3:]] == [
        ("Genotype · mother.bam", "0/0"), ("Genotype · father.bam", "0/1")]


def test_cpi_log_scale_family_and_named_cutoff_curve_mapping(archive):
    mapping = [{"sample_id": "MotherM", "original_path": "Materna.txt"}, {"sample_id": "FatherF", "original_path": "Paterno.txt"}]
    run = make_run(archive, "cpi", mapping=mapping)
    name = "MotherM-FatherF_DNPs"
    table(run / "output/Summary_FetalFraction_CPI.csv", ["Pair", "Cutoff", "Median_fetal_fraction_percent", "CPI_medianFF", "N_sites_mother", "N_sites_father"],
          [[name, "Panel A", "6", "0.602", "3", "3"], [name, "Panel B", "NA", "NA", "0", "0"]])
    curves = []
    for n, cutoff in enumerate(["Panel A", "Panel B"], 1):
        relative = f"output/curves/{name}_panel_{n}.tsv"
        table(run / relative, ["Iteration", "log_CPI", "CPI"], [["2", "1.30102999566398", "20"]] if n == 1 else [])
        curves.append(artifact(run, relative, cutoff=cutoff))
    curves[0]["prenatal_support"] = {"paternal_used_at_median": 2}
    validation(run, "cpi", {"cpi-pairs": [{"pair": "M:F", "native_pair": name, "mother": {"sample": "M"}, "father": {"sample": "F"}, "curves": curves}]})
    store = ResultsStore(archive)
    entries = store.overview("example")["modules"][0]["entries"]
    assert summary_metrics(entries[0])["paternal_used_at_median"] == "2"
    assert "paternal_used_at_median" not in summary_metrics(entries[1])
    assert entries[0]["family_label"] == "Materna.txt / Paterno.txt"
    assert entries[0]["metrics"][1]["unit"] == "log10"
    assert entries[0]["metrics"][1]["label"] == "log₁₀(CPI) alla soglia mediana di letture fetali"
    assert entries[0]["metrics"][0]["scale"] == 1 and entries[0]["metrics"][0]["unit"] == "%"
    assert entries[0]["curve_file_ids"] != entries[1]["curve_file_ids"]
    assert all(len(e["curve_file_ids"]) == 1 for e in entries)
    assert entries[1]["metrics"][1]["value"] is None
    assert entries[0]["summary"]["guide_band"] is None
    assert summary_metrics(entries[0])["CPI_medianFF"] == "0.602"


def test_summary_resolves_each_family_and_panel_independently_of_archive_order(archive):
    run = make_run(archive, "cpi")
    summary = "output/Summary_FetalFraction_CPI.csv"
    table(run / summary, ["Pair", "Cutoff", "CPI_medianFF", "N_sites_mother", "N_sites_father"],
          [["p2", "B", "0.3", 5, 5], ["p1", "A", "0.2", 5, 5], ["p2", "A", "0.1", 5, 5]])
    families, expected = [], {}
    for i, native in enumerate(("p1", "p2")):
        curves = []
        for j, cutoff in enumerate(("A", "B"), 1):
            path = f"output/curves/{native}_panel_{j}.tsv"
            table(run / path, ["Iteration", "log_CPI", "CPI"], [[1, "0.3", "2"]])
            count = i * 2 + j
            curves.append(artifact(run, path, cutoff=cutoff, prenatal_support={"paternal_used_at_median": count}))
            expected[native, cutoff] = (path, str(count))
        families.append({"pair": f"family{i}", "native_pair": native, "curves": curves})
    validation(run, "cpi", {"summary": artifact(run, summary), "cpi-pairs": families})
    store = ResultsStore(archive)
    group, = store.overview("example")["modules"]
    paths = {f["id"]: f["relative_path"] for f in group["files"]}
    assert [entry["family_id"] for entry in group["entries"]] == ["family1", "family0", "family1"]
    for entry in group["entries"]:
        curve, = entry["curve_file_ids"]
        actual = paths[curve], summary_metrics(entry)["paternal_used_at_median"]
        assert actual == expected[entry["native_family"], entry["cutoff"]]

    # A new read must use the current inventory, including files moved since the previous read.
    (run / expected["p2", "B"][0]).unlink()
    first, second, third = store.overview("example")["modules"][0]["entries"]
    assert first["curve_file_ids"] == [] and "paternal_used_at_median" not in summary_metrics(first)
    assert second["curve_file_ids"] and third["curve_file_ids"]


def test_postnatal_scalar_uses_recorded_log_bounds_and_links_included_and_excluded_sites(archive):
    run = make_run(archive, "cpin", marker="SNP")
    names = ("family_panel_1", "second", "third", "fourth", "fifth", "sixth")
    logs = ("-3.0001", "-3", "0", "2", "2.0001", "NA")
    columns = ["Trio", "Marker_type", "Log10_CPI", "CPI", "N_sites", "Matching_sites", "Mismatching_sites",
               "No_obligatory_allele_sites", "Mismatch_probability"]
    table(run / "output/Summary_Postnatal_CPI.txt", columns, [
        [name, "SNP", log, "NA" if log == "NA" else str(10 ** float(log)),
         0 if log == "NA" else 2, 1, 0, 1, 0.001] for name, log in zip(names, logs)])
    families = []
    for name in names:
        relative = f"output/{name}_sites.txt"
        table(run / relative, ["Genotype_combination", "Status", "Paternity_status"], [
            ["het_het", "eligible", "no_obligatory_allele"], ["hom_hom", "combination_not_selected", "NA"]])
        families.append({"trio": name, "native_trio": name, "sites": artifact(run, relative)})
    settings = "output/scientific-settings.json"
    write_json(run / settings, {"schema_version": 1, "workflow": "cpin",
                                "parameters": {"log_cpi_lower": -3, "log_cpi_upper": 2}})
    validation(run, "cpin", {"scientific-settings": artifact(run, settings), "cpin-trios": families,
                             "summary": artifact(run, "output/Summary_Postnatal_CPI.txt")})
    store = ResultsStore(archive, language="en")
    group = store.overview("example")["modules"][0]
    assert group["summary_columns"]["Mismatch_probability"]["label"] == "Paternal mismatch weight"
    entries = group["entries"]
    assert [e["summary"]["guide_band"]["position"] for e in entries[:-1]] == [
        "below", "at_lower", "between", "at_upper", "above"]
    assert entries[-1]["summary"]["guide_band"] is None
    assert summary_metrics(entries[-1])["CPI"] is None
    for entry, name in zip(entries, names, strict=True):
        assert entry["family_id"] == name and not entry["curve_file_ids"] and not entry["plot_file_ids"]
        page = store.table("example", entry["site_file_id"])
        assert page["file"]["name"] == f"{name}_sites.txt"
        assert page["columns"][0]["values"]["het_het"] == "Heterozygous mother, heterozygous child"
        assert page["columns"][1]["values"]["combination_not_selected"] == "Mother–child combination excluded"
        assert page["columns"][2]["values"]["no_obligatory_allele"] == "No obligatory paternal allele"


def test_cpin_selection_and_interval_endpoints_stay_separate(archive):
    run = make_run(archive, "cpin")
    name = "MotherM-FatherF-ChildC_DNPs"
    columns = ["Trio", "Analysis", "CPI", "Log10_CPI", "N_sites", "Matching_sites", "Mismatching_sites"]
    table(run / "output/Summary_Postnatal_CPI.txt", columns, [
        [name, "all_compatible_sites", "0.00046474155109453", "-3.33278849686833", "3", "2", "1"],
        [name, "heterozygous_child_sites", "0.000278844930656718", "-3.55463724648469", "2", "1", "1"]])
    site = f"output/sites/{name}_sites.tsv"
    table(run / site, ["chr", "pos1", "pos2", "Status", "Paternity_Index"], [["chr1", 1, 2, "quality_filter", "NA"]])
    analyses = []
    for analysis in ["all_compatible_sites", "heterozygous_child_sites"]:
        relative = f"output/curves/{name}_{analysis}_curve.tsv"
        table(run / relative, ["Min_child_reads", "Through_min_child_reads", "Log10_CPI"], [["2", "5", "-3.33278849686833"], ["6", "6", "-3.42969850987639"], ["7", "10", "0.221848749616356"]])
        analyses.append({"analysis": analysis, "curve": artifact(run, relative)})
    validation(run, "cpin", {"cpin-trios": [{"trio": "family", "native_trio": name, "analyses": analyses, "sites": artifact(run, site)}]})
    store = ResultsStore(archive)
    group = store.overview("example")["modules"][0]
    entries = group["entries"]
    assert len(entries) == 2 and entries[0]["analysis"] != entries[1]["analysis"]
    assert all(e["summary"]["kind"] == "postnatal_cpi" and "guide_band" not in e["summary"] for e in entries)
    assert [summary_metrics(e)["CPI"] for e in entries] == ["0.00046474155109453", "0.000278844930656718"]
    assert [summary_metrics(e)["Log10_CPI"] for e in entries] == ["-3.33278849686833", "-3.55463724648469"]
    assert all(not e["curve_file_ids"] for e in entries)
    originals = [file for file in group["files"] if file["name"].endswith("_curve.tsv")]
    assert {file["analysis"] for file in originals} == {entry["analysis"] for entry in entries}
    page = store.table("example", originals[0]["id"])
    assert [(r["Min_child_reads"], r["Through_min_child_reads"]) for r in page["rows"]] == [("2", "5"), ("6", "6"), ("7", "10")]
    assert column_description("Status")["values"]["quality_filter"] == "Filtro di qualità non superato"


@pytest.mark.parametrize("column,genotypes,expected", [
    ("GT", [], (0, 0)), ("GT", ["NA", ""], (0, 2)), ("GT", ["0/1", "unknown"], (None, None)),
    ("genotype", ["0/1"], (None, None)),
])
def test_calling_summary_preserves_unavailable_genotypes(archive, column, genotypes, expected):
    run = make_run(archive, "snp-call", marker="SNP")
    table(run / "output/SNPcall_output.txt", [column, "total_count"], [(gt, "9") for gt in genotypes])
    entry = ResultsStore(archive).overview("example")["modules"][0]["entries"][0]
    assert (entry["assigned"], entry["unassigned"]) == expected
    metrics = summary_metrics(entry)
    assert metrics["site_count"] == str(len(genotypes))
    assert metrics["heterozygous"] == ("0" if expected[0] == 0 else None)


@pytest.mark.parametrize("marker", ["DNP", "SNP"])
def test_prenatal_guides_use_published_value_support_and_run_settings(archive, marker):
    run = make_run(archive, "cpi", marker=marker)
    columns = ["Pair", "Marker_type", "CPI_medianFF", "Median_logCPI", "N_sites_mother", "N_sites_father"]
    other = "DNP" if marker == "SNP" else "SNP"
    estimates = ["-2.251", "-2.250", "0", "3.500", "3.501", "NA", "Inf"]
    rows = [["family", marker, x, "9", "3", "3"] for x in estimates]
    rows.extend([["family", marker, "5", "9", "0", "3"], ["family", marker, "5", "9", "3", "wrong"],
                 ["family", other, "5", "9", "3", "3"]])
    table(run / "output/Summary_FetalFraction_CPI.csv", columns, rows)
    relative = "output/scientific-settings.json"
    write_json(run / relative, {"schema_version": 1, "workflow": "cpi",
                               "parameters": {"log_cpi_lower": -2.25, "log_cpi_upper": 3.5}})
    validation(run, "cpi", {"scientific-settings": artifact(run, relative),
                            "summary": artifact(run, "output/Summary_FetalFraction_CPI.csv")})
    store = ResultsStore(archive)
    entries = store.overview("example")["modules"][0]["entries"]
    assert all(e["summary"]["kind"] == "prenatal_cpi" and e["summary"]["step_status"] == "succeeded" for e in entries)
    guides = [e["summary"]["guide_band"] for e in entries]
    assert [g["position"] if g else None for g in guides] == [
        "below", None, "between", None, "above", None, None, None, None, None]
    assert all(g["lower"] == "-2.25" and g["upper"] == "3.5" for g in guides if g)
    assert [summary_metrics(e)["CPI_medianFF"] for e in entries[:9]] == [*estimates[:5], None, None, None, None]

    # A new file with the same name in a subdirectory cannot replace this
    # step's archived settings, and a changed tracked digest cannot set a band.
    (run / relative).rename(run / "original.json")
    write_json(run / "output/other/scientific-settings.json", json.loads((run / "original.json").read_text()))
    assert all(e["summary"]["guide_band"] is None for e in store.overview("example")["modules"][0]["entries"])
    write_json(run / relative, {"schema_version": 1, "workflow": "cpi",
                               "parameters": {"log_cpi_lower": -1, "log_cpi_upper": 1}})
    assert all(e["summary"]["guide_band"] is None for e in store.overview("example")["modules"][0]["entries"])


@pytest.mark.parametrize("workflow,lower,upper,status", [
    ("cpi", 3, 3, "succeeded"), ("cpi", False, 3, "succeeded"), ("cpi", 3, 2, "succeeded"),
    ("cpin", -4, 4, "succeeded"), ("cpi", "-4", 4, "succeeded"), ("cpi", -4, 4, "failed"),
])
def test_prenatal_guides_require_valid_recorded_parameters_and_completed_step(archive, workflow, lower, upper, status):
    run = make_run(archive, "cpi")
    metadata = json.loads((run / "run.json").read_text())
    write_json(run / "run.json", {**metadata, "status": status})
    write_json(run / "output/scientific-settings.json", {"schema_version": 1, "workflow": workflow,
               "parameters": {"log_cpi_lower": lower, "log_cpi_upper": upper}})
    validation(run, "cpi", {"scientific-settings": artifact(run, "output/scientific-settings.json")})
    table(run / "output/Summary_FetalFraction_CPI.csv", ["Pair", "CPI_medianFF", "N_sites_mother", "N_sites_father"],
          [["family", "2", 10, 5]])
    entry = ResultsStore(archive).overview("example")["modules"][0]["entries"][0]
    assert entry["summary"]["guide_band"] is None and entry["summary"]["step_status"] == status


def test_prenatal_workflow_steps_do_not_share_guides_or_family_files(archive):
    from test_workflow_five_modules import plan_for
    from newpat_scientific.plan import validate_plan
    run = make_run(archive, "analysis")
    source = plan_for("SNP", called=False)
    prenatal = next(step for step in source["steps"] if step["workflow"] == "cpi")
    source["steps"] = [{**prenatal, "id": name} for name in ("first", "second", "legacy")]
    del source["presentation"]
    plan = validate_plan(source)["plan"]
    expected = [{"id": s["id"], "workflow": s["workflow"]} for s in plan["steps"]]
    metadata = json.loads((run / "run.json").read_text())
    metadata["parameters"] = {"plan": plan, "expected_steps": expected,
        "sample_mapping": [{"sample_id": s["id"], "original_path": s["id"] + ".tsv", "container_path": s["path"]}
                           for s in plan["samples"]]}
    write_json(run / "run.json", metadata)
    workflow_root = run / "output/workflow"
    observed = []
    for step in expected:
        upper = 4 if step["id"] == "second" else 1
        relative = f"steps/{step['id']}/output/scientific-settings.json"
        output = (workflow_root / relative).parent
        write_json(output / "scientific-settings.json", {"schema_version": 1, "workflow": "cpi",
                   "parameters": {"log_cpi_lower": -1, "log_cpi_upper": upper}})
        summary = output / "Summary_FetalFraction_CPI.csv"
        table(summary, ["Pair", "CPI_medianFF", "N_sites_mother", "N_sites_father"],
              [["family", "3", "2", "1"]])
        artifacts = {} if step["id"] == "legacy" else {"scientific-settings": artifact(workflow_root, relative)}
        artifacts["summary"] = artifact(workflow_root, summary.relative_to(workflow_root).as_posix())
        # Deliberately reuse both the native name and family ID in different steps.
        if step["id"] != "legacy":
            curve = output / "family_curve.tsv"
            table(curve, ["Iteration", "log_CPI", "CPI"], [[1, "3", "1000"]])
            artifacts["cpi-pairs"] = [{
                "pair": "same_id", "native_pair": "family", "father": {"sample": step["id"]},
                "curves": [artifact(workflow_root, curve.relative_to(workflow_root).as_posix())],
            }]
        observed.append({**step, "status": "succeeded", "artifacts": artifacts})
    write_json(workflow_root / "workflow-state.json", {"schema_version": 1, "interface": "workflow-plan-execution-v2",
               "status": "succeeded", "steps": observed})
    group, = ResultsStore(archive).overview("example")["modules"]
    entries = group["entries"]
    bands = {entry["step_id"]: entry["summary"]["guide_band"] for entry in entries}
    assert bands["first"]["position"] == "above" and bands["second"]["position"] == "between"
    assert bands["legacy"] is None
    files = {f["id"]: f for f in group["files"]}
    assert [entry["step_id"] for entry in entries] == [step["id"] for step in expected]
    by_step = {entry["step_id"]: entry for entry in entries}
    for entry in (by_step["first"], by_step["second"]):
        curve_id, = entry["curve_file_ids"]
        assert entry["family_id"] == "same_id"
        assert entry["family_label"] == files[curve_id]["family_label"] == entry["step_id"]
        assert files[curve_id]["step_id"] == entry["step_id"]
    assert by_step["legacy"]["family_id"] == "family"
    assert not by_step["legacy"]["curve_file_ids"]


def test_summaries_with_insufficient_sites_keep_original_cells(archive):
    post = make_run(archive, "cpin")
    table(post / "output/Summary_Postnatal_CPI.txt", ["Trio", "Analysis", "CPI", "Log10_CPI", "N_sites"],
          [["family", "all_compatible_sites", "1", "0", 0]])
    entries = ResultsStore(archive).overview("example")["modules"][0]["entries"]
    assert summary_metrics(entries[0])["CPI"] is None and summary_metrics(entries[0])["Log10_CPI"] is None
    assert entries[0]["row"]["CPI"] == "1"

    contamination = make_run(archive, name="contamination")
    table(contamination / "output/contamination_summary.txt", ["individuo", "informative_sites", "mean_contamination", "sd_contamination"],
          [["sample", "1", "0.375", "0"], ["sample", "0", "0.4", "0.1"], ["sample", "3", "1.2", "-0.2"]])
    single, empty, malformed = ResultsStore(archive).overview("contamination")["modules"][0]["entries"]
    assert summary_metrics(single) == {"mean_contamination": "0.375", "sd_contamination": None, "informative_sites": "1"}
    for entry in (empty, malformed):
        assert summary_metrics(entry)["mean_contamination"] is None and summary_metrics(entry)["sd_contamination"] is None


@pytest.mark.parametrize("marker", ["DNP", "SNP"])
def test_interactive_prenatal_curve_is_complete_and_keeps_original_values(archive, marker):
    run = make_run(archive, "cpi", marker=marker)
    native = "MotherM-FatherF_" + marker + "s"
    summary = run / "output/Summary_FetalFraction_CPI.csv"
    table(summary, ["Pair", "Median_fetal_fraction_percent", "CPI_medianFF"], [[native, "6", "0.602"]])
    relative = f"output/curves/{native}_panel_1.tsv"
    columns = ["Iteration", "InfSites_mother", "InfSites_father", "CPI", "log_CPI", "Mismatch", "NotMismatch", "Cutoff"]
    rows = [[str(i + 2), "10", "9", "Inf" if i == 0 else "NA", "0.1234567890123456789" if i == 0 else "NA", "1", "8", "ALL"]
            for i in range(1005)]
    table(run / relative, columns, rows)
    validation(run, "cpi", {"cpi-pairs": [{"pair": "M:F", "native_pair": native,
        "mother": {"sample": "M"}, "father": {"sample": "F"},
        "curves": [artifact(run, relative, cutoff=None)]}]})
    store = ResultsStore(archive)
    entry = store.overview("example")["modules"][0]["entries"][0]
    assert len(entry["curve_file_ids"]) == 1  # all-sites mode has no Cutoff in the summary
    original = (run / relative).read_bytes()
    curve = store.curve("example", entry["curve_file_ids"][0])
    assert len(curve["rows"]) == 1005 and curve["has_more"] is False
    assert curve["rows"][0] == dict(zip(columns, rows[0]))
    assert curve["rows"][-1] == dict(zip(columns, rows[-1]))
    assert curve["row_numbers"][-1] == 1004
    assert curve["curve"] == {"x_key": "Iteration", "y_key": "log_CPI", "through_key": None, "interval_endpoints": None}
    assert curve["columns"][0]["label"] == "Letture fetali minime"
    assert (run / relative).read_bytes() == original


def test_archived_postnatal_tables_keep_intervals_and_site_counts_without_interactive_curve(archive):
    run = make_run(archive, "cpin")
    relative = "output/curves/family_all_compatible_sites_curve.tsv"
    columns = ["Min_child_reads", "Through_min_child_reads", "Log10_CPI", "N_sites", "Matching_sites", "Mismatching_sites"]
    rows = [["2", "5", "-3.33278849686833", "3", "2", "1"],
            ["6", "8", "0", "1", "1", "0"]]
    table(run / relative, columns, rows)
    store = ResultsStore(archive)
    file_id = file_named(store, Path(relative).name)["id"]
    with pytest.raises(ValueError, match="non è una curva CPI prenatale"):
        store.curve("example", file_id)
    curve = store.table("example", file_id)
    assert curve["rows"] == [dict(zip(columns, row)) for row in rows]
    assert "curve" not in curve
    assert "entrambi gli estremi" in curve["columns"][1]["description"]
    assert curve["total"] == 2  # no expansion, interpolation or repeated thresholds


def test_interactive_curves_reject_partial_or_unbounded_reads_but_keep_original_table(archive, monkeypatch):
    from newpat.desktop import results

    run = make_run(archive, "cpi")
    path = run / "output/curves/family_panel_1.tsv"
    table(path, ["Iteration", "log_CPI"], [[2, "1.1234567890123456789"], [3, "NA"]])
    store = ResultsStore(archive, language="en")
    file_id = file_named(store, path.name)["id"]
    monkeypatch.setattr(results, "_MAX_CURVE_ROWS", 1)
    with pytest.raises(ValueError, match="full table or original PDF"):
        store.curve("example", file_id)
    assert store.table("example", file_id)["total"] == 2
    monkeypatch.setattr(results, "_MAX_CURVE_ROWS", 20)
    monkeypatch.setattr(results, "_MAX_CURVE_BYTES", 2)
    with pytest.raises(ValueError, match="interactive chart limit"):
        store.curve("example", file_id)
    monkeypatch.setattr(results, "_MAX_CURVE_BYTES", 1024)
    from newpat.desktop import result_tables
    original_rows = result_tables._checked_records

    def changing_rows(reader, width):
        yield from original_rows(reader, width)
        path.write_text("Iteration\tlog_CPI\n2\t8\n")

    monkeypatch.setattr(result_tables, "_checked_records", changing_rows)
    with pytest.raises(ValueError, match="changed while reading"):
        store.curve("example", file_id)


def test_interactive_curve_requires_matching_schema_and_scoped_curve_file(archive, tmp_path):
    run = make_run(archive, "cpi")
    path = run / "output/curves/family_curve.tsv"
    table(path, ["Min_child_reads", "Through_min_child_reads", "Log10_CPI"], [[2, 4, "1"]])
    store = ResultsStore(archive)
    file_id = file_named(store, path.name)["id"]
    with pytest.raises(ValueError, match="colonne richieste"):
        store.curve("example", file_id)
    table(run / "output/not-a-curve.tsv", ["Iteration", "log_CPI"], [[2, "1"]])
    with pytest.raises(ValueError, match="non è una curva"):
        store.curve("example", file_named(store, "not-a-curve.tsv")["id"])
    for run_id, identifier in [("../outside", file_id), ("example", "../private")]:
        with pytest.raises(ValueError):
            store.curve(run_id, identifier)
    path.unlink()
    outside = tmp_path / "secret.tsv"
    outside.write_text("PRIVATE")
    try:
        path.symlink_to(outside)
    except (OSError, NotImplementedError):
        return
    with pytest.raises(ValueError):
        store.curve("example", file_id)


def test_scoped_reads_reject_links_traversal_and_unregistered_ids(archive, tmp_path):
    run = make_run(archive)
    secret = tmp_path / "secret.tsv"
    secret.write_text("private\n42\n")
    (run / "output/linked.tsv").symlink_to(secret)
    (run / "output/external").symlink_to(tmp_path, target_is_directory=True)
    store = ResultsStore(archive)
    assert not any(f["name"] == "linked.tsv" for f in store.files("example"))
    for run_id in ["../", str(tmp_path), "example/../../", r"C:\Windows", "imported-" + "a" * 32]:
        with pytest.raises(ValueError):
            store.get_run(run_id)
    with pytest.raises(ValueError):
        store.file_path("example", "../../secret.tsv")
    forged = hashlib.sha256(b"output/linked.tsv").hexdigest()[:32]
    with pytest.raises(ValueError):
        store.file_path("example", forged)
    unrelated = run / "work/secret.tsv"
    unrelated.parent.mkdir(); unrelated.write_text("do not expose")
    forged = hashlib.sha256(b"work/secret.tsv").hexdigest()[:32]
    with pytest.raises(ValueError):
        store.file_path("example", forged)
    (run / "work/scientific-validation.json").symlink_to(secret)
    assert not any(f["relative_path"] == "work/scientific-validation.json" for f in store.files("example"))
    forged = hashlib.sha256(b"work/scientific-validation.json").hexdigest()[:32]
    with pytest.raises(ValueError):
        store.file_path("example", forged)


def test_archive_registry_recovers_old_whitespace_and_preserves_last_valid_state(archive, tmp_path, monkeypatch):
    store = ResultsStore(archive)
    prior = {"schema_version": 1, "imports": {}, "hidden": [str(tmp_path / "old")]}
    compact_size = len(json.dumps(prior, separators=(",", ":"), ensure_ascii=False).encode()) + 1
    monkeypatch.setattr(store, "_REGISTRY_BYTES", compact_size + 4)
    store.registry_path.parent.mkdir(exist_ok=True, parents=True)
    store.registry_path.write_text(json.dumps(prior, indent=2), encoding="utf-8")
    assert store.registry_path.stat().st_size > store._REGISTRY_BYTES
    assert store._registry() == prior
    store.hide_path(tmp_path / "old")
    compact = store.registry_path.read_bytes()
    assert len(compact) <= store._REGISTRY_BYTES
    with pytest.raises(ValueError, match="dimensione"):
        store.hide_path(tmp_path / "new")
    assert store.registry_path.read_bytes() == compact
    assert store._registry() == prior


def test_import_registers_in_place_persists_and_never_changes_native_files(archive, tmp_path):
    external = tmp_path / "external"
    run = make_run(external, "snp-call", marker="SNP")
    table(run / "output/SNPcall_output.txt", ["chr", "pos", "GT", "total_count"], [["chr1", "5", "0/1", "12"]])
    before = {p.relative_to(external).as_posix(): p.read_bytes() for p in external.rglob("*") if p.is_file()}
    store = ResultsStore(archive)
    imported = store.register_run(external)
    assert imported["count"] == 1 and imported["imported"][0].startswith("imported-")
    fresh = ResultsStore(archive)
    run_id = fresh.list_runs()["runs"][0]["id"]
    assert run_id == imported["imported"][0]
    f = file_named(fresh, "SNPcall_output.txt", run_id)
    assert fresh.file_path(run_id, f["id"]) == run / "output/SNPcall_output.txt"
    assert before == {p.relative_to(external).as_posix(): p.read_bytes() for p in external.rglob("*") if p.is_file()}
    assert store.register_run(run)["imported"] == [run_id]
    assert fresh.list_runs()["total"] == 1
    moved = tmp_path / "moved"
    external.rename(moved)
    external.symlink_to(moved, target_is_directory=True)
    with pytest.raises(ValueError, match="importata"):
        fresh.file_path(run_id, f["id"])


@pytest.mark.parametrize("workflow", [False, True], ids=["standalone", "gui-workflow"])
def test_export_roundtrip_preserves_scientific_identity_details_and_warnings(archive, tmp_path, workflow):
    run = make_run(archive, "analysis" if workflow else "contamination")
    output = run / ("output/workflow/steps/contamination/output" if workflow else "output")
    table(output / "contamination_summary.txt",
          ["individuo", "informative_sites", "mean_contamination", "sd_contamination"],
          [["native-A", "2", "0.02", "0.01"]])
    sites = output / "contamination_native-A.txt"
    table(sites, ["chr", "pos1", "pos2", "contamination"], [["chr1", "1", "2", "0.02"]])
    warning = {"code": "input.example", "message": "Original scientific warning"}
    if workflow:
        from test_workflow_five_modules import plan_for
        from newpat_scientific.plan import validate_plan
        plan = validate_plan(plan_for("SNP", called=False))["plan"]
        steps = [{"id": step["id"], "workflow": step["workflow"], "status": "succeeded", "artifacts": {}}
                 for step in plan["steps"]]
        metadata = json.loads((run / "run.json").read_text(encoding="utf-8"))
        metadata["parameters"] = {"plan": plan,
            "expected_steps": [{"id": step["id"], "workflow": step["workflow"]} for step in steps],
            "sample_mapping": [{"sample_id": s["id"], "original_path": s["id"] + ".tsv", "container_path": s["path"]}
                               for s in plan["samples"]]}
        write_json(run / "run.json", metadata)
        relative = sites.relative_to(run / "output/workflow").as_posix()
        steps[0]["artifacts"] = {"contamination-tables": [{"path": relative, "sample": "mother", "native_name": "native-A"}]}
        steps[0]["quality_warnings"] = [warning]
        write_json(run / "output/workflow/workflow-state.json", {"schema_version": 1,
                   "interface": "workflow-plan-execution-v2", "status": "succeeded", "steps": steps})
        write_json(run / "gui.json", {"schema_version": 1, "name": "GUI experiment", "draft": {"caller": "tables"}})
    else:
        validation(run, "contamination", {"contamination-tables": [
            artifact(run, sites.relative_to(run).as_posix(), sample="A", native_name="native-A")]}, [warning])
    (run / "work").mkdir(exist_ok=True)
    (run / "work/unrelated.tsv").write_text("private\n42\n")
    store = ResultsStore(archive)
    before = store.overview("example")
    entry = next(g for g in before["modules"] if g["module"] == "contamination")["entries"][0]
    assert entry["sample_id"] == ("mother" if workflow else "A")
    assert entry["site_file_id"] is not None and before["warnings"]
    destination = tmp_path / "export.zip"
    application = DesktopApplication.__new__(DesktopApplication)
    application.host = SimpleNamespace(save_file=lambda *_: destination)
    application.service = SimpleNamespace(_results=lambda: store)
    from unittest.mock import patch
    with patch.object(store, "_file_descriptors", wraps=store._file_descriptors) as inventory:
        application.export_run({"run_id": "example"})
        assert inventory.call_count == 1
    restored_root = tmp_path / "restored"
    restored = restored_root / "example"
    with zipfile.ZipFile(destination) as exported:
        assert "work/unrelated.tsv" not in exported.namelist()
        assert ("output/workflow/workflow-state.json" if workflow else "work/scientific-validation.json") in exported.namelist()
        for name in exported.namelist():
            assert exported.read(name) == (run / name).read_bytes()
        exported.extractall(restored)
    reopened = ResultsStore(restored_root)
    original, copied = store.get_run("example"), reopened.get_run("example")
    # Same scientific identity, separate physical archives.
    assert original.pop("run_token") != copied.pop("run_token")
    assert original == copied
    assert reopened.overview("example") == before
    assert reopened.table("example", entry["site_file_id"]) == store.table("example", entry["site_file_id"])


def test_gui_snapshot_is_readonly_name_and_query_use_human_labels(archive):
    run = make_run(archive)
    gui = {"schema_version": 1, "name": "Studio clinico è", "draft": {"samples": ["A"]}, "execution": {"parallel": "serial"}}
    write_json(run / "gui.json", gui)
    settings = {"schema_version": 1, "workflow": "contamination", "parameters": {"include_zero": True}}
    write_json(run / "output/scientific-settings.json", settings)
    before = (run / "gui.json").read_bytes()
    store = ResultsStore(archive)
    assert store.list_runs(query="studio CLINICO")["total"] == 1
    assert store.list_runs(query="Campione è")["total"] == 1
    record = store.get_run("example")
    assert record["name"] == "Studio clinico è" and record["draft"] == gui["draft"]
    assert record["settings"][0]["document"] == settings
    record["draft"]["samples"].append("B")
    assert (run / "gui.json").read_bytes() == before


def test_failed_runs_remain_failed_and_quality_warnings_are_visible(archive):
    run = make_run(archive)
    metadata = json.loads((run / "run.json").read_text(encoding="utf-8")); metadata["status"] = "failed"
    write_json(run / "run.json", metadata)
    table(run / "output/contamination_summary.txt", ["individuo", "informative_sites", "mean_contamination", "sd_contamination"], [["A", "0", "NA", "NA"]])
    validation(run, "contamination", {}, [{"code": "output.no_sites", "message": "Nessun sito informativo."}])
    store = ResultsStore(archive)
    assert store.get_run("example")["status"] == "failed"
    overview = store.overview("example")
    assert overview["modules"][0]["status"] == "failed"
    assert overview["warnings"][0]["message"] == "Nessun sito informativo."


def test_bilingual_field_labels_do_not_change_cell_values(archive):
    run = make_run(archive, "snp-call", marker="SNP")
    table(run / "output/SNPcall_output.txt", ["chr", "pos", "GT", "GL0", "resident_MB_end"], [["chr1", "10", "NA", "-1.23456789012345", "128.5"]])
    it, en = ResultsStore(archive), ResultsStore(archive, language="en")
    f = file_named(it, "SNPcall_output.txt")
    left, right = it.table("example", f["id"]), en.table("example", f["id"])
    assert left["rows"] == right["rows"]
    assert left["columns"][0]["label"] == "Cromosoma" and right["columns"][0]["label"] == "Chromosome"
    assert right["columns"][3]["unit"] == "ln"
    assert "not peak" in right["columns"][4]["description"]
    assert right["columns"][4]["unit"] == "MiB"
    assert right["file"]["label"] == "Counts and genotypes"
    metrics = en.overview("example")["modules"][0]["entries"][0]["metrics"]
    assert metrics[0]["label"] == "Sites in table"
    assert metrics[-1]["value"] is None and not metrics[-1]["available"]


def test_legacy_execution_snapshot_and_upset_meaning(archive):
    run = make_run(archive, "dnp-call")
    metadata = json.loads((run / "run.json").read_text(encoding="utf-8"))
    metadata["execution_options"] = {"cpus": 2, "memory_mb": 4096, "max_workers": 3}
    write_json(run / "run.json", metadata)
    (run / "output/DNPs_covered_UpSet_plot.pdf").write_bytes(b"%PDF-1.4\n")
    store = ResultsStore(archive, language="en")
    assert store.get_run("example")["execution"] == metadata["execution_options"]
    assert file_named(store, "DNPs_covered_UpSet_plot.pdf")["label"] == "Shared loci with assigned genotypes"


def test_read_totals_preserve_integer_precision_and_missingness(archive):
    run = make_run(archive, "snp-call", marker="SNP")
    path = run / "output/SNPcall_output.txt"
    table(path, ["chr", "pos", "GT", "total_count"],
          [["chr1", "10", "0/1", "9007199254740993"], ["chr1", "20", "NA", "1e2"]])
    store = ResultsStore(archive)
    entry = store.overview("example")["modules"][0]["entries"][0]
    assert entry["read_observations"] == 9007199254741093
    assert entry["metrics"][-1]["value"] == "9007199254741093"
    table(path, ["chr", "pos", "GT", "total_count"],
          [["chr1", "10", "0/1", "0"], ["chr1", "20", "NA", "NA"]])
    entry = store.overview("example")["modules"][0]["entries"][0]
    assert entry["read_observations"] is None and entry["sites_with_missing_read_counts"] == 1
    assert entry["metrics"][-1]["value"] is None


@pytest.mark.parametrize("explicit_marker", [True, False])
def test_validated_workflow_preserves_snp_branch_without_callers(archive, explicit_marker):
    from test_workflow_five_modules import plan_for
    from newpat_scientific.plan import validate_plan
    run = make_run(archive, "analysis")
    plan = validate_plan(plan_for("SNP", called=False))["plan"]
    if not explicit_marker:
        for step in plan["steps"]:
            del step["parameters"]["marker_type"]
    steps = [{"id": step["id"], "workflow": step["workflow"]} for step in plan["steps"]]
    metadata = json.loads((run / "run.json").read_text(encoding="utf-8"))
    metadata["parameters"] = {"plan": plan, "expected_steps": steps,
        "sample_mapping": [{"sample_id": s["id"], "original_path": s["id"] + ".tsv", "container_path": s["path"]}
                           for s in plan["samples"]]}
    write_json(run / "run.json", metadata)
    write_json(run / "output/workflow/workflow-state.json", {"schema_version": 1,
        "interface": "workflow-plan-execution-v2", "status": "succeeded",
        "steps": [{**step, "status": "succeeded", "artifacts": {}} for step in steps]})
    store = ResultsStore(archive)
    record = store.get_run("example")
    assert record["status"] == "succeeded"
    assert record["markers"] == ["SNP"]
    assert record["modules"] == ["contamination", "cpi", "cpin"]
    overview = store.overview("example")
    assert overview["not_run"] == ["dnp-call", "snp-call", "fetal-sex"]
    assert all(g["marker"] == "SNP" for g in overview["modules"])
    metadata["parameters"]["expected_steps"][0]["id"] = "../outside"
    write_json(run / "run.json", metadata)
    assert store.get_run("example")["status"] == "unreadable"
    assert store.overview("example")["warnings"]


@pytest.mark.parametrize("language", ["it", "en"])
@pytest.mark.parametrize("month", [1, 7])
def test_archive_matches_displayed_date_across_midnight_and_keeps_iso(archive, language, month):
    wall = datetime(2026, month, 15, 0, 30).astimezone()
    # Encode the previous calendar day independently of the test machine's zone.
    offset = wall.utcoffset() - timedelta(hours=2)
    started = wall.astimezone(timezone(offset)).isoformat()
    run = make_run(archive)
    metadata = json.loads((run / "run.json").read_text(encoding="utf-8"))
    write_json(run / "run.json", dict(metadata, started_at=started))
    store = ResultsStore(archive, language=language)
    date = f"15/{month:02}/"
    for query in (date + "26", date + "2026", date + "26, 00:30", date + "2026 00:30",
                  "00:30", started, started[:10]):
        assert store.list_runs(query=query)["total"] == 1, query
    for query in ("22:30", date + "20", f"14/{month:02}/26", date + "2026, 00:31"):
        assert store.list_runs(query=query)["total"] == 0, query
    assert store.list_runs(query=date + "26", marker="SNP")["total"] == 0
    write_json(run / "run.json", dict(metadata, started_at="legacy-date"))
    assert store.list_runs(query=date + "26")["total"] == 0
    assert store.list_runs(query="legacy-date")["total"] == 1


def test_archive_reads_only_selected_cards_and_searches_all_runs(archive, monkeypatch):
    from unittest.mock import Mock
    from newpat.desktop import results
    for number in range(36):
        make_run(archive, name=f"run-{number:02}", marker="DNP" if number % 2 else "SNP",
                 mapping=[{"sample_id": f"ID{number:02}", "original_path": f"Échantillon {number:02}.bam"}])
    store = ResultsStore(archive)
    details = Mock(wraps=store._context)
    read_metadata = Mock(wraps=results.read_run_metadata)
    monkeypatch.setattr(store, "_context", details)
    monkeypatch.setattr(results, "read_run_metadata", read_metadata)

    home = store.list_runs(limit=5)
    assert [row["id"] for row in home["runs"]] == [f"run-{i:02}" for i in range(35, 30, -1)]
    assert home["archive_total"] == home["total"] == 36 and home["has_more"]
    assert details.call_count == 5
    details.reset_mock()
    read_metadata.reset_mock()
    page = store.list_runs(offset=25, limit=25)
    assert [row["id"] for row in page["runs"]] == [f"run-{i:02}" for i in range(10, -1, -1)]
    assert not page["has_more"]
    assert details.call_count == read_metadata.call_count == 11
    for text in ("éCHANTILLON 00", "id00", "run-00"):
        matched = store.list_runs(query=text, status="succeeded", marker="SNP", limit=25)
        assert [row["id"] for row in matched["runs"]] == ["run-00"]
        assert (matched["total"], matched["archive_total"]) == (1, 36)
        assert store.list_runs(query=text, marker="DNP")["total"] == 0
    details.reset_mock()
    assert store.list_runs(offset=36, limit=25)["runs"] == []
    details.assert_not_called()


def test_unavailable_import_does_not_hide_other_runs_or_allow_forgetting_on_access_error(
        archive, tmp_path, monkeypatch):
    make_run(archive, name="local")
    imported = make_run(tmp_path / "external").resolve()
    store = ResultsStore(archive)
    identifier, = store.register_run(imported)["imported"]
    stat = Path.stat

    def deny_metadata(path, *args, **kwargs):
        if path == imported / "run.json":
            raise PermissionError("temporarily inaccessible")
        return stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", deny_metadata)
        runs = {run["id"]: run for run in store.list_runs()["runs"]}
        assert runs["local"]["status"] == "succeeded"
        assert runs[identifier]["status"] == "unreadable"
        assert not runs[identifier]["can_remove"]
        assert not store.forget_missing_import(identifier)
    restored, = store.list_runs(run_id=identifier)["runs"]
    assert restored["status"] == "succeeded"


def test_import_moved_between_index_and_card_can_be_reopened(archive, tmp_path, monkeypatch):
    imported = make_run(tmp_path / "external").resolve()
    store = ResultsStore(archive)
    identifier, = store.register_run(imported)["imported"]
    moved = imported.with_name("moved")
    context = store._context

    def move_before_read(*args, **kwargs):
        imported.rename(moved)
        return context(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(store, "_context", move_before_read)
        row, = store.list_runs()["runs"]
        assert row["id"] == identifier and row["status"] == "unreadable"
        assert row["can_remove"]
    moved.rename(imported)
    assert not store.forget_missing_import(identifier)
    restored, = store.list_runs()["runs"]
    assert restored["id"] == identifier and restored["status"] == "succeeded"


def test_archive_imports_use_one_registry_snapshot_and_reflect_external_changes(archive, tmp_path, monkeypatch):
    from unittest.mock import Mock
    external = tmp_path / "elsewhere"
    for number in range(12):
        make_run(external, name=f"run-{number:02}")
    store = ResultsStore(archive)
    store.register_run(external)
    registry = Mock(wraps=store._registry)
    monkeypatch.setattr(store, "_registry", registry)
    page = store.list_runs(limit=5)
    assert (len(page["runs"]), page["total"], registry.call_count) == (5, 12, 1)
    path = external / "run-01"
    run_id = store.identifier_for_path(path)
    assert store.list_runs(query=run_id)["total"] == 1
    assert store.list_runs(query="2026-11-15T10:00:00Z")["total"] == 12

    metadata = json.loads((path / "run.json").read_text(encoding="utf-8"))
    metadata.update(started_at="2027-01-01", status="failed")
    metadata["parameters"]["marker_type"] = "SNP"
    write_json(path / "run.json", metadata)
    write_json(path / "gui.json", {"schema_version": 1, "name": "Renamed experiment"})
    assert store.list_runs(limit=1)["runs"][0]["id"] == run_id
    matched, = store.list_runs(query="renamed", status="failed", marker="SNP")["runs"]
    assert matched["id"] == run_id
    (path / "gui.json").unlink()
    assert store.list_runs(query="renamed")["total"] == 0
    other = ResultsStore(archive)
    other.remove_run(run_id)
    assert store.list_runs(query=run_id)["total"] == 0
    other.register_run(path)
    assert store.list_runs(query=run_id)["total"] == 1
    (path / "run.json").unlink()
    missing, = store.list_runs(query=run_id, status="unreadable")["runs"]
    assert missing["id"] == run_id and missing["can_remove"]
    assert other.forget_missing_import(run_id)
    assert store.list_runs()["archive_total"] == 11
    make_run(archive, name="another")
    assert store.list_runs(query="another")["archive_total"] == 12


def test_archive_status_filter_rechecks_live_observations_even_on_empty_page(archive):
    path = make_run(archive)
    metadata = json.loads((path / "run.json").read_text(encoding="utf-8"))
    metadata["status"] = "running"
    write_json(path / "run.json", metadata)
    observation = {"status": "unknown", "status_reason": "checking"}
    store = ResultsStore(archive, status_observer=lambda *_: observation.copy())
    pending = store.list_runs(status="interrupted")
    assert pending["runs"] == [] and pending["checking_status"]
    observation.update(status="interrupted", status_reason="abandoned", can_remove=True)
    ready = store.list_runs(status="interrupted")
    assert not ready["checking_status"]
    assert ready["runs"][0]["id"] == "example" and ready["runs"][0]["can_remove"]
    assert store.list_runs(status="unknown")["total"] == 0


def test_archive_filters_revalidate_workflow_state_without_run_metadata_change(archive):
    run = make_run(archive, module="dnp-contamination")
    document = run / "output/workflow/workflow-state.json"
    state = {"schema_version": 1, "interface": "workflow-plan-execution-v2", "status": "succeeded",
             "steps": [{"id": "dnp", "workflow": "dnp-call", "status": "succeeded"},
                       {"id": "contamination", "workflow": "contamination", "status": "succeeded"}]}
    write_json(document, state)
    store = ResultsStore(archive)
    assert store.list_runs(status="succeeded", marker="DNP")["total"] == 1
    write_json(document, {**state, "steps": []})
    assert store.list_runs(status="succeeded", marker="DNP")["total"] == 0
    assert store.list_runs(status="unreadable")["runs"][0]["id"] == "example"
    write_json(document, state)
    assert store.list_runs(status="succeeded", marker="DNP")["total"] == 1


def test_archive_shows_applied_loci_only_while_the_engine_inventory_matches_its_receipt(archive):
    from newpat.experiments.result_receipts import receipt_database, record_receipt
    run = make_run(archive, "dnp-contamination")
    metadata = json.loads((run / "run.json").read_text())
    metadata.update(result_receipt=1, run_id="reviewed-run")
    metadata["parameters"]["sample_mapping"][0]["container_path"] = "/inputs/sample_0001.bam"
    write_json(run / "run.json", metadata)
    workflow_root = run / "output/workflow"
    relative = "steps/contamination/output/Summary.txt"
    table(workflow_root / relative, ["Sample", "N_sites"], [["A", 2]])
    review = {"A": {"source_sha256": "a" * 64, "filtered_sha256": "b" * 64,
                    "loci": [["chr1", 10, 11]], "total": 3, "retained": 2}}
    counts = "steps/dnp/output/individual_outputs/full_output_sample_0001.txt"
    details = "steps/contamination/output/contamination_A.txt"
    for filename in (counts, details):
        table(workflow_root / filename, ["chr", "pos1", "pos2"], [["chr1", 10, 11]])
    state = {"schema_version": 1, "interface": "workflow-plan-execution-v2", "status": "succeeded", "exit_code": 0, "steps": [
        {"id": "dnp", "workflow": "dnp-call", "status": "succeeded", "exit_code": 0,
         "artifacts": {"dnp-tables": [artifact(workflow_root, counts, sample="A")]}},
        {"id": "contamination", "workflow": "contamination", "status": "succeeded", "exit_code": 0, "locus_reviews": review,
         "artifacts": {"summary": artifact(workflow_root, relative),
                       "contamination-tables": [artifact(workflow_root, details, sample="A")]}}]}
    state_file = workflow_root / "workflow-state.json"
    write_json(state_file, state)
    store = ResultsStore(archive, data_dir=archive.parent)
    record_receipt(receipt_database(archive.parent), run, metadata)
    assert store.get_run("example")["locus_reviews"] == {"contamination": review}
    review["A"]["loci"] = [["chr1", 20, 21]]
    write_json(state_file, state)
    changed = store.get_run("example")
    assert any(w["code"] == "archive.integrity" for w in changed["warnings"])
    assert "locus_reviews" not in changed


def test_archive_filtered_card_uses_the_observation_that_selected_it(archive):
    run = make_run(archive)
    metadata = json.loads((run / "run.json").read_text(encoding="utf-8"))
    write_json(run / "run.json", {**metadata, "status": "running"})
    states = iter([{"status": "unknown", "status_reason": "checking", "can_remove": False},
                   {"status": "interrupted", "status_reason": "abandoned", "can_remove": True}])
    store = ResultsStore(archive, status_observer=lambda *_: next(states))
    pending, = store.list_runs(status="unknown")["runs"]
    assert pending["status"] == "unknown" and not pending["can_remove"]
    ready, = store.list_runs(status="interrupted")["runs"]
    assert ready["status"] == "interrupted" and ready["can_remove"]


def test_archive_lookup_by_exact_id_excludes_hidden_history(archive, monkeypatch):
    from unittest.mock import Mock
    store = ResultsStore(archive)
    other_window = ResultsStore(archive)
    for name in ("case-1", "case-10", "group/case-1"):
        make_run(archive, name=name)
    index = Mock(wraps=store._archive_entry)
    monkeypatch.setattr(store, "_archive_entry", index)
    result = store.list_runs(run_id="case-1", limit=1)
    assert [r["id"] for r in result["runs"]] == ["case-1"]
    assert (result["total"], result["archive_total"], index.call_count) == (1, 3, 1)
    other_window.remove_run("case-1")
    hidden = store.list_runs(run_id="case-1", limit=1)
    assert hidden["runs"] == [] and hidden["total"] == 0 and hidden["archive_total"] == 2
    assert index.call_count == 1
    assert store.list_runs(run_id="../case-1")["total"] == 0
    assert store.get_run("case-1")["id"] == "case-1"  # Removal preserved the original files.


@pytest.mark.parametrize("language,names", [
    ("it", ["Cromosoma X", "Cromosoma Y", "Autosomi"]),
    ("en", ["Chromosome X", "Chromosome Y", "Autosomes"]),
])
def test_comparison_matrices_follow_recorded_regions_not_lexical_order(language, names):
    from newpat.desktop.result_summaries import _add_genotypes

    steps = [{"id": name, "workflow": "snp-call", "parameters": {"panel_region": region}}
             for name, region in zip(("second", "third", "first"), ("x", "y", "autosomes"))]
    context = {"metadata": {"workflow": "analysis"}, "parameters": {"plan": {"steps": steps}}}
    group = {"files": [{"kind": "table", "name": "SNPcall_AllGenotypes.txt",
                        "id": str(i), "step_id": step["id"]} for i, step in enumerate(steps)]}
    _add_genotypes("run", group, context, {}, language, None)
    assert [group["matrix_labels"][key] for key in group["matrix_file_ids"]] == names


def test_open_view_shares_only_the_current_inventory(archive, monkeypatch):
    from newpat.errors import DesktopMessageError

    run = make_run(archive, "snp-call", marker="SNP")
    table(run / "output/SNPcall_output.txt", ["GT", "total_count"], [["0/1", "102"]])
    original = ResultsStore(archive)
    expected = {"run": original.get_run("example"), "files": original.files("example"),
                "overview": original.overview("example")}
    store = ResultsStore(archive)
    calls = []
    for name in ("_checked_run", "_file_descriptors"):
        def count(*args, original=getattr(store, name), **kw):
            calls.append(original.__name__)
            return original(*args, **kw)
        monkeypatch.setattr(store, name, count)
    assert store.open_view("example", run_token=expected["run"]["run_token"]) == expected
    assert calls == ["_checked_run", "_file_descriptors"]
    table(run / "output/added.tsv", ["id"], [["new"]])
    assert len(store.open_view("example")["files"]) == len(expected["files"])+1
    with pytest.raises(DesktopMessageError) as stale:
        store.open_view("example", run_token="stale")
    assert stale.value.code == "archive_changed"
    build = store._build_overview

    def replace_before_return(*args):
        overview = build(*args)
        run.rename(archive / "previous")
        make_run(archive)
        return overview

    monkeypatch.setattr(store, "_build_overview", replace_before_return)
    with pytest.raises(DesktopMessageError) as replaced:
        store.open_view("example")
    assert replaced.value.code == "archive_changed"


@pytest.mark.parametrize(("value", "expected"), [
    ("0", 0), ("001", 1), ("9" * 18, 10**18 - 1), ("9" * 19, 10**19 - 1),
    ("1e3", 1000), ("-1", None), ("0.1", None), ("Inf", None), ("NA", None), ("1e309", None),
])
def test_read_native_counts_without_rounding(value, expected):
    from newpat.desktop.result_fields import read_count

    assert read_count(value) == expected
