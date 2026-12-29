"""Cross-check DNP frequency warnings against the loci selected by native R."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from downstream_oracle_tables import alleles, coordinate, coordinate_header, write_calls, write_table
from native_engine_helpers import execute_workflow
from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON
from newpat_scientific.errors import PlanExecutionError
from newpat_scientific.outputs import validate_standalone_outputs
from test_native_r_cpi_locus_scope import run_case
from test_native_r_edge_cases import table


@unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
class NativeFrequencyUsage(unittest.TestCase):
    def checked_audit(self, run, artifact):
        path = run / artifact["path"]
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), artifact["sha256"])
        data = table(path)
        self.assertEqual(len(data), artifact["count"])
        return {row["pos1"]: row for row in data}

    def test_prenatal_distinguishes_median_curve_only_and_empty_panel_for_each_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            samples = []
            for name, alt_counts in (
                ("MotherM", [2, 4, 6, 8, 0]),
                ("FatherF", [100, 100, 100, 20, 0]),
                ("FatherG", [20, 100, 20, 20, 20]),
            ):
                source = root / (name + ".txt")
                write_calls(source, "DNP", [(i, (100 - alt, alt, 0)) for i, alt in enumerate(alt_counts, 1)])
                samples.append({"name": source.name, "path": str(source)})
            pop = root / "freq.tsv"
            keys = [coordinate("DNP", i) for i in range(1, 6)]
            coords = coordinate_header("DNP")
            write_table(pop, (*coords, "Ref_f.pop", "Alt_f.pop"),
                        [(*k, ref, alt) for k, ref, alt in zip(
                            keys, [".745", ".75", "0,75000000000000000001", ".76", ".8"],
                            [".25", ".25", "0,25", ".25", ".3"], strict=True)])
            cutoffs = []
            for name, sites in (("all", keys), ("hom", keys[-1:])):
                panel = root / (name + ".tsv")
                write_table(panel, (*coords, "REF", "ALT"), [(*k, *alleles("DNP")) for k in sites])
                cutoffs.append({"label": name, "path": str(panel)})
            run = root / "run"
            result = execute_workflow(
                "cpi", run, marker_type="DNP", samples=samples, pairs="M:F,M:G",
                mother_prefix="Mother", father_prefix="Father", popfreq=str(pop),
                cutoff_mode="named", cutoffs=cutoffs, scientific_settings={"include_homozygous_child": True})
            self.assertEqual(result.returncode, 0, result.stderr)
            manifest = json.loads((run / "work/scientific-validation.json").read_text())
            first, second = manifest["artifacts"]["cpi-pairs"]
            curve, hom_only = first["curves"]
            self.assertEqual(curve["prenatal_support"]["median_fetal_reads"], 5)
            self.assertNotIn("dnp_frequency_usage", hom_only)
            self.assertFalse(any("dnp_frequency_usage" in c for c in second["curves"]))
            self.assertEqual(len(list((run / "output").glob("*_DNP_frequency_usage.tsv"))), 1)
            audit = curve["dnp_frequency_usage"]
            rows = self.checked_audit(run, audit)
            self.assertEqual(audit["count_at_median"], 2)
            self.assertEqual({k: (r["Frequency_delta"], r["Used_at_median"]) for k, r in rows.items()},
                             {"10": ("-0.005", "FALSE"), "30": ("+0.00000000000000000001", "TRUE"),
                              "50": ("+0.1", "TRUE")})
            self.assertEqual(rows["30"]["Ref_f.pop"], "0,75000000000000000001")
            # At the first threshold the balanced second site also contributes.
            # At the median only the third HET and the constant HOM contribute.
            points = table(run / curve["path"])
            self.assertAlmostEqual(float(points[0]["CPI"]), 4**3 / .8)
            self.assertAlmostEqual(float(points[3]["CPI"]), 4 / .8)
            self.assertEqual([points[i]["InfSites_father"] for i in (0, 3)], ["4", "2"])
            request = json.loads((run / "request.json").read_text())
            validate_standalone_outputs(request)
            original = pop.read_bytes()
            pop.write_bytes(original.replace(b".745", b".755"))
            with self.assertRaisesRegex(PlanExecutionError, "frequencies changed"):
                validate_standalone_outputs(request)
            pop.write_bytes(original)
            (run / audit["path"]).write_text("changed\n")
            with self.assertRaisesRegex(PlanExecutionError, "frequency usage"):
                validate_standalone_outputs(request)

    def test_postnatal_uses_only_eligible_dnp_and_preserves_input_aliases(self):
        sites = [("1", "0.61\t0.4", 5, 100), ("chr1", "0.51\t0.48", 50, 50),
                 ("1", "0.61\t0.4", 5, 20), ("chr1", "1\t1e-400", 5, 100)]
        for marker in ("DNP", "SNP"):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                result, out = run_case(Path(tmp), "cpin", marker, sites, count_chrom="chr1")
                self.assertEqual(result.returncode, 0, result.stderr)
                run = out.parent
                manifest = json.loads((run / "work/scientific-validation.json").read_text())
                trio, = manifest["artifacts"]["cpin-trios"]
                native = table(run / trio["sites"]["path"])
                self.assertEqual([row["Status"] for row in native],
                                 ["eligible", "eligible", "father_unassigned", "frequency_below_numeric_range"])
                if marker == "SNP":
                    self.assertNotIn("dnp_frequency_usage", trio)
                    self.assertFalse(list(out.glob("*_DNP_frequency_usage.tsv")))
                    continue
                rows = self.checked_audit(run, trio["dnp_frequency_usage"])
                self.assertEqual({k: (v["chr"], v["Frequency_delta"]) for k, v in rows.items()},
                                 {"10": ("chr1", "+0.01"), "11": ("chr1", "-0.01")})
                self.assertNotIn("Used_at_median", rows["10"])
