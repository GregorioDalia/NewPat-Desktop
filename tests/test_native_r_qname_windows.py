"""CON-16. Check selective exclusion against known record identities.

An independent fixture declares the positions each record contributes before
writing the BAM. Compare two views of the same records: unique names for the
native controls and collapsed names for what can actually be inferred.
Exercise the same cases with the production filter in both callers. Coordinates
are one-based, offsets zero-based.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import product
import os
from pathlib import Path
import tempfile
import unittest

from native_engine_helpers import execute_workflow
from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON
from newpat_scientific.dnp_pileup import MPILEUP_OPTIONS
from newpat_scientific.errors import ValidationError
from newpat_scientific.files import require_snp_pileup
from newpat_scientific.settings import samtools_options
from test_native_r_edge_cases import table
from test_native_r_qname_evidence import SETTINGS, samtools


# Do not let BAQ change the declared Q12, Q13 and Q14 boundary conditions.
# test_native_r_qname_evidence separately exercises the ordinary BAQ path.
PROFILE = {**SETTINGS, "baq": False}


@dataclass(frozen=True)
class Record:
    name: str
    scores: str  # 0 below, 1 exactly at, 2 above Q13
    edit: str = ""  # one-base CIGAR insertion or deletion
    anchor: int = 0


def alignment(record):
    # Two extra bases allow an event at the last position in the window.
    bases = ("A" if record.name == "ref" else "G") * (len(record.scores) + 2)
    quality = "".join(chr(33 + 12 + int(q)) for q in record.scores) + "II"
    if not record.edit:
        return f"{len(bases)}M", bases, quality
    cut = record.anchor + 1
    if record.edit == "I":
        remaining = len(bases) - cut
        bases = bases[:cut] + "C" + bases[cut:]
        quality = quality[:cut] + "I" + quality[cut:]
    elif record.edit == "D":
        remaining = len(bases) - cut - 1
        bases = bases[:cut] + bases[cut + 1:]
        quality = quality[:cut] + quality[cut + 1:]
    else:
        raise ValueError(f"Unknown edit: {record.edit}")
    return f"{cut}M1{record.edit}{remaining}M", bases, quality


def support_pairs(size):
    masks = ["".join(bits) for bits in product("01", repeat=size)]
    return product(masks, repeat=2)


def windows(size):
    """Keep the groups far apart except for the deliberately shared windows."""
    full = "1" * size
    reference = Record("ref", full)
    yield "omitted", [reference]
    for pair in support_pairs(size):
        yield pair, [reference, *(Record("q", mask) for mask in pair)]

    # Both names repeat in the middle. With opposite gaps the union spans
    # the window but neither name can supply a whole record. Then fill one gap.
    middle = "01" + "0" * (size - 2)
    left_gap = "0" + full[1:]
    right_gap = full[:-1] + "0"
    for label, second in (("two-gaps", right_gap), ("one-gap", full)):
        yield label, [reference, Record("q", left_gap), Record("q", middle),
                      Record("b", second), Record("b", middle)]
    yield "three-copies", [reference, Record("q", left_gap),
                           Record("q", middle), Record("q", middle)]
    yield "above", [reference, Record("q", "2" * size), Record("q", middle)]

    # The repeated coordinate belongs to both targets. Only the left target
    # lacks a required position for q. Its neighbor must retain one ALT.
    yield "adjacent", [Record("ref", full + "1"), Record("q", "0" + full),
                       Record("q", middle + "0")]

    # The background indel makes the denominator observable even for a
    # flanking event. The rest of the window still contributes to the check.
    background = [reference, Record("background", full, "I", 1)]
    yield "indel-control", background
    for edit, anchor, missing in product("ID", range(size), (False, True)):
        gap = left_gap if anchor else right_gap
        event = Record("q", gap if missing else full, edit, anchor)
        duplicate = Record("q", middle if anchor else "1" + "0" * (size - 1))
        yield (edit, anchor, missing), [*background, event, duplicate]

    # An unavailable name need not occur twice at any one coordinate.
    yield "anonymous-full", [reference, Record("*", full)]
    yield "anonymous-split", [reference, Record("*", left_gap), Record("*", "1" + "0" * (size - 1))]
    yield "uncovered", []
    yield "filtered", [Record("q", "0" * size), Record("q", "0" * size)]
    # Keep an actual collision on the very last line.
    yield "last", [reference, Record("q", left_gap), Record("q", "0" * (size - 1) + "1")]


def masked_name(pos, record):
    return "*" if record.name == "*" else f"p{pos}_{record.name}"


def fixture(root, width):
    size = width + 2
    sites = {key: (32 * i + 12, records) for i, (key, records) in enumerate(windows(size))}
    length = 32 * len(sites)
    ref = root / "ref.fa"
    ref.write_text(">chr1\n" + "A" * length + "\n")
    samtools("faidx", ref)
    panel, bed = root / "panel.tsv", root / "windows.bed"
    targets = [pos + offset for key, (pos, _) in sites.items()
               for offset in range(2 if key == "adjacent" else 1)]
    with panel.open("w", newline="\n") as out:
        if width == 1:
            out.write("chr\tpos\tref\talt\n")
        for pos in targets:
            coords = str(pos) if width == 1 else f"{pos}\t{pos + 1}"
            out.write(f"chr1\t{coords}\t{'A' * width}\t{'G' * width}\n")
    bed.write_text("".join(f"chr1\t{pos - 2}\t{pos + width}\n" for pos in targets))

    def bam(label, collapse):
        source, dest = root / f"{label}.sam", root / f"{label}.bam"
        with source.open("w", newline="\n") as out:
            out.write(f"@HD\tVN:1.6\tSO:coordinate\n@SQ\tSN:chr1\tLN:{length}\n")
            for pos, records in sites.values():
                for j, record in enumerate(records):
                    name = masked_name(pos, record) if collapse else f"p{pos}_{j}"
                    cigar, seq, qual = alignment(record)
                    out.write(f"{name}\t0\tchr1\t{pos - 1}\t60\t{cigar}\t*\t0\t0\t{seq}\t{qual}\n")
        samtools("view", "-b", "-o", dest, source)
        samtools("quickcheck", dest)
        return dest

    return sites, targets, ref, panel, bed, bam("sample_0001", False), bam("masked", True)


def normalized(row):
    return {k: v for k, v in row.items() if k not in ("chr", "pos", "pos1", "pos2", "read_identity")}


@unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
class WindowEvidence(unittest.TestCase):
    def test_snp(self):
        self.check_windows(1)

    def test_dnp(self):
        self.check_windows(2)

    def check_windows(self, width):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.size = width + 2
        workflow = "snp-call" if width == 1 else "dnp-call"
        sites, targets, ref, panel, bed, control, masked = fixture(root, width)
        self.pos = {key: pos for key, (pos, _) in sites.items()}
        # First run a control with known, distinct identities.
        run = root / "run"
        if width == 1:
            fields = dict(bam=str(control), mode="bam", pileup=None)
            output = "SNPcall_output.txt"
        else:
            fields = dict(samples=[{"sample_id": control.stem, "path": str(control)}], parallel=False)
            output = "individual_outputs/full_output_sample_0001.txt"
        proc = execute_workflow(workflow, run, scientific_settings=PROFILE, panel=str(panel),
                                env=dict(os.environ, NEWPAT_DNP_KEEP_PILEUP="1", NEWPAT_PERFORMANCE_DIR=str(root / "metrics")),
                                reference=str(ref), timeout=180, **fields)
        self.assertEqual(proc.returncode, 0, proc.stderr[-1500:])
        calls = table(run / "output" / output)
        coordinate = "pos" if width == 1 else "pos1"
        self.assertCountEqual([int(row[coordinate]) for row in calls], targets)
        self.calls = {int(row[coordinate]): normalized(row) for row in calls}

        # Verify that renaming alone produces precisely the masked BAM's pileup.
        # This checks quality filtering, all event encodings and the final row.
        path = run / ("work/pileup.txt" if width == 1 else "mpileup.txt")
        args = ("mpileup", "-f", ref, "-l", bed, *MPILEUP_OPTIONS, *samtools_options(workflow, PROFILE))
        hidden = samtools(*args, masked).decode().splitlines()
        aliases = {f"p{pos}_{i}": masked_name(pos, record)
                   for pos, records in sites.values() for i, record in enumerate(records)}
        self.rows = {}
        for original, masked_row in zip(path.read_text().splitlines(), hidden, strict=True):
            fields = original.split("\t")
            if int(fields[3]):
                fields[6] = ",".join(aliases[name] for name in fields[6].split(","))
            self.assertEqual("\t".join(fields), masked_row)
            self.assertNotIn(int(fields[1]), self.rows)
            self.rows[int(fields[1])] = fields
        self.assertEqual(max(self.rows), targets[-1] + width)
        if width == 2:
            zero = table(run / "work/dnp-zero-depth.tsv")
            self.assertCountEqual([(r["chr"], int(r["position"])) for r in zero],
                                  [(r[0], pos) for pos, r in self.rows.items() if r[3] == "0"])
            self.assertEqual(set(zero[0]), {"chr", "position"})
        self.check_pairs()
        self.check_multiple_names_and_neighbors()
        self.check_indels()
        self.check_placeholders()
        self.assertFalse((run / "output/read_identity.tsv").exists())
        self.check_production(root, workflow, panel, ref, masked, targets, output)
        if width == 1:
            self.check_import(root, panel, path, calls)

    def check_production(self, root, workflow, panel, ref, masked, targets, output):
        # Derive the oracle directly from raw fields, independently of R's join
        # and grouping. Distinct names on separate coordinates are unremarkable.
        snp = workflow == "snp-call"
        run = root / "collapsed"
        (root / "hidden").mkdir()
        bam = masked.rename(root / "hidden/sample_0001.bam")
        fields = (dict(bam=str(bam), mode="bam", pileup=None) if snp else
                  dict(samples=[{"sample_id": "sample_0001", "path": str(bam)}], parallel=True))
        proc = execute_workflow(workflow, run, scientific_settings={"baq": False}, panel=str(panel),
                                env=dict(os.environ, NEWPAT_DNP_BLOCK_LOCI="19", NEWPAT_MAX_WORKERS="2"),
                                execution_mode="auto", reference=str(ref), timeout=240, **fields)
        self.assertEqual(proc.returncode, 0, proc.stderr[-1500:])
        if not os.environ.get("NEWPAT_PERFORMANCE_DIR"):
            self.assertFalse((run / "work/dnp-zero-depth.tsv").exists())
        result = {int(r["pos" if snp else "pos1"]): normalized(r) for r in table(run / "output" / output)}
        self.assertEqual(sorted(result), targets)
        expected = set()
        for target in targets:
            support = defaultdict(Counter)
            for position in range(target - 1, target + self.size - 1):
                row = self.rows.get(position)
                if row and int(row[3]):
                    for name in row[6].split(","):
                        support[name][position] += 1
            ambiguous = False
            for name, positions in support.items():
                for position, copies in positions.items():
                    if name != "*" and copies == 1:
                        continue
                    missing = name == "*"
                    exclude = missing or len(positions) == self.size
                    expected.add(("sample_0001", "chr1", target, target + self.size - 3, position,
                                  "missing_qname" if missing else "repeated_qname",
                                  "exclude_marker" if exclude else "exclude_group"))
                    ambiguous |= exclude
            with self.subTest(target=target):
                if ambiguous:
                    self.assertEqual(result[target], self.call("uncovered"))
                elif all(support[f"p{target}_q"].get(pos, 0) == 1
                         for pos in range(target - 1, target + self.size - 1)):
                    # One valid name seen once per position is indistinguishable
                    # from a single spanning record, even for disjoint fragments.
                    self.assertEqual(result[target], self.call(("1" * self.size, "0" * self.size)))
                else:
                    # Includes the collision-free controls and every omitted
                    # group. The corresponding records have known identities.
                    self.assertEqual(result[target], self.calls[target])
        # An exported individual file carries precisely the same decisions.
        by_site = defaultdict(set)
        for _, _, start, _, at, why, action in expected:
            by_site[start].add(f"{at}:{why}:{action}")
        for row in table(run / "output" / output):
            start = int(row["pos" if snp else "pos1"])
            self.assertEqual(set(row["read_identity"].split("|")), by_site[start] or {"NA"})
        events = table(run / "output/read_identity.tsv")
        self.assertCountEqual([(e["sample"], e["chr"], int(e["pos1"]), int(e["pos2"]),
                                int(e["position"]), e["reason"], e["action"]) for e in events], expected)
        self.assertEqual(result[self.pos["adjacent"]], self.call("omitted"))
        self.assertEqual(result[self.pos["adjacent"] + 1], self.call("uncovered"))
        if snp:
            # Import the exact same named observations, with the panel in
            # reverse order and no final LF. Missing names are invalid on import.
            skip = {i for k in ("anonymous-full", "anonymous-split")
                    for i in range(self.pos[k] - 1, self.pos[k] + 2)}
            imported = root / "named.pileup"
            imported.write_text("\n".join("\t".join(r) for p, r in self.rows.items() if p not in skip))
            reverse = root / "reverse.tsv"
            header, *data = panel.read_text().splitlines()
            reverse.write_text("\n".join([header, *reversed(data)]) + "\n")
            replay = root / "imported"
            proc = execute_workflow(workflow, replay, mode="pileup", pileup=str(imported),
                                    bam=None, reference=None, panel=str(reverse), timeout=180)
            self.assertEqual(proc.returncode, 0, proc.stderr[-1500:])
            self.assertEqual({int(r["pos"]): normalized(r) for r in table(replay / "output" / output)}, result)
            self.assertEqual(table(replay / "output/read_identity.tsv"),
                             [e for e in events if e["reason"] != "missing_qname"])

    def call(self, key):
        return self.calls[self.pos[key]]

    def window(self, key):
        start = self.pos[key] - 1
        return [self.rows[at] for at in range(start, start + self.size)]

    def copies(self, key, name="q"):
        return tuple(row[6].split(",").count(f"p{self.pos[key]}_{name}") for row in self.window(key))

    def signature(self, key):
        # Normalize the site and its prefix, keeping every pileup observation.
        prefix = f"p{self.pos[key]}_"
        return tuple((*row[2:6], row[6].replace(prefix, "")) for row in self.window(key))

    def check_pairs(self):
        baseline = self.call("omitted")
        self.assertEqual((baseline["N_REF"], baseline["N_ALT"], baseline["GT"]), ("1", "0", "0/0"))
        classes = defaultdict(set)
        collisions = Counter()
        for pair in support_pairs(self.size):
            with self.subTest(pair=pair):
                multiplicities = self.copies(pair)
                self.assertEqual(multiplicities, tuple(int(a) + int(b) for a, b in zip(*pair)))
                complete = pair.count("1" * self.size)
                row = self.call(pair)
                self.assertEqual((row["N_REF"], row["N_ALT"], row["N_Other"], row["GT"]),
                                 ("1", str(complete), "0", "0/1" if complete else "0/0"))
                if 0 in multiplicities:
                    self.assertEqual(complete, 0)
                if not complete:
                    self.assertEqual(row, baseline)
                if 2 in multiplicities:
                    classes[self.signature(pair)].add(complete)
                    collisions["gap" if 0 in multiplicities else "covered"] += 1
        # These are counts of constructed cases, not estimates of prevalence.
        expected = {3: (18, 19, 3), 4: (110, 65, 10)}
        ambiguous = sum(outcomes == {0, 1} for outcomes in classes.values())
        self.assertEqual((collisions["gap"], collisions["covered"], ambiguous), expected[self.size])

    def check_multiple_names_and_neighbors(self):
        baseline = self.call("omitted")
        self.assertEqual(self.copies("two-gaps")[0], 0)
        self.assertEqual(self.copies("two-gaps", "b")[-1], 0)
        self.assertEqual(self.call("two-gaps"), baseline)
        self.assertEqual(self.call("three-copies"), baseline)
        self.assertEqual(self.copies("three-copies")[1], 3)
        for label in ("one-gap", "two-gaps"):
            self.assertEqual((self.copies(label)[1], self.copies(label, "b")[1]), (2, 2))
        for label in ("one-gap", "above"):
            self.assertEqual((self.call(label)["N_ALT"], self.call(label)["GT"]), ("1", "0/1"))
        self.assertEqual(self.copies("adjacent")[:2], (0, 2))
        self.assertEqual(self.call("adjacent"), baseline)
        neighbor = self.calls[self.pos["adjacent"] + 1]
        self.assertEqual((neighbor["N_ALT"], neighbor["GT"]), ("1", "0/1"))
        self.assertEqual(self.call("last"), baseline)
        self.assertEqual(self.copies("last")[-1], 2)

    def check_indels(self):
        for edit, anchor, missing in product("ID", range(self.size), (False, True)):
            with self.subTest(edit=edit, anchor=anchor, missing=missing):
                label = edit, anchor, missing
                copies = self.copies(label)
                self.assertIn(2, copies)
                self.assertEqual(0 in copies, missing)
                bases = self.window(label)[anchor][4]
                # The fixed background already contains an insertion at offset 1.
                self.assertEqual(bases.count("+1"), int(anchor == 1) + int(edit == "I"))
                self.assertEqual(bases.count("-1"), int(edit == "D"))
                if edit == "D" and anchor < self.size - 1 and not missing:
                    self.assertIn("*", self.window(label)[anchor + 1][4])
                    self.assertEqual(copies[anchor + 1], 1)
                row = self.call(label)
                if missing:
                    self.assertEqual(row, self.call("indel-control"))
                self.assertEqual((row["N_REF"], row["N_ALT"], row["GT"]), ("1", "0", "0/0"))
                # A deletion anchored on the left flank reaches the first central base.
                central = 0 < anchor < self.size - 1 or (edit == "D" and anchor == 0)
                marked = 1 + int(not missing and central)
                self.assertEqual(int(row["reads_discarded_for_indels"]), marked)
                self.assertAlmostEqual(float(row["ratio_reads_discarded_for_indels"]),
                                       marked / (2 if missing else 3), delta=0.00051)

    def check_placeholders(self):
        self.assertEqual(self.signature("anonymous-full"), self.signature("anonymous-split"))
        for row in self.window("anonymous-split"):
            self.assertEqual(row[3], "2")
            self.assertEqual(row[6].split(","), [f'p{self.pos["anonymous-split"]}_ref', "*"])
        self.assertEqual(self.call("anonymous-split"), self.call("omitted"))
        self.assertEqual(self.call("anonymous-full")["GT"], "0/1")
        self.assertTrue(all(r[3:] == ["0", "*", "*", "*"] for r in self.window("filtered")))
        first = self.pos["uncovered"] - 1
        self.assertTrue(self.rows.keys().isdisjoint(range(first, first + self.size)))
        for key in ("uncovered", "filtered"):
            row = self.call(key)
            self.assertEqual((row["N_REF"], row["N_ALT"], row["N_Other"], row["GT"]),
                             ("0", "0", "0", "NA"))
        self.assertEqual(self.call("filtered"), self.call("uncovered"))

    def check_import(self, root, panel, path, calls):
        # An absent identity remains invalid even when it occurs only once per row.
        imported = root / "import.pileup"
        imported.write_text("\n".join("\t".join(r) for r in self.window("anonymous-split")))
        with self.assertRaisesRegex(ValidationError, "QNAME mancante"):
            require_snp_pileup(imported)
        # The final flank in the masked view has a collision even without LF.
        imported.write_text("\n".join("\t".join(r) for r in self.window("last")))
        require_snp_pileup(imported)
        # Importing known identities cannot reapply the Q40 acquisition threshold.
        content = path.read_bytes().removesuffix(b"\n")
        imported.write_bytes(content)
        replay = root / "replay"
        proc = execute_workflow("snp-call", replay, mode="pileup", pileup=str(imported),
                                bam=None, reference=None, panel=str(panel), timeout=180,
                                scientific_settings={"min_base_quality": 40})
        self.assertEqual(proc.returncode, 0, proc.stderr[-1500:])
        self.assertEqual(table(replay / "output/SNPcall_output.txt"), calls)
        self.assertEqual(imported.read_bytes(), content)
