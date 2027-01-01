"""One full HTSlib pass must imply the same BAI and safe split as the existing tools."""

import base64
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from newpat_scientific import dnp_pileup as pool, scratch, snp
from newpat_scientific.settings import settings_context


def samtools(*args):
    return subprocess.run(["samtools", *args], check=True, capture_output=True).stdout


def record(flag=99, name="pair", mate="=", pos=40, chrom="chr2"):
    mate_pos = 0 if mate == "*" else 45
    return f"{name}\t{flag}\t{chrom}\t{pos}\t60\t10M\t{mate}\t{mate_pos}\t0\tAAAAAAAAAA\tIIIIIIIIII\n"


@unittest.skipUnless(scratch._CHECKED_BAI.is_file() or os.getenv("NEWPAT_NATIVE_TEST_PAYLOAD_ROOT"),
                     "requires the packaged HTSlib companion")
class NativeCheckedBai(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bam = self.root / "sample_0001.bam"
        self.bai = self.root / "new.bai"
        self.report = self.root / "screen"
        self.contigs = ("chr2", "chr1")

    def write(self, records):
        source = self.root / "source.sam"
        source.write_text("@HD\tVN:1.6\tSO:coordinate\n"
                          + "".join(f"@SQ\tSN:{name}\tLN:1000\n" for name in self.contigs) + records)
        samtools("view", "-b", "-o", self.bam, source)

    def build(self, threads=2):
        return subprocess.run([scratch._CHECKED_BAI, "index", str(threads), self.bai, self.report, self.bam],
                              capture_output=True)

    def test_complete_indexes_and_pair_screen_against_samtools(self):
        for number, (reads, expected) in enumerate((
            ("", "clear"),
            (record() + record(147, pos=45) + record(0, chrom="chr1")
             + "unplaced\t4\t*\t0\t0\t*\t*\t0\t0\tA\tI\n", "clear"),
            ("".join(record(3 | excluded) for excluded in (4, 256, 512, 1024)), "clear"),
            (record(2147), "review"), (record(3), "review"), (record(195), "review"),
            (record(name="*"), "review"), (record(mate="*"), "review"),
            (record() * 4000 + record(2147, chrom="chr1", pos=990), "review"),
        )):
            with self.subTest(case=number):
                self.report.unlink(missing_ok=True)
                self.bai.unlink(missing_ok=True)
                self.write(reads)
                reference = self.root / "samtools.bai"
                samtools("index", "-b", "-o", reference, self.bam)
                result = self.build(2 + number % 3)
                self.assertEqual(result.returncode, 0, result.stderr)
                check = scratch._screen_report(self.report)
                self.assertEqual(check["result"], expected)
                self.assertEqual(self.bai.read_bytes(), reference.read_bytes())
                for chrom in self.contigs:
                    self.assertEqual(samtools("view", "-X", self.bam, self.bai, chrom),
                                     samtools("view", "-X", self.bam, reference, chrom))
                hits = int(samtools("view", "-c", "-f", "3", "-F", "1796", "-e",
                                    '((flag & 2304) != 0 || (flag & 192) == 0 || (flag & 192) == 192'
                                    ' || qname == "*" || mrefid < 0)', self.bam))
                self.assertEqual(bool(hits), expected == "review")

    def test_probe_streams_the_same_checked_index_without_creating_a_sidecar(self):
        for flag, expected in ((99, "clear"), (2147, "review")):
            with self.subTest(flag=flag):
                self.write(record(flag))
                samtools("index", "-b", "-o", self.bai, self.bam)
                reference = self.bai.read_bytes()
                self.bai.unlink()
                before = set(self.root.iterdir())
                result = subprocess.run([scratch._CHECKED_BAI, "index", "4", "-", self.report, self.bam],
                                        cwd=self.root, check=True, capture_output=True)
                self.assertEqual(result.stdout, reference)
                self.assertEqual(scratch._screen_report(self.report)["result"], expected)
                self.report.unlink()
                self.assertEqual(set(self.root.iterdir()), before)

    def test_every_sam_flag_combination_against_the_panel_predicate(self):
        # Positions and MAPQ are identical. Each unsafe record has to cause
        # review on its own. Pool the complementary set to catch false alarms.
        predicate = ('((flag & 2304) != 0 || (flag & 192) == 0 || (flag & 192) == 192'
                     ' || qname == "*" || mrefid < 0)')
        for label, kwargs in (("named", {}), ("anonymous", {"name": "*"}), ("unplaced-mate", {"mate": "*"})):
            with self.subTest(case=label):
                reads = [record(flag, **kwargs) for flag in range(4096)]
                self.write("".join(reads))
                hits = samtools("view", "-f", "3", "-F", "1796", "-e", predicate, self.bam).splitlines()
                unsafe = {int(line.split()[1]) for line in hits}
                self.assertEqual(len(unsafe), 48 if label == "named" else 64)
                strict = samtools("view", "-f", "3", "-F", "3844", "-e", predicate, self.bam).splitlines()
                strict_flags = {int(line.split()[1]) for line in strict}
                self.assertEqual(strict_flags, {flag for flag in unsafe if not flag & 2048})
                self.assertEqual(len(strict_flags), 16 if label == "named" else 32)
                self.write("".join(read for flag, read in enumerate(reads) if flag not in unsafe))
                self.assertEqual(self.build().returncode, 0)
                self.assertEqual(scratch._screen_report(self.report)["result"], "clear")
                self.report.unlink()
                for flag in sorted(unsafe):
                    self.write(reads[flag])
                    self.assertEqual(self.build().returncode, 0, flag)
                    self.assertEqual(scratch._screen_report(self.report)["result"], "review", flag)
                    self.report.unlink()

    def test_multiple_read_windows_and_damage_beyond_the_first_mib(self):
        random_bytes = random.Random(21).randbytes
        self.write("".join(record().rstrip() + "\tXX:Z:" + base64.b64encode(random_bytes(1024)).decode() + "\n"
                           for _ in range(2200)) + record(2147, chrom="chr1"))
        self.assertGreater(self.bam.stat().st_size, 2 * 1024**2)
        oracle = self.root / "samtools.bai"
        samtools("index", "-b", "-o", oracle, self.bam)
        self.assertEqual(self.build(4).returncode, 0)
        self.assertEqual(scratch._screen_report(self.report)["result"], "review")
        self.assertEqual(self.bai.read_bytes(), oracle.read_bytes())
        self.assertEqual(samtools("view", "-X", self.bam, self.bai, "chr1"),
                         samtools("view", "-X", self.bam, oracle, "chr1"))
        self.report.unlink()
        self.bai.unlink()
        data = bytearray(self.bam.read_bytes())
        data[1024**2 + 12345] ^= 1
        self.bam.write_bytes(data)
        self.assertNotEqual(self.build(4).returncode, 0)
        self.assertFalse(self.bai.exists())
        self.assertFalse(self.report.exists())

    def test_missing_eof_marker_cannot_certify_a_whole_file_zero(self):
        self.write(record())
        self.bam.write_bytes(self.bam.read_bytes()[:-28])
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(scratch._screen_report(self.report)["result"], "review")

    def test_no_published_answer_for_bad_tail_after_early_hit(self):
        for failure in ("unsorted", "truncated", "crc"):
            with self.subTest(failure=failure):
                self.write(record(2147) + record() * 5000 + record(pos=30 if failure == "unsorted" else 60))
                if failure != "unsorted":
                    data = bytearray(self.bam.read_bytes())
                    if failure == "truncated":
                        del data[-64:]
                    else:
                        data[-36] ^= 1  # CRC of the last data block, preceding the BGZF EOF marker.
                    self.bam.write_bytes(data)
                self.assertNotEqual(self.build().returncode, 0)
                self.assertFalse(self.report.exists())
                self.assertFalse(self.bai.exists())

    def test_managed_acquisition_never_confuses_a_possible_hit_with_the_panel_decision(self):
        enabled = os.getenv("NEWPAT_SAMTOOLS_MODE") != "replay"
        self.assertEqual(scratch._matching_tool("samtools") is not None, enabled)
        ref, bed, inputs = (self.root / name for name in ("seq.fa", "targets.bed", "inputs.txt"))
        ref.write_text("".join(f">{name}\n{'A' * 1000}\n" for name in self.contigs))
        samtools("faidx", ref)
        bed.write_text("".join(f"{name}\t40\t47\n" for name in self.contigs))
        inputs.write_text(str(self.bam) + "\n")
        budget = dict(mode="auto", workers=2, cpu_limit=6, worker_ceiling=6, index_thread_limit=6)
        for label, extra in (("normal", ""), ("control", ""), ("outside", record(2147, pos=101)),
                             ("supplementary", record(2147)), ("historical", record(2147)),
                             ("inside", record(3)), ("anonymous", record(name="*"))):
            with self.subTest(case=label):
                self.write(record() + extra + record(0, chrom="chr1"))
                foreign = Path(str(self.bam) + ".bai")
                foreign.write_bytes(b"invalid")
                mask = 1796 if label == "historical" else 3844
                oracle = samtools("mpileup", "-l", bed, "-f", ref, *pool.MPILEUP_OPTIONS,
                                  "-d", "0", "--ff", str(mask), self.bam)
                work = self.root / label
                work.mkdir()
                flag = {"NEWPAT_BENCHMARK_PANEL_CHECK": "1" if label == "control" else "0"}
                with patch.dict(os.environ, flag), scratch.shared_input_indexes(work), patch.object(pool, "_SCAN_MIN_BYTES", 0), \
                        settings_context("dnp-call", {"excluded_flags": mask}, work):
                    doc = pool.generate_pileup(inputs, bed, ref, work / "out", work, work / "doc", budget=budget)
                    index = doc["samples"][0]["alignment_index"]
                    self.assertEqual(index["action"], "generated")
                    self.assertEqual("pair_screen" in index, enabled)
                    used = enabled and label == "normal"
                    self.assertEqual(bool(doc.get("overlap_checked_at_index")), used)
                    self.assertEqual(any(r["stage"] == "overlap-check" for r in doc["processes"]), not used)
                    self.assertEqual(doc["strategy"] == "indexed-chromosomes", label not in {"inside", "historical", "anonymous"})
                    self.assertEqual((work / "out").read_bytes(), oracle)
                    self.assertEqual(foreign.read_bytes(), b"invalid")
                self.assertFalse(Path(index["path"]).exists())

    def test_snp_planner_hands_the_proof_to_the_acquisition_process(self):
        ref = self.root / "seq.fa"
        ref.write_text("".join(f">{name}\n{'A' * 1000}\n" for name in self.contigs))
        samtools("faidx", ref)
        panel = self.root / "panel.tsv"
        panel.write_text("chr\tpos\tref\talt\nchr2\t41\tA\tC\nchr1\t41\tA\tC\n")
        self.write(record() + record(0, chrom="chr1"))

        def launch(command):
            if command[0] == "Rscript":
                Path(command[-1]).write_text(json.dumps(dict(mode="auto", workers=2, worker_ceiling=6,
                    cpu_limit=6, index_thread_limit=6, memory_budget_mib=4096, coordinator_rss_mib=256)))
                return 0
            return subprocess.run(command, check=True, capture_output=True).returncode

        enabled = os.getenv("NEWPAT_SAMTOOLS_MODE") != "replay"
        for attempt in range(3):
            flag = {"NEWPAT_BENCHMARK_PANEL_CHECK": str(attempt % 2)}
            with self.subTest(attempt=attempt), patch.dict(os.environ, flag), scratch.shared_input_indexes(self.root), \
                    patch.object(pool, "_SCAN_MIN_BYTES", 0):
                work = self.root / f"work-{attempt}"
                request = dict(schema_version=1, workflow="snp-call", mode="bam", bam=str(self.bam),
                               pileup=None, panel=str(panel), reference=str(ref), work_dir=str(work),
                               out_dir=str(self.root / f"out-{attempt}"))
                preparation = snp.prepare_snp(request)
                check = json.loads((work / "input-validation.json").read_bytes())["reference_check"]
                self.assertIs(check["reused"], False)
                code, command = preparation.plan_acquisition(launch, work)
                self.assertEqual(code, 0)
                metadata = work / "snp-acquisition.json"
                self.assertEqual(command[2], str(metadata))
                snp._run_acquisition(metadata, command[3:])
                doc = json.loads(metadata.read_bytes())
                self.assertEqual(doc["alignment_index"]["action"], "generated")
                self.assertEqual(doc["strategy"], "indexed-chromosomes")
                integrated = enabled and attempt != 1
                self.assertEqual(bool(doc.get("overlap_checked_at_index")), integrated)
                self.assertEqual(any(p["stage"] == "overlap-check" for p in doc["processes"]), not integrated)
                oracle = samtools("mpileup", "-l", work / "snp_regions.bed", "-f", ref,
                                  *pool.MPILEUP_OPTIONS, "-d", "0", "--ff", "3844", self.bam)
                self.assertTrue(oracle)
                self.assertEqual(preparation.generated_pileup.read_bytes(), oracle)
