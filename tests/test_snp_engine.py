from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from reference_fixtures import bgzf_block
from newpat_scientific.errors import ValidationError
from newpat_scientific.files import require_snp_pileup
from newpat_scientific.snp import prepare_snp


class SnpEngineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="newpat SNP à ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.panel = self.inputs / "SNP list.tsv"
        self.panel.write_text("pos\tref\talt\nchr1:100\tA\tC\n", encoding="utf-8")
        self.pileup = self.inputs / "pileup.txt"
        self.pileup.write_text("chr1\t100\tA\t1\t.\tI\tread1\n", encoding="utf-8")
        self.bam = self.inputs / "sample.bam"
        self.bam.write_bytes(b"BAM fixture, parsed by samtools only")
        self.reference = self.inputs / "genome.fa"
        self.reference.write_text(">chr1\n" + "A" * 200 + "\n", encoding="utf-8", newline="\n")
        Path(str(self.reference) + ".fai").write_text("chr1\t200\t6\t200\t201\n", encoding="utf-8")
        self.work = self.root / "results/work"
        self.output = self.root / "results/output"
        self.request = {
            "schema_version": 1, "workflow": "snp-call", "mode": "pileup",
            "panel": str(self.panel), "bam": None, "pileup": str(self.pileup),
            "reference": None, "work_dir": str(self.work), "out_dir": str(self.output),
        }

    def bam_request(self):
        return {**self.request, "mode": "bam", "bam": str(self.bam), "pileup": None,
                "reference": str(self.reference)}

    def assert_no_preparation(self):
        self.assertFalse(self.work.exists())
        self.assertFalse(self.output.exists())

    def test_existing_pileup_preserved_and_panel_normalized_with_provenance(self):
        original = {path: path.read_bytes() for path in self.inputs.iterdir()}
        prepared = prepare_snp(self.request)
        self.assertIsNone(prepared.preparation_command)
        self.assertIsNone(prepared.generated_pileup)
        self.assertEqual(prepared.native_arguments, [
            "--pileup", str(self.pileup), "--snplist", str(self.work / "SNPpanel.tsv"),
            "--out", str(self.output / "SNPcall_output.txt"),
        ])
        self.assertEqual({p.name for p in self.work.iterdir()}, {"SNPpanel.tsv", "input-validation.json"})
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual(original, {path: path.read_bytes() for path in self.inputs.iterdir()})

    def test_import_rejects_ambiguous_or_inconsistent_tail_before_preparation(self):
        first = "chr1\t99\tA\t1\t.\tI\ta"
        for extra, width in (("\t0", 8), ("\t0\t0", 9), ("\t2\tCC\tII\tb,c", 11)):
            with self.subTest(width=width):
                self.pileup.write_text(first + "\n\n" + first + extra + "\n")
                with self.assertRaisesRegex(ValidationError, rf"pileup\.txt: riga 3, trovate {width} colonne"):
                    prepare_snp(self.request)
                self.assert_no_preparation()

    def test_uniform_layout_must_identify_one_sample(self):
        first = "chr1\t100\tA\t1\t.\tI\tread1"
        for width in (7, 8, 10, 14, 16, 20):
            with self.subTest(width=width):
                self.pileup.write_text(first + "\t0" * (width - 7) + "\n")
                require_snp_pileup(self.pileup)
        for width in (9, 11, 12, 13, 15, 19, 28):
            with self.subTest(width=width):
                self.pileup.write_text(first + "\t0" * (width - 7) + "\n")
                with self.assertRaisesRegex(ValidationError, rf"riga 1, trovate {width} colonne.*un solo BAM"):
                    prepare_snp(self.request)
                self.assert_no_preparation()

    def test_import_checks_read_identifiers_on_every_covered_row_before_preparation(self):
        first = "chr1\t100\tA\t1\t.\tI\tread1"
        for depth, names in ((1, ""), (1, "*"), (0, "read"), (2, "one"), (2, "one,two,three"),
                             (2, "one,"), (2, ",two"), (3, "one,,three"),
                             (1, "read name"), (1, "read@1"), (1, "é"), (1, "x" * 255)):
            with self.subTest(depth=depth, names=names):
                self.pileup.write_text(f"{first}\n\nchrX\t77\tA\t{depth}\t.\tI\t{names}\n", encoding="utf-8")
                with self.assertRaisesRegex(ValidationError, r"pileup\.txt: riga 3, .*QNAME.*ciascun campione"):
                    prepare_snp(self.request)
                self.assert_no_preparation()

    def test_import_accepts_zero_depth_and_distinct_sam_read_names_verbatim(self):
        names = ",".join(["0", "00", "NA", "read*1", "x" * 254])
        self.pileup.write_text(f"chr1\t99\tA\t0\t*\t*\t*\n"
                               f"chr1\t100\tA\t5\t.....\tIIIII\t{names}\n"
                               f"chr1\t101\tA\t5\t.....\tIIIII\t{names}\n", encoding="utf-8")
        self.assertIsNone(prepare_snp(self.request).preparation_command)

    def test_import_accepts_named_collisions_and_compact_indels_without_rewriting(self):
        for ending in ("\n", "\r\n", ""):
            with self.subTest(ending=ending):
                contents = ("chr1\t100\tA\t2\t^].+2*$\tII\ta,a" + ending).encode()
                self.pileup.write_bytes(contents)
                require_snp_pileup(self.pileup)
                self.assertEqual(self.pileup.read_bytes(), contents)

    def test_import_requires_a_quality_for_each_named_observation(self):
        self.pileup.write_text("chr1\t100\tA\t2\t..\tI\tone,two\n")
        with self.assertRaisesRegex(ValidationError, r"riga 1, attese 2 qualità"):
            prepare_snp(self.request)
        self.assert_no_preparation()

    def test_import_distinguishes_last_flank_collision_from_invalid_evidence(self):
        # Multiple observations can have the same valid name. The caller
        # needs the whole window to decide which markers are affected.
        prefix = ["chr1\t99\tA\t1\t.\tI\tread", "chr1\t100\tA\t1\t.\tI\tread"]
        tails = (
            ("101\tA\t4\t.GGC\tIII\ta,b,a,b", "attese 4 qualità"),
            ("101\tA\t2\t.\tII\tread,read", "basi non coerenti"),
            ("101\tA\t2\t.G\tI \tread,read", "qualità non valide"),
            ("101\tA\t0\t.\tI\t*", "basi o qualità presenti"),
            ("101\tA\t2\t.G\tII\tread,*", "QNAME mancante"),
            ("101\tA\t1\t.\tI\t", "QNAME mancante"),
            ("101\tA\t2\t..\tII\tread", "attesi 2 QNAME"),
            ("101\tA\t2\t..\tI\tread,other", "attese 2 qualità"),
            ("101\tA\t1\t.\tI", "6 colonne"),
            ("100\tA\t1\t.\tI\tother", "posizione pileup duplicata"),
            ("101\tA\t0\t*\t*\tread", "QNAME presenti con profondità zero"),
        )
        for ending in ("\n", "\r\n", ""):
            separator = ending or "\n"
            for tail, reason in tails:
                with self.subTest(ending=ending, reason=reason):
                    payload = (separator.join([*prefix, "chr1\t" + tail]) + ending).encode()
                    self.pileup.write_bytes(payload)
                    with self.assertRaisesRegex(ValidationError, f"riga 3, .*{reason}"):
                        prepare_snp(self.request)
                    self.assert_no_preparation()
                    self.assertEqual(self.pileup.read_bytes(), payload)

    def test_bam_preserves_three_base_windows_exact_flags_and_optional_index(self):
        original = {path: path.read_bytes() for path in self.inputs.iterdir()}
        prepared = prepare_snp(self.bam_request())
        self.assertEqual((self.work / "snp_regions.bed").read_text(), "chr1\t98\t101\n")
        self.assertEqual(prepared.preparation_command, [
            "samtools", "mpileup", "-f", str(self.reference), "-l", str(self.work / "snp_regions.bed"),
            "--output-QNAME", "-d", "0", "--ff", "3844", "--no-output-ins", "--no-output-del", "--no-output-ends",
            "-o", str(self.work / "pileup.txt"), str(self.bam),
        ])
        self.assertEqual(prepared.generated_pileup, self.work / "pileup.txt")
        self.assertFalse(prepared.generated_pileup.exists())
        self.assertEqual(prepared.native_arguments[1], str(prepared.generated_pileup))
        self.assertEqual(original, {path: path.read_bytes() for path in self.inputs.iterdir()})

    def test_position_one_is_invalid_for_both_modes_in_snp2(self):
        self.panel.write_text("pos\tref\talt\nchr1:1\tA\tC\n", encoding="utf-8")
        for request in (self.request, self.bam_request()):
            with self.assertRaisesRegex(ValidationError, "posizione fuori intervallo"):
                prepare_snp(request)
            self.assert_no_preparation()

    def test_snp2_four_column_panel_and_legacy_normalize_identically(self):
        prepared = prepare_snp(self.request)
        normalized = (self.work / "SNPpanel.tsv").read_text()
        self.assertEqual(normalized, "chr\tpos\tref\talt\nchr1\t100\tA\tC\n")
        self.panel.write_text("chr\tpos\tref\talt\nchr1\t100\ta\tc\n", encoding="utf-8")
        original = self.panel.read_bytes()
        second = {**self.request, "work_dir": str(self.root / "work2"), "out_dir": str(self.root / "output2")}
        prepare_snp(second)
        self.assertEqual((self.root / "work2/SNPpanel.tsv").read_text(), normalized)
        self.assertEqual(self.panel.read_bytes(), original)

    def test_schema_and_mode_mismatches_fail_before_writes(self):
        cases = [
            None, [], {}, {**self.request, "schema_version": True},
            {**self.request, "schema_version": 2}, {**self.request, "workflow": "cpi"},
            {**self.request, "mode": []}, {**self.request, "mode": "invalid"},
            {**self.request, "unknown": "value"}, {**self.request, "panel": "relative.tsv"},
            {**self.request, "bam": str(self.bam)},
            {**self.request, "reference": str(self.reference)},
            {**self.request, "pileup": None},
            {**self.bam_request(), "pileup": str(self.pileup)},
            {**self.bam_request(), "reference": None},
            {**self.bam_request(), "bam": None},
        ]
        for request in cases:
            with self.subTest(request=request):
                with self.assertRaises(ValidationError):
                    prepare_snp(request)
                self.assert_no_preparation()

    def test_invalid_panel_missing_input_and_invalid_pileup_fail_before_writes(self):
        for contents in ("", "chr1\t100\tA\t1\t.\tI\n", "chr\tpos\tref\tcount\tbases\tqual\tqname\n"):
            self.pileup.write_text(contents, encoding="utf-8")
            with self.subTest(contents=contents):
                with self.assertRaises(ValidationError):
                    prepare_snp(self.request)
                self.assert_no_preparation()
        self.pileup.unlink()
        with self.assertRaisesRegex(ValidationError, "Pileup SNP non trovato"):
            prepare_snp(self.request)
        self.panel.write_text("invalid panel", encoding="utf-8")
        with self.assertRaisesRegex(ValidationError, "colonne"):
            prepare_snp(self.bam_request())
        self.assert_no_preparation()

    def test_columns_after_qname_remain_supported(self):
        self.pileup.write_text("chr1\t100\tA\t1\t.\tI\tread1\textra\n", encoding="utf-8")
        self.assertIsNone(prepare_snp(self.request).preparation_command)

    def test_snp_rejects_panel_window_outside_reference_before_writes(self):
        for coordinate in ("chr1:200", "01:100"):
            self.panel.write_text(f"pos\tref\talt\n{coordinate}\tA\tC\n", encoding="utf-8")
            with self.assertRaisesRegex(ValidationError, "fuori dal riferimento"):
                prepare_snp(self.bam_request())
            self.assert_no_preparation()

    def test_reference_index_is_required_and_bgzf_requires_gzi(self):
        index = Path(str(self.reference) + ".fai")
        index_bytes = index.read_bytes()
        index.unlink()
        with self.assertRaisesRegex(ValidationError, "Indice FASTA non trovato"):
            prepare_snp(self.bam_request())
        self.assert_no_preparation()
        compressed = self.inputs / "genome.fa.gz"
        compressed.write_bytes(bgzf_block(self.reference.read_bytes()) + bgzf_block(b""))
        Path(str(compressed) + ".fai").write_bytes(index_bytes)
        request = {**self.bam_request(), "reference": str(compressed)}
        with self.assertRaisesRegex(ValidationError, "Indice FASTA BGZF non trovato"):
            prepare_snp(request)
        self.assert_no_preparation()
        Path(str(compressed) + ".gzi").write_bytes(b"stale")
        with self.assertRaisesRegex(ValidationError, "non corrispondono al FASTA"):
            prepare_snp(request)
        self.assert_no_preparation()
        Path(str(compressed) + ".gzi").write_bytes(bytes(8))
        prepared = prepare_snp(request)
        self.assertEqual(prepared.preparation_command[3], str(compressed))

    def test_overlap_between_work_output_or_inputs_is_rejected(self):
        for change in (
            {"out_dir": str(self.work)}, {"out_dir": str(self.work / "output")},
            {"out_dir": str(self.work.parent)}, {"work_dir": str(self.inputs)},
            {"out_dir": str(self.inputs)},
        ):
            with self.subTest(change=change):
                with self.assertRaises(ValidationError):
                    prepare_snp({**self.request, **change})
                self.assert_no_preparation()

    def test_existing_intermediates_and_output_are_not_overwritten(self):
        self.work.mkdir(parents=True)
        for name in ("snp_regions.bed", "pileup.txt"):
            with self.subTest(name=name):
                existing = self.work / name
                existing.write_text("prior work", encoding="utf-8")
                with self.assertRaisesRegex(ValidationError, "già presente"):
                    prepare_snp(self.bam_request())
                self.assertEqual(existing.read_text(), "prior work")
                existing.unlink()
        self.output.mkdir()
        previous = self.output / "SNPcall_output.txt"
        previous.write_text("prior output", encoding="utf-8")
        with self.assertRaisesRegex(ValidationError, "deve essere vuota"):
            prepare_snp(self.request)
        self.assertEqual(previous.read_text(), "prior output")

    def test_existing_metadata_in_work_is_preserved(self):
        self.work.mkdir(parents=True)
        request_file = self.work / "engine-request.json"
        request_file.write_text("metadata", encoding="utf-8")
        prepare_snp(self.bam_request())
        self.assertEqual(request_file.read_text(), "metadata")


if __name__ == "__main__":
    unittest.main()
