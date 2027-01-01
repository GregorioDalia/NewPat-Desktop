"""Verify SNP regional acquisition against an independent, index-free pileup."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from native_engine_helpers import execute_workflow
from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON
from test_native_r_caller_oracle import Locus, Read, write_fixture
from test_native_r_dnp_indexes import write_chimeric_fixture
from test_native_r_edge_cases import table


def _samtools(*args):
    return subprocess.run(["samtools", *map(str, args)], check=True, capture_output=True).stdout


def _snapshot(directory):
    return {path.name: (hashlib.sha256(path.read_bytes()).digest(), path.stat().st_mtime_ns)
            for path in directory.iterdir()}


def _write_anonymous_pairs(bam, sequence):
    """Write two ordinary overlapping/nonoverlapping pairs with SAM's unavailable QNAME."""
    header = _samtools("view", "--no-PG", "-H", bam).decode()
    reads = (("chr2", 99, 51, 180, 20, 149), ("chr2", 147, 180, 51, 20, -149),
             ("chr1", 99, 18, 30, 85, 87), ("chr1", 147, 30, 18, 75, -87))
    sam = bam.with_suffix(".sam")
    with sam.open("w") as out:
        out.write(header)
        for chrom, flags, pos, mate, length, insert in reads:
            bases = sequence[pos - 1:pos - 1 + length]
            out.write(f"*\t{flags}\t{chrom}\t{pos}\t60\t{length}M\t=\t{mate}\t{insert}\t{bases}\t{'I' * length}\n")
    _samtools("view", "--no-PG", "-b", "-o", bam, sam)


def _write_pair_targets(root, sequence):
    loci = (("chr2", 61), ("chr1", 41))
    panel = root / "panel.tsv"
    with panel.open("w") as out:
        out.write("chr\tpos\tref\talt\n")
        for contig, pos in loci:
            ref = sequence[pos - 1]
            alt = "A" if ref != "A" else "C"
            out.write(f"{contig}\t{pos}\t{ref}\t{alt}\n")
    bed = root / "windows.bed"
    bed.write_text("".join(f"{contig}\t{pos - 2}\t{pos + 1}\n" for contig, pos in loci))
    return panel, bed


@unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
class NativeSnpIndexes(unittest.TestCase):
    def test_diagnostic_profile_is_optional_and_preserves_scientific_tables(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        site = Locus("chr1", 100, "A", "G", (Read("A", (40,)),) * 10)
        bam, panel, ref = write_fixture(root, [site])
        for name in ("ordinary", "diagnostic"):
            env = dict(os.environ)
            env.pop("NEWPAT_PERFORMANCE_DIR", None)
            if name == "diagnostic":
                env["NEWPAT_PERFORMANCE_DIR"] = str(root / "metrics")
            run = root / name
            result = execute_workflow("snp-call", run, env=env, panel=str(panel), mode="bam",
                                      bam=str(bam), reference=str(ref), pileup=None)
            self.assertEqual(result.returncode, 0, (result.stderr, result.stdout))
            profile = run / "work/snp-profile.json"
            if name == "ordinary":
                self.assertFalse(profile.exists())
                continue
            phases = json.loads(profile.read_text())["phases"]
            self.assertEqual(set(phases), {"read", "parse", "group", "counts", "likelihood", "format", "write", "plots"})
            self.assertTrue(all(x["seconds"] >= 0 and x["calls"] > 0 for x in phases.values()))
            self.assertEqual(phases["write"]["calls"], 2)
            for table_path in (run / "output").rglob("*.txt"):
                self.assertEqual(table_path.read_bytes(),
                                 (root / "ordinary" / table_path.relative_to(run)).read_bytes())

    def test_external_indexes_cannot_hide_a_covered_chromosome(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="newpat-snp-index-")))
        current, previous = root / "current", root / "previous"
        current.mkdir()
        previous.mkdir()
        first = Locus("chr1", 100, "A", "G", (Read("A", (40,)),) * 10)
        second = Locus("chr2", 100, "A", "G", (Read("G", (40,)),) * 10)
        bam, panel, ref = write_fixture(current, [first, second])
        old_bam, _, _ = write_fixture(previous, [first, Locus("chr2", 100, "A", "G", ())])
        bai = Path(str(bam) + ".bai")
        csi = bam.with_suffix(".csi")
        good_bai = bai.read_bytes()
        bai.unlink()
        old_bai = Path(str(old_bam) + ".bai")
        old_csi = root / "previous.csi"
        _samtools("index", "-c", "-o", old_csi, old_bam)
        self.assertEqual(_samtools("view", "-c", "-X", bam, old_bai, "chr2").strip(), b"0")
        self.assertEqual(_samtools("view", "-c", "-X", bam, old_csi, "chr2").strip(), b"0")

        bed = root / "windows.bed"
        bed.write_text("chr1\t98\t101\nchr2\t98\t101\n")
        expected_pileup = _samtools("mpileup", "-B", "-d", "0", "-f", ref, "-l", bed, "--output-QNAME",
                                    "--no-output-ins", "--no-output-del", "--no-output-ends", bam)
        fields = dict(panel=str(panel), mode="bam", bam=str(bam), reference=str(ref),
                      pileup=None, scientific_settings={"baq": False})
        baseline = root / "baseline"
        result = execute_workflow("snp-call", baseline, **fields)
        self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-2000:])
        self.assertEqual((baseline / "work/pileup.txt").read_bytes(), expected_pileup)
        direct = json.loads((baseline / "work/snp-acquisition.json").read_bytes())
        self.assertEqual(direct["parallel"]["observed_max_processes"], 1)
        scan, = direct["processes"]
        self.assertEqual((scan["stage"], scan["outcome"]), ("mpileup-sequential", "succeeded"))
        self.assertGreater(scan["pid"], 0)
        self.assertLess(scan["started_at_unix"], scan["finished_at_unix"])
        output = Path("output/SNPcall_output.txt")
        expected_table = (baseline / output).read_bytes()
        rows = table(baseline / output)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(len(row) == 17 for row in rows))
        self.assertEqual([(r["chr"], r["N_REF"], r["N_ALT"], r["total_count"], r["GT"]) for r in rows],
                         [("chr1", "10", "0", "10", "0/0"), ("chr2", "0", "10", "10", "1/1")])

        # A legal index from an earlier BAM can have any timestamp after files are copied.
        cases = (("missing", ()), ("valid-older", ((bai, good_bai, -10),)),
                 ("valid-newer", ((bai, good_bai, 10),)), ("stale-equal", ((bai, old_bai.read_bytes(), 0),)),
                 ("stale-older", ((csi, old_csi.read_bytes(), -10),)),
                 ("stale-newer", ((csi, old_csi.read_bytes(), 10),)),
                 ("malformed", ((bai, b"bad BAI", 10), (csi, b"bad CSI", 10))))
        observed = []
        for name, indexes in cases:
            with self.subTest(index_state=name):
                bai.unlink(missing_ok=True)
                csi.unlink(missing_ok=True)
                for path, data, offset in indexes:
                    path.write_bytes(data)
                    stamp = bam.stat().st_mtime_ns + offset * 10**9
                    os.utime(path, ns=(stamp, stamp))
                before = _snapshot(current)
                folder = root / name
                result = execute_workflow("snp-call", folder, execution_mode="auto",
                                          env=dict(os.environ, NEWPAT_MAX_WORKERS="2"), **fields)
                self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-2000:])
                self.assertEqual(_snapshot(current), before)
                self.assertEqual((folder / "work/pileup.txt").read_bytes(), expected_pileup)
                self.assertEqual((folder / output).read_bytes(), expected_table)
                plan = json.loads((folder / "work/snp-acquisition.json").read_bytes())
                self.assertFalse(plan["external_indexes_used"])
                self.assertEqual(plan["index_access"], "private-alignment-index")
                self.assertEqual(plan["staged_bytes"], 0)
                self.assertEqual(plan["alignment_index"]["action"], "generated")
                self.assertFalse(Path(plan["alignment_index"]["path"]).exists())
                self.assertNotIn("scan-targets", [r["stage"] for r in plan["processes"]])
                self.assertEqual(plan["parallel"]["workers"], 2)
                observed.append(plan["parallel"]["observed_max_processes"])
        # Very small shards can finish before the supervisor polls both processes.
        # Exercise real overlap across the matrix without depending on every launch racing the same way.
        self.assertEqual(max(observed, default=0), 2)

    def test_ambiguous_template_names_preserve_sequential_marker_exclusion(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="newpat-snp-chimeric-")))
        bam, reference, sequence = write_chimeric_fixture(root)
        panel, bed = _write_pair_targets(root, sequence)
        for template, names in (("chimeric", b"template,template"), ("unavailable-qname", b"*,*")):
            if template == "unavailable-qname":
                _write_anonymous_pairs(bam, sequence)
            expected = _samtools("mpileup", "-d", "0", "-f", reference, "-l", bed, "--output-QNAME",
                                 "--no-output-ins", "--no-output-del", "--no-output-ends", bam)
            # A global scan retains two records at this site. Starting independent
            # regional pileups would discard one and turn an ambiguity into a genotype.
            site = next(line.split(b"\t") for line in expected.splitlines() if line.startswith(b"chr1\t41\t"))
            self.assertEqual((site[3], site[6]), (b"2", names))
            for mode in ("serial", "auto"):
                with self.subTest(template=template, execution_mode=mode):
                    folder = root / f"{template}-{mode}"
                    result = execute_workflow("snp-call", folder, execution_mode=mode,
                                              env=dict(os.environ, NEWPAT_MAX_WORKERS="2"), mode="bam",
                                              panel=str(panel), reference=str(reference), bam=str(bam), pileup=None,
                                              scientific_settings={"excluded_flags": 1796})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual((folder / "work/pileup.txt").read_bytes(), expected)
                    calls = table(folder / "output/SNPcall_output.txt")
                    site_call, = [r for r in calls if r["chr"] == "chr1"]
                    self.assertEqual((site_call["GT"], site_call["total_count"]), ("NA", "0"))
                    reason = "missing_qname" if template == "unavailable-qname" else "repeated_qname"
                    events = table(folder / "output/read_identity.tsv")
                    self.assertIn(("chr1", "41", reason, "exclude_marker"),
                                  [(e["chr"], e["position"], e["reason"], e["action"]) for e in events])
                    if mode == "auto":
                        plan = json.loads((folder / "work/snp-acquisition.json").read_bytes())
                        self.assertEqual(plan["index_access"], "sequential-scan")
                        self.assertEqual(plan["staged_bytes"], 0)
                        self.assertEqual(plan["parallel"]["reason"], "paired-read-overlap")
                        self.assertEqual(plan["parallel"]["planned_workers"], 2)
                        self.assertEqual(plan["parallel"]["workers"], 1)

    def test_unknown_mate_reference_preserves_snp_no_call(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="newpat-snp-mate-")))
        bam, reference, sequence = write_chimeric_fixture(root)
        panel, bed = _write_pair_targets(root, sequence)
        header = _samtools("view", "--no-PG", "-H", bam).decode()
        sam = bam.with_suffix(".sam")
        with sam.open("w") as out:
            out.write(header)
            for flag, chrom, pos in ((99, "chr2", 18), (147, "chr1", 30)):
                bases = sequence[pos - 1:pos - 1 + 75]
                out.write(f"unique_template\t{flag}\t{chrom}\t{pos}\t60\t75M\t*\t0\t0\t{bases}\t{'I' * 75}\n")
        _samtools("view", "--no-PG", "-b", "-o", bam, sam)
        args = ("mpileup", "-d", "0", "-f", reference, "-l", bed, "--output-QNAME",
                "--no-output-ins", "--no-output-del", "--no-output-ends")
        expected = _samtools(*args, bam)
        self.assertIn(b"chr2\t61\tC\t0\t", expected)
        # A current index also changes the result if separate mpileup processes
        # cannot retain the named pair's overlap state across chromosomes.
        _samtools("index", bam)
        self.assertIn(b"chr2\t61\tC\t1\t", _samtools(*args, "-r", "chr2", bam))

        output = Path("output/SNPcall_output.txt")
        for mode in ("serial", "auto"):
            with self.subTest(execution_mode=mode):
                folder = root / mode
                result = execute_workflow("snp-call", folder, execution_mode=mode, mode="bam",
                                          env=dict(os.environ, NEWPAT_MAX_WORKERS="2"), panel=str(panel),
                                          reference=str(reference), bam=str(bam), pileup=None)
                self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-2000:])
                self.assertEqual((folder / "work/pileup.txt").read_bytes(), expected)
                rows = table(folder / output)
                self.assertEqual([(r["chr"], r["pos"], r["total_count"], r["GT"]) for r in rows],
                                 [("chr1", "41", "1", "0/0"), ("chr2", "61", "0", "NA")])
                if mode == "auto":
                    self.assertEqual((folder / output).read_bytes(), (root / "serial" / output).read_bytes())
                    plan = json.loads((folder / "work/snp-acquisition.json").read_bytes())
                    self.assertEqual(plan["index_access"], "sequential-scan")
                    self.assertEqual(plan["staged_bytes"], 0)
                    self.assertEqual(plan["parallel"]["planned_workers"], 2)
                    self.assertEqual(plan["parallel"]["reason"], "paired-read-overlap")
                    self.assertEqual(plan["parallel"]["workers"], 1)
