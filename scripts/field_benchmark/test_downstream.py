import csv
import math
from pathlib import Path
import sys
import tempfile
import unittest

import downstream

PROJECT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PROJECT / "src"), str(PROJECT / "scripts/acceptance")]


def write_table(path, rows, delimiter="\t"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter=delimiter)
        writer.writeheader()
        writer.writerows(rows)


class FamilyBenchmarkTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def test_single_table_workflow_uses_only_session_owned_files(self):
        from newpat.cli import build_parser

        args = downstream.prepare_arguments(PROJECT, self.root / "family")
        parsed = build_parser().parse_args([str(value) for value in args])
        self.assertEqual(parsed.caller, "tables")
        self.assertIsNone(parsed.sample)
        self.assertEqual(parsed.dnp_analyses, "contamination,cpi,cpin")
        self.assertEqual(parsed.trio, [["trio", "mother", "father", "child"]])
        self.assertEqual([pair[0] for pair in parsed.dnp_table], ["mother", "father", "child"])
        for value in [*(pair[1] for pair in parsed.dnp_table), *parsed.fetal_sex[1:],
                      parsed.dnp_popfreq, parsed.dnp_contamination_panel]:
            self.assertTrue(Path(value).is_file() and Path(value).is_relative_to(self.root))

    def outputs(self):
        profiles = [dict(individuo=n, informative_sites=sites, mean_contamination=fraction)
                    for n, sites, fraction in (("mom", 3, .04), ("dad", 0, "NA"), ("kid", 0, "NA"))]
        prenatal = dict(N_sites_mother=3, N_sites_father=3, Median_fetal_fraction_percent=8, CPI_medianFF=.903)
        postnatal = dict(N_sites=3, N_hom_het=3, Matching_sites=3, Mismatching_sites=0, CPI=8, Log10_CPI=math.log10(8))
        sex = dict(Fetal_reads_A=6, Fetal_reads_X=2, Reads_Y=12, Ratio_A=1/3, Ratio_B=2, Ratio_C=6, Fetal_sex="M")
        data = {"contamination": profiles, "cpi": [prenatal], "cpin": [postnatal], "fetal-sex": [sex]}
        steps = []
        for module, values in data.items():
            filename = "steps/" + module + "/output/summary"
            write_table(self.root / filename, values, delimiter="," if module == "cpi" else "\t")
            steps.append({"id": module, "workflow": module, "started_utc": "2026-11-28T18:00:00Z",
                          "finished_utc": "2026-11-28T18:00:01Z", "artifacts": {"summary": {"path": filename}}})
        steps[0]["artifacts"]["contamination-tables"] = [
            {"sample": sample, "native_name": label}
            for sample, label in (("dnp_mother", "mom"), ("dnp_father", "dad"), ("dnp_child", "kid"))
        ]
        write_table(self.root / "steps/cpi/output/curves/pair.tsv", [
            {"Cutoff": "ALL", "Iteration": i, "CPI": 8, "log_CPI": math.log10(8)} for i in (2, 3, 4)])
        return {"steps": steps}

    def test_rejects_numerical_errors_despite_successful_steps(self):
        state = self.outputs()
        self.assertEqual(downstream.check_results(self.root, state)["postnatal_cpi"], 8)
        cases = (("cpin", "CPI", "80"), ("fetal-sex", "Ratio_B", "0.0"),
                 ("cpi", "Median_fetal_fraction_percent", "80"), ("contamination", "informative_sites", "1"))
        for module, column, wrong in cases:
            with self.subTest(module=module):
                state = self.outputs()
                path = self.root / "steps" / module / "output/summary"
                delimiter = "," if module == "cpi" else "\t"
                with path.open(encoding="utf-8", newline="") as stream:
                    rows = list(csv.DictReader(stream, delimiter=delimiter))
                rows[0][column] = wrong
                write_table(path, rows, delimiter)
                with self.assertRaises(AssertionError):
                    downstream.check_results(self.root, state)
