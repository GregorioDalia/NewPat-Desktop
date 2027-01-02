from __future__ import annotations

import copy
import csv
import math
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from newpat_scientific.errors import PlanExecutionError
from newpat_scientific.outputs import _read_identity, validate_standalone_outputs
from snp_output_helpers import write_snp_auxiliary


class ScientificOutputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / "output"
        self.output.mkdir()
        panel = self.root / "panel.tsv"
        panel.write_text("pos\tref\talt\nchr1:10\ta\tg\n", encoding="utf-8")
        self.request = {"workflow": "snp-call", "panel": str(panel), "mode": "pileup",
                        "work_dir": str(self.root / "work"), "out_dir": str(self.output)}

    def settings(self, workflow):
        from newpat_scientific.settings import normalize_settings, describe_settings
        (self.output / "scientific-settings.json").write_text(json.dumps({
            "schema_version": 1, "workflow": workflow, "parameters": normalize_settings(workflow),
            "constants": describe_settings(workflow)["constants"]}))

    def snp(self, ratio, ref=1):
        path = self.output / "SNPcall_output.txt"
        path.write_text("chr\tpos\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\tratio\tGL0\tGL1\tGL2\tGT\treads_discarded_for_indels\tratio_reads_discarded_for_indels\tcombined_bases\tcombined_counts\n"
                        f"chr1\t10\tA\tG\t{ref}\t0\t0\t{ref}\t{ratio}\t"
                        + ("-0.0001\t-0.6931\t-9.21\t0/0" if ref else "NA\tNA\tNA\tNA")
                        + "\t0\t0\tNA\tNA\n", encoding="utf-8")
        write_snp_auxiliary(self.output)
        return path

    def test_scientific_settings_sidecar_must_match_schema_parameters_and_constants(self):
        from newpat_scientific.settings import normalize_settings, describe_settings
        self.snp("1")
        self.request["scientific_settings"] = {"other_fraction_max": 0.25}
        document = {"schema_version": 1, "workflow": "snp-call",
            "parameters": normalize_settings("snp-call", self.request["scientific_settings"]),
            "constants": describe_settings("snp-call")["constants"]}
        path = self.output / "scientific-settings.json"
        path.write_text(json.dumps(document))
        self.assertIn("scientific-settings", validate_standalone_outputs(self.request))
        for mutation in (lambda value: value.update(schema_version=999),
                         lambda value: value.update(schema_version=True),
                         lambda value: value["parameters"].update(other_fraction_max=0.9),
                         lambda value: value["parameters"].update(max_depth=False),
                         lambda value: value["parameters"].pop("max_depth"),
                         lambda value: value.update(constants={}),
                         lambda value: value.update(workflow="dnp-call")):
            invalid = copy.deepcopy(document)
            mutation(invalid)
            path.write_text(json.dumps(invalid))
            with self.assertRaises(PlanExecutionError):
                validate_standalone_outputs(self.request)
        path.unlink()
        with self.assertRaisesRegex(PlanExecutionError, "scientific-settings.json"):
            validate_standalone_outputs(self.request)

    def test_expected_na_and_anomalous_estimates_have_distinct_outcomes(self):
        for value, count, expected in (("NA", 0, None), ("NA", 1, "output.missing_estimate"),
                                       ("NaN", 0, "output.nonfinite"), ("Inf", 1, "output.nonfinite")):
            with self.subTest(value=value, count=count):
                path = self.snp(value, count)
                original = path.read_bytes()
                result = validate_standalone_outputs(self.request)
                self.assertEqual([w["code"] for w in result["quality_warnings"]], [expected] if expected else [])
                self.assertEqual(path.read_bytes(), original)
                if expected:
                    self.assertEqual(result["quality_warnings"][0]["context"], {"chr": "chr1", "pos": "10"})

    def test_missing_nonnumeric_and_badly_encoded_results_fail_cleanly(self):
        for value in ("", "unknown"):
            with self.subTest(value=value):
                self.snp(value)
                with self.assertRaises(PlanExecutionError):
                    validate_standalone_outputs(self.request)
        path = self.snp("1")
        path.write_bytes(b"\xff\xfeunreadable")
        with self.assertRaises(PlanExecutionError):
            validate_standalone_outputs(self.request)
        path.unlink()
        with self.assertRaises(PlanExecutionError):
            validate_standalone_outputs(self.request)

    def test_snp2_q_zero_negative_infinity_is_valid_but_nan_and_positive_infinity_fail(self):
        path = self.snp("1")
        template = path.read_text()
        path.write_text(template.replace("-0.0001", "-Inf"))
        self.assertEqual(validate_standalone_outputs(self.request)["quality_warnings"], [])
        for value in ("NaN", "Inf", "nonnumeric"):
            path.write_text(template.replace("-0.0001", value))
            with self.subTest(value=value), self.assertRaises(PlanExecutionError):
                validate_standalone_outputs(self.request)

    def test_snp2_alleles_and_unassigned_genotype_contract_are_checked(self):
        path = self.snp("1")
        template = path.read_text()
        for changed in (template.replace("chr1\t10\tA\tG", "chr1\t10\tA\tT"),
                        template.replace("0/0", "0|1"),
                        template.replace("\t1\t0\t0\t1\t1\t", "\t9\t0\t1\t10\t1\t")):
            path.write_text(changed)
            with self.assertRaises(PlanExecutionError):
                validate_standalone_outputs(self.request)
        # At exactly 10% Other, counts and GL stay available while GT is NA.
        path.write_text(template.replace("\t1\t0\t0\t1\t1\t", "\t9\t0\t1\t10\t1\t").replace("0/0", "NA"))
        write_snp_auxiliary(self.output)
        self.assertEqual(validate_standalone_outputs(self.request)["quality_warnings"], [])

    def test_snp2_missing_plots_resources_or_inconsistent_genotypes_are_rejected(self):
        for mutation in ("plot", "resources", "genotypes"):
            self.snp("1")
            if mutation == "plot":
                (self.output / "plots/sample_0001/sample_0001_Ref_read_count.pdf").unlink()
            elif mutation == "resources":
                (self.output / "summary/resources.tsv").unlink()
            else:
                path = self.output / "summary/SNPcall_AllGenotypes.txt"
                path.write_text(path.read_text().replace("0/0", "1/1"))
            with self.subTest(mutation=mutation), self.assertRaises(PlanExecutionError):
                validate_standalone_outputs(self.request)

    def assert_rejects_reintroduced_marker(self, request, sample, chromosome, end):
        work = Path(request["work_dir"])
        work.mkdir(exist_ok=True)
        validation = work / "input-validation.json"
        event = [sample, chromosome, 10, end, 9, "repeated_qname", "exclude_marker"]
        validation.write_text(json.dumps({"read_identity": [event]}))
        try:
            with self.assertRaisesRegex(PlanExecutionError, "ambiguous marker"):
                validate_standalone_outputs(request)
        finally:
            validation.unlink()

    def test_contamination_summary_and_site_rows_must_agree(self):
        self.settings("contamination")
        request = {"workflow": "contamination", "samples": [{"name": "sample.txt"}],
                   "work_dir": str(self.root / "work"), "out_dir": str(self.output)}
        summary = self.output / "contamination_summary.txt"
        summary.write_text("individuo\tinformative_sites\tmean_contamination\tsd_contamination\n"
                           "sample\t1\t0.01\tNA\n", encoding="utf-8")
        table = self.output / "contamination_sample.txt"
        table.write_text("chr\tpos1\tpos2\tcontamination\nchr1\t10\t11\t0.01\n", encoding="utf-8")
        self.assertEqual(validate_standalone_outputs(request)["quality_warnings"], [])
        self.assert_rejects_reintroduced_marker(request, "sample.txt", "chr1", 11)
        table.write_text("chr\tpos1\tpos2\tcontamination\n", encoding="utf-8")
        with self.assertRaisesRegex(PlanExecutionError, "site count"):
            validate_standalone_outputs(request)
        summary.write_text("individuo\tinformative_sites\tmean_contamination\tsd_contamination\n"
                           "sample\t1\t0.01\n", encoding="utf-8")
        with self.assertRaises(PlanExecutionError):
            validate_standalone_outputs(request)

    def test_contamination_statistics_match_the_actual_sites_before_sealing(self):
        self.settings("contamination")
        request = {"workflow": "contamination", "samples": [{"name": "sample.txt"}],
                   "marker_type": "SNP", "work_dir": str(self.root / "work"), "out_dir": str(self.output)}

        def verify(values, mean, sd):
            (self.output / "contamination_summary.txt").write_text(
                "individuo\tinformative_sites\tmean_contamination\tsd_contamination\n"
                f"sample\t{len(values)}\t{mean}\t{sd}\n")
            (self.output / "contamination_sample.txt").write_text(
                "chr\tpos\tcontamination\n" + "".join(f"chr1\t{i}\t{value}\n" for i, value in enumerate(values, 1)))
            return validate_standalone_outputs(request)

        for values, mean, sd in [
                ([], "NA", "NA"), ([0], 0, "NA"), ([0.01], 0.01, "NA"),
                ([0, 0.02], 0.01, 0.014142135623731), ([0.1] * 3, 0.1, 0)]:
            with self.subTest(values=values):
                self.assertEqual(verify(values, mean, sd)["quality_warnings"], [])
        for values, mean, sd in [
                ([0.01], 0.08, "NA"), ([0, 0.02], 0.01, 0.01), ([], 0, "NA"), ([0], 0, 0),
                ([0], "NA", "NA"), ([1.2], 1.2, "NA"), ([-0.1], -0.1, "NA"),
                (["NaN"], 0, "NA"), (["NA"], 0, "NA"), ([0.02], "Inf", "NA")]:
            with self.subTest(values=values, mean=mean, sd=sd), self.assertRaises(PlanExecutionError):
                verify(values, mean, sd)

    def test_prenatal_raw_cpi_must_agree_with_log_even_when_both_exports_match(self):
        self.settings("cpi")
        request = {"workflow": "cpi", "pairs": "M:F", "marker_type": "SNP", "cutoff_mode": "all",
                   "work_dir": str(self.root / "work"), "out_dir": str(self.output)}
        pair = "MotherM-FatherF_SNPs"
        for name in ("plots", "curves"):
            (self.output / name).mkdir()
        for name in ("All_CPIplots.pdf", f"{pair}_CPIplot.pdf"):
            (self.output / "plots" / name).write_bytes(b"%PDF-1.7")
        het = self.output / f"{pair}_HET_child_sites.txt"
        het.write_text("chr\tpos\tfetal_reads\nchr1\t10\t2\n")
        (self.output / f"{pair}_HOM_child_sites.txt").write_text(
            "chr\tpos\tPaternal_allele\tFather_genotype\tMismatch\tPaternity_Index\n")

        def write_row(path, row):
            with path.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=row, delimiter="," if path.suffix == ".csv" else "\t")
                writer.writeheader()
                writer.writerow(row)

        def verify(raw, log):
            components = dict(N_sites_HET_child=1, N_sites_HOM_child=0, Matching_HET_child=1,
                              Mismatching_HET_child=0, Matching_HOM_child=0, Mismatching_HOM_child=0,
                              Log10_CPI_HET_child=log, Log10_CPI_HOM_child=0)
            iteration = dict(Iteration=2, InfSites_mother=1, InfSites_father=1, Mismatch=0, NotMismatch=1,
                             CPI=raw, log_CPI=log, **components)
            write_row(self.output / f"{pair}_CPI_iterations.csv", iteration)
            write_row(self.output / "curves" / f"{pair}_panel_1.tsv", dict(iteration, Cutoff="ALL", HET_with_frequency=1))
            write_row(self.output / "Summary_FetalFraction_CPI.csv", dict(
                Pair=pair, Marker_type="SNP", Include_homozygous_child="FALSE", Min_coverage="NA",
                Max_other_fraction=0.1, Min_fetal_reads=2, Min_fetal_percent="NA", Error_constant=0.001,
                N_sites_mother=1, N_sites_father=1, Median_fetal_fraction_raw=0.1, Median_fetal_fraction_percent=10,
                Max_logCPI=log, Min_logCPI=log, Median_logCPI=log, Mean_logCPI=log, CPI_medianFF=log,
                Log10_CPI_medianFF=log, **components))
            return validate_standalone_outputs(request)

        for raw, log in [("12589.2541179417", 4.1), (1, 0), ("Inf", 320), (0, -324),
                         ("9.99988867182683e-321", -320), ("9.88131291682493e-324", -323)]:
            with self.subTest(raw=raw, log=log):
                self.assertEqual(verify(raw, log)["quality_warnings"], [])
        self.assert_rejects_reintroduced_marker({**request, "father_prefix": "Parent"}, "ParentF.txt", "1", 10)
        for raw, log in [(2, 4.1), (0, 4.1), ("Inf", 4.1), ("NaN", 4.1), (-1, 4.1),
                         (0, -323), ("4.94065645841247e-324", -323), ("Inf", 308)]:
            with self.subTest(raw=raw, log=log), self.assertRaisesRegex(PlanExecutionError, "invalid CPI components"):
                verify(raw, log)

        for data in ("", "chr1\t10\t123", "chr1\t10\t1", "chr1\tbad\t2", "chr1\t0\t2",
                     "chr1\t10\t2\n1\t10\t2", "chr1\t10\t1.5", "chrX\t10\t2"):
            with self.subTest(data=data), self.assertRaises(PlanExecutionError):
                het.write_text(f"chr\tpos\tfetal_reads\n{data}\n")
                verify(1, 0)

    def test_cpin_summary_and_provenance_must_match_requested_settings(self):
        from newpat_scientific.settings import normalize_settings, describe_settings
        request = {"workflow": "cpin", "trios": "M:F:C", "marker_type": "SNP",
            "scientific_settings": {"min_coverage": 5, "mismatch_probability_snp": 0.02},
            "work_dir": str(self.root / "work"), "out_dir": str(self.output)}
        effective = normalize_settings("cpin", request["scientific_settings"])
        sidecar = self.output / "scientific-settings.json"
        sidecar.write_text(json.dumps({"schema_version": 1, "workflow": "cpin", "parameters": effective,
            "constants": describe_settings("cpin")["constants"]}))
        native = "MotherM-FatherF-ChildC_SNPs"
        row = {"Trio": native, "Marker_type": "SNP", "N_sites": 2, "N_hom_hom": 0, "N_hom_het": 1,
               "N_het_hom": 0, "N_het_het": 1, "Matching_sites": 1, "Mismatching_sites": 0,
               "No_obligatory_allele_sites": 1, "Maternal_incompatible_sites": 1, "Log10_CPI": math.log10(2),
               "CPI": 2, "Mismatch_probability": 0.02, "Min_coverage": 5,
               **{f"Include_{pair}": "TRUE" for pair in ("hom_hom", "hom_het", "het_hom", "het_het")}}
        summary = self.output / "Summary_Postnatal_CPI.txt"

        def write_rows(*values):
            with summary.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(row), delimiter="\t")
                writer.writeheader()
                writer.writerows(values)

        write_rows(row)
        sites = self.output / f"{native}_sites.txt"
        table = ("chr\tpos\tStatus\tGenotype_combination\tPaternity_status\tPaternity_Index\tMismatch"
                 "\tRequired_paternal_allele\tPaternal_transmission\tRef_f.pop\tAlt_f.pop\n"
                 "chr1\t10\teligible\thom_het\tmatch\t2\tFALSE\tREF\t1\t0.5\t0.5\n"
                 "chr1\t20\teligible\thet_het\tno_obligatory_allele\t1\tNA\tNA\tNA\t0.5\t0.5\n"
                 "chr1\t30\tmother_child_incompatible\tNA\tNA\tNA\tNA\tNA\tNA\t0.5\t0.5\n")
        sites.write_text(table)
        artifacts = validate_standalone_outputs(request)
        self.assertIn("scientific-settings", artifacts)
        self.assertEqual(artifacts["cpin-trios"][0]["sites"]["path"], f"output/{native}_sites.txt")
        self.assert_rejects_reintroduced_marker(request, "ChildC.txt", "1", 10)
        self.assertNotIn("combined-plot", artifacts)
        for field, value in (("Marker_type", "DNP"), ("Min_coverage", "NA"), ("Mismatch_probability", 0.001),
                             ("Include_het_het", "FALSE"), ("N_het_het", 2), ("Log10_CPI", .45), ("CPI", 3)):
            write_rows({**row, field: value})
            with self.subTest(field=field), self.assertRaises(PlanExecutionError):
                validate_standalone_outputs(request)
        write_rows(row, row)
        with self.assertRaisesRegex(PlanExecutionError, "duplicate"):
            validate_standalone_outputs(request)
        write_rows(row)
        for changed in (table.replace("chr1\t20", "1\t10"), table.replace("chr1\t30", "chr1\t10"),
                        table.replace("chr1\t20", "chr1\tbad"), table.replace("chr1\t10", "chr1\t0"),
                        table.replace("no_obligatory_allele", "mismatch"), table.replace("match\t2", "match\t4"),
                        table.replace("NA\tNA\tNA\tNA", "NA\tNA\t1\tNA")):
            sites.write_text(changed)
            with self.assertRaises(PlanExecutionError):
                validate_standalone_outputs(request)
        sites.write_text(table)
        sidecar.unlink()
        with self.assertRaisesRegex(PlanExecutionError, "scientific-settings.json"):
            validate_standalone_outputs(request)

    def test_dnp_identity_binds_aliases_and_counts_distinct_markers_not_raw_rows(self):
        path = self.output / "read_identity.tsv"
        names = {"sample_0001": "case-A", "sample_0002": "case-B"}
        loci = {("01", 10, 11): None, ("01", 20, 21): None}
        # Partial groups at already unavailable loci do not inflate the second count.
        path.write_text("sample\tchr\tpos1\tpos2\tposition\treason\taction\n"
                        "sample_0002\t01\t10\t11\t9\trepeated_qname\texclude_group\n"
                        "sample_0002\t01\t10\t11\t12\tmissing_qname\texclude_marker\n"
                        "sample_0002\t01\t10\t11\t10\trepeated_qname\texclude_marker\n"
                        "sample_0002\t01\t20\t21\t22\trepeated_qname\texclude_group\n"
                        "sample_0002\t01\t20\t21\t21\trepeated_qname\texclude_group\n")
        artifacts, alerts, excluded = _read_identity(self.output, self.root, "DNP", names, loci)
        self.assertEqual(artifacts["read-identity-check"], {"schema_version": 1, "events": 5})
        self.assertEqual(artifacts["read-identity"]["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(excluded, {("sample_0002", ("01", 10, 11))})
        self.assertEqual([(a["sample"], a["excluded_markers"], a["missing_names"], a["partial_markers"])
                          for a in alerts], [("case-B", 1, 1, 1)])

    def test_snp_identity_rejects_malformed_decisions_and_retained_evidence(self):
        path = self.output / "read_identity.tsv"
        self.snp("NA", 0)
        self.assertEqual(validate_standalone_outputs(self.request)["read-identity-check"],
                         {"schema_version": 1, "events": 0})
        header = "sample\tchr\tpos1\tpos2\tposition\treason\taction\n"
        row = "sample_0001\tchr1\t10\t10\t11\tmissing_qname\texclude_marker\n"
        for invalid in ("", row * 2, row.replace("0001", "0002"), row.replace("chr1", "1"),
                        row.replace("10\t10", "10\t11"), row.replace("11\t", "12\t"),
                        row.replace("missing_qname", "unknown"), row.replace("marker", "group"),
                        row.replace("exclude_marker", "keep")):
            path.write_text(header + invalid)
            with self.subTest(row=invalid), self.assertRaises(PlanExecutionError):
                validate_standalone_outputs(self.request)
        path.write_text(header + row)
        calls = self.output / "SNPcall_output.txt"
        fields, data = calls.read_text().splitlines()
        for code in (None, "NA", "10:missing_qname:exclude_marker", "11:repeated_qname:exclude_marker"):
            if code:
                calls.write_text(f"{fields}\tread_identity\n{data}\t{code}\n")
            with self.subTest(value=code), self.assertRaisesRegex(PlanExecutionError, "identity report"):
                validate_standalone_outputs(self.request)
        calls.write_text(f"{fields}\tread_identity\n{data}\t11:missing_qname:exclude_marker\n")
        path.unlink()
        with self.assertRaisesRegex(PlanExecutionError, "identity report"):
            validate_standalone_outputs(self.request)
        path.write_text(header + row)
        artifacts = validate_standalone_outputs(self.request)
        self.assertEqual(artifacts["read-identity-check"], {"schema_version": 1, "events": 1})
        alert, = artifacts["quality_warnings"]
        self.assertEqual((alert["code"], alert["excluded_markers"]), ("output.read_identity", 1))
        table = self.snp("1")
        for genotype in ("0/0", "NA"):
            table.write_text(table.read_text().replace("0/0", genotype))
            with self.subTest(gt=genotype), self.assertRaisesRegex(PlanExecutionError, "ambiguous marker"):
                validate_standalone_outputs(self.request)

    def test_dnp_preserves_uncovered_panel_locus_but_rejects_truncation(self):
        self.settings("dnp-call")
        panel = self.root / "DNP_list.txt"
        panel.write_text("chr1\t10\t11\tAA\tGG\nchr1\t20\t21\tAA\tGG\n", encoding="utf-8")
        request = {"workflow": "dnp-call", "panel": str(panel),
                   "samples": [{"sample_id": "sample_0001"}],
                   "work_dir": str(self.root / "work"), "out_dir": str(self.output)}
        directory = self.output / "individual_outputs"
        directory.mkdir()
        path = directory / "full_output_sample_0001.txt"
        header = "chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\tGT\n"
        covered = "chr1\t10\t11\tAA\tGG\t5\t0\t0\t5\t0/0\n"
        uncovered = "chr1\t20\t21\tAA\tGG\t0\t0\t0\tNA\tNA\n"
        path.write_text(header + covered + uncovered, encoding="utf-8")
        summary = self.output / "summary" / "output_AllGenotypes.txt"
        summary.parent.mkdir()
        summary_text = ("chr\tpos1\tpos2\tREF\tALT\tGT_sample_0001\n"
                        "chr1\t10\t11\tAA\tGG\t0/0\nchr1\t20\t21\tAA\tGG\tNA\n")
        summary.write_text(summary_text, encoding="utf-8")
        overview = summary.parent / "Unassigned_genotypes.pdf"
        overview.write_bytes(b"%PDF-1.4 example")
        original = path.read_bytes()
        artifacts = validate_standalone_outputs(request)
        self.assertEqual([plot["path"] for plot in artifacts["plots"]], ["output/summary/Unassigned_genotypes.pdf"])
        self.assertEqual(artifacts["quality_warnings"], [])
        self.assertEqual(artifacts["dnp-summary"]["genotypes"]["path"],
                         "output/summary/output_AllGenotypes.txt")
        self.assertEqual(path.read_bytes(), original)
        for invalid in (summary_text.replace("\tNA\n", "\t1/1\n"),
                        summary_text.replace("\tGG\tNA", "\tTT\tNA"),
                        summary_text.replace("GT_sample_0001", "GT_sample_0002"),
                        summary_text + summary_text.splitlines()[1] + "\n"):
            summary.write_text(invalid, encoding="utf-8")
            with self.assertRaisesRegex(PlanExecutionError, "DNP genotype summary"):
                validate_standalone_outputs(request)
        summary.unlink()
        with self.assertRaisesRegex(PlanExecutionError, "output_AllGenotypes.txt"):
            validate_standalone_outputs(request)
        summary.write_text(summary_text, encoding="utf-8")
        for contents in (header, header + covered):
            path.write_text(contents, encoding="utf-8")
            with self.assertRaisesRegex(PlanExecutionError, "loci"):
                validate_standalone_outputs(request)


if __name__ == "__main__":
    unittest.main()
