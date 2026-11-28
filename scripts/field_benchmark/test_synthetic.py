"""Test the fabricated reference, panels, conversions, and synthetic calling oracle."""
from __future__ import annotations

from collections import Counter
import csv
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from synthetic import _write_reference_and_panels, check_synthetic_calls, prepare_synthetic

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT / "src"))
from newpat_scientific.panels import read_dnp_list, read_snp_list

DIGEST = "sha256:" + "1" * 64


def samtools(*args):
    return subprocess.check_output(["samtools", *args], text=True, encoding="ascii")


def fingerprint(directory):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.iterdir()}


class SyntheticWorkloadTests(unittest.TestCase):
    def test_rejects_unpinned_image_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "Immagine"):
                prepare_synthetic(tmp, docker_prefix=["docker"], runtime_image="latest")
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_failed_conversion_leaves_no_partial_dataset(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(
            "synthetic._convert", side_effect=RuntimeError("conversion failed")
        ):
            with self.assertRaisesRegex(RuntimeError, "conversion failed"):
                prepare_synthetic(tmp, docker_prefix=["docker"], runtime_image=DIGEST)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_oracle_rejects_wrong_depth_genotype_or_missing_and_duplicate_sites(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            _write_reference_and_panels(work)
            records = read_snp_list(work / "snp.tsv")
            fields = ("chr", "pos", "REF", "ALT", "N_REF", "N_ALT", "N_Other", "total_count", "GT")
            rows = []
            for i, record in enumerate(records):
                ref, alt, gt = ((48, 48, "0/1"), (96, 0, "0/0"), (0, 96, "1/1"),
                                (72, 24, "0/1"))[i % 4]
                if i == 0:
                    ref = alt = 4096
                rows.append(dict(zip(fields, (record.chromosome, record.position, record.reference,
                                              record.alternative, ref, alt, 0, ref + alt, gt))))
            table = work / "output.tsv"

            def write(values):
                with table.open("w", encoding="ascii", newline="") as stream:
                    writer = csv.DictWriter(stream, fields, delimiter="\t", lineterminator="\n")
                    writer.writeheader()
                    writer.writerows(values)

            write(reversed(rows))
            check_synthetic_calls("SYN02", "snp", table)
            for pattern, values in [
                ("N_REF", [{**rows[0], "total_count": 8000, "N_REF": 4000, "N_ALT": 4000}, *rows[1:]]),
                ("GT", [{**rows[0], "GT": "0/0"}, *rows[1:]]),
                ("duplicato", [*rows, rows[0]]),
                ("mancano", rows[1:]),
                ("mancano", []),
            ]:
                with self.subTest(pattern=pattern, rows=len(values)):
                    write(values)
                    with self.assertRaisesRegex(ValueError, pattern):
                        check_synthetic_calls("SYN02", "snp", table)

            write(rows)
            header, first, *rest = table.read_text().splitlines()
            for pattern, lines in [
                ("duplicate", [header + "\tGT", first + "\t0/1", *rest]),
                ("colonne", [header, first + "\tunexpected", *rest]),
                ("colonne", [header, first.split("\t", 1)[1], *rest]),
                ("tabella non valida", [header, '"unterminated']),
            ]:
                with self.subTest(pattern=pattern):
                    table.write_text("\n".join(lines), encoding="ascii")
                    with self.assertRaisesRegex(ValueError, pattern):
                        check_synthetic_calls("SYN02", "snp", table)

    @unittest.skipUnless(shutil.which("samtools") and shutil.which("sh") and shutil.which("tar"),
                         "Needs samtools, tar and sh to execute the image payload locally")
    def test_reference_panels_bams_indexes_counts_and_reproducibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            # Execute the genuine conversion payload. Field tests cover WSL/Lima transport.
            proxy = work / "image.py"
            proxy.write_text(
                "import os, sys\n"
                "assert sys.argv[1:3] == ['run', '--rm']\n"
                "assert '--network=none' in sys.argv and '--read-only' in sys.argv\n"
                "assert sys.argv[-4:-1] == ['/bin/sh', 'sha256:' + '1' * 64, '-c']\n"
                "os.execvp('sh', ['sh', '-c', sys.argv[-1]])\n", encoding="ascii")

            def prepare(directory):
                return prepare_synthetic(directory, docker_prefix=[sys.executable, str(proxy)],
                                         runtime_image=DIGEST)

            reference, dnp, snp, samples = prepare(work / "one")
            with self.assertRaises(FileExistsError):
                prepare(work / "one")
            duplicate, *_ = prepare(work / "two")
            self.assertEqual(fingerprint(reference.parent), fingerprint(duplicate.parent))
            self.assertEqual(list(samples), ["SYN01", "SYN02"])

            # Rebuild the FAI independently to check byte offsets and line widths.
            index = Path(str(reference) + ".fai")
            expected = index.read_bytes()
            index.unlink()
            samtools("faidx", reference)
            self.assertEqual(index.read_bytes(), expected)
            lines = reference.read_text().splitlines()
            dna = {header.removeprefix(">"): seq for header, seq in zip(lines[::2], lines[1::2])}
            self.assertEqual(len(dna), 6)
            dnps, snps = read_dnp_list(dnp), read_snp_list(snp)
            self.assertEqual((len(dnps), len(snps)), (24, 24))
            for pair, single in zip(dnps, snps):
                self.assertEqual(pair.chromosome, single.chromosome)
                sequence = dna[pair.chromosome]
                self.assertEqual(pair.reference, sequence[pair.pos1 - 1:pair.pos2])
                self.assertEqual(single.reference, sequence[single.position - 1])
                self.assertNotEqual(single.reference, single.alternative)
                self.assertTrue(all(ref != alt for ref, alt in zip(pair.reference, pair.alternative)))

            for name, bam in samples.items():
                samtools("quickcheck", bam)
                # A region query requires the BAM index.
                region = f"{dnps[0].chromosome}:{dnps[0].pos1}-{dnps[0].pos2}"
                self.assertEqual(int(samtools("view", "-c", bam, region)), 64 if name == "SYN01" else 8192)

                counts = Counter()
                for alignment in samtools("view", bam).splitlines():
                    fields = alignment.split("\t")
                    label, target, _ = fields[0].split("_")
                    self.assertEqual(label, name)
                    target = int(target)
                    pair, single = dnps[target], snps[target]
                    self.assertEqual(fields[2], pair.chromosome)
                    start = int(fields[3])
                    bases = fields[9]
                    pair_allele = bases[pair.pos1 - start:pair.pos2 - start + 1]
                    snp_allele = bases[single.position - start]
                    counts[target, pair_allele, snp_allele, int(fields[1])] += 1
                expected = Counter()
                for target, (pair, single) in enumerate(zip(dnps, snps)):
                    if name == "SYN01":
                        depth, alt_quarters = 64, (1, 2, 0, 4)[target % 4]
                    else:
                        depth, alt_quarters = 8192 if target == 0 else 96, (2, 0, 4, 1)[target % 4]
                    for flag in (0, 16):
                        alt_count = depth * alt_quarters // 8
                        expected[target, pair.alternative, single.alternative, flag] = alt_count
                        expected[target, pair.reference, single.reference, flag] = depth // 2 - alt_count
                self.assertEqual(counts, expected)


if __name__ == "__main__":
    unittest.main()
