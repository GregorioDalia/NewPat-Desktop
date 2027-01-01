"""CON-16. Verify DNP identity and scheduling independence with overlapping windows."""

import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
import unittest

from native_engine_helpers import execute_workflow
from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON
from test_native_r_edge_cases import HELPERS, table


def write_bam(root, ref, number):
    sample = f"sample_{number:04d}"
    sam, bam = root / f"{sample}.sam", root / f"{sample}.bam"
    records = [(f"pass{i}", 61, 76) for i in range(8)]
    records.extend([("other", 61, 76), ("extra", 99, 60),
                    ("extra" if number == 1 else "independent", 99, 63), ("far", 170, 60)])
    with sam.open("w") as stream:
        stream.write("@HD\tVN:1.6\tSO:coordinate\n@SQ\tSN:chr1\tLN:320\n")
        for name, pos, size in records:
            seq = list(ref[pos - 1:pos - 1 + size])
            if name == "other":
                seq[99 - pos] = "C"
            quality = "I" * size
            if pos == 99:
                good = 3 if size == 60 else 1
                quality = "I" * good + "#" * (4 - good) + quality[4:]
            stream.write(f"{name}\t0\tchr1\t{pos}\t60\t{size}M\t*\t0\t0\t{''.join(seq)}\t{quality}\n")
    subprocess.run(["samtools", "view", "-b", "-o", str(bam), str(sam)], check=True)
    return {"sample_id": sample, "path": str(bam)}


@unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
class RepeatedReadNames(unittest.TestCase):
    def test_adjacent_site_and_unique_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref = random.Random(301).choices("ACGT", k=320)
            for pos in (99, 100, 101, 200, 201):
                ref[pos - 1] = "A"
            fasta = root / "reference.fa"
            fasta.write_text(">chr1\n" + "".join(ref) + "\n")
            subprocess.run(["samtools", "faidx", str(fasta)], check=True)
            samples = [write_bam(root, ref, i) for i in (1, 2)]
            original = [hashlib.sha256(Path(s["path"]).read_bytes()).digest() for s in samples]
            results, common = {}, {}
            helper = root / "capacity.R"
            helper.write_text(
                'source(Sys.getenv("NEWPAT_TEST_PARALLEL_SOURCE"))\n'
                'capacity <- newpat_parallel_capacity()\n'
                'capacity$cpu_limit <- capacity$worker_ceiling <- 2L\n'
                'capacity$memory_capacity_mib <- 8192L\n'
                'capacity$memory_budget_mib <- 6144L\n'
                '.newpat_parallel_capacity_cache$value <- capacity\n')
            for case, loci, limit in (("far", (99, 200), 1), ("near", (99, 100, 200), 1),
                                       ("reverse", (200, 100, 99), 1), ("wide", (99, 100, 200), 64)):
                panel = root / f"{case}.tsv"
                panel.write_text("".join(f"chr1\t{k}\t{k + 1}\tAA\tGG\n" for k in loci))
                run = root / case
                env = dict(os.environ, NEWPAT_DNP_KEEP_PILEUP="1", NEWPAT_DNP_BLOCK_LOCI=str(limit),
                           NEWPAT_TEST_PARALLEL_SOURCE=str(HELPERS / "parallel.R"), NEWPAT_DNP_R_WORKERS="2",
                           NEWPAT_MAX_WORKERS="2", NEWPAT_PARALLEL_CHILD="")
                result = execute_workflow("dnp-call", run, env=env, panel=str(panel),
                                          reference=str(fasta), samples=samples, parallel=True, timeout=180, parallel_helper=helper,
                                          execution_mode="auto" if case == "reverse" else "serial")
                self.assertEqual(result.returncode, 0, (result.stderr, result.stdout))
                metrics = json.loads((run / "work/dnp-blocks.json").read_text())
                self.assertEqual(metrics["qname_rows_by_sample"], {"sample_0001": 1, "sample_0002": 0})
                self.assertEqual(metrics["repeated_qname_rows"], 1)
                self.assertEqual(metrics["workers"], 2 if case == "reverse" else 1)
                self.assertEqual(metrics["compatibility_reasons"], [])
                self.assertEqual(metrics["sample_block_count"], 2 if limit == 64 else 2 * len(loci))
                self.assertEqual(len(metrics["samples"]["sample_0001"]["blocks"]), 1 if limit == 64 else len(loci))
                self.assertEqual(len(metrics["samples"]["sample_0002"]["blocks"]), 1 if limit == 64 else len(loci))
                validation = json.loads((run / "work/scientific-validation.json").read_text())
                warnings = [w for w in validation["quality_warnings"] if w["code"] == "output.read_identity"]
                self.assertEqual([(w["sample"], w["excluded_markers"], w["partial_markers"]) for w in warnings],
                                 [("sample_0001", 0, 1 if case == "far" else 2)])
                self.assertNotIn("extra", json.dumps(warnings))
                for i, sample in enumerate(samples):
                    name = sample["sample_id"]
                    pileup = (run / f"pileups/{name}.pileup").read_text().splitlines()
                    rows = {r.split("\t")[1]: r for r in pileup}
                    # Independent oracle: two occurrences at 99 in only the first BAM.
                    self.assertEqual(rows["99"].split("\t")[-1].split(",").count("extra"), 2 - i)
                    for pos in ("99", "100", "200", "201"):
                        self.assertEqual(common.setdefault((i, pos), rows[pos]), rows[pos])
                    path = run / f"output/individual_outputs/full_output_{name}.txt"
                    results[case, i] = {r["pos1"]: r for r in table(path)}
                    self.assertEqual(hashlib.sha256(Path(sample["path"]).read_bytes()).digest(), original[i])
            for i in (0, 1):
                self.assertEqual(results["near", i], results["reverse", i])
                self.assertEqual(results["near", i], results["wide", i])
                self.assertEqual(results["near", i]["200"], results["far", i]["200"])
            self.assertEqual(results["near", 1]["99"], results["far", 1]["99"])

            self.assertEqual(results["near", 0]["99"], results["far", 0]["99"])
            for case in ("far", "near", "reverse", "wide"):
                events = table(root / case / "output/read_identity.tsv")
                self.assertEqual([(e["sample"], e["pos1"], e["position"], e["reason"], e["action"])
                                  for e in events],
                                 [("sample_0001", p, "99", "repeated_qname", "exclude_group")
                                  for p in (["99"] if case == "far" else ["99", "100"])])

            # Neither incomplete observation can span the four required positions.
            def counts(case, i):
                row = results[case, i]["99"]
                return tuple(row[k] for k in ("N_REF", "N_ALT", "N_Other", "GT"))
            self.assertEqual(counts("far", 1), ("8", "0", "1", "NA"))
            self.assertEqual(counts("far", 0), ("8", "0", "1", "NA"))
            self.assertEqual(counts("near", 0), ("8", "0", "1", "NA"))
