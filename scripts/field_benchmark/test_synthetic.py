"""Field synthetic workloads, including integration with the native samtools binary."""
from __future__ import annotations

import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from synthetic import _bam_dictionary, _read_segments, _selected, prepare_synthetic

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT / "src"))
EXAMPLE = PROJECT / "examples/synthetic-trio/timing"


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


class SyntheticWorkloadTests(unittest.TestCase):
    def test_spread_targets_across_panel(self):
        records = [(f"chr{c:02}", i, "C", "A") for c in range(28) for i in range(500)]
        chosen = _selected(reversed(records))
        self.assertEqual(chosen, _selected(records))
        self.assertEqual(len(chosen), 256)
        self.assertEqual({r[0] for r in chosen}, {r[0] for r in records})

    def test_reads_reference_at_real_panel_coordinates(self):
        dictionary = _bam_dictionary(EXAMPLE / "timing.bam")
        segments = _read_segments(EXAMPLE / "reference.fa", dictionary, EXAMPLE / "dnp.tsv", EXAMPLE / "snp.tsv")
        self.assertEqual({s[0] for s in segments}, set(dictionary))
        self.assertTrue(all(len(ref) == len(alt) and ref != alt for _, _, ref, alt in segments))
        with self.assertRaisesRegex(ValueError, "Contig"):
            _read_segments(EXAMPLE / "reference.fa", {}, EXAMPLE / "dnp.tsv", EXAMPLE / "snp.tsv")

    @unittest.skipUnless(shutil.which("samtools") and shutil.which("sh") and shutil.which("tar"),
                         "Needs samtools, tar and sh for local verification of the image command")
    def test_bams_and_indexes_are_real_reproducible_and_independent(self):
        digest = "sha256:" + "1" * 64
        source = EXAMPLE / "timing.bam"
        original = sha(source)
        contigs = list(_bam_dictionary(source))
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            # Run the exact /bin/sh conversion payload with local samtools.
            # The outer WSL/Lima/Docker launch still needs testing on the field machines.
            proxy = work / "image.py"
            proxy.write_text(
                "import os, sys\n"
                "assert sys.argv[1:3] == ['run', '--rm'] and '--network=none' in sys.argv\n"
                "assert sys.argv[-3].startswith('sha256:') and sys.argv[-2] == '-c'\n"
                "os.execvp('sh',['sh','-c',sys.argv[-1]])\n", encoding="utf-8")
            def prepare(folder, fasta):
                return prepare_synthetic(folder, fasta, EXAMPLE / "dnp.tsv", EXAMPLE / "snp.tsv",
                                         template_bam=source, docker_prefix=[sys.executable, str(proxy)],
                                         runtime_image=digest)
            first = prepare(work / "one", EXAMPLE / "reference.fa")
            compressed = work / "other.fa.gz"
            subprocess.run(["samtools", "faidx", "-o", compressed, EXAMPLE / "reference.fa",
                            *reversed(contigs)], check=True)
            subprocess.run(["samtools", "faidx", compressed], check=True)
            # Reference in a different contig order, compressed and newly wrapped.
            second = prepare(work / "two", compressed)
            self.assertEqual([sha(p) for p in first], [sha(p) for p in second])
            self.assertNotEqual(sha(first[0]), sha(first[1]))
            for bam, copy in zip(first, second):
                self.assertEqual(list(_bam_dictionary(bam)), contigs)
                self.assertEqual(sha(Path(str(bam)+".bai")), sha(Path(str(copy)+".bai")))
                subprocess.run(["samtools", "quickcheck", bam], check=True)
                depth = subprocess.check_output(["samtools", "view", "-c", bam, contigs[0] + ":64-64"])
                self.assertGreaterEqual(int(depth), 8192 if bam == first[1] else 64)
                sample = subprocess.check_output(["samtools", "view", bam, contigs[-1] + ":64-64"])
                self.assertTrue(sample.startswith(b"SYN"))
            with self.assertRaises(FileExistsError):
                prepare(work / "one", EXAMPLE / "reference.fa")
            self.assertEqual(sha(source), original)


if __name__ == "__main__":
    unittest.main()
