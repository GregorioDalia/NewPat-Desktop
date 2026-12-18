import tempfile
import unittest
from pathlib import Path

from newpat.adapters.panels import (
    read_dnp_list,
    read_snp_positions,
    write_position_panel,
    write_snp_bed,
)
from newpat.errors import ValidationError
from newpat_scientific.chromosomes import chromosome_region
from newpat_scientific.panels import read_position_panel, read_regional_panel, read_snp_list, require_bam_targets, write_snp_list


class PanelTests(unittest.TestCase):
    def test_dnp_panel_is_read_and_adapted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory)
            source = tmp_path / "DNP_list.txt"
            source.write_text(
                "chr1\t10\t11\tAC\tGT\nchr2\t20\t21\tAA\tCC\n", encoding="utf-8"
            )
            records = read_dnp_list(source)
            destination = tmp_path / "DNPpanel.txt"
            write_position_panel(records, destination)
            self.assertEqual(
                destination.read_text(encoding="utf-8").splitlines(),
                [
                    "chr\tpos1\tpos2\tREF\tALT",
                    "chr1\t10\t11\tAC\tGT",
                    "chr2\t20\t21\tAA\tCC",
                ],
            )

    def test_panel_positions_reject_python_digit_grouping(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "panel.tsv"
            for reader, locus in ((read_dnp_list, "chr1\t1_0\t11\tAC\tGT"),
                                  (read_position_panel, "chr1\t10\t1_1"),
                                  (read_snp_list, "chr\tpos\tref\talt\nchr1\t1_0\tA\tG")):
                source.write_text(locus + "\n")
                with self.subTest(reader=reader), self.assertRaises(ValidationError):
                    reader(source)

    def test_position_panel_width_matches_each_declared_or_headerless_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "panel.tsv"
            for marker, header, first, second in (
                ("SNP", "chr\tpos", "chr1\t10", "chr2\t20"),
                ("DNP", "chr\tpos1\tpos2", "chr1\t10\t11", "chr2\t20\t21"),
            ):
                extra = second.replace("chr2", "chr2\t19")
                whitespace = header.replace("\t", " ")
                for line, text in (
                    (3, f"{header}\n{first}\n{extra}"),
                    (3, f"{header}\tannotation\n{first}\tx\n{second}"),
                    (3, f"{whitespace}\n{first}\n{extra}"),
                    (2, f"{first}\n{extra}"),
                    (1, extra),
                ):
                    source.write_text(text + "\n")
                    for lang, word in (("en", "row"), ("it", "riga")):
                        with self.subTest(marker=marker, text=text, lang=lang):
                            with self.assertRaisesRegex(ValidationError, rf"panel\.tsv: {word} {line},"):
                                read_position_panel(source, marker, language=lang)
                source.write_text(f"{header}\tannotation\n{first}\tx\n{second}\ty\n")
                records = read_position_panel(source, marker)
                self.assertEqual([r.chromosome for r in records], ["chr1", "chr2"])

    def test_dnp_panel_rejects_non_adjacent_positions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "DNP_list.txt"
            source.write_text("chr1\t10\t12\tAC\tGT\n", encoding="utf-8")
            with self.assertRaisesRegex(ValidationError, "pos2"):
                read_dnp_list(source)

    def test_dnp_panel_requires_the_preceding_base_but_accepts_position_two(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "DNP_list.txt"
            for position in (-1, 0, 1):
                with self.subTest(position=position):
                    source.write_text(f"chr1\t{position}\t{position + 1}\tAC\tGT\n", encoding="utf-8")
                    with self.assertRaisesRegex(ValidationError, "pos1 deve essere almeno 2"):
                        read_dnp_list(source)
            source.write_text("chr1\t2\t3\tAC\tGT\n", encoding="utf-8")
            record = read_dnp_list(source)[0]
            self.assertEqual((record.pos1, record.pos2), (2, 3))

    def test_snp_panel_generates_three_base_windows(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory)
            source = tmp_path / "SNPlist.txt"
            source.write_text("pos\tref\talt\nchr1:100\tA\tG\n", encoding="utf-8")
            positions = read_snp_positions(source)
            destination = tmp_path / "regions.bed"
            write_snp_bed(positions, destination)
            self.assertEqual(destination.read_text(encoding="utf-8"), "chr1\t98\t101\n")

    def test_snp2_native_panel_coordinate_limits_and_alleles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "SNPs.tsv"
            source.write_text("chr\tpos\tref\talt\nchr1\t2\ta\tg\nchrX\t2147483646\tC\tT\n")
            self.assertEqual(read_snp_positions(source), [("chr1", 2), ("chrX", 2147483646)])
            for row in ("chr1\t1\tA\tG", "chr1\t2147483647\tA\tG",
                        "chr:1\t10\tA\tG", "chr 1\t10\tA\tG", "chr1\t10\tA\tA",
                        "chr1\t10\tAA\tG", "chr1\t10\tA\tN"):
                source.write_text("chr\tpos\tref\talt\n" + row + "\n")
                for for_bed in (False, True):
                    with self.subTest(row=row, for_bed=for_bed), self.assertRaises(ValidationError):
                        read_snp_positions(source, for_bed=for_bed)

    def test_snp2_native_panel_rejects_duplicate_coordinates_and_extra_columns(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "SNPs.tsv"
            for text in ("chr\tpos\tref\talt\nchr1\t10\tA\tG\nchr1\t10\tA\tT\n",
                         "chr\tpos\tref\talt\textra\nchr1\t10\tA\tG\tignored\n"):
                source.write_text(text)
                with self.assertRaises(ValidationError):
                    read_snp_positions(source)

    def test_headerless_y_panel_retains_every_locus_and_normalizes_to_the_same_caller_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Y.tsv"
            for chromosome in ("Y", "chrY"):
                with self.subTest(chromosome=chromosome):
                    records = f"{chromosome}\t50\ta\tg\r\n{chromosome}\t51\tT\tC\r\n"
                    formats = [records, "chr\tpos\tref\talt\r\n" + records,
                               f"pos\tref\talt\r\n{chromosome}:50\ta\tg\r\n{chromosome}:51\tT\tC\r\n"]
                    for index, content in enumerate(formats):
                        source.write_bytes(("\ufeff\r\n" + content).encode())
                        self.assertEqual(read_snp_positions(source), [(chromosome, 50), (chromosome, 51)])
                        normalized = root / f"{chromosome}-{index}.tsv"
                        write_snp_list(read_snp_list(source), normalized)
                        self.assertEqual(normalized.read_bytes(), (
                            f"chr\tpos\tref\talt\n{chromosome}\t50\tA\tG\n{chromosome}\t51\tT\tC\n").encode())

    def test_headerless_panel_rejects_invalid_rows_and_conflicting_aliases(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "Y.tsv"
            for content in (
                "chrY\t0\tA\tG", "chrY\t+50\tA\tG", "chrY\tpos\tref\talt",
                "chrY\t50\tA\tA", "chrY\t50\tA\tG,T",
                "chrY\t50\tA\tG\nY\t050\tA\tT",
                "chrY\t50\tA\tG\nchrY\t51\tT", "chrY\t50\tA\tG\nchrY\t51\tT\tC\textra",
                "chr\tposition\tref\talt\nchrY\t50\tA\tG",
            ):
                with self.subTest(content=content), self.assertRaises(ValidationError):
                    source.write_text(content + "\n")
                    read_snp_list(source)

    def test_headerless_autosomes_and_x_and_reordered_dnp_header_keep_the_first_locus(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory) / "panel.tsv"
            for text in ("1:10\tA\tT\nchrX:12\tT\tG", "1\t10\tA\tT\nchrX\t12\tT\tG"):
                p.write_text(text)
                self.assertEqual(read_snp_positions(p, contigs={"chr1", "X"}), [("chr1", 10), ("X", 12)])
            p.write_text("pos2 REF ALT CHR pos1\n11 AA GG chr1 10\n11 AA GG 1 10")
            warnings = []
            records = read_dnp_list(p, contigs={"1"}, warnings=warnings)
            self.assertEqual([(r.chromosome, r.pos1, r.pos2) for r in records], [("1", 10, 11)])
            self.assertEqual([(w["row"], w["code"]) for w in warnings], [(3, "input.duplicate_marker")])
            p.write_text("1 10 11 AA GG\nchr1 10 11 AA TT")
            with self.assertRaisesRegex(ValidationError, "discordanti.*1.*2"):
                read_dnp_list(p, contigs={"1"})
            p.write_text("1 10 11 AA GG")
            with self.assertRaisesRegex(ValidationError, "più contig"):
                read_dnp_list(p, contigs={"1", "chr1"})

    def test_region_check_reports_wrong_marker_and_preserves_distinct_contig_identities(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory) / "X.tsv"
            p.write_text("X\t55\tA\tT\nchrY\t57\tG\tA")
            with self.assertRaisesRegex(ValidationError, r"X.tsv: riga 2.*chrY:57"):
                read_regional_panel(p, "SNP", "x")
            self.assertEqual(chromosome_region("CM000663.2"), "autosomes")
            self.assertEqual(chromosome_region("NC_000023.11"), "x")
            self.assertEqual(chromosome_region("NC_000024.10"), "y")
            self.assertIsNone(chromosome_region("NC_000001.99"))
            self.assertIsNone(chromosome_region("1_KI270706v1_random"))
            p.write_text("chr1\t3\tA\tT\nNC_000001.11\t3\tA\tT")
            self.assertEqual(len(read_regional_panel(p, "SNP", "autosomes")), 2)

    def test_bam_rejects_ambiguous_names_only_for_targeted_chromosomes(self):
        bam = Path("maternal.bam")
        contigs = {"1": 10, "chr1": 10, "chrX": 20}
        with self.assertRaisesRegex(ValidationError, "maternal.bam.*contig distinti 1 e chr1"):
            require_bam_targets(bam, contigs, {"chr1"}, {"chr1": 10})
        require_bam_targets(bam, contigs, {"chrX"}, {"chrX": 20})


if __name__ == "__main__":
    unittest.main()
