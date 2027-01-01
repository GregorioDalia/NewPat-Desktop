"""CON-16. What can be inferred from a repeated name in a seven-column pileup?

Make different assignments of bases to records, then hide record identity.
Use the native callers only on controls with known, distinct identities.
The experiment does not decide which record to discard in production.
"""

import itertools
from pathlib import Path
import random
import subprocess
import tempfile
import unittest

from native_engine_helpers import execute_workflow
from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON
from newpat_scientific.dnp_pileup import MPILEUP_OPTIONS
from newpat_scientific.settings import samtools_options
from test_native_r_edge_cases import table


# Background REF/ALT/Other, candidate base, GT with one complete candidate, GT without.
# The mixtures deliberately exercise decision boundaries, not population frequencies.
CASES = (
    ((9, 0, 0), "G", "0/1", "0/0"),
    ((92, 7, 0), "G", "0/1", "0/0"),
    ((9, 0, 1), "A", "0/0", "NA"),
    ((9, 0, 0), "C", "NA", "0/0"),
    ((5, 4, 0), "G", "0/1", "0/1"),
    ((0, 0, 0), "G", "1/1", "NA"),
)
SETTINGS = {"excluded_flags": 3844, "count_overlaps": False, "min_base_quality": 13}
READ_LENGTH = 80
MARKER_OFFSET = 39  # zero-based offset within an alignment
FIRST = 80  # Simulate two adjacent targets here too.
CONTROLS = ("complete", "complementary", "missing", "omitted")


def samtools(*args):
    return subprocess.run(["samtools", *args], check=True, capture_output=True).stdout


def support(width, repeated):
    window = set(range(width + 2))
    other = (repeated + 1) % len(window)
    # Two records pass at 'repeated'. Moving one other base from the first
    # to the second makes both incomplete, without changing any pileup row.
    return {
        "complete": (window, {repeated}),
        "complementary": (window - {other}, {repeated, other}),
        "missing": (window - {other}, {repeated}),
        "omitted": (),
    }


def write_bam(root, sequence, sites, width, variants, *, collision):
    root.mkdir()
    source, bam = root / "input.sam", root / "sample_0001.bam"
    with source.open("w", newline="\n") as out:
        out.write("@HD\tVN:1.6\tSO:coordinate\n")
        for i in range(len(variants)):
            out.write(f"@SQ\tSN:chr{i+1}\tLN:{len(sequence)}\n")
        for i, variant in enumerate(variants, 1):
            for pos, ((counts, candidate, _, _), repeated) in sites.items():
                start = pos - MARKER_OFFSET
                prefix = sequence[start - 1:pos - 1]
                # Also challenge two adjacent windows in the first region.
                span = width + 2 if pos == FIRST else width
                suffix = sequence[pos - 1 + span:start - 1 + READ_LENGTH]

                def record(name, base, quality):
                    bases = prefix + base * span + suffix
                    out.write(f"r{i}_{pos}_{name}\t0\tchr{i}\t{start}\t60\t{READ_LENGTH}M\t*\t0\t0\t"
                              f"{bases}\t{quality}\n")

                for base, count in zip("AGC", counts, strict=True):
                    for j in range(count):
                        record(f"{base}{j}", base, "I" * READ_LENGTH)
                for j, observed in enumerate(support(width, repeated)[variant]):
                    quality = list("I" * READ_LENGTH)
                    # Restrict the second record to its declared positions,
                    # including when the panel extends beyond the first window.
                    for offset in range((span if j == 1 else width) + 2):
                        if offset not in observed:
                            quality[MARKER_OFFSET - 1 + offset] = "#"  # Phred 2
                    record("q" if collision else f"q{j}", candidate, "".join(quality))
    samtools("view", "-b", "-o", bam, source)
    samtools("quickcheck", bam)
    return bam


@unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
class ReadIdentityEvidence(unittest.TestCase):
    def test_snp(self):
        self.check_windows(1)

    def test_dnp(self):
        self.check_windows(2)

    def check_windows(self, width):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        workflow = "snp-call" if width == 1 else "dnp-call"
        cases = itertools.product(CASES, range(width + 2))
        sites = {160 * i + FIRST: item for i, item in enumerate(cases)}
        sequence = random.Random(301).choices("ACGT", k=160 * len(sites))
        targets = sorted([*sites, FIRST + 1, FIRST + 2])
        for pos in targets:
            sequence[pos - 1:pos - 1 + width] = "A" * width
        sequence = "".join(sequence)
        ref, bed, panel = (root / name for name in ("ref.fa", "targets.bed", "panel.tsv"))
        ref.write_text("".join(f">chr{i}\n{sequence}\n" for i in range(1, len(CONTROLS) + 1)))
        samtools("faidx", ref)
        bed.write_text("".join(f"chr1\t{pos-2}\t{pos+width}\n" for pos in targets))

        def ambiguous(variant):
            bam = write_bam(root / variant, sequence, sites, width, [variant], collision=True)
            return samtools("mpileup", "-f", ref, "-l", bed, *MPILEUP_OPTIONS,
                            *samtools_options(workflow, SETTINGS), bam)

        first = ambiguous("complete")
        self.assertEqual(first, ambiguous("complementary"))

        def names(payload):
            fields = (line.split("\t") for line in payload.decode().splitlines())
            return {int(row[1]): row[6].split(",") for row in fields}

        rows, short = names(first), names(ambiguous("missing"))
        for at in range(FIRST + 1, FIRST + 3 + width):
            self.assertEqual(short[at].count(f"r1_{FIRST}_q"), 1)
        for pos, (_, repeated) in sites.items():
            name = f"r1_{pos}_q"
            window = range(pos - 1, pos + width + 1)
            copies = [rows[at].count(name) for at in window]
            partial = [short.get(at, []).count(name) for at in window]
            self.assertEqual(copies[repeated], 2)
            self.assertEqual(sorted(copies), [1] * (width + 1) + [2])
            self.assertEqual(partial[repeated], 2)
            self.assertEqual(sorted(partial), [0] + [1] * width + [2])

        # Batch the four distinct-name controls on identical contigs. Actual
        # BAM -> pileup -> R runs cost just one engine startup per caller.
        bam = write_bam(root / "controls", sequence, sites, width, CONTROLS, collision=False)
        with panel.open("w", newline="\n") as out:
            if width == 1:
                out.write("chr\tpos\tref\talt\n")
            for i in range(1, len(CONTROLS) + 1):
                for pos in targets:
                    coords = str(pos) if width == 1 else f"{pos}\t{pos+1}"
                    out.write(f"chr{i}\t{coords}\t{'A'*width}\t{'G'*width}\n")
        if width == 1:
            fields = dict(bam=str(bam), mode="bam", pileup=None)
            output = "SNPcall_output.txt"
        else:
            fields = dict(samples=[{"sample_id": bam.stem, "path": str(bam)}], parallel=False)
            output = "individual_outputs/full_output_sample_0001.txt"
        run = root / "run"
        result = execute_workflow(workflow, run, scientific_settings=SETTINGS, panel=str(panel),
                                  reference=str(ref), timeout=180, **fields)
        self.assertEqual(result.returncode, 0, result.stderr[-1500:])
        calls = table(run / "output" / output)
        self.assertEqual(len(calls), len(targets) * len(CONTROLS))
        key = "pos" if width == 1 else "pos1"
        by_site = {(r["chr"], int(r[key])): {k: v for k, v in r.items() if k != "chr"}
                   for r in calls}
        # Even the group missing a base for the first site carries a complete
        # observation for the third. Deleting its name across the BAM is unsafe.
        for chrom, pos in (("chr1", FIRST + 1), ("chr3", FIRST + 2)):
            self.assertEqual(by_site[chrom, pos]["GT"], "0/1")
            self.assertEqual(by_site["chr4", pos]["GT"], "0/0")
        for pos, ((baseline, base, full_gt, omitted_gt), offset) in sites.items():
            with self.subTest(pos=pos, repeated_offset=offset):
                full, complementary, missing, omitted = (
                    by_site[f"chr{i}", pos] for i in range(1, len(CONTROLS) + 1))
                self.assertEqual(complementary, omitted)
                self.assertEqual(missing, omitted)
                self.assertEqual((full["GT"], omitted["GT"]), (full_gt, omitted_gt))
                for j, field in enumerate(("N_REF", "N_ALT", "N_Other")):
                    self.assertEqual(int(omitted[field]), baseline[j])
                    self.assertEqual(int(full[field]), baseline[j] + int("AGC"[j] == base))
