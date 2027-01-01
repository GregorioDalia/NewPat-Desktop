"""Synthetic caller regressions exercised against the installed R payload."""

import gzip
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import zipfile

from newpat_scientific.settings import describe_settings, normalize_settings

from native_engine_helpers import execute_workflow
from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON, comparison_files
from test_native_r_edge_cases import HELPERS, PAYLOAD, ROOT, table


@unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
class NativeCallerInputs(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="newpat-audit-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.env = dict(os.environ, NEWPAT_EXECUTION_MODE="serial",
                        NEWPAT_PARALLEL_HELPER=str(HELPERS / "parallel.R"),
                        NEWPAT_SETTINGS_HELPER=str(HELPERS / "settings.R"),
                        NEWPAT_SETTINGS_REGISTRY=str(HELPERS / "settings_data.json"),
                        NEWPAT_PLOTS_HELPER=str(HELPERS / "plots.R"))
        self.env.pop("NEWPAT_SCIENTIFIC_SETTINGS", None)

    def run_r(self, script, arguments, *, root=None):
        return subprocess.run(
            ["Rscript", str(PAYLOAD / "scientific/vendor" / script), *arguments],
            cwd=root or self.root, env=self.env, capture_output=True, text=True, timeout=90,
        )

    def execute(self, workflow, root, **fields):
        return execute_workflow(workflow, root, env=self.env, **fields)

    def fasta(self, contigs):
        fasta = self.root / "reference.fa"
        fasta.write_text("".join(f">{contig}\n" + "A" * 100 + "\n" for contig in contigs), encoding="utf-8")
        subprocess.run(["samtools", "faidx", str(fasta)], check=True, capture_output=True)
        return str(fasta)

    def bam(self, name, dictionary, reads):
        sam = self.root / f"{name}.sam"
        sam.write_text("@HD\tVN:1.6\tSO:coordinate\n"
                       + "".join(f"@SQ\tSN:{contig}\tLN:{length}\n" for contig, length in dictionary)
                       + "".join(f"{qname}\t0\t{contig}\t49\t60\t4M\t*\t0\t0\t{bases}\tIIII\n"
                                 for contig, qname, bases in reads), encoding="utf-8")
        bam = self.root / f"{name}.bam"
        subprocess.run(["samtools", "view", "--no-PG", "-b", "-o", str(bam), str(sam)],
                       check=True, capture_output=True)
        return bam

    def test_dnp_reports_missing_native_arguments_as_a_failure(self):
        result = self.run_r("DNPcall/DNPcall.R", [])
        self.assertEqual(result.returncode, 2)
        self.assertIn("bamlist, DNPs, reference, out", result.stderr)
        self.assertFalse((self.root / "individual_outputs").exists())

    def test_imported_reference_archives_preserve_caller_tables_and_reference_bases(self):
        from newpat.desktop.references import ReferenceCatalog

        if self.env.get("NEWPAT_SAMTOOLS_EVIDENCE"):
            self.env["NEWPAT_DNP_KEEP_PILEUP"] = "1"
        plain = Path(self.fasta(("chr1",)))
        archive = self.root / "genome.zip"
        packed = self.root / "genome.fa.gz"
        # Keep the archive metadata independent of the source file's path, mode and mtime.
        content = plain.read_bytes()
        member = zipfile.ZipInfo("nested/reference.fa", date_time=(1980, 1, 1, 0, 0, 0))
        member.create_system = 3  # Unix
        member.external_attr = 0o100644 << 16
        with zipfile.ZipFile(archive, "w") as out:
            out.writestr(member, content, compress_type=zipfile.ZIP_DEFLATED)
        with packed.open("wb") as stream, gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=0) as out:
            out.write(content)
        catalog = ReferenceCatalog(self.root / "settings" / "references.json")
        bam = self.bam("sample_0001", [("chr1", 100)],
                       [("chr1", f"alt{n}", "AGGA") for n in range(10)])
        snp_panel = self.root / "snp.tsv"
        snp_panel.write_text("chr\tpos\tref\talt\nchr1\t50\tA\tG\n")
        dnp_panel = self.root / "dnp.tsv"
        dnp_panel.write_text("chr1\t50\t51\tAA\tGG\n")
        comparison_files("reference-inputs", {p.name: p for p in (bam, plain, archive, packed, snp_panel, dnp_panel)},
                         share=True)
        baseline = {}
        for flavor, source in (("plain", plain), ("gzip", packed), ("zip", archive)):
            entry = catalog.register("custom", source)
            self.assertEqual(subprocess.check_output(["samtools", "faidx", entry["fasta"], "chr1:49-52"]),
                             b">chr1:49-52\nAAAA\n")
            for caller, panel, output, fields in (
                ("snp-call", snp_panel, "output/SNPcall_output.txt",
                 dict(mode="bam", bam=str(bam), pileup=None)),
                ("dnp-call", dnp_panel, "output/individual_outputs/full_output_sample_0001.txt",
                 dict(samples=[{"sample_id": "sample_0001", "path": str(bam)}], parallel=False)),
            ):
                with self.subTest(reference_input=flavor, caller=caller):
                    run = self.root / f"{flavor}-{caller}"
                    result = self.execute(caller, run, panel=str(panel), reference=entry["fasta"],
                                          scientific_settings={"baq": False}, **fields)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    row, = table(run / output)
                    self.assertEqual((row["N_REF"], row["N_ALT"], row["GT"]), ("0", "10", "1/1"))
                    data = (run / output).read_bytes()
                    comparison_files(f"{flavor}-{caller}", {
                        "table": run / output, "pileup": run / ("mpileup.txt" if caller == "dnp-call" else "work/pileup.txt")})
                    if flavor == "plain":
                        baseline[caller] = data
                    else:
                        self.assertEqual(data, baseline[caller])

    def test_distributed_timing_bam_has_expected_counts_at_every_locus(self):
        if self.env.get("NEWPAT_SAMTOOLS_EVIDENCE"):
            self.env["NEWPAT_DNP_KEEP_PILEUP"] = "1"
        source = ROOT / "examples/synthetic-trio/timing"
        files = {name: source / name for name in ("timing.bam", "reference.fa", "reference.fa.fai", "dnp.tsv", "snp.tsv")}
        # Exercise the installed caller's numbered sample alias without changing the shipped BAM.
        files["timing.bam"] = Path(shutil.copyfile(files["timing.bam"], self.root / "sample_0001.bam"))
        comparison_files("timing-inputs", files)
        expected = {(f"chrTiming{index:02d}", pos) for index in range(1, 5) for pos in range(64, 4096, 128)}
        for marker, output, pileup, fields in (
            ("dnp", "individual_outputs/full_output_sample_0001.txt", "mpileup.txt",
             dict(samples=[{"sample_id": "sample_0001", "path": str(files["timing.bam"])}], parallel=False)),
            ("snp", "SNPcall_output.txt", "work/pileup.txt",
             dict(mode="bam", bam=str(files["timing.bam"]), pileup=None)),
        ):
            with self.subTest(marker=marker):
                run = self.root / marker
                result = self.execute(marker + "-call", run, panel=str(files[marker + ".tsv"]),
                                      reference=str(files["reference.fa"]), scientific_settings={"baq": False}, **fields)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                path = run / "output" / output
                rows = table(path)
                position = "pos1" if marker == "dnp" else "pos"
                self.assertEqual(len(rows), len(expected))
                self.assertEqual({(row["chr"], int(row[position])) for row in rows}, expected)
                self.assertEqual({(r["N_REF"], r["N_ALT"], r["N_Other"], r["GT"]) for r in rows},
                                 {("600", "400", "0", "0/1")})
                if marker == "dnp" and os.getenv("NEWPAT_NATIVE_TEST_PAYLOAD_ROOT"):
                    metrics = json.loads((run / "work/dnp-blocks.json").read_text())
                    self.assertEqual(metrics["index_block_scans"], 1)
                comparison_files("timing-" + marker, {"table": path, "pileup": run / pileup})

    def test_snp_calls_each_textual_contig_with_real_coverage(self):
        contigs = ("01", "1", "NA", "chr@1", "chr|1")
        rows = [("01", "001", "A"), ("1", "01", "G"), ("NA", "1", "A"),
                ("chr@1", "a", "A"), ("chr|1", "b", "G")]
        reference = self.fasta(contigs)
        bam = self.bam("reads", [(contig, 100) for contig in contigs],
                       [(contig, qname, f"A{base}AA") for contig, qname, base in rows])
        pileup = self.root / "pileup.tsv"
        pileup.write_text("".join(f"{contig}\t{pos}\tA\t1\t{base if pos == 50 else '.'}\tI\t{qname}\n"
                                  for contig, qname, base in rows for pos in (49, 50, 51)), encoding="utf-8")
        panel = self.root / "SNPpanel.tsv"
        panel.write_text("chr\tpos\tref\talt\n" + "".join(f"{contig}\t50\tA\tG\n" for contig in contigs),
                         encoding="utf-8")
        expected = {"01": ("1", "0", "0/0"), "1": ("0", "1", "1/1"), "NA": ("1", "0", "0/0"),
                    "chr@1": ("1", "0", "0/0"), "chr|1": ("0", "1", "1/1")}
        for mode, sources in (("bam", dict(bam=str(bam), reference=reference, pileup=None)),
                              ("pileup", dict(bam=None, reference=None, pileup=str(pileup)))):
            with self.subTest(mode=mode):
                output = self.root / mode
                result = self.execute("snp-call", output, mode=mode, panel=str(panel),
                                      scientific_settings={"baq": False}, **sources)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                actual = table(output / "output/SNPcall_output.txt")
                self.assertEqual({row["chr"]: (row["N_REF"], row["N_ALT"], row["GT"]) for row in actual},
                                 expected)

    def test_snp_preserves_a_high_precision_setting_through_output_validation(self):
        panel = self.root / "panel.tsv"
        panel.write_text("chr\tpos\tref\talt\nchr1\t50\tA\tG\n")
        pileup = self.root / "pileup.tsv"
        pileup.write_text("chr1\t49\tA\t1\t.\tI\tread1\n"
                          "chr1\t50\tA\t1\tG\tI\tread1\n"
                          "chr1\t51\tA\t1\t.\tI\tread1\n")
        run = self.root / "run"
        threshold = 0.9999999999999999
        result = self.execute("snp-call", run, mode="pileup", panel=str(panel),
                              pileup=str(pileup), bam=None, reference=None,
                              scientific_settings={"other_fraction_max": threshold})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        row, = table(run / "output/SNPcall_output.txt")
        self.assertEqual((row["N_REF"], row["N_ALT"], row["GT"]), ("0", "1", "1/1"))
        for path in ("work/effective-scientific-settings.json", "output/scientific-settings.json"):
            self.assertEqual(json.loads((run / path).read_bytes())["parameters"]["other_fraction_max"],
                             threshold)

    def test_bam_depth_default_and_saved_limit_reach_both_scientific_tables(self):
        reference = self.fasta(("chr1",))
        bam = self.bam("sample_0001", [("chr1", 100)], [("chr1", f"read{i}", "AAAA") for i in range(9001)])
        for caller in ("dnp-call", "snp-call"):
            panel = self.root / f"{caller}.tsv"
            if caller == "dnp-call":
                panel.write_text("chr1\t50\t51\tAA\tGG\n")
                inputs = {"samples": [{"sample_id": "sample_0001", "path": str(bam)}], "parallel": False}
                result_table = "output/individual_outputs/full_output_sample_0001.txt"
            else:
                panel.write_text("chr\tpos\tref\talt\nchr1\t50\tA\tG\n")
                inputs = {"mode": "bam", "bam": str(bam), "pileup": None}
                result_table = "output/SNPcall_output.txt"
            for label, overrides, expected in (("default", {}, "9001"), ("saved", {"max_depth": 8000}, "8000")):
                with self.subTest(caller=caller, depth=label):
                    output = self.root / f"{caller}-{label}"
                    result = self.execute(caller, output, panel=str(panel), reference=reference,
                                          scientific_settings={**overrides, "baq": False}, **inputs)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    row, = table(output / result_table)
                    self.assertEqual((row["N_REF"], row["N_ALT"], row["GT"]), (expected, "0", "0/0"))

    def test_dnp_accepts_at_in_covered_contig(self):
        reference = self.fasta(("chr@1",))
        bam = self.bam("sample_0001", [("chr@1", 100)], [("chr@1", "read", "AAAA")])
        panel = self.root / "dnp.tsv"
        panel.write_text("chr@1\t50\t51\tAA\tGG\n", encoding="utf-8")
        output = self.root / "results"
        result = self.execute("dnp-call", output, panel=str(panel), reference=reference,
                              samples=[{"sample_id": "sample_0001", "path": str(bam)}],
                              parallel=False, scientific_settings={"baq": False})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        row, = table(output / "output/individual_outputs/full_output_sample_0001.txt")
        self.assertEqual((row["chr"], row["N_REF"], row["N_ALT"], row["GT"]), ("chr@1", "1", "0", "0/0"))

    def test_callers_reject_mismatched_bam_targets_and_keep_true_zero_coverage(self):
        reference = self.fasta(("chrA", "chrB"))
        snp_panel, dnp_panel = self.root / "snp.tsv", self.root / "dnp.tsv"
        snp_panel.write_text("chr\tpos\tref\talt\nchrA\t50\tA\tG\n", encoding="utf-8")
        dnp_panel.write_text("chrA\t50\t51\tAA\tGG\n", encoding="utf-8")
        for case, dictionary, error in (
            ("missing", [("chrB", 100)], "assente dal dizionario BAM"),
            ("unequal", [("chrA", 101)], "lunghezza discordante"),
            ("other-build", [("chrA", 100), ("chrB", 101)], "lunghezza discordante per chrB"),
            ("extra-decoy", [("chrA", 100), ("decoy", 90)], None),
            ("empty", [("chrA", 100)], None),
        ):
            with self.subTest(case=case):
                bam = self.bam("sample_0001", dictionary, [])
                outputs = (self.root / (case + "-snp"), self.root / (case + "-dnp"))
                results = (
                    self.execute("snp-call", outputs[0], mode="bam", panel=str(snp_panel),
                                 reference=reference, bam=str(bam), pileup=None),
                    self.execute("dnp-call", outputs[1], panel=str(dnp_panel), reference=reference,
                                 samples=[{"path": str(bam), "sample_id": "sample_0001"}], parallel=False),
                )
                tables = ("SNPcall_output.txt", "individual_outputs/full_output_sample_0001.txt")
                for result, output, table_name in zip(results, outputs, tables, strict=True):
                    if error:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(error, result.stdout + result.stderr)
                        self.assertFalse((output / "work/scientific-validation.json").exists())
                    else:
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        row, = table(output / "output" / table_name)
                        self.assertEqual((row["chr"], row["N_REF"], row["GT"]), ("chrA", "0", "NA"))

    def test_dnp_rejects_reordered_bam_targets_before_joint_pileup(self):
        reference = self.fasta(("chrA", "chrB"))
        panel = self.root / "dnp.tsv"
        panel.write_text("chrA\t50\t51\tAA\tGG\nchrB\t50\t51\tAA\tGG\n", encoding="utf-8")
        first = self.bam("sample_0001", [("chrA", 100), ("chrB", 100)], [("chrA", "read1", "AAAA")])
        second = self.bam("sample_0002", [("chrB", 100), ("chrA", 100)], [("chrB", "read2", "AAAA")])
        samples = [{"path": str(path), "sample_id": path.stem} for path in (first, second)]
        for case in ("unindexed", "mixed", "indexed"):
            with self.subTest(case=case):
                if case != "unindexed":
                    subprocess.run(["samtools", "index", str(first if case == "mixed" else second)],
                                   check=True, capture_output=True)
                output = self.root / case
                result = self.execute("dnp-call", output, panel=str(panel), reference=reference,
                                      samples=samples, parallel=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Dizionari BAM incompatibili", result.stdout + result.stderr)
                evidence = json.loads((output / "work/dnp-pileup.json").read_text(encoding="utf-8"))
                self.assertEqual(evidence["status"], "failed")
                self.assertEqual([item["stage"] for item in evidence["processes"]], ["header", "header"])
                self.assertFalse((output / "work/scientific-validation.json").exists())

    def test_snp_reads_chr_y_site_lists_with_or_without_a_header(self):
        pileup = self.root / "reads.pileup"
        pileup.write_text("".join(
            f"chrY\t{pos}\tA\t4\t{bases}\tI?5I\tshared,ref,alt,other\n"
            for pos, bases in ((49, "...."), (50, ".GG."), (51, "T.T."), (52, "...."))))
        panel = self.root / "sites.tsv"
        output = self.root / "calls.tsv"
        args = ["--pileup", str(pileup), "--snplist", str(panel), "--out", str(output)]
        records = "chrY\t50\tA\tG\nchrY\t51\tA\tT\n"
        calls = []
        for content in (records, "chr\tpos\tref\talt\n" + records,
                        "pos\tref\talt\nchrY:50\tA\tG\nchrY:51\tA\tT\n"):
            with self.subTest(content=content):
                output.unlink(missing_ok=True)
                panel.write_text(content)
                result = self.run_r("NEWPAT/SNPcall/SNPcall.R", args)
                self.assertEqual(result.returncode, 0, result.stderr)
                rows = [(r["pos"], r["ALT"], r["N_REF"], r["N_ALT"], r["GT"]) for r in table(output)]
                self.assertEqual(rows, [("50", "G", "2", "2", "0/1"), ("51", "T", "2", "2", "0/1")])
                calls.append(output.read_bytes())
        self.assertEqual(len(set(calls)), 1)
        panel.write_text("Y:50\tA\tG\nchrY:50\tA\tG\nY:51\tA\tT\n")
        result = self.run_r("NEWPAT/SNPcall/SNPcall.R", args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Collapsed identical", result.stderr)
        self.assertEqual(output.read_bytes(), calls[0])
        for extra, message in (("Y\t050\tA\tC", "Conflicting alleles"),
                               ("chrY\t52\tA\tC\textra", "malformed tab-separated SNP list")):
            with self.subTest(extra=extra):
                output.unlink(missing_ok=True)
                panel.write_text(records + extra + "\n")
                result = self.run_r("NEWPAT/SNPcall/SNPcall.R", args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse(output.exists())

    def test_snp_preserves_names_and_distinguishes_wrong_ref_from_repeated_names(self):
        snp = self.root / "panel.tsv"
        pileup = self.root / "pileup.tsv"
        output = self.root / "snp.tsv"
        snp.write_text("chr\tpos\tref\talt\n01\t50\tA\tG\n1\t50\tA\tG\n")
        args = ["--pileup", str(pileup), "--snplist", str(snp), "--out", str(output)]
        for label, reference, obs, qnames, error in (
            ("distinct", "A", ".", ("001", "01", "1"), None),
            ("reference", "G", ".", ("read", "read", "read"), "panel REF differs"),
            ("duplicate", "A", "..", ("read,read",) * 3, None),
            ("bad-cardinality", "A", ".", ("read,read",) * 3, "Invalid SNP pileup depth"),
        ):
            with self.subTest(label=label):
                pileup.write_text("".join(
                    f"01\t{position}\t{reference}\t{len(obs)}\t{obs}\t{'I' * len(obs)}\t{name}\n"
                    for position, name in zip(range(49, 52), qnames, strict=True)))
                result = self.run_r("NEWPAT/SNPcall/SNPcall.R", args)
                if error:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stderr)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    rows = {row["chr"]: row for row in table(output)}
                    self.assertEqual(set(rows), {"01", "1"})
                    self.assertTrue(all(row["N_REF"] == "0" and row["GT"] == "NA"
                                        for row in rows.values()))

    def test_dnp_rejects_wrong_reference_and_represents_empty_sample(self):
        self.assertIsNotNone(shutil.which("samtools"), "Native DNP checks require samtools")
        self.env.update(PYTHONPATH=str(HELPERS.parent),
                        NEWPAT_DNP_KEEP_PILEUP="1",
                        NEWPAT_DNP_BLOCKS_HELPER=str(HELPERS / "dnp_blocks.R"),
                        NEWPAT_DNP_PILEUP_HELPER=str(HELPERS / "dnp_pileup.py"))
        settings = self.root / "dnp-settings.json"
        settings.write_text(json.dumps({"schema_version": 1, "workflow": "dnp-call",
                                        "parameters": normalize_settings("dnp-call", {"baq": False}),
                                        "constants": describe_settings("dnp-call")["constants"]}))
        self.env["NEWPAT_SCIENTIFIC_SETTINGS"] = str(settings)
        reference = self.root / "reference.fa"
        reference.write_text(">01\n" + "A" * 100 + "\n")
        subprocess.run(["samtools", "faidx", str(reference)], check=True, capture_output=True)
        for case, allele, record in (
            ("covered", "AA", "read\t0\t01\t47\t60\t10M\t*\t0\t0\tAAAAAAAAAA\tIIIIIIIIII\n"),
            ("all-ambiguous", "AA", "read\t0\t01\t47\t60\t10M\t*\t0\t0\tAAAAAAAAAA\tIIIIIIIIII\n" * 2),
            ("wrong-ref", "GG", "read\t0\t01\t47\t60\t10M\t*\t0\t0\tAAAAAAAAAA\tIIIIIIIIII\n"),
            ("uncovered", "AA", ""),
            ("distinct-numeric-reads", "AA", "".join(
                f"{'0' * (52 - position)}1\t0\t01\t{position}\t60\t1M\t*\t0\t0\tA\tI\n"
                for position in range(49, 53))),
        ):
            with self.subTest(case=case):
                directory = self.root / case
                directory.mkdir()
                (directory / "work").mkdir()
                (directory / "output").mkdir()
                sam = directory / "sample.sam"
                bam = directory / "sample_0001.bam"
                sam.write_text("@HD\tVN:1.6\tSO:coordinate\n@SQ\tSN:01\tLN:100\n" + record)
                subprocess.run(["samtools", "view", "-b", "-o", str(bam), str(sam)],
                               check=True, capture_output=True)
                (directory / "bamlist.txt").write_text(str(bam) + "\n")
                panel_row = f"01\t50\t51\t{allele}\t{'GG' if allele == 'AA' else 'AA'}\n"
                panel = "chr\tpos1\tpos2\tREF\tALT\n" + panel_row * 2 if case == "covered" else panel_row
                (directory / "panel.txt").write_text(panel)
                result = self.run_r("DNPcall/DNPcall.R", ["--bamlist=bamlist.txt", "--DNPs=panel.txt",
                    "--out=output", f"--reference={reference}"], root=directory)
                if case == "wrong-ref":
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("panel REF differs", result.stderr)
                elif case == "distinct-numeric-reads":
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("no retained reference/alternative likelihoods", result.stderr)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    report = directory / "output/read_identity.tsv"
                    if case == "all-ambiguous":
                        events = table(report)
                        self.assertEqual([(e["chr"], e["position"], e["action"]) for e in events],
                                         [("01", str(pos), "exclude_marker") for pos in range(49, 53)])
                    else:
                        self.assertFalse(report.exists())
                    row, = table(directory / "output/individual_outputs/full_output_sample_0001.txt")
                    self.assertEqual((row["chr"], row["N_REF"], row["GT"]),
                                     ("01", "1", "0/0") if case == "covered" else ("01", "0", "NA"),
                                     (directory / "mpileup.txt").read_text())

    def test_contamination_uses_counts_and_exact_contig(self):
        panel = self.root / "panel.tsv"
        panel.write_text("chr\tpos\n01\t50\n")
        calls = self.root / "calls.tsv"
        calls.write_text("chr\tpos\tN_REF\tN_ALT\tN_Other\tratio_REF_ALT\n"
                         "01\t50\t99\t1\t0\t0.01\n1\t50\t100\t0\t0\t1\n")
        out = self.root / "results"
        result = self.run_r("NEWPAT/contamination/detect_contamination.R",
                            [str(panel), str(calls), str(out)])
        self.assertEqual(result.returncode, 0, result.stderr)
        row, = table(out / "contamination_calls.txt")
        self.assertEqual(row["chr"], "01")
        self.assertAlmostEqual(float(row["contamination"]), 0.01)


if __name__ == "__main__":
    unittest.main()
