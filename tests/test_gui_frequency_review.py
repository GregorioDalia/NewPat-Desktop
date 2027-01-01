"""Population frequencies are reviewed before running any parentage calculation."""
from copy import deepcopy
from pathlib import Path

import pytest

from newpat.desktop.frequency_review import review_frequencies
from newpat.desktop.marker_panels import marker_catalog
from newpat.errors import ValidationError
from newpat_scientific.files import require_population_frequencies
from test_gui_service import GuiFixture


@pytest.mark.parametrize("build", ("grch37", "grch38"))
@pytest.mark.parametrize("cutoff,total,different,above,outside", (
    ("0.3", 798, 58, 14, 45), ("0.5", 759, 54, 14, 41), ("0.8", 602, 46, 8, 38)))
def test_preset_review_includes_every_decimal_difference_before_confirmation(
        build, cutoff, total, different, above, outside):
    preset = next(r for r in marker_catalog() if r["build"] == build and r["marker"] == "DNP"
                  and r["role"] == "frequencies" and r["cutoff"] == cutoff)
    draft = {"branches": {"DNP": ["cpin"]}, "resources": {"DNP": {"popfreq": preset["path"]}}}
    first = review_frequencies(draft, language="it")
    assert first["counts"] == dict(all=total, different=different, above=above, outside=outside)
    assert first["source_sha256"] == preset["sha256"]
    rows = first["rows"].copy()
    if len(rows) < different:
        rows.extend(review_frequencies(draft, language="it", offset=first["limit"],
                                        source_sha256=first["source_sha256"])["rows"])
    assert len({row["line"] for row in rows}) == len(rows) == different
    assert {row["direction"] for row in rows} == {"above", "below"}
    over = review_frequencies(draft, language="en", mode="above")["rows"]
    assert over == [row for row in rows if row["direction"] == "above"]
    assert any(row["delta"] == "+0.00000001" for row in over)
    if cutoff == "0.3":
        extreme, = [r for r in rows if r["delta"] == "-0.86396940"]
        assert extreme["sum"] == "0.13603060"
        assert extreme["pos1"] == ("194308955" if build == "grch37" else "194588226")
        assert any(row["delta"] == "+0.03416810" for row in over)


class FrequencyReviewTests(GuiFixture):
    def setUp(self):
        super().setUp()
        self.gui = self.service()
        self.selection = self.draft("tables", dnp=["cpi"])

    def page(self, **params):
        return self.gui.call("plan.dnp_frequencies", {"draft": self.selection, **params})

    def test_exact_differences_include_rounding_and_never_use_other_counts(self):
        self.dnp_freq.write_text(
            "chr\tpos1\tpos2\tRef_f.pop\tAlt_f.pop\tN_Other\n"
            "chr1\t2\t3\t0,1\t0,9\t999\n"
            "chr1\t4\t5\t0.499999\t0.5\t0\n"
            "chr1\t6\t7\t5e-1\t0.500001\t0\n"
            "chr1\t8\t9\t0,34\t0,23\t0\n"
            "chr1\t10\t11\t0.50000000000000000000000000001\t0.5\t0\n"
            "chr1\t12\t13\t0.5000001\t0.500001\t0\n", encoding="utf-8-sig")
        original, snapshot = self.dnp_freq.read_bytes(), deepcopy(self.selection)
        page = self.page()
        self.assertEqual(page["counts"], dict(all=6, different=5, above=3, outside=2))
        self.assertEqual([row["delta"] for row in page["rows"]],
                         ["-0.000001", "+0.000001", "-0.43", "+0." + "0" * 28 + "1", "+0.0000011"])
        self.assertEqual([row["line"] for row in self.page(mode="outside")["rows"]], [5, 7])
        self.assertEqual(page["rows"][2], dict(line=5, chr="chr1", pos1="8", pos2="9", ref="0,34",
                                              alt="0,23", sum="0.57", delta="-0.43", direction="below"))
        self.assertEqual(self.page(mode="all")["rows"][0]["direction"], "equal")
        self.assertEqual(original, self.dnp_freq.read_bytes())
        self.assertEqual(snapshot, self.selection)
        self.assertFalse(self.layout.runs_dir.exists())

    def test_review_decodes_quoted_fields_and_rejects_embedded_separators(self):
        header = '"chr"\tpos1\tpos2\t"Ref_f.pop"\tAlt_f.pop\t"source pos label"\n'
        data = '"chr1"\t2\t3\t"0,20"\t0,8\t"Panel A"\n'
        self.dnp_freq.write_text(header + data)
        row, = self.page(mode="all")["rows"]
        self.assertEqual((row["chr"], row["ref"], row["alt"], row["direction"]),
                         ("chr1", "0,20", "0,8", "equal"))
        self.dnp_freq.write_text(header + data.replace("Panel A", "Panel\tA"))
        for language, location in (("it", "riga 2"), ("en", "row 2")):
            self.gui.ui_save({"language": language, "reduce_motion": True})
            with self.assertRaisesRegex(ValidationError, location) as caught:
                self.page()
            self.assertIn(self.dnp_freq.name, str(caught.exception))

    def test_no_differences_and_changed_file_on_filter(self):
        page = self.page()
        self.assertEqual(page["rows"], [])
        self.dnp_freq.write_text(self.dnp_freq.read_text().replace("0.6", "0.7"))
        with self.assertRaisesRegex(ValidationError, "cambiata"):
            self.page(mode="all", source_sha256=page["source_sha256"])

    def test_outside_filter_and_engine_warnings_match_on_decimal_boundaries(self):
        self.dnp_freq.write_text(
            "chr\tpos1\tpos2\tRef_f.pop\tAlt_f.pop\n"
            "chr1\t2\t3\t0.1\t0.899999\n"
            "chr1\t4\t5\t0.2\t0.80000100000000001\n"
            "chr1\t6\t7\t0.2\t0.7999989999999999999999999999999999\n")
        original = self.dnp_freq.read_bytes()
        self.assertEqual([row["line"] for row in self.page(mode="outside")["rows"]], [3, 4])
        self.assertEqual([w["row"] for w in require_population_frequencies(self.dnp_freq)], [3, 4])
        self.assertEqual(self.dnp_freq.read_bytes(), original)

    def test_review_uses_only_the_selected_dnp_frequency_table(self):
        for invalid in (dict(offset=True), dict(offset=-1), dict(mode="SNP")):
            with self.assertRaises(ValidationError):
                self.page(**invalid)
        for invalid in (None, {}, self.draft("tables", snp=["cpi"]), self.draft("dnp", dnp=["contamination"])):
            with self.assertRaisesRegex(ValidationError, "Scegli una tabella"):
                self.page(draft=invalid)
        for path in (self.snp_freq, self.root, Path("relative.tsv"), self.root / "no-table.tsv"):
            self.selection["resources"]["DNP"]["popfreq"] = str(path)
            with self.assertRaises(ValidationError):
                self.page()

    def test_review_uses_native_frequency_checks_and_ui_language(self):
        self.dnp_freq.write_text(self.dnp_freq.read_text().replace("0.6", "0.0"))
        for language, row in (("it", "riga 2"), ("en", "row 2")):
            self.gui.ui_save({"language": language, "reduce_motion": True})
            with self.assertRaisesRegex(ValidationError, row + ", Ref_f.pop"):
                self.page()
