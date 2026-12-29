"""Postnatal decision limits through the installed engine, including native R."""

from decimal import Decimal
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from newpat_scientific.outputs import validate_standalone_outputs
from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON
from test_native_r_cpi_locus_scope import run_case
from test_native_r_edge_cases import table


@unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
class NativePostnatalPrecision(unittest.TestCase):
    def execute(self, marker, sites):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        result, output = run_case(Path(temp.name), "cpin", marker, sites)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = output / "Summary_Postnatal_CPI.txt"
        before = path.read_bytes()
        record = json.loads((output.parent / "work/scientific-validation.json").read_text())
        self.assertEqual(record["artifacts"]["summary"]["sha256"], hashlib.sha256(before).hexdigest())
        request = json.loads((output.parent / "request.json").read_text())
        validate_standalone_outputs(request)
        self.assertEqual(path.read_bytes(), before)
        row, = table(path)
        original = output.parent / "work" / ("native-" + path.name)
        if "Log10_CPI_native" in row:
            native, = table(original)
            self.assertEqual(row["Log10_CPI_native"], native["Log10_CPI"])
        else:
            self.assertFalse(original.exists())
        return row

    def test_exact_powers_despite_cancellation_in_the_native_sum(self):
        # SNP mismatch weight 0.001. The exact products are
        # 0.001 * 2^7 * 5 * 125^2 and 0.001^3 * 2^5 * 5 * 25^2.
        for limit, mismatches, twos, tail in ((4, 1, 7, "0.008"), (-4, 3, 5, "0.04")):
            with self.subTest(limit=limit):
                sites = ([("chr1", "0.1\t1", 5, 0)] * mismatches +
                         [("chr1", "0.5\t0.5", 5, 100)] * twos +
                         [("chr1", "0.8\t0.2", 5, 100)] +
                         [("chr1", "0.99\t" + tail, 5, 100)] * 2)
                row = self.execute("SNP", sites)
                self.assertEqual(Decimal(row["Log10_CPI"]), limit)
                self.assertEqual(Decimal(row["CPI"]), Decimal(10) ** limit)

    def test_distinct_source_denominators_that_round_to_the_same_double(self):
        for marker, last in (("SNP", "0.00009999999999999999999"),
                             ("DNP", "0,00010000000000000000001")):
            with self.subTest(marker=marker):
                # The second locus would reverse the result if included.
                row = self.execute(marker, [("chr1", "0.9999\t" + last, 5, 100),
                                            ("chrX", "0.5\t0.5", 5, 0)])
                self.assertEqual(row["N_sites"], "1")
                self.assertEqual(float(row["Log10_CPI_native"]), 4)
                comparison = Decimal(row["Log10_CPI"]).compare(Decimal(4))
                self.assertEqual(comparison, 1 if marker == "SNP" else -1)
