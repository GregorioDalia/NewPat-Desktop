"""DNP acquisition must reproduce a scan of the current BAMs, regardless of external sidecars."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from newpat_scientific import dnp_pileup
from newpat_scientific.dnp_pileup import generate_pileup
from newpat_scientific.errors import ValidationError
from newpat_scientific.scratch import existing_alignment_index, prepare_alignment_index, shared_input_indexes
from newpat_scientific.settings import settings_context

from native_engine_helpers import execute_workflow
from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON
from test_native_r_edge_cases import HELPERS, table


def samtools(*args):
    return subprocess.run(["samtools", *map(str, args)], check=True, capture_output=True).stdout


def write_chimeric_fixture(root, contigs=("chr2", "chr1")):
    """One template has a supplementary R1 on the contig preceding its primary pair."""
    prefix = ("GGTTTGTGCACAGATTCACTTCCTCCCCATACTGTTCAAGTTATAAGAAGTAGTATGATACAGTATTAAACCGCTAGTGTC"
              "CCCGAGACTCCAGCCCCTACATCTTAGTGTCACCCCAGGCACATCCCCAAGCTATGGCCGCAGTATCCGTCCAGCGACTCTT"
              "ACGGGTGTAGTCACATCGAACTGATAAAGAAAGGAGTAGCAGGTAGGCGTATTGGTGATTGCGTCGTGATAACAAACGA")
    sequence = prefix + "A" * 1_000_100
    reference = root / "chimeric.fa"
    reference.write_text("".join(f">{name}\n{sequence}\n" for name in contigs))
    samtools("faidx", reference)
    supplementary, primary = contigs
    r1 = prefix[50:65] + prefix[17:102]
    r2 = prefix[29:104]
    # The first 15 R1 bases map to the first contig, the remaining 85 to
    # the second. Its primary mate and all mate coordinates remain unchanged.
    sam = root / "chimeric.sam"
    sam.write_text("@HD\tVN:1.6\tSO:coordinate\n"
                   + "".join(f"@SQ\tSN:{c}\tLN:{len(sequence)}\n" for c in contigs)
                   + f"template\t2147\t{supplementary}\t51\t60\t15M85S\t{primary}\t30\t0\t"
                     f"{r1}\t{'I' * len(r1)}\tSA:Z:{primary},18,+,15S85M,60,0;\n"
                     f"template\t99\t{primary}\t18\t60\t15S85M\t=\t30\t87\t{r1}\t{'I' * len(r1)}\t"
                     f"SA:Z:{supplementary},51,+,15M85S,60,0;\n"
                     f"template\t147\t{primary}\t30\t60\t75M\t=\t18\t-87\t{r2}\t{'I' * len(r2)}\n")
    bam = root / "sample_0001.bam"
    samtools("view", "--no-PG", "-b", "-o", bam, sam)
    return bam, reference, prefix


@unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
class NativeDnpIndexes(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="newpat-index-")))
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        # Dictionary order differs from lexical order. Reads span two disjoint BED
        # windows per contig; the two long contigs also qualify for bounded -r I/O.
        self.contigs = ("chr2", "chr1")
        self.sequence = "ACGT" * 250_100
        self.reference = self.inputs / "reference.fa"
        self.reference.write_text("".join(f">{name}\n{self.sequence}\n" for name in self.contigs))
        samtools("faidx", self.reference)
        self.panel = self.inputs / "panel.tsv"
        self.panel.write_text("".join(f"{name}\t{pos}\t{pos + 1}\tAC\tGT\n"
                                      for name in self.contigs for pos in (41, 61)))
        self.bed = self.inputs / "targets.bed"
        self.bed.write_text("".join(f"{name}\t{pos - 2}\t{pos + 2}\n"
                                    for name in self.contigs for pos in (41, 61)))
        self.bams = [self.inputs / f"sample_{i:04d}.bam" for i in (1, 2)]
        self.indexes = {}
        for sample, bam in enumerate(self.bams):
            self.write_bam(bam, sample, self.contigs[:1])
            samtools("index", bam)
            bai = Path(str(bam) + ".bai")
            stale = bai.read_bytes()
            self.write_bam(bam, sample, self.contigs)
            # Demonstrate the failure independently of NewPat: a successful
            # regional query using the old readable BAI silently loses chr1.
            self.assertEqual(samtools("view", "-c", bam, "chr1").strip(), b"0")
            self.assertEqual(samtools("view", "-c", bam).strip(), b"20")
            bai.unlink()
            samtools("index", bam)
            self.indexes[bam] = (bai.read_bytes(), stale)
            bai.unlink()

    def write_bam(self, bam, sample, contigs, depth=10):
        sam = self.root / "fixture.sam"
        header = "@HD\tVN:1.6\tSO:coordinate\n" + "".join(
            f"@SQ\tSN:{c}\tLN:{len(self.sequence)}\n" for c in self.contigs)
        reads = []
        for i, contig in enumerate(contigs):
            sequence = list(self.sequence[19:99])
            if i != sample:
                for pos in (41, 61):
                    sequence[pos - 20:pos - 18] = "GT"
            for j in range(depth):
                reads.append(f"{sample}_{contig}_{j}\t0\t{contig}\t20\t60\t80M\t*\t0\t0\t"
                             f"{''.join(sequence)}\t{'I' * 80}\n")
        sam.write_text(header + "".join(reads))
        samtools("view", "--no-PG", "-b", "-o", bam, sam)

    def test_private_bai_rejects_bad_interior_bgzf_crc_with_and_without_threads(self):
        bam = self.inputs / "blocks.bam"
        self.write_bam(bam, 0, self.contigs, depth=2048)
        lengths = dict.fromkeys(self.contigs, len(self.sequence))
        clean = bam.read_bytes()
        # BSIZE in each BGZF header includes the footer and is stored minus one.
        ends = []
        start = 0
        while start < len(clean):
            self.assertEqual(clean[start+12:start+14], b"BC")
            start += int.from_bytes(clean[start+16:start+18], "little") + 1
            ends.append(start)
        self.assertEqual(start, len(clean))
        self.assertGreater(len(ends), 4)
        damaged = bytearray(clean)
        damaged[ends[len(ends) // 2] - 8] ^= 1  # Change only the CRC, leaving header and EOF intact.
        samtools("index", bam)
        expected = Path(str(bam) + ".bai").read_bytes()

        def run(command):
            return subprocess.run(command, capture_output=True, timeout=30).returncode

        for threads in (0, 2):
            with self.subTest(extra_threads=threads), shared_input_indexes(self.root):
                bam.write_bytes(damaged)
                samtools("quickcheck", bam)
                with self.assertRaises(ValidationError):
                    prepare_alignment_index(bam, lengths, run, extra_threads=threads)
                with existing_alignment_index(bam) as partial:
                    self.assertIsNone(partial)
                bam.write_bytes(clean)
                index = prepare_alignment_index(bam, lengths, run, extra_threads=threads)
                self.assertEqual(index["action"], "generated")
                self.assertEqual(Path(index["path"]).read_bytes(), expected)

    def set_indexes(self, states):
        for bam, state in zip(self.bams, states, strict=True):
            bai = Path(str(bam) + ".bai")
            if state == "missing":
                bai.unlink(missing_ok=True)
                continue
            current, stale = self.indexes[bam]
            data = stale if state.startswith("stale") else b"invalid index" if state == "corrupt" else current
            bai.write_bytes(data)
            offset = {"older": -10, "stale-equal": 0}.get(state, 10)
            stamp = bam.stat().st_mtime_ns + offset * 10**9
            os.utime(bai, ns=(stamp, stamp))

    def input_snapshot(self):
        return {p.name: (hashlib.sha256(p.read_bytes()).digest(), p.stat().st_mtime_ns)
                for p in self.inputs.iterdir()}

    def sequential_oracle(self, *settings):
        # Called before any index is installed, using a BED and no region query.
        return samtools("mpileup", "-l", self.bed, "-f", self.reference, "--output-QNAME",
                        "--no-output-ins", "--no-output-del", "--no-output-ends", *settings, *self.bams)

    def acquire(self, name, budget, settings):
        folder = self.root / name
        folder.mkdir()
        bamlist = folder / "inputs.txt"
        bamlist.write_text("".join(f"{bam}\n" for bam in self.bams))
        with settings_context("dnp-call", settings, folder):
            result = generate_pileup(bamlist, self.bed, self.reference, folder / "result",
                                     folder, folder / "evidence.json", budget=budget)
        return (folder / "result").read_bytes(), result

    def _separate_pileups(self, folder, *, workers=8, excluded_flags=3844, **budget):
        folder.mkdir()
        bamlist = folder / "samples.list"
        bamlist.write_text("".join(f"{bam}\n" for bam in self.bams))
        with settings_context("dnp-call", {"max_depth": 3, "excluded_flags": excluded_flags}, folder):
            report = generate_pileup(bamlist, self.bed, self.reference, folder / "pileups", folder,
                                     folder / "evidence.json", budget={"mode": "auto", "workers": workers, **budget},
                                     per_sample=True)
        for sample, bam in zip(report["samples"], self.bams, strict=True):
            expected = samtools("mpileup", "-l", self.bed, "-f", self.reference, *dnp_pileup.MPILEUP_OPTIONS,
                                "-d", "3", bam)
            self.assertEqual((folder / "pileups" / sample["pileup"]).read_bytes(), expected)
        return report

    def test_independent_regional_pileups_use_one_pool_and_new_private_indexes_each_run(self):
        # A late empty fragment and the opposite BED/dictionary orders must not
        # shift rows or transfer columns between samples.
        self.write_bam(self.bams[1], 1, self.contigs[:1])
        self.bed.write_text("chr1\t39\t43\nchr2\t39\t43\nchr2\t59\t63\n")
        self.set_indexes(("stale-newer", "corrupt"))
        empty = self.inputs / "empty.bam"
        self.write_bam(empty, 2, ())
        self.bams.append(empty)
        before = self.input_snapshot()
        for iteration in range(2):
            folder = self.root / str(iteration)
            with shared_input_indexes(self.root), patch.object(dnp_pileup, "_SCAN_MIN_BYTES", 0), \
                    patch.object(dnp_pileup, "select_for_scan", side_effect=AssertionError("unexpected projection")):
                report = self._separate_pileups(folder)
            self.assertEqual(self.input_snapshot(), before)
            self.assertEqual(report["strategy"], "indexed-chromosomes")
            self.assertEqual(report["index_access"], "private-alignment-index")
            self.assertEqual(report["staged_bytes"], 0)
            self.assertFalse(report["external_indexes_used"])
            self.assertEqual([s["alignment_index"]["action"] for s in report["samples"]], ["generated"] * 3)
            self.assertEqual(report["parallel"]["workers"], 3)
            self.assertEqual(report["parallel"]["tasks"], 6)
            self.assertGreaterEqual(report["assembly_seconds"], 0)
            self.assertEqual(report["assembly_bytes"], sum(s["pileup_bytes"] for s in report["samples"]))
            self.assertLessEqual(report["parallel"]["observed_max_processes"], 3)
            tasks = [p for p in report["processes"] if p["stage"] == "mpileup-chromosome"]
            self.assertEqual([(t["sample_id"], t["contig"]) for t in tasks],
                             [(bam.stem, c) for c in self.contigs for bam in self.bams])
            self.assertTrue(all(t["region"].startswith("{" + t["contig"] + "}:") for t in tasks))
            self.assertFalse(list(folder.glob("indexed-*")))

    def test_regional_batch_assembly_is_atomic_even_after_one_complete_output(self):
        original = dnp_pileup._assemble_fragments

        def fail_second(tasks, output, cancellation, document, *, maps=None):
            if output.name.endswith("0002.pileup"):
                raise OSError("second sample failed")
            original(tasks, output, cancellation, document, maps=maps)

        folder = self.root / "failed"
        with shared_input_indexes(self.root), patch.object(dnp_pileup, "_SCAN_MIN_BYTES", 0), \
                patch.object(dnp_pileup, "_assemble_fragments", side_effect=fail_second), \
                self.assertRaisesRegex(OSError, "second sample failed"):
            self._separate_pileups(folder)
        self.assertEqual(json.loads((folder / "evidence.json").read_text())["status"], "failed")
        self.assertFalse((folder / "pileups").exists())
        self.assertFalse(list(folder.glob(".pileups-*")))
        self.assertFalse(list(folder.glob("indexed-*")))

    def test_inconclusive_depth_disables_regional_pool_for_every_sample(self):
        with shared_input_indexes(self.root), patch.object(dnp_pileup, "_SCAN_MIN_BYTES", 0), \
                patch.object(dnp_pileup, "_sample_depth_evidence", return_value=("index-counts-unavailable", None)):
            report = self._separate_pileups(self.root / "unsafe-depth", verify_depth_limit=8000)
        self.assertEqual(report["regional_fallback"], "depth-budget")
        self.assertEqual(report["index_access"], "sequential-scan")
        self.assertEqual(report["parallel"]["workers"], 1)
        self.assertFalse(any(p["stage"] in ("mpileup-chromosome", "scan-targets") for p in report["processes"]))

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("prlimit"), "Linux file limit required")
    def test_bounded_sample_scans_reuse_only_private_indexes_and_retry_the_full_batch(self):
        # A single target contig still needs the bounded scan path. Both BED
        # windows intersect each read on the contig absent from the newer BAI.
        self.bed.write_text("chr1\t39\t43\nchr1\t59\t63\n")
        expected = [samtools("mpileup", "-l", self.bed, "-f", self.reference, *dnp_pileup.MPILEUP_OPTIONS,
                             "-d", "3", bam) for bam in self.bams]
        self.set_indexes(("stale-newer", "corrupt"))
        before = self.input_snapshot()
        bamlist = self.root / "samples.list"
        bamlist.write_text("".join(f"{bam}\n" for bam in self.bams))
        with shared_input_indexes(self.root), patch.object(dnp_pileup, "_SCAN_MIN_BYTES", 0):
            for mode, limits in (("auto", [65536, 65536]), ("serial", [65536, 64])):
                folder = self.root / mode
                folder.mkdir()
                output = folder / "pileups"
                with settings_context("dnp-call", {"max_depth": 3}, folder), \
                        patch.object(dnp_pileup, "_selection_limit", side_effect=limits):
                    report = generate_pileup(bamlist, self.bed, self.reference, output, folder,
                                             folder / "evidence.json", budget={"mode": mode, "workers": 2},
                                             per_sample=True)
                self.assertEqual([(output / sample["pileup"]).read_bytes() for sample in report["samples"]], expected)
                self.assertEqual(self.input_snapshot(), before)
                self.assertFalse(report["external_indexes_used"])
                self.assertFalse(list(folder.glob("indexed-*")))
                self.assertEqual(len([r for r in report["processes"] if r["stage"] == "scan-targets"]), 2)
                actions = [item["alignment_index"]["action"] for item in report["samples"]]
                if mode == "auto":
                    self.assertEqual(actions, ["generated", "generated"])
                    self.assertEqual(report["index_worker_limit"], 2)
                    self.assertEqual(report["index_access"], "private-target-scan")
                    self.assertNotIn("selection_fallback", report)
                else:
                    self.assertEqual(actions, ["reused", "reused"])
                    self.assertNotIn("index_worker_limit", report)
                    self.assertEqual(report["parallel"]["observed_max_processes"], 1)
                    self.assertEqual(report["index_access"], "sequential-scan")
                    self.assertTrue(report["selection_fallback"])

    def test_each_sample_pileup_matches_its_own_samtools_scan_with_partial_and_empty_coverage(self):
        self.write_bam(self.bams[1], 1, self.contigs[:1])
        self.set_indexes(("stale-newer", "corrupt"))
        empty = self.inputs / "empty reads.cram"
        self.write_bam(self.root / "empty.bam", 2, ())
        samtools("view", "-C", "-T", self.reference, "-o", empty, self.root / "empty.bam")
        samples = [self.bams[1], empty, self.bams[0]]
        bamlist = self.inputs / "samples.list"
        bamlist.write_text("".join(f"{bam}\n" for bam in samples))
        for mode, workers in (("serial", 1), ("auto", 2)):
            folder = self.root / f"separate-{mode}"
            folder.mkdir()
            output = folder / "pileups"
            with settings_context("dnp-call", {"max_depth": 3}, folder):
                result = generate_pileup(bamlist, self.bed, self.reference, output, folder,
                                         folder / "evidence.json", budget={"mode": mode, "workers": workers},
                                         per_sample=True)
            self.assertEqual(result["parallel"]["workers"], workers)
            self.assertFalse(result["external_indexes_used"])
            self.assertEqual(result["index_access"], "sequential-scan")
            self.assertEqual(result["strategy"], "per-sample")
            self.assertEqual(len(result["samples"]), 3)
            for i, (bam, item) in enumerate(zip(samples, result["samples"], strict=True), 1):
                expected = samtools("mpileup", "-l", self.bed, "-f", self.reference, "--output-QNAME",
                                    "--no-output-ins", "--no-output-del", "--no-output-ends", "-d", "3", bam)
                self.assertEqual(item["pileup"], f"sample-{i:04d}.pileup")
                actual = (output / item["pileup"]).read_bytes()
                self.assertEqual(actual, expected)
                rows = [line.split(b"\t") for line in actual.splitlines()]
                self.assertTrue(all(len(row) == 7 for row in rows))
                contigs = {row[0].decode() for row in rows}
                self.assertEqual(contigs, ({"chr2"}, set(), set(self.contigs))[i-1])

    def test_external_indexes_preserve_exact_joint_pileup_and_worker_budget(self):
        baseline = self.sequential_oracle("-d", "0")
        self.assertTrue(baseline)
        layouts = (("current", "current"), ("older", "older"), ("stale-equal", "current"),
                   ("stale-newer", "current"), ("corrupt", "current"), ("missing", "missing"),
                   ("stale-newer", "missing"))
        for mode, workers in (("serial", 1), ("auto", 2), ("unbudgeted", 1)):
            for states in layouts:
                with self.subTest(mode=mode, indexes=states):
                    self.set_indexes(states)
                    before = self.input_snapshot()
                    budget = None if mode == "unbudgeted" else dict(
                        mode=mode, workers=workers, verify_depth_limit=8000,
                        acquisition_pool_budget_mib=512, memory_per_worker_mib=128)
                    pileup, result = self.acquire(f"{mode}-{'-'.join(states)}", budget, {})
                    self.assertEqual(pileup, baseline)
                    self.assertEqual(self.input_snapshot(), before)
                    if budget:
                        self.assertEqual(result["parallel"]["workers"], workers)
                    self.assertFalse(result["external_indexes_used"])
                    self.assertEqual(result["index_access"],
                                     "private-target-index" if workers == 2 else "sequential-scan")
                    if workers == 2:
                        regions = [p.get("region") for p in result["processes"] if p["stage"] == "mpileup-chromosome"]
                        self.assertEqual(regions, ["{chr2}:40-63", "{chr1}:40-63"])

    def test_direct_joint_acquisition_binds_each_bam_and_depth_probe_to_its_own_index(self):
        expected = self.sequential_oracle("-d", "0")
        self.set_indexes(("stale-newer", "corrupt"))
        for bam in self.bams:
            Path(str(bam) + ".csi").write_bytes(b"invalid index")
        before = self.input_snapshot()
        with shared_input_indexes(self.root), patch.object(
                dnp_pileup, "_stage_target_bam", side_effect=AssertionError("unexpected projection")):
            for limit, reason in ((8000, "indexed-chromosomes"), (1, "depth-budget")):
                budget = dict(mode="auto", workers=2, verify_depth_limit=limit)
                actual, result = self.acquire(f"managed-{limit}", budget, {})
                self.assertEqual(actual, expected)
                self.assertEqual(result["index_access"],
                                 "private-alignment-index" if limit == 8000 else "sequential-scan")
                self.assertEqual(result["parallel"]["reason"], reason)
                self.assertFalse(result["external_indexes_used"])
                self.assertEqual(result["staged_bytes"], 0)
                self.assertNotIn("scan-targets", [r["stage"] for r in result["processes"]])
                for sample in result["samples"]:
                    self.assertEqual(sample["alignment_index"]["action"], "generated" if limit == 8000 else "reused")
                    if limit == 8000:
                        self.assertEqual(sample["depth_evidence"]["upper_bound"], 20)
        self.assertEqual(before, self.input_snapshot())

    def test_partitioned_dnp_check_covers_only_matching_snp_windows_in_one_run(self):
        from newpat_scientific.snp import _acquire_pileup

        expected = self.sequential_oracle("-d", "0")
        sub = self.root / "subset.bed"
        sub.write_text("chr1\t39\t42\nchr2\t39\t42\n")
        bam = self.bams[0]
        self.set_indexes(("stale-newer", "corrupt"))
        before = self.input_snapshot()

        def run_snp(label, index, panel, extra=()):
            folder = self.root / label
            folder.mkdir()
            output = folder / "result"
            options = ["-f", str(self.reference), "-l", str(panel), "--output-QNAME", "-d", "0",
                       *([] if "--ff" in extra else ["--ff", "3844"]), *extra, str(bam)]
            plan = {"workers": 2, "reason": "planning", "observed_max_processes": 0, "pool_rss_limit_mib": 512}
            doc = {"alignment_index": index, "processes": [], "parallel": plan, "contigs": self.contigs}
            _acquire_pileup(["samtools", "mpileup", *options], output, dnp_pileup.Cancellation(),
                            doc, folder / "evidence.json")
            self.assertEqual(output.read_bytes(), samtools("mpileup", *options))
            self.assertEqual(doc["staged_bytes"], 0)
            self.assertEqual(doc["index_access"], "private-alignment-index")
            return doc

        def scans(doc):
            return [p for p in doc["processes"] if p["stage"] == "overlap-check"]

        with patch.object(dnp_pileup, "_SCAN_MIN_BYTES", 0), shared_input_indexes(self.root):
            actual, result = self.acquire("paired", {"mode": "auto", "workers": 2}, {})
            self.assertEqual(actual, expected)
            self.assertEqual(len(scans(result)), 4)
            self.assertEqual(result["staged_bytes"], 0)
            index = result["samples"][0]["alignment_index"]
            proofs = {p["overlap_proof"] for p in scans(result) if p["overlap_index_path"] == index["path"]}
            self.assertEqual(len(proofs), 1)
            covered = run_snp("covered", index, sub)
            self.assertIn(covered["overlap_proof"], proofs)
            self.assertEqual(scans(covered), [])
            for label, flags in (("mapq", ["-q", "1"]), ("include", ["-A"]), ("flags", ["--ff", "1796"])):
                doc = run_snp(label, index, sub, flags)
                self.assertNotIn("overlap_proof", doc)
                self.assertEqual(len(scans(doc)), 2)
            sub.write_text("chr1\t39\t42\nchr2\t39\t44\n")
            outside = run_snp("outside", index, sub)
            self.assertNotIn("overlap_proof", outside)
            self.assertEqual(len(scans(outside)), 2)
        self.assertFalse(Path(index["path"]).parent.exists())
        self.assertEqual(before, self.input_snapshot())

    def test_private_overlap_evidence_crosses_processes_but_not_filters_or_experiments(self):
        from newpat_scientific.snp import prepare_snp

        bam, self.reference, _ = write_chimeric_fixture(self.inputs)
        self.bams = [bam]
        self.panel.write_text("chr\tpos\tref\talt\nchr2\t61\tC\tA\nchr1\t41\tT\tA\n")
        # DNP masks the supplementary alignment on chr2. With the old mask
        # the same template changes overlap handling on chr1, even in a subset.
        masked = {"excluded_flags": 3844}
        expected = self.sequential_oracle("-d", "0", "--ff", "3844")
        before = self.input_snapshot()

        def acquire_snp(name, settings, flags):
            work = self.root / name
            prep = prepare_snp(dict(schema_version=1, workflow="snp-call", mode="bam", bam=str(bam),
                                    reference=str(self.reference), panel=str(self.panel), pileup=None,
                                    work_dir=str(work), out_dir=str(self.root / (name + "-out")),
                                    scientific_settings=settings))
            code, command = prep.plan_acquisition(
                lambda argv: subprocess.run(argv, capture_output=True, timeout=30).returncode, work)
            self.assertEqual(code, 0)
            metadata = work / "snp-acquisition.json"
            plan = json.loads(metadata.read_bytes())
            self.assertEqual(plan["alignment_index"]["action"], "reused")
            # Fix the grant independently of host limits. Let the real SNP
            # supervisor in a fresh interpreter resolve the DNP evidence.
            plan["parallel"]["budget"] = dict(mode="auto", workers=2, memory_budget_mib=2048)
            metadata.write_text(json.dumps(plan))
            run = subprocess.run(command, cwd=work, capture_output=True, timeout=30,
                                 env=dict(os.environ, PYTHONPATH=str(HELPERS.parent)))
            self.assertEqual(run.returncode, 0, run.stderr)
            actual = prep.generated_pileup.read_bytes()
            self.assertEqual(actual, samtools("mpileup", "-f", self.reference, "-l", work / "snp_regions.bed",
                                              "--output-QNAME", "--no-output-ins", "--no-output-del",
                                              "--no-output-ends", "-d", "0", *flags, bam))
            completed = json.loads(metadata.read_bytes())
            self.assertEqual(completed["staged_bytes"], 0)
            self.assertFalse(completed["external_indexes_used"])
            return actual, completed

        proofs = set()
        with patch.dict(os.environ, NEWPAT_EXECUTION_MODE="auto", NEWPAT_MAX_WORKERS="2", NEWPAT_PARALLEL_CHILD="0"):
            for attempt in ("first", "second"):
                with shared_input_indexes(self.root), patch.object(dnp_pileup, "_SCAN_MIN_BYTES", 0):
                    actual, dnp = self.acquire(attempt, {"mode": "auto", "workers": 2}, masked)
                    self.assertEqual(actual, expected)
                    index = dnp["samples"][0]["alignment_index"]
                    self.assertEqual(index["action"], "generated")
                    counts = [p for p in dnp["processes"] if p["stage"] == "overlap-check"]
                    self.assertEqual([p["potential_overlap_records"] for p in counts], [0, 0])
                    filtered, covered = acquire_snp(attempt + "-masked", masked, ["--ff", "3844"])
                    self.assertIn(b"chr1\t41\tT\t1\t", filtered)
                    self.assertEqual(covered["strategy"], "indexed-chromosomes")
                    self.assertEqual({p["overlap_proof"] for p in counts}, {covered["overlap_proof"]})
                    self.assertNotIn("overlap-check", [p["stage"] for p in covered["processes"]])
                    proofs.add(covered["overlap_proof"])
                    old, unsafe = acquire_snp(attempt + "-old", {"excluded_flags": 1796}, [])
                    self.assertIn(b"chr1\t41\tT\t2\t", old)
                    self.assertNotIn("overlap_proof", unsafe)
                    self.assertEqual(unsafe["parallel"]["reason"], "paired-read-overlap")
                    self.assertEqual(unsafe["index_access"], "sequential-scan")
                    self.assertEqual([p["stage"] for p in unsafe["processes"]],
                                     ["overlap-check", "mpileup-sequential"])
                self.assertFalse(Path(index["path"]).parent.exists())
        self.assertEqual(len(proofs), 2)
        self.assertEqual(before, self.input_snapshot())

    def test_late_positive_partition_keeps_multisample_pileup_in_one_ordered_scan(self):
        risky, self.reference, _ = write_chimeric_fixture(self.inputs)
        safe = self.bams[1]
        samtools("view", "--no-PG", "-b", "-F", "2048", "-o", safe, risky)
        self.bams = [safe, risky]
        # Inspect the risky contig last, in the second sample only. The output
        # must still follow BAM dictionary order (chr2, chr1), not BED order.
        self.bed.write_text("chr1\t39\t43\nchr2\t59\t63\n")
        expected = self.sequential_oracle("-d", "0")
        with shared_input_indexes(self.root), patch.object(dnp_pileup, "_SCAN_MIN_BYTES", 0):
            actual, result = self.acquire("mixed", {"mode": "auto", "workers": 2}, {"excluded_flags": 1796})
            self.assertEqual(actual, expected)
            self.assertEqual(result["parallel"]["reason"], "paired-read-overlap")
            self.assertEqual(result["index_access"], "sequential-scan")
            self.assertEqual([p["stage"] for p in result["processes"] if p["stage"].startswith("mpileup")],
                             ["mpileup"])
            scans = [p for p in result["processes"] if p["stage"] == "overlap-check"]
            self.assertEqual([p["potential_overlap_records"] for p in scans if p["sample_id"] == safe.stem], [0, 0])
            unsafe = [p for p in scans if p["sample_id"] == risky.stem]
            self.assertEqual([p["potential_overlap_records"] for p in unsafe], [0, 1])
            self.assertFalse(any("overlap_proof" in p for p in unsafe))
            self.assertFalse(Path(result["samples"][1]["alignment_index"]["path"]).with_suffix(".overlap").exists())

            separate = self._separate_pileups(self.root / "mixed-independent", excluded_flags=1796)
            self.assertEqual(separate["regional_fallback"], "paired-read-overlap")
            self.assertEqual(separate["index_access"], "sequential-scan")
            self.assertEqual([p["stage"] for p in separate["processes"] if p["stage"].startswith("mpileup")],
                             ["mpileup-sample"] * 2)

    def test_target_projection_preserves_gapped_reads_overlap_handling_and_depth_caps(self):
        # The input contains a pair overlapping both loci, a deletion at a
        # target, and a spliced read skipping a target. BED filtering may drop
        # off-target reads but must preserve the order and CIGAR of retained reads.
        bam = self.bams[0]
        self.bams = [bam]
        sam = self.root / "gapped.sam"
        header = samtools("view", "-H", "--no-PG", bam).decode()
        with sam.open("w") as stream:
            stream.write(header)
            for c in self.contigs:
                def read(name, pos, cigar, seq, flag=0, mate=None, template_length=0):
                    stream.write(f"{c}_{name}\t{flag}\t{c}\t{pos}\t60\t{cigar}\t{'=' if mate else '*'}\t"
                                 f"{mate or 0}\t{template_length}\t{seq}\t{'I' * len(seq)}\n")

                read("off-target", 16, "23M", self.sequence[15:38])
                read("mates", 18, "65M", self.sequence[17:82], 99, 30, 77)
                read("deletion", 23, "14M7D48M", self.sequence[22:36] + self.sequence[43:91])
                read("splice", 28, "14M28N30M", self.sequence[27:41] + self.sequence[69:99])
                read("mates", 30, "65M", self.sequence[29:94], 147, 18, -77)
        samtools("view", "--no-PG", "-b", "-o", bam, sam)
        for label, flags, settings in (
                ("default", ["-d", "0"], {}),
                ("overlap-included", ["-d", "0", "-B", "-Q", "0", "-x"],
                 {"baq": False, "min_base_quality": 0, "count_overlaps": True}),
                ("depth-limited", ["-d", "2"], {"max_depth": 2})):
            with self.subTest(profile=label):
                expected = self.sequential_oracle(*flags)
                self.assertIn(b"mates", expected)
                if label == "overlap-included":
                    self.assertIn(b"deletion", expected)
                    self.assertIn(b"splice", expected)
                    self.assertNotIn(b"off-target", expected)
                budget = {"mode": "auto", "workers": 2}
                actual, result = self.acquire(label, budget, settings)
                self.assertEqual(result["index_access"], "private-target-index")
                self.assertEqual(actual, expected)
                with shared_input_indexes(self.root):
                    direct, report = self.acquire(label + "-direct", budget, settings)
                self.assertEqual(report["index_access"], "private-alignment-index")
                self.assertEqual(report["staged_bytes"], 0)
                self.assertEqual(direct, expected)

    def test_chimeric_template_preserves_sequential_overlap_counts_and_caller_result(self):
        inputs = self.root / "chimeric"
        inputs.mkdir()
        bam, self.reference, sequence = write_chimeric_fixture(inputs, self.contigs)
        self.bams = [bam]
        self.panel = inputs / "panel.tsv"
        with self.panel.open("w") as stream:
            for c in self.contigs:
                for pos in (41, 61):
                    ref = sequence[pos - 1:pos + 1]
                    stream.write(f"{c}\t{pos}\t{pos + 1}\t{ref}\t{'AC' if ref == 'GT' else 'GT'}\n")

        expected = self.sequential_oracle("-d", "0")
        expected_depth = {(r[0], int(r[1])): int(r[3]) for r in
                          (line.split("\t") for line in expected.decode().splitlines())}
        self.assertEqual(expected_depth[("chr1", 41)], 2)
        for label, flags, settings, workers in (
                ("suppress-overlaps", ["-d", "0"], {"excluded_flags": 1796}, 1),
                ("count-overlaps", ["-d", "0", "-x"], {"count_overlaps": True, "excluded_flags": 1796}, 2),
                ("exclude-nonprimary", ["-d", "0", "--ff", "3844"], {}, 2)):
            with self.subTest(profile=label):
                actual, result = self.acquire(label, {"mode": "auto", "workers": 2}, settings)
                self.assertEqual(actual, self.sequential_oracle(*flags))
                with shared_input_indexes(self.root), patch.object(dnp_pileup, "_SCAN_MIN_BYTES", 0):
                    direct, report = self.acquire(label + "-direct", {"mode": "auto", "workers": 2}, settings)
                self.assertEqual(direct, actual)
                self.assertEqual(report["parallel"]["reason"], result["parallel"]["reason"])
                self.assertEqual(report["index_access"], "private-alignment-index" if workers == 2 else "sequential-scan")
                self.assertEqual(report["staged_bytes"], 0)
                self.assertEqual(result["parallel"]["workers"], workers)
                if workers == 1:
                    self.assertEqual(result["index_access"], "private-target-scan")
                    self.assertEqual(result["parallel"]["reason"], "paired-read-overlap")

        # The historical mask retains the ambiguity. Both execution modes
        # must exclude that marker and retain all other results identically.
        outcomes = []
        for mode in ("serial", "auto"):
            folder = self.root / f"caller-{mode}"
            run = execute_workflow(
                "dnp-call", folder, panel=str(self.panel), reference=str(self.reference),
                scientific_settings={"excluded_flags": 1796},
                samples=[{"sample_id": bam.stem, "path": str(bam)}], parallel=mode == "auto", execution_mode=mode,
                env=dict(os.environ, NEWPAT_DNP_KEEP_PILEUP="1", NEWPAT_MAX_WORKERS="2"))
            self.assertEqual((folder / "mpileup.txt").read_bytes(), expected, mode)
            output = folder / "output" / "individual_outputs" / f"full_output_{bam.stem}.txt"
            self.assertEqual(run.returncode, 0, run.stderr)
            events = (folder / "output/read_identity.tsv").read_bytes()
            self.assertIn(b"repeated_qname\texclude_marker", events)
            outcomes.append((events, output.read_bytes()))
        self.assertEqual(outcomes[0], outcomes[1])

    def test_multisegment_primary_templates_keep_sequential_overlap_counts(self):
        # SAM v1 permits interior segments (READ1 and READ2) or unknown
        # segment order (neither). Every record here is a primary alignment.
        bam = self.bams[0]
        self.bams = [bam]
        header = samtools("view", "-H", "--no-PG", bam).decode()
        sam = self.root / "multisegment.sam"
        for label, middle in (("ordered", 0xC0), ("unknown", 0)):
            with self.subTest(ordering=label):
                with sam.open("w") as stream:
                    stream.write(header)
                    for flag, contig, pos, next_contig, next_pos in (
                            (67, "chr2", 51, "chr1", 18), (middle | 35, "chr1", 18, "=", 30),
                            (middle | 19, "chr1", 30, "=", 35), (131, "chr1", 35, "chr2", 51)):
                        seq = self.sequence[pos - 1:pos + 64]
                        stream.write(f"linked\t{flag}\t{contig}\t{pos}\t60\t65M\t{next_contig}\t"
                                     f"{next_pos}\t0\t{seq}\t{'I' * len(seq)}\n")
                samtools("view", "--no-PG", "-b", "-o", bam, sam)
                expected = self.sequential_oracle("-d", "0", "-B", "--ff", "3844")
                self.assertIn(b"chr1\t41\tA\t3\t", expected)
                actual, result = self.acquire(label, {"mode": "auto", "workers": 2},
                                              {"baq": False, "excluded_flags": 3844})
                self.assertEqual(actual, expected)
                self.assertEqual(result["index_access"], "private-target-scan")
                self.assertEqual(result["parallel"]["reason"], "paired-read-overlap")

    def _fixed_capacity_helper(self):
        helper = self.root / "capacity.R"
        helper.write_text(
            'source(Sys.getenv("NEWPAT_TEST_PARALLEL_SOURCE"))\n'
            'capacity <- newpat_parallel_capacity()\n'
            'capacity$cpu_limit <- capacity$worker_ceiling <- 12L\n'
            'capacity$memory_capacity_mib <- 65536L\n'
            'capacity$memory_budget_mib <- floor(0.8 * capacity$memory_capacity_mib)\n'
            '.newpat_parallel_capacity_cache$value <- capacity\n')
        return helper

    def test_managed_multisample_chromosomes_match_serial_tables_pileups_and_genotypes(self):
        # Uncompressed off-panel reads reach the real size threshold without
        # turning this native integration check into a large pileup benchmark.
        padding = "A" * 4096
        sam = self.root / "with-padding.sam"
        for bam in self.bams:
            sam.write_bytes(samtools("view", "-h", "--no-PG", bam))
            with sam.open("a") as out:
                for i in range(4096):
                    out.write(f"off{i}\t0\tchr1\t700\t60\t4M\t*\t0\t0\tTACG\tIIII\tZZ:Z:{padding}\n")
            samtools("view", "-u", "-o", bam, sam)
            self.assertGreaterEqual(bam.stat().st_size, dnp_pileup._SCAN_MIN_BYTES)
        self.set_indexes(("stale-newer", "corrupt"))
        before = self.input_snapshot()
        helper = self._fixed_capacity_helper()
        outputs = []
        for mode in ("serial", "auto"):
            folder = self.root / mode
            run = execute_workflow(
                "dnp-call", folder, panel=str(self.panel), reference=str(self.reference),
                samples=[{"sample_id": b.stem, "path": str(b)} for b in self.bams],
                parallel=True, execution_mode=mode, parallel_helper=helper,
                env=dict(os.environ, NEWPAT_DNP_KEEP_PILEUP="1", NEWPAT_DNP_R_WORKERS="1",
                         NEWPAT_DNP_STREAM_INDEX="1",
                         NEWPAT_MAX_WORKERS="", NEWPAT_DNP_PILEUP_WORKERS="", NEWPAT_PARALLEL_CHILD="",
                         NEWPAT_TEST_PARALLEL_SOURCE=str(HELPERS / "parallel.R")))
            self.assertEqual(run.returncode, 0, run.stderr[-2000:] + run.stdout[-2000:])
            decision = json.loads((folder / "work/dnp-pileup.json").read_text())
            self.assertEqual([s["alignment_index"]["action"] for s in decision["samples"]], ["generated"] * 2)
            if os.getenv("NEWPAT_NATIVE_TEST_PAYLOAD_ROOT"):
                metrics = json.loads((folder / "work/dnp-blocks.json").read_text())
                self.assertEqual(metrics["index_stream_scans"], len(self.bams) if mode == "auto" else 0)
            if mode == "auto":
                self.assertEqual(decision["index_access"], "private-alignment-index")
                self.assertEqual(decision["staged_bytes"], 0)
                self.assertEqual(decision["parallel"]["tasks"], 4)
                self.assertNotIn("scan-targets", [p["stage"] for p in decision["processes"]])
            else:
                self.assertEqual(decision["parallel"]["workers"], 1)
            exports = [folder / "output/summary/output_AllGenotypes.txt"]
            for bam in self.bams:
                exports.append(folder / f"pileups/{bam.stem}.pileup")
                exports.append(folder / f"output/individual_outputs/full_output_{bam.stem}.txt")
            outputs.append([path.read_bytes() for path in exports])
            self.assertTrue(all(outputs[-1]))
            self.assertEqual(self.input_snapshot(), before)
        self.assertEqual(*outputs)

    def test_eight_chromosome_pileup_matches_serial_counts_and_genotypes(self):
        # Only the host capacity is synthetic. The native caller, scheduling,
        # private indexing, individual samtools processes and tables are real.
        self.contigs = tuple(f"chr{i}" for i in range(8, 0, -1))
        self.sequence = "ACGT" * 256
        self.reference.write_text("".join(f">{name}\n{self.sequence}\n" for name in self.contigs))
        samtools("faidx", self.reference)
        self.panel.write_text("".join(f"{name}\t{p}\t{p+1}\tAC\tGT\n"
                                     for name in self.contigs for p in (41, 61)))
        self.bed.write_text("".join(f"{name}\t{p-2}\t{p+2}\n"
                                   for name in self.contigs for p in (41, 61)))
        self.bams = self.bams[:1]
        bam = self.bams[0]
        self.write_bam(bam, 0, self.contigs, depth=1200)
        expected = self.sequential_oracle("-d", "80")
        helper = self._fixed_capacity_helper()
        tables = []
        for mode, workers in (("serial", 1), ("auto", len(self.contigs))):
            folder = self.root / mode
            run = execute_workflow(
                "dnp-call", folder, panel=str(self.panel), reference=str(self.reference),
                samples=[{"sample_id": bam.stem, "path": str(bam)}], scientific_settings={"max_depth": 80},
                parallel=True, execution_mode=mode, parallel_helper=helper,
                env=dict(os.environ, NEWPAT_DNP_KEEP_PILEUP="1", NEWPAT_DNP_R_WORKERS="1",
                         NEWPAT_MAX_WORKERS="", NEWPAT_DNP_PILEUP_WORKERS="", NEWPAT_PARALLEL_CHILD="",
                         NEWPAT_TEST_PARALLEL_SOURCE=str(HELPERS / "parallel.R")))
            self.assertEqual(run.returncode, 0, run.stderr[-2000:] + run.stdout[-2000:])
            decision = json.loads((folder / "work/dnp-pileup.json").read_text())
            self.assertEqual(decision["parallel"]["workers"], workers)
            if mode == "auto":
                self.assertEqual(decision["index_access"], "private-alignment-index")
                self.assertEqual(decision["staged_bytes"], 0)
                self.assertNotIn("scan-targets", [r["stage"] for r in decision["processes"]])
                operated = [p for p in decision["processes"] if p["stage"] == "mpileup-chromosome"]
                self.assertEqual([p["contig"] for p in operated], list(self.contigs))
                self.assertTrue(all(p["returncode"] == 0 for p in operated))
            self.assertEqual((folder / "mpileup.txt").read_bytes(), expected)
            output = folder / "output" / "individual_outputs" / f"full_output_{bam.stem}.txt"
            self.assertEqual(len(table(output)), 2 * len(self.contigs))
            tables.append(output.read_bytes())
        self.assertEqual(*tables)

    def test_disjoint_bam_cram_and_empty_sample_match_their_individual_calls(self):
        # The former joint pileup inserted "0 * * *" for an absent sample at a
        # locus covered by someone else. The legacy R parser counted the "*" as an indel.
        self.write_bam(self.bams[0], 0, self.contigs[:1])
        self.write_bam(self.bams[1], 1, self.contigs[1:])
        cram = self.bams[1].with_suffix(".cram")
        samtools("view", "-C", "-T", self.reference, "-o", cram, self.bams[1])
        empty = self.inputs / "sample_0003.bam"
        self.write_bam(empty, 0, [])
        inputs = [self.bams[0], cram, empty]
        records = [{"sample_id": path.stem, "path": str(path)} for path in inputs]
        serial_tables = []
        serial_pileups = []
        for mode in ("serial", "auto"):
            folder = self.root / ("disjoint-" + mode)
            run = execute_workflow("dnp-call", folder, panel=str(self.panel), reference=str(self.reference),
                                   samples=records, parallel=mode == "auto", execution_mode=mode,
                                   scientific_settings={"max_depth": 80, "baq": False}, env=dict(os.environ,
                                   NEWPAT_DNP_KEEP_PILEUP="1", NEWPAT_DNP_BLOCK_LOCI="1", NEWPAT_MAX_WORKERS="2"))
            self.assertEqual(run.returncode, 0, run.stderr[-2500:] + run.stdout[-1200:])
            self.assertFalse((folder / "mpileup.txt").exists())
            for i, path in enumerate(inputs):
                output = folder / "output/individual_outputs" / ("full_output_" + path.stem + ".txt")
                pileup = (folder / "pileups" / (path.stem + ".pileup")).read_bytes()
                if mode == "serial":
                    serial_tables.append(output.read_bytes())
                    serial_pileups.append(pileup)
                else:
                    self.assertEqual(output.read_bytes(), serial_tables[i])
                    self.assertEqual(pileup, serial_pileups[i])
                rows = table(output)
                self.assertEqual([(r["chr"], r["pos1"]) for r in rows],
                                 [(c, p) for c in sorted(self.contigs) for p in ("41", "61")])
                for row in rows:
                    if i < 2 and row["chr"] == self.contigs[i]:
                        self.assertEqual((row["total_count"], row["GT"]), ("10", ("0/0", "1/1")[i]))
                    else:
                        self.assertEqual((row["N_REF"], row["N_ALT"], row["GT"],
                                          row["reads_discarded_for_indels"], row["ratio_reads_discarded_for_indels"]),
                                         ("0", "0", "NA", "NA", "NA"))
            matrix = table(folder / "output/summary/output_AllGenotypes.txt")
            self.assertEqual(list(matrix[0])[-3:], ["GT_" + path.stem for path in inputs])
        self.assertEqual(serial_pileups[-1], b"")
        for i, original in enumerate(inputs):
            # The direct engine validates the ordered sample_0001, ... aliases.
            directory = self.root / f"individual-{i}"
            directory.mkdir()
            path = directory / ("sample_0001" + original.suffix)
            os.link(original, path)
            run = execute_workflow("dnp-call", directory / "single", panel=str(self.panel),
                                   reference=str(self.reference), samples=[{"sample_id": path.stem, "path": str(path)}],
                                   parallel=False, scientific_settings={"max_depth": 80, "baq": False},
                                   env=dict(os.environ, NEWPAT_DNP_KEEP_PILEUP="1", NEWPAT_DNP_BLOCK_LOCI="1"))
            self.assertEqual(run.returncode, 0, run.stderr[-2500:])
            self.assertEqual((directory / "single/mpileup.txt").read_bytes(), serial_pileups[i])
            self.assertEqual((directory / "single/output/individual_outputs/full_output_sample_0001.txt").read_bytes(),
                             serial_tables[i])


    def test_dnp_phase_worker_limits_preserve_joint_caller_outputs(self):
        outputs = []
        # The two limits are intentionally reversed in the second run. Host
        # constraints may shrink either pool further, including to one worker.
        for pileup, r_workers in ((1, 2), (2, 1)):
            with self.subTest(pileup=pileup, r_workers=r_workers):
                folder = self.root / f"capped-{pileup}-{r_workers}"
                run = execute_workflow(
                    "dnp-call", folder, panel=str(self.panel), reference=str(self.reference),
                    samples=[{"sample_id": b.stem, "path": str(b)} for b in self.bams],
                    parallel=True, execution_mode="auto",
                    env=dict(os.environ, NEWPAT_DNP_BLOCK_LOCI="1",
                             NEWPAT_DNP_PILEUP_WORKERS=str(pileup), NEWPAT_DNP_R_WORKERS=str(r_workers)))
                self.assertEqual(run.returncode, 0, run.stderr[-2000:] + run.stdout[-2000:])
                acquisition = json.loads((folder / "work/dnp-acquisition-budget.json").read_text())
                blocks = json.loads((folder / "work/dnp-blocks.json").read_text())
                applied = json.loads((folder / "work/dnp-pileup.json").read_text())["parallel"]
                self.assertEqual(acquisition["max_workers"], pileup)
                self.assertLessEqual(applied["workers"], pileup)
                self.assertLessEqual(blocks["workers"], r_workers)
                self.assertEqual(len(list((folder / "output/individual_outputs").glob("full_output_*"))), len(self.bams))
                outputs.append([(folder / "output/individual_outputs" / f"full_output_{b.stem}.txt").read_bytes()
                                for b in self.bams])
        self.assertEqual(outputs[0], outputs[1])

    def test_dnp_genotypes_match_sequential_reference_with_stale_and_mixed_indexes(self):
        baseline = self.sequential_oracle("-d", "0", "-B")
        expected_tables = []
        for states in (("missing", "missing"), ("stale-equal", "current"), ("stale-newer", "missing")):
            with self.subTest(indexes=states):
                self.set_indexes(states)
                before = self.input_snapshot()
                folder = self.root / "-".join(states)
                result = execute_workflow(
                    "dnp-call", folder, panel=str(self.panel), reference=str(self.reference),
                    samples=[{"sample_id": b.stem, "path": str(b)} for b in self.bams],
                    parallel=False, scientific_settings={"baq": False},
                    env=dict(os.environ, NEWPAT_DNP_KEEP_PILEUP="1"))
                self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-2000:])
                self.assertFalse((folder / "mpileup.txt").exists())
                for number, bam in enumerate(self.bams):
                    start = 3 + 4 * number
                    fields = [line.split(b"\t") for line in baseline.splitlines()]
                    expected = b"".join(b"\t".join(row[:3] + row[start:start + 4]) + b"\n" for row in fields)
                    self.assertEqual((folder / "pileups" / (bam.stem + ".pileup")).read_bytes(), expected)
                self.assertEqual(self.input_snapshot(), before)
                tables = []
                for i, bam in enumerate(self.bams):
                    path = folder / "output" / "individual_outputs" / f"full_output_{bam.stem}.txt"
                    tables.append(path.read_bytes())
                    actual = {(r["chr"], int(r["pos1"])): (r["N_REF"], r["N_ALT"], r["total_count"], r["GT"])
                              for r in table(path)}
                    self.assertEqual(actual, {(c, p): ("10", "0", "10", "0/0") if i == j
                                              else ("0", "10", "10", "1/1")
                                              for j, c in enumerate(self.contigs) for p in (41, 61)})
                if not expected_tables:
                    expected_tables = tables
                self.assertEqual(tables, expected_tables)
