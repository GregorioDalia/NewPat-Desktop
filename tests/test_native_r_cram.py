"""Lossless reference-dependent CRAM must produce the same scientific tables offline."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from newpat_scientific.executor import execute_plan

from native_engine_helpers import execute_workflow
from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON, comparison_files
from test_native_r_edge_cases import HELPERS, PAYLOAD, table


@unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
class NativeCramTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="newpat-cram-")))
        self.enterContext(patch.dict(os.environ, {
            "REF_PATH": str(self.root / "no-external-reference" / "%s"),
            "REF_CACHE": str(self.root / "empty-cache" / "%s"),
            "NEWPAT_MAX_WORKERS": "2", "NEWPAT_PARALLEL_HELPER": str(HELPERS / "parallel.R"),
            "NEWPAT_SETTINGS_HELPER": str(HELPERS / "settings.R"),
            "NEWPAT_SETTINGS_REGISTRY": str(HELPERS / "settings_data.json"),
            "NEWPAT_PLOTS_HELPER": str(HELPERS / "plots.R"),
            "NEWPAT_DNP_BLOCKS_HELPER": str(HELPERS / "dnp_blocks.R"),
            "NEWPAT_DNP_PILEUP_HELPER": str(HELPERS / "dnp_pileup.py"),
        }))
        self.reference = self.root / "genome.fa"
        contigs = ("chr2", "chr1")
        # Long contigs also qualify for chromosome-level acquisition.
        length = 1_000_004
        original = self.root / "unavailable-at-analysis.fa"
        original.write_text("".join(f">{name}\n" + "A" * length + "\n" for name in contigs))
        self.samtools("faidx", original)
        self.dnp = self.root / "dnp.tsv"
        self.snp = self.root / "snp.tsv"
        self.dnp.write_text("".join(f"{c}\t50\t51\tAA\tGG\n" for c in contigs))
        self.snp.write_text("chr\tpos\tref\talt\n" + "".join(f"{c}\t50\tA\tG\n" for c in contigs))
        self.bams, self.crams = [], []
        md5 = hashlib.md5(b"A" * length, usedforsecurity=False).hexdigest()
        self.header = "@HD\tVN:1.6\tSO:coordinate\n" + "".join(
            f"@SQ\tSN:{c}\tLN:{length}\tM5:{md5}\n" for c in contigs)
        for number in (1, 2):
            sam = self.root / "reads.sam"
            reads = []
            for chrom in contigs:
                seq = "A" * 19 + ("GG" if number == 1 else "AA") + "A" * 29
                for index in range(10):
                    reads.append(f"r{number}_{chrom}_{index}\t0\t{chrom}\t31\t60\t50M\t*\t0\t0\t{seq}\t{'I' * 50}\n")
            sam.write_text(self.header + "".join(reads))
            bam = self.root / f"sample_{number:04d}.bam"
            cram = bam.with_suffix(".cram")
            self.samtools("view", "--no-PG", "-b", "-o", bam, sam)
            self.samtools("view", "-O", "cram,embed_ref=0,no_ref=0", "-T", original, "-o", cram, bam)
            # Reuse the SAM dictionary (including M5) without the temporary UR or @PG.
            # Writing to stdout also keeps the temporary path out of the CRAM file ID.
            cram.write_bytes(self.samtools("reheader", "--no-PG", sam, cram).stdout)
            self.bams.append(bam)
            self.crams.append(cram)
        # One missing CRAI and one unusable CRAI. Neither may govern scientific results.
        self.crams[1].with_suffix(".crai").write_bytes(b"stale index")
        original.rename(self.reference)
        Path(str(original) + ".fai").rename(Path(str(self.reference) + ".fai"))
        self.assertFalse(original.exists())

    def samtools(self, *args):
        return subprocess.run(["samtools", *map(str, args)], check=True, capture_output=True)

    def plan(self, paths, name, mode):
        ids = ("caseA", "caseB")
        settings = {"baq": False, "max_depth": 100}
        common = {"reference": str(self.reference)}
        steps = [{"id": "dnp", "workflow": "dnp-call", "inputs": {
            **common, "samples": list(ids), "panel": str(self.dnp)},
            "parameters": {"parallel": True, "scientific_settings": settings}}]
        for identifier in ids:
            steps.append({"id": "snp_" + identifier, "workflow": "snp-call", "inputs": {
                **common, "sample": identifier, "panel": str(self.snp)},
                "parameters": {"mode": "bam", "scientific_settings": settings}})
        plan = {"schema_version": 1, "samples": [
            {"id": identifier, "kind": "bam", "path": str(path)} for identifier, path in zip(ids, paths)
        ], "steps": steps}
        scripts = {"dnp-call": PAYLOAD / "scientific/vendor/DNPcall/DNPcall.R",
                   "snp-call": PAYLOAD / "scientific/vendor/NEWPAT/SNPcall/SNPcall.R"}
        run = self.root / name
        with patch.dict(os.environ, {"NEWPAT_EXECUTION_MODE": mode}):
            state = execute_plan(plan, run_dir=run, script_paths=scripts)
        return run, state

    def test_multi_sample_lossless_cram_matches_bam_without_source_reference(self):
        comparison_files("alignment-inputs", {p.name: p for p in (*self.bams, *self.crams, self.reference,
                                                                  self.dnp, self.snp)}, share=True)
        # Check the actual inputs, including replay. An embedded reference would let this decode.
        for cram in self.crams:
            self.assertEqual(self.samtools("view", "-H", "--no-PG", cram).stdout, self.header.encode())
            missing = subprocess.run(["samtools", "view", cram], capture_output=True)
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn(b"Unable to fetch reference", missing.stderr)
        baseline = {}
        for name, paths, mode in (("bam", self.bams, "serial"), ("cram", self.crams, "serial"),
                                 ("mixed", [self.crams[0], self.bams[1]], "auto")):
            with self.subTest(input=name, execution=mode):
                run, state = self.plan(paths, name, mode)
                self.assertEqual(state["status"], "succeeded", state.get("error"))
                dnp_access = json.loads((run / "steps/dnp/work/dnp-pileup.json").read_text())
                self.assertFalse(dnp_access["external_indexes_used"])
                tables = {}
                files = {}
                for index, identifier in enumerate(("caseA", "caseB"), 1):
                    snp_access = json.loads((run / f"steps/snp_{identifier}/work/snp-acquisition.json").read_text())
                    records = [dnp_access["samples"][index - 1]["alignment_index"], snp_access["alignment_index"]]
                    self.assertCountEqual([r["action"] for r in records], ["generated", "reused"])
                    self.assertEqual(records[0]["path"], records[1]["path"])
                    self.assertGreater(records[0]["bytes"], 0)
                    self.assertEqual(records[0]["format"], "CRAI" if paths[index - 1].suffix == ".cram" else "BAI")
                    self.assertFalse(Path(records[0]["path"]).exists())  # Removed at experiment end.
                    for step, filename in (("dnp", f"individual_outputs/full_output_sample_{index:04d}.txt"),
                                           ("snp_" + identifier, "SNPcall_output.txt")):
                        path = run / "steps" / step / "output" / filename
                        rows = table(path)
                        self.assertEqual({row["chr"] for row in rows}, {"chr2", "chr1"})
                        expected = ("0", "10", "1/1") if index == 1 else ("10", "0", "0/0")
                        self.assertEqual({(r["N_REF"], r["N_ALT"], r["GT"]) for r in rows}, {expected})
                        tables[(step, filename)] = path.read_bytes()
                        files[f"{step}-{index}"] = path
                    files[f"snp-pileup-{index}"] = run / f"steps/snp_{identifier}/work/pileup.txt"
                comparison_files(name, files)
                if name == "bam":
                    baseline = tables
                else:
                    self.assertEqual(tables, baseline)

    def test_checksum_mismatch_fails_before_interpretation(self):
        # Same contig names and lengths; only the sequence is wrong.
        sequence = self.reference.read_bytes()
        self.reference.write_bytes(sequence[:-2] + b"C\n")  # Last base of chr1 is outside both panels.
        self.samtools("faidx", self.reference)
        for alignment in ("bam", "cram"):
            inputs = self.bams if alignment == "bam" else self.crams
            with self.subTest(alignment=alignment):
                run, state = self.plan(inputs, "mismatch-" + alignment, "serial")
                self.assertEqual(state["status"], "failed")
                logs = "\n".join(p.read_text(errors="replace") for p in run.rglob("*.log"))
                self.assertRegex(logs, r"MD5 \(M5\).*chr1")
                self.assertFalse(any(run.rglob("full_output_sample*.txt")))
                snp_run = self.root / ("snp-mismatch-" + alignment)
                result = execute_workflow("snp-call", snp_run, env=os.environ.copy(), mode="bam",
                                          panel=str(self.snp), reference=str(self.reference),
                                          bam=str(inputs[0]), pileup=None)
                self.assertNotEqual(result.returncode, 0)
                self.assertRegex(result.stdout + result.stderr, r"MD5 \(M5\).*chr1")
                self.assertFalse((snp_run / "output" / "SNPcall_output.txt").exists())
