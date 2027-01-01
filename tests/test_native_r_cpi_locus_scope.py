"""Scientific regression cases for CPI chromosome scope and finite extreme log indices."""

import json
import math
from pathlib import Path
import tempfile
import unittest

from newpat_scientific.outputs import validate_standalone_outputs
from downstream_oracle_tables import alleles, coordinate, coordinate_header, write_calls, write_table
from native_engine_helpers import execute_workflow
from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON
from test_native_r_edge_cases import table


X_NAMES = ("X", "chrX", "CHRX", "NC_000023.10", "NC_000023.11", "CM000685.1", "CM000685.2")


def run_case(root, workflow, marker, sites, *, explicit=False, hom=False, count_chrom=None, maternal_ids=None):
    coord = "chr\tpos" if marker == "SNP" else "chr\tpos1\tpos2"
    alleles = "A\tT" if marker == "SNP" else "AA\tTC"
    population = root / "freq.tsv"
    panel = root / "panel.tsv"
    coordinates = [f"{chrom}\t{i}" + (f"\t{i + 1}" if marker == "DNP" else "")
                   for i, (chrom, _, _, _) in enumerate(sites, 10)]
    panel.write_text(coord + "\tREF\tALT\n" + "".join(f"{key}\t{alleles}\n" for key in coordinates))
    frequencies = [f"{key}\t{freq}\n" for key, (_, freq, _, _) in zip(coordinates, sites) if freq is not None]
    # The reference population may contain only autosomes, even with an X-only calling panel.
    population.write_text(coord + "\tRef_f.pop\tAlt_f.pop\n" +
                          ("".join(frequencies) or ("chr1\t1" + ("\t2" if marker == "DNP" else "") + "\t0.5\t0.5\n")))
    samples = []
    for role, name in enumerate(("MotherM", "FatherF", "ChildC") if workflow == "cpin" else ("MotherM", "FatherF")):
        path = root / (name + ".txt")
        with path.open("w") as out:
            out.write(coord + "\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n")
            for key, (_, _, mother_alt, father_alt) in zip(coordinates, sites):
                if count_chrom is not None:
                    chrom = count_chrom[role] if isinstance(count_chrom, tuple) else count_chrom
                    key = chrom + "\t" + key.split("\t", 1)[1]
                alt = (mother_alt, father_alt, 50)[role]
                out.write(f"{key}\t{alleles}\t{100-alt}\t{alt}\t0\t100\n")
        if role == 0 and maternal_ids is not None:
            rows = zip(("ID", *maternal_ids), path.read_text().splitlines(), strict=True)
            path.write_text("".join(f"{tag}\t{row}\n" for tag, row in rows))
        samples.append({"name": path.name, "path": str(path)})
    options = (dict(pairs="M:F", cutoff_mode="panel" if explicit else "all",
                    cutoffs=[{"label": "", "path": str(panel)}] if explicit else [],
                    scientific_settings={"include_homozygous_child": hom})
               if workflow == "cpi" else dict(trios="M:F:C", child_prefix="Child",
                                             markers=str(panel) if explicit else None))
    run = root / "result"
    original = {path: path.read_bytes() for path in root.glob("*") if path.is_file()}
    result = execute_workflow(workflow, run, marker_type=marker, samples=samples, popfreq=str(population),
                              mother_prefix="Mother", father_prefix="Father", **options)
    if any(path.read_bytes() != content for path, content in original.items()):
        raise AssertionError("CPI changed an input table")
    return result, run / "output"


@unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
class NativeCpiLocusScope(unittest.TestCase):
    def test_quoted_population_sites_survive_with_and_without_chromosome_aliases(self):
        for workflow in ("cpi", "cpin"):
            for marker in ("SNP", "DNP"):
                for chrom, frequencies in (('"chr1"', '0.99\t0.01'), ('"1"', '"0,99"\t"0,01"')):
                    with self.subTest(workflow=workflow, marker=marker, chrom=chrom), tempfile.TemporaryDirectory() as tmp:
                        sites = [("chr1", "0.999\t0.001", 5, 100), (chrom, frequencies, 5, 100)]
                        result, out = run_case(Path(tmp), workflow, marker, sites, count_chrom="chr1")
                        self.assertEqual(result.returncode, 0, result.stderr)
                        if workflow == "cpi":
                            row, = table(out / "Summary_FetalFraction_CPI.csv", ",")
                            self.assertEqual(row["N_sites_HET_child"], "2")
                            self.assertAlmostEqual(float(row["Log10_CPI_medianFF"]), 5)
                        else:
                            row, = table(out / "Summary_Postnatal_CPI.txt")
                            self.assertEqual(row["N_sites"], "2")
                            self.assertAlmostEqual(float(row["Log10_CPI"]), 5)
                            self.assertAlmostEqual(float(row["CPI"]), 100000)

    def test_maternal_id_starting_with_hash_does_not_hide_a_reviewed_site(self):
        from newpat_scientific.locus_review import review_page

        sites = [("chr1", "0.999\t0.001", 5, 100), ("chr2", "0.99\t0.01", 5, 100)]
        for workflow in ("cpi", "cpin"):
            for marker in ("SNP", "DNP"):
                with self.subTest(workflow=workflow, marker=marker), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    result, out = run_case(root, workflow, marker, sites, maternal_ids=("row1", "#2"))
                    self.assertEqual(result.returncode, 0, result.stderr)
                    reviewed = review_page(root / "MotherM.txt", marker)
                    self.assertEqual(reviewed["total"], 2)
                    if workflow == "cpi":
                        row, = table(out / "Summary_FetalFraction_CPI.csv", ",")
                        count, log_index = row["N_sites_HET_child"], row["Log10_CPI_medianFF"]
                    else:
                        row, = table(out / "Summary_Postnatal_CPI.txt")
                        count, log_index = row["N_sites"], row["Log10_CPI"]
                    self.assertEqual(int(count), reviewed["total"])
                    self.assertAlmostEqual(float(log_index), 5)

    def test_padded_maternal_chromosome_is_joined_to_the_validated_autosome(self):
        for workflow in ("cpi", "cpin"):
            for marker in ("SNP", "DNP"):
                with self.subTest(workflow=workflow, marker=marker), tempfile.TemporaryDirectory() as tmp:
                    sites = [("chr2", "0.999\t0.001", 5, 100), ("chr2", "0.99\t0.01", 5, 100)]
                    result, out = run_case(Path(tmp), workflow, marker, sites,
                                           count_chrom=('" chr2 "', "chr2", "chr2"))
                    self.assertEqual(result.returncode, 0, result.stderr)
                    if workflow == "cpi":
                        row, = table(out / "Summary_FetalFraction_CPI.csv", ",")
                        self.assertEqual(row["N_sites_HET_child"], "2")
                        self.assertAlmostEqual(float(row["Log10_CPI_medianFF"]), 5)
                    else:
                        row, = table(out / "Summary_Postnatal_CPI.txt")
                        self.assertEqual(row["N_sites"], "2")
                        self.assertAlmostEqual(float(row["Log10_CPI"]), 5)

    def test_panel_autosome_absent_from_all_counts_still_requires_its_frequency(self):
        for workflow in ("cpi", "cpin"):
            for marker in ("SNP", "DNP"):
                with self.subTest(workflow=workflow, marker=marker), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    panel, pop = root / "panel.tsv", root / "freq.tsv"
                    first, second = coordinate(marker, 1), coordinate(marker, 2, "chr2")
                    write_table(panel, (*coordinate_header(marker), "REF", "ALT"),
                                [(*key, *alleles(marker)) for key in (first, second)])
                    calls = {"MotherM": (96, 4, 0), "FatherF": (50, 50, 0)}
                    if workflow == "cpi":
                        options = dict(pairs="M:F", cutoff_mode="panel",
                                       cutoffs=[{"label": "", "path": str(panel)}])
                    else:
                        calls["ChildC"] = (50, 50, 0)
                        options = dict(trios="M:F:C", markers=str(panel), child_prefix="Child")
                    samples = []
                    for name, counts in calls.items():
                        path = root / f"{name}.txt"
                        write_calls(path, marker, [(1, counts)])
                        samples.append({"path": str(path), "name": path.name})
                    rows = [(*first, .75, .25), (*coordinate(marker, 2, "2"), .75, .25)]
                    for size in (1, 2):
                        write_table(pop, (*coordinate_header(marker), "Ref_f.pop", "Alt_f.pop"), rows[:size])
                        run = root / str(size)
                        result = execute_workflow(workflow, run, marker_type=marker, samples=samples,
                                                  popfreq=str(pop), mother_prefix="Mother",
                                                  father_prefix="Father", **options)
                        if size == 1:
                            self.assertNotEqual(result.returncode, 0)
                            self.assertIn("Missing population frequencies", result.stdout + result.stderr)
                        else:
                            self.assertEqual(result.returncode, 0, result.stderr)
                            if workflow == "cpi":
                                row, = table(run / "output/Summary_FetalFraction_CPI.csv", ",")
                                self.assertEqual((row["N_sites_HET_child"], row["CPI_medianFF"]), ("1", "0.301"))
                            else:
                                row, = table(run / "output/Summary_Postnatal_CPI.txt")
                                self.assertEqual((row["N_sites"], row["CPI"]), ("1", "2"))

    def test_population_aliases_preserve_autosomal_sites_and_indices(self):
        for workflow in ("cpi", "cpin"):
            for marker in ("SNP", "DNP"):
                for explicit in (False, True):
                    for population, counts, expected in (("chr1", "1", "1"), ("1", "chr1", "chr1"),
                                                         ("1", ("1", "chr1", "1"), "chr1")):
                        with self.subTest(workflow=workflow, marker=marker, panel=explicit, counts=counts), \
                                tempfile.TemporaryDirectory() as tmp:
                            result, out = run_case(Path(tmp), workflow, marker, [(population, "0.5\t0.5", 5, 100)],
                                                   explicit=explicit, count_chrom=counts)
                            self.assertEqual(result.returncode, 0, result.stderr)
                            if workflow == "cpi":
                                row, = table(out / "Summary_FetalFraction_CPI.csv", ",")
                                self.assertEqual((row["N_sites_HET_child"], row["CPI_medianFF"]), ("1", "0.301"))
                                locus, = table(out / f"MotherM-FatherF_{marker}s_HET_child_sites.txt")
                            else:
                                row, = table(out / "Summary_Postnatal_CPI.txt")
                                self.assertEqual((row["N_sites"], row["CPI"]), ("1", "2"))
                                locus, = table(out / f"MotherM-FatherF-ChildC_{marker}s_sites.txt")
                            self.assertEqual(locus["chr"], expected)

    def test_only_primary_autosomes_contribute_to_cpi_or_fetal_fraction(self):
        for workflow in ("cpi", "cpin"):
            for marker in ("SNP", "DNP"):
                for scope in ("autosomes", "mixed-all", "mixed-panel", "excluded-only-all", "excluded-only-panel"):
                    with self.subTest(workflow=workflow, marker=marker, scope=scope), tempfile.TemporaryDirectory() as tmp:
                        # A real count dictionary uses one spelling per primary chromosome.
                        # Exercise the historical X spellings together only without a panel
                        # that would have to resolve them to a single actual contig.
                        x_names = ("chrX",) if scope.endswith("-panel") else X_NAMES
                        excluded = () if scope == "autosomes" else (*x_names, "chrY", "MT", "chr1_random",
                            "chr23", "01", "NC_000001.99", "CM000684.3", "NC_000024.10")
                        excluded_only = scope.startswith("excluded-only")
                        sites = [(chrom, None if i % 2 == 0 else "0.5\t0.5", 9, 100)
                                 for i, chrom in enumerate(excluded)]
                        if not excluded_only:
                            sites.append(("chr1", "0.5\t0.5", 5, 100))
                        result, out = run_case(Path(tmp), workflow, marker, sites, explicit=scope.endswith("-panel"))
                        self.assertEqual(result.returncode, 0, result.stderr)
                        if workflow == "cpi":
                            row, = table(out / "Summary_FetalFraction_CPI.csv", ",")
                            self.assertEqual(row["CPI_medianFF"], "NA" if excluded_only else "0.301")
                            self.assertEqual(row["Median_fetal_fraction_percent"], "NA" if excluded_only else "10")
                            self.assertEqual(row["N_sites_HET_child"], "0" if excluded_only else "1")
                            exclusion_file = out / "CPI_excluded_X.tsv"
                            self.assertEqual(exclusion_file.exists(), bool(excluded))
                            if excluded:
                                self.assertEqual({r["chr"] for r in table(exclusion_file)}, set(x_names))
                                self.assertEqual({r["chr"] for r in table(out / "CPI_excluded_non_autosomal.tsv")},
                                                 set(excluded))
                            loci = table(out / f"MotherM-FatherF_{marker}s_HET_child_sites.txt")
                            self.assertEqual([r["chr"] for r in loci], [] if excluded_only else ["chr1"])
                        else:
                            row, = table(out / "Summary_Postnatal_CPI.txt")
                            self.assertEqual(row["CPI"], "NA" if excluded_only else "2")
                            self.assertEqual(row["N_sites"], "0" if excluded_only else "1")
                            loci = table(out / f"MotherM-FatherF-ChildC_{marker}s_sites.txt")
                            self.assertEqual({r["chr"] for r in loci if r["Status"] == "excluded_chromosome_X"}, set(excluded) & set(X_NAMES))
                            self.assertEqual({r["chr"] for r in loci if r["Status"] == "excluded_non_autosomal"},
                                             set(excluded) - set(X_NAMES))
                            self.assertTrue(all(r["Paternity_Index"] == "NA" for r in loci if r["chr"] in excluded))

    def test_primary_chromosome_aliases_are_eligible_across_assemblies(self):
        names = ("1", "chr22", "CHR2", "NC_000001.10", "NC_000001.11", "CM000684.1", "CM000684.2")
        sites = [(chrom, "0.5\t0.5", 5, 100) for chrom in names]
        for workflow in ("cpi", "cpin"):
            with self.subTest(workflow=workflow), tempfile.TemporaryDirectory() as tmp:
                result, out = run_case(Path(tmp), workflow, "SNP", sites, explicit=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                if workflow == "cpi":
                    summary, = table(out / "Summary_FetalFraction_CPI.csv", ",")
                    self.assertEqual(int(summary["N_sites_HET_child"]), len(names))
                    self.assertFalse((out / "CPI_excluded_non_autosomal.tsv").exists())
                else:
                    summary, = table(out / "Summary_Postnatal_CPI.txt")
                    self.assertEqual(int(summary["N_sites"]), len(names))

    def test_summary_retains_decision_log_before_display_rounding(self):
        for workflow in ("cpi", "cpin"):
            for marker in ("SNP", "DNP"):
                with self.subTest(workflow=workflow, marker=marker), tempfile.TemporaryDirectory() as tmp:
                    frequency = 10 ** -4.0004
                    sites = [("chr1", f"{1-frequency}\t{frequency}", 5, 100)]
                    result, out = run_case(Path(tmp), workflow, marker, sites)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    if workflow == "cpi":
                        row, = table(out / "Summary_FetalFraction_CPI.csv", ",")
                        self.assertEqual(float(row["CPI_medianFF"]), 4)
                        value = row["Log10_CPI_medianFF"]
                    else:
                        row, = table(out / "Summary_Postnatal_CPI.txt")
                        value = row["Log10_CPI"]
                    self.assertAlmostEqual(float(value), 4.0004, places=12)
                    self.assertGreater(float(value), 4)

    def test_mismatch_product_underflow_preserves_negative_log_for_both_cpis(self):
        sites = [("chr1", "0.5\t0.5", 5, 0)] * 130
        for workflow in ("cpi", "cpin"):
            for marker, epsilon in (("SNP", .001), ("DNP", .00008923)):
                with self.subTest(workflow=workflow, marker=marker), tempfile.TemporaryDirectory() as tmp:
                    result, out = run_case(Path(tmp), workflow, marker, sites)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    expected = len(sites) * math.log10(epsilon / .5)
                    if workflow == "cpi":
                        summary, = table(out / "Summary_FetalFraction_CPI.csv", ",")
                        self.assertEqual(float(summary["Error_constant"]), epsilon)
                        self.assertAlmostEqual(float(summary["CPI_medianFF"]), expected, places=3)
                        curve = table(out / f"MotherM-FatherF_{marker}s_CPI_iterations.csv", ",")
                        self.assertTrue(curve)
                        for row in curve:
                            self.assertEqual(int(row["Mismatch"]), len(sites))
                            self.assertEqual(float(row["CPI"]), 0)
                            self.assertAlmostEqual(float(row["log_CPI"]), expected, places=10)
                    else:
                        summary, = table(out / "Summary_Postnatal_CPI.txt")
                        self.assertEqual(float(summary["Mismatch_probability"]), epsilon)
                        self.assertEqual(int(summary["Mismatching_sites"]), len(sites))
                        self.assertEqual(float(summary["CPI"]), 0)
                        self.assertAlmostEqual(float(summary["Log10_CPI"]), expected, places=10)

    def test_numeric_limit_excludes_only_contributions_requiring_the_unrepresentable_allele(self):
        sites = [("chr1", "0.75\t0.25", 5, 100), ("chr2", "1\t1e-400", 5, 100),
                 ("chr3", "2e-450\t1", 5, 100), ("chr4", "0.75\t0.25", 5, 20)]
        for workflow in ("cpi", "cpin"):
            for marker in ("SNP", "DNP"):
                with self.subTest(workflow=workflow, marker=marker), tempfile.TemporaryDirectory() as tmp:
                    result, out = run_case(Path(tmp), workflow, marker, sites)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    issues = table(out / "CPI_frequency_numeric_limits.tsv")
                    self.assertCountEqual([(r["chr"], r["Column"], r["Value"], r["Reason"]) for r in issues],
                                          [("chr2", "Alt_f.pop", "1e-400", "frequency_below_numeric_range"),
                                           ("chr3", "Ref_f.pop", "2e-450", "frequency_below_numeric_range")])
                    position = "pos" if marker == "SNP" else "pos1"
                    self.assertEqual({r["chr"]: r[position] for r in issues}, {"chr2": "11", "chr3": "12"})
                    if marker == "DNP":
                        self.assertEqual({r["chr"]: r["pos2"] for r in issues}, {"chr2": "12", "chr3": "13"})
                    artifacts = validate_standalone_outputs(json.loads((out.parent / "request.json").read_text()))
                    if workflow == "cpi":
                        summary, = table(out / "Summary_FetalFraction_CPI.csv", ",")
                        excluded, = table(next(out.glob("*_numeric_exclusions.tsv")))
                        self.assertEqual((excluded["chr"], excluded[position], excluded["Paternal_allele"],
                                          excluded["Child_type"], excluded["Reason"]),
                                         ("chr2", "11", "ALT", "HET", "frequency_below_numeric_range"))
                        support = artifacts["cpi-pairs"][0]["curves"][0]["prenatal_support"]
                        self.assertEqual((support["numeric_limit"], support["unassigned_father"],
                                          support["missing_frequency"]), (1, 1, 0))
                        self.assertEqual((support["paternal_candidates"], support["paternal_used"]), (4, 2))
                        self.assertEqual(summary["N_sites_HET_child"], "2")
                        self.assertAlmostEqual(float(summary["Log10_CPI_medianFF"]), math.log10(4))
                    else:
                        summary, = table(out / "Summary_Postnatal_CPI.txt")
                        audit = {row["chr"]: row for row in table(next(out.glob("*_sites.txt")))}
                        self.assertEqual((audit["chr2"]["Status"], audit["chr2"]["Paternity_Index"]),
                                         ("frequency_below_numeric_range", "NA"))
                        self.assertEqual((audit["chr3"]["Status"], float(audit["chr3"]["Paternity_Index"])),
                                         ("eligible", 1.0))
                        self.assertEqual(audit["chr4"]["Status"], "father_unassigned")
                        self.assertEqual(summary["N_sites"], "2")
                        self.assertAlmostEqual(float(summary["Log10_CPI"]), math.log10(4))

    def test_overflowing_site_indices_keep_finite_prenatal_log(self):
        for marker in ("SNP", "DNP"):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                sites = [("chr1", "1\t1e-310", 5, 100), ("chr2", "1e-310\t1", 0, 0)]
                result, out = run_case(Path(tmp), "cpi", marker, sites, hom=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                artifacts = validate_standalone_outputs(json.loads((out.parent / "request.json").read_text()))
                self.assertIn("het_sites", artifacts["cpi-pairs"][0]["curves"][0])
                self.assertNotIn("excluded_chromosome_x", artifacts)
                summary, = table(out / "Summary_FetalFraction_CPI.csv", ",")
                self.assertEqual((summary["N_sites_HET_child"], summary["N_sites_HOM_child"]), ("1", "1"))
                self.assertAlmostEqual(float(summary["CPI_medianFF"]), 620)
                self.assertAlmostEqual(float(summary["Log10_CPI_HET_child"]), 310)
                self.assertAlmostEqual(float(summary["Log10_CPI_HOM_child"]), 310)
                curves = table(out / f"MotherM-FatherF_{marker}s_CPI_iterations.csv", ",")
                self.assertTrue(curves)
                for row in curves:
                    self.assertTrue(math.isinf(float(row["CPI"])))
                    self.assertAlmostEqual(float(row["log_CPI"]), 620)

    def test_numeric_coordinate_identity_in_cpi_joins_and_allele_checks(self):
        # The 14th eligible locus moves this synthetic result above log10(CPI)=4.
        # Only the last locus truly lacks a paternal call. DNP exercises both
        # columns at a position R may print as either 100000 or 1e+05.
        positions = [99999, 100000, *range(100101, 100113), 200000]
        for marker in ("SNP", "DNP"):
            header = coordinate_header(marker)
            bases = alleles(marker)

            def locus(position, style="integer"):
                coords = (position,) if marker == "SNP" else (position, position + 1)
                return ("chr1", *(format(p, style) if style != "integer" else str(p) for p in coords))

            for workflow in ("cpi", "cpin"):
                for case in ("integers", "mixed", "no_panel", "wrong_frequency", "wrong_parent"):
                    if case == "wrong_parent" and workflow == "cpin":
                        continue  # The trio checks shared alleles after a full join.
                    with self.subTest(workflow=workflow, marker=marker, case=case), tempfile.TemporaryDirectory() as tmp:
                        root = Path(tmp)
                        explicit = case in ("integers", "mixed")
                        panel = root / "panel.tsv"
                        write_table(panel, (*header, "REF", "ALT"), [(*locus(p), *bases) for p in positions])
                        freq = root / "population.tsv"
                        style = "integer" if case == "integers" else ".1f"
                        freq_header = [] if case == "wrong_parent" else ["REF", "ALT"]
                        rows = []
                        for p in positions:
                            pair = bases[::-1] if case == "wrong_frequency" and p == 100000 else bases
                            rows.append((*locus(p, style), *(pair if freq_header else ()), .75, .25))
                        write_table(freq, (*header, *freq_header, "Ref_f.pop", "Alt_f.pop"), rows)
                        calls = {"MotherM": (96, 4), "FatherF": (50, 50)}
                        if workflow == "cpi":
                            options = dict(pairs="M:F", cutoff_mode="panel" if explicit else "all",
                                           cutoffs=[{"label": "", "path": str(panel)}] if explicit else [])
                        else:
                            calls["ChildC"] = (50, 50)
                            options = dict(trios="M:F:C", markers=str(panel) if explicit else None, child_prefix="Child")
                        samples = []
                        for name, counts in calls.items():
                            path = root / f"{name}.txt"
                            rows = []
                            for p in positions[:-1] if name == "FatherF" else positions:
                                swap = name == "FatherF" and case == "wrong_parent" and p == 100000
                                key = locus(p, ".6e" if swap else "integer")
                                rows.append((*key, *(bases[::-1] if swap else bases), *counts, 0, 100))
                            write_table(path, (*header, "REF", "ALT", "N_REF", "N_ALT", "N_Other", "total_count"), rows)
                            samples.append({"path": str(path), "name": path.name})
                        result = execute_workflow(workflow, root / "run", marker_type=marker, samples=samples,
                                                  popfreq=str(freq), mother_prefix="Mother", father_prefix="Father",
                                                  **options)
                        if case.startswith("wrong"):
                            self.assertNotEqual(result.returncode, 0)
                            self.assertIn("alleli REF/ALT discordanti dalle frequenze di popolazione" if case == "wrong_frequency"
                                          else "different REF or ALT alleles", result.stdout + result.stderr)
                            continue
                        self.assertEqual(result.returncode, 0, result.stderr)
                        out = root / "run/output"
                        if workflow == "cpi":
                            row, = table(out / "Summary_FetalFraction_CPI.csv", ",")
                            self.assertEqual((row["N_sites_mother"], row["N_sites_father"]), ("15", "14"))
                            count, log_index = row["N_sites_HET_child"], row["Log10_CPI_medianFF"]
                            sites = table(next(out.glob("*_HET_child_sites.txt")))
                        else:
                            row, = table(out / "Summary_Postnatal_CPI.txt")
                            count, log_index = row["N_sites"], row["Log10_CPI"]
                            self.assertEqual(float(row["CPI"]), 2**14)
                            sites = table(next(out.glob("*_sites.txt")))
                            self.assertEqual([s["Status"] for s in sites], ["eligible"] * 14 + ["missing_call"])
                        self.assertEqual([tuple(site[c] for c in header) for site in sites],
                                         [locus(p) for p in positions[:len(sites)]])
                        self.assertEqual(count, "14")
                        self.assertAlmostEqual(float(log_index), math.log10(2**14))
