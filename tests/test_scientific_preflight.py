from __future__ import annotations

import json
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch

from newpat_scientific.errors import ValidationError
from newpat_scientific.files import (
    require_contamination_input, require_count_input, require_dnp_input, require_population_frequencies,
    require_snp_pileup, table_rows, nonnegative_integer,
)
from newpat_scientific.panels import read_snp_list
from newpat_scientific.snp import prepare_snp


class ScientificPreflightTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.table = self.root / "table.tsv"

    def counts(self, row="chr1\t10\t11\t95\t5\t0", extra_header="", extra_row=""):
        rows = [line + "\tAA\tGG" + extra_row for line in row.splitlines()]
        self.table.write_text("chr\tpos1\tpos2\tN_REF\tN_ALT\tN_Other\tREF\tALT" + extra_header +
                              "\n" + "\n".join(rows) + "\n", encoding="utf-8")
        return self.table

    def test_imported_read_identity_is_explicit_local_and_consistent(self):
        header = "\ttotal_count\tGT\tread_identity"
        group = "9:repeated_qname:exclude_group"
        marker = "12:missing_qname:exclude_marker"
        for cpi in (False, True):
            events = {}
            for value in ("NA", group):
                path = self.counts(extra_header=header, extra_row=f"\t100\tNA\t{value}")
                require_count_input(path, "DNP", cpi=cpi, identity_events=events)
                self.assertEqual(bool(events), value == group)
            path = self.counts("chr1\t10\t11\t0\t0\t0", header, f"\tNA\tNA\t{group}|{marker}")
            require_count_input(path, "DNP", cpi=cpi, identity_events=events)
            self.assertEqual(events, {("chr1", 10, 11): ((9, "repeated_qname", "exclude_group"),
                                                        (12, "missing_qname", "exclude_marker"))})
            for value in (marker.replace("12", "13"), marker.replace("marker", "group"), group + "|" + group,
                          group + "|", group.replace("repeated", "unknown"), "NA|" + marker, "0" * 1000):
                path = self.counts("chr1\t10\t11\t0\t0\t0", header, f"\tNA\tNA\t{value}")
                with self.subTest(cpi=cpi, value=value), self.assertRaisesRegex(ValidationError, "read_identity"):
                    require_count_input(path, "DNP", cpi=cpi)
            for ref, total, gt in ((1, 1, "NA"), (0, 0, "0/0"), (0, 1, "NA")):
                path = self.counts(f"chr1\t10\t11\t{ref}\t0\t0", header, f"\t{total}\t{gt}\t{marker}")
                with self.subTest(cpi=cpi, gt=gt, ref=ref), self.assertRaisesRegex(ValidationError, "read_identity"):
                    require_count_input(path, "DNP", cpi=cpi)

    def test_counts_reject_invalid_values_without_rewriting(self):
        for value in ("-1", "0.5", "NA", "NaN", "Inf", "-Inf", "1e100000000", "abc"):
            with self.subTest(value=value):
                path = self.counts(f"chr1\t10\t11\t95\t{value}\t0")
                before = path.read_bytes()
                with self.assertRaisesRegex(ValidationError, "riga 2.*N_ALT"):
                    require_contamination_input(path)
                self.assertEqual(path.read_bytes(), before)

    def test_whitespace_rows_keep_the_original_posix_quoting_and_delimiters(self):
        examples = [
            "  chr1\t\t17  A#B", '"chr 1" 17 "a b"', "chr1 17 ''", r"chr\ 1 17 a\#b",
            "chr1 17 A\u00a0B", "chr1 17 A\vB", "chr1 17 a\x1cb", "chr1 17 a\fb",
            "chr1 17 é", "chr1 17 \u2002a", "chr1 17 #literal",
        ]
        self.table.write_text("chr pos label\n\n" + "\n".join(examples), encoding="utf-8")
        with patch("newpat_scientific.files.shlex.split", wraps=shlex.split) as quoted:
            actual = list(table_rows(self.table, {"chr", "pos"}, "test", whitespace=True))
        self.assertEqual([(n, list(row.values())) for n, row in actual],
                         [(n, shlex.split(s, comments=False)) for n, s in enumerate(examples, 3)])
        self.assertFalse(any(call.args[0].strip() == examples[0].strip() for call in quoted.call_args_list))
        for bad in ['"chr1 17 A', "chr1 17 a\\"]:
            self.table.write_text("chr pos label\n\n" + bad, encoding="utf-8")
            with self.assertRaisesRegex(ValidationError, "row 3, invalid quoting"):
                list(table_rows(self.table, set(), "test", whitespace=True, language="en"))

    def test_integer_tokens_keep_precision_range_and_positive_constraint(self):
        def parse(value, positive=False):
            return nonnegative_integer(value, self.table, 8, "position", positive=positive, language="en")

        for token in ("0", "000", "-0", "0e+4"):
            self.assertEqual(parse(token), 0)
            with self.assertRaisesRegex(ValidationError, "row 8.*positive"):
                parse(token, True)
        for token, value in (("0123", 123), (" 12 ", 12), ("+12.0", 12), ("12e2", 1200),
                             ("9" * 18, 10**18 - 1), ("9" * 19, 10**19 - 1), ("1e300", 10**300)):
            self.assertEqual(parse(token, True), value)
        for token in ("", "1_2", "٣", "²", "3.1", "1e309", "-1", "nan", "9" * 5000):
            with self.assertRaisesRegex(ValidationError, "row 8.*non-negative"):
                parse(token)

    def test_padded_names_return_canonical_contigs_and_never_hide_duplicate_loci(self):
        path = self.counts('" chr1 "\t10\t11\t95\t5\t0', extra_header="\ttotal_count", extra_row="\t100")
        original = path.read_bytes()
        for cpi in (False, True):
            with self.subTest(cpi=cpi):
                path.write_bytes(original)
                contigs = set()
                require_count_input(path, "DNP", cpi=cpi, contigs=contigs)
                self.assertEqual(contigs, {"chr1"})
                path.write_bytes(original + original.splitlines(keepends=True)[1].replace(b'" chr1 "', b'chr1'))
                with self.assertRaisesRegex(ValidationError, "coordinate duplicate"):
                    require_count_input(path, "DNP", cpi=cpi)

    def test_external_numbers_follow_native_syntax_in_both_languages(self):
        for language, where in (("en", "row 2"), ("it", "riga 2")):
            for field, invalid in (("pos1", "1_0"), ("pos2", "1_1"), ("N_REF", "9_5"),
                                   ("N_ALT", "５"), ("ratio_REF_ALT", "0.9_5")):
                with self.subTest(language=language, field=field):
                    header = "chr pos1 pos2 REF ALT N_REF N_ALT N_Other ratio_REF_ALT".split()
                    cells = ["chr1", "10", "11", "AA", "CC", "95", "5", "0", "0.95"]
                    cells[header.index(field)] = invalid
                    self.table.write_text("\t".join(header) + "\n" + "\t".join(cells) + "\n", encoding="utf-8")
                    with self.assertRaisesRegex(ValidationError, f"{where}.*{field}"):
                        require_count_input(self.table, "DNP", cpi=False, language=language)
            self.table.write_text("chr\tpos\tRef_f.pop\tAlt_f.pop\nchr1\t10\t0.99\t0.0_1\n")
            with self.assertRaisesRegex(ValidationError, f"{where}.*Alt_f.pop"):
                require_population_frequencies(self.table, language=language)

    def test_counts_zero_and_empty_rows_have_valid_no_information_semantics(self):
        require_contamination_input(self.counts("chr1\t10\t11\t0\t0\t0"))
        self.table.write_text("chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\n", encoding="utf-8")
        require_contamination_input(self.table)

    def test_native_dnp_uncovered_locus_allows_na_total_only_with_zero_primary_counts(self):
        for function in (require_contamination_input, require_dnp_input):
            with self.subTest(function=function.__name__):
                self.table.write_text("chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n"
                                      "chr1\t10\t11\tAA\tGG\t0\t0\t0\tNA\n", encoding="utf-8")
                original = self.table.read_bytes()
                self.assertEqual(function(self.table), [])
                self.assertEqual(self.table.read_bytes(), original)
                for suffix in ("1\t0\t0\tNA", "NA\t0\t0\tNA", "0\t0\t0\tNaN", "0\t0\t0\t"):
                    self.table.write_text("chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n"
                                          "chr1\t10\t11\tAA\tGG\t" + suffix + "\n", encoding="utf-8")
                    with self.assertRaises(ValidationError):
                        function(self.table)

    def test_locus_duplicates_and_reversed_coordinates_are_rejected(self):
        for row in ("chr1\t10\t10\t95\t5\t0", "chr1\t10\t9\t95\t5\t0",
                    "chr1\t0\t1\t95\t5\t0", "chr1\t10\t11\t95\t5\t0\nchr1\t10\t11\t95\t5\t0"):
            with self.subTest(row=row):
                with self.assertRaises(ValidationError):
                    require_contamination_input(self.counts(row))

    def test_supplied_ratio_and_total_mismatches_are_warnings_not_repairs(self):
        path = self.counts(extra_header="\tratio_REF_ALT\ttotal_count", extra_row="\t0.9\t101")
        original = path.read_bytes()
        warnings = require_contamination_input(path)
        self.assertEqual({w["code"] for w in warnings}, {"input.ratio_mismatch", "input.total_count_mismatch"})
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(all(w["row"] == 2 for w in warnings))

    def test_cpi_rejects_a_total_that_disagrees_with_counts(self):
        path = self.counts(extra_header="\ttotal_count", extra_row="\t101")
        original = path.read_bytes()
        with self.assertRaisesRegex(ValidationError, "total_count diverso"):
            require_dnp_input(path)
        self.assertEqual(path.read_bytes(), original)

    def test_missing_supplied_ratio_remains_explicit(self):
        warnings = require_contamination_input(self.counts(extra_header="\tratio_REF_ALT", extra_row="\tNA"))
        self.assertEqual([w["code"] for w in warnings], ["input.missing_ratio"])
        self.assertEqual(require_contamination_input(self.counts("chr1\t10\t11\t0\t0\t0",
                         extra_header="\tratio_REF_ALT", extra_row="\tNA")), [])

    def test_whitespace_and_quoted_cpi_tables_remain_supported(self):
        self.table.write_text('"chr" "pos1" "pos2" "REF" "ALT" "N_REF" "N_ALT" "N_Other" "total_count"\n'
                              '"chr1" 10 11 "AA" "GG" 98 2 0 100\n', encoding="utf-8")
        self.assertEqual(require_dnp_input(self.table), [])

    def test_frequency_range_and_duplicate_keys_are_rejected(self):
        header = "chr\tpos1\tpos2\tRef_f.pop\tAlt_f.pop\n"
        for row in ("chr1\t10\t11\t-0.1\t1.1\n", "chr1\t10\t11\t0.5\tInf\n",
                    "chr1\t10\t11\t0.5\tNA\n", "chr1\t10\t11\t0.5\t0.5\n" * 2, ""):
            with self.subTest(row=row):
                self.table.write_text(header + row, encoding="utf-8")
                with self.assertRaises(ValidationError):
                    require_population_frequencies(self.table)

    def test_frequency_decimal_comma_preserved_and_zero_is_rejected(self):
        self.table.write_text("chr\tpos1\tpos2\tRef_f.pop\tAlt_f.pop\n"
                              "chr1\t10\t11\t0,5\t0,5\n"
                              "chr1\t20\t21\t0,25\t0,5\n", encoding="utf-8")
        original = self.table.read_bytes()
        warnings = require_population_frequencies(self.table)
        self.assertEqual({w["code"] for w in warnings}, {"input.frequency_sum"})
        self.assertEqual(self.table.read_bytes(), original)
        for ref, alt in (("0", "1"), ("1", "0")):
            with self.subTest(ref=ref, alt=alt):
                self.table.write_text(original.decode().replace("0,25\t0,5", f"{ref}\t{alt}"))
                with self.assertRaises(ValidationError):
                    require_population_frequencies(self.table)
        self.table.write_text(original.decode().replace("0,25", "1"))
        self.assertEqual([warning["code"] for warning in require_population_frequencies(self.table)],
                         ["input.frequency_sum"])

    def test_positive_frequency_below_machine_range_names_the_locus(self):
        for columns, site in (("chr\tpos", "chr1\t10"), ("chr\tpos1\tpos2", "chr1\t10\t11")):
            with self.subTest(columns=columns):
                self.table.write_text(columns + "\tRef_f.pop\tAlt_f.pop\n" + site + "\t1\t1e-400\n")
                warning, = require_population_frequencies(self.table)
                self.assertEqual((warning["code"], warning["path"], warning["row"], warning["column"], warning["value"]),
                                 ("input.frequency_below_numeric_range", str(self.table), 2, "Alt_f.pop", "1e-400"))
                for coordinate in site.split("\t"):
                    self.assertIn(coordinate, warning["message"])

    def test_compare_source_decimals_before_any_machine_rounding(self):
        for header, site in (("chr\tpos", "chr1\t10"), ("chr\tpos1\tpos2", "chr1\t10\t11")):
            for ref, alt, outside in (
                ("0.1", "0.899999", False),
                ("0,2", "8,00001e-1", False),
                ("0.2", "0.80000100000000001", True),
                ("0.2", "0.7999989999999999999999999999999999", True),
                ("0.2", "0.8000010000000000000000000000000001", True),
            ):
                with self.subTest(header=header, ref=ref, alt=alt):
                    self.table.write_text(f"{header}\tRef_f.pop\tAlt_f.pop\n{site}\t{ref}\t{alt}\n")
                    warnings = require_population_frequencies(self.table)
                    self.assertEqual([(w["row"], w["code"]) for w in warnings],
                                     [(2, "input.frequency_sum")] if outside else [])
            self.table.write_text(f"{header}\tRef_f.pop\tAlt_f.pop\n{site}\t1e-17\t1.00000000000000001\n")
            with self.assertRaisesRegex(ValidationError, "row 2, Alt_f.pop"):
                require_population_frequencies(self.table, language="en")

    def test_invalid_text_header_and_rows_raise_shared_validation_error(self):
        cases = [b"\xff\xfeinvalid", b"chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\tN_REF\n",
                 b"chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\nchr1\t10\t11\t1\n"]
        for content in cases:
            with self.subTest(content=content):
                self.table.write_bytes(content)
                with self.assertRaises(ValidationError):
                    require_contamination_input(self.table)

    def test_pileup_checks_later_rows_in_stream(self):
        for pos, depth in (("11", "-1"), ("1_1", "1"), ("11", "0_1")):
            with self.subTest(pos=pos, depth=depth):
                self.table.write_text("chr1\t10\tA\t1\t.\tI\tread1\n"
                                      f"chr1\t{pos}\tA\t{depth}\t.\tI\tread1\n", encoding="utf-8")
                with self.assertRaisesRegex(ValidationError, "riga 2"):
                    require_snp_pileup(self.table)

    def test_snp_normalization_preserves_original_and_records_exact_copy(self):
        self.table.write_text("pos\tref\talt\nchr1:10\ta\tg\n", encoding="utf-8")
        original = self.table.read_bytes()
        pileup = self.root / "pileup.txt"
        pileup.write_text("chr1\t10\tA\t1\tG\tI\tread1\n", encoding="utf-8")
        request = {"schema_version": 1, "workflow": "snp-call", "mode": "pileup",
                   "panel": str(self.table), "pileup": str(pileup), "bam": None, "reference": None,
                   "work_dir": str(self.root / "run/work"), "out_dir": str(self.root / "run/output")}
        prepared = prepare_snp(request)
        normalized = Path(prepared.native_arguments[3])
        self.assertEqual(normalized.read_text(), "chr\tpos\tref\talt\nchr1\t10\tA\tG\n")
        self.assertEqual(self.table.read_bytes(), original)
        report = json.loads((self.root / "run/work/input-validation.json").read_text())
        self.assertEqual(report["warnings"], [])
        self.assertNotEqual(report["normalizations"][0]["source_sha256"],
                            report["normalizations"][0]["prepared_sha256"])

    def test_snp_invalid_or_duplicate_alleles_fail(self):
        for row in ("chr1:10\tA\tA", "chr1:10\tAA\tG", "chr1:10\tA\tN", "chr1:10\tA\t",
                    "chr1:10\tA\tG\nchr1:10\tA\tT"):
            with self.subTest(row=row):
                self.table.write_text("pos\tref\talt\n" + row + "\n", encoding="utf-8")
                with self.assertRaises(ValidationError):
                    read_snp_list(self.table)


if __name__ == "__main__":
    unittest.main()
