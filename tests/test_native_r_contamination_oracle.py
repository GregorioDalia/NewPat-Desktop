"""Exact per-site, sample mean and sample SD oracles over input count grids."""

from fractions import Fraction
import math
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import unittest

from newpat_scientific.files import require_count_input
from newpat_scientific.presentation import _copy_table
from newpat_scientific.settings import settings_context

from downstream_oracle_tables import alleles, coordinate as make_coordinate, coordinate_header, write_table
from native_engine_helpers import execute_workflow
from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON
from test_native_r_edge_cases import HELPERS, PAYLOAD, table


def coordinate(marker, locus):
    # This independent (non-CPI) model also supports arbitrary contig names.
    return make_coordinate(marker, locus, "NA" if locus % 3 == 0 else "01")


def write_samples(inputs, marker):
    inputs.mkdir()
    header = (*coordinate_header(marker), "N_REF", "N_ALT", "N_Other", "ratio_REF_ALT")
    panel = []
    grid = []
    # Each depth stratum spans all 91 possible REF counts out of 90.
    # REF-dependent depth distinguishes the arithmetic mean from a pooled read fraction.
    for group, other in enumerate((0, 10, 11, 24)):
        for ref in range(91):
            locus = 1 + 91 * group + ref
            coord = coordinate(marker, locus)
            panel.append(coord)
            copies = 3 if 9 <= ref <= 70 else 1
            grid.append((*coord, ref * copies, (90 - ref) * copies, other * copies, 0.5))
    # Same positions, different contig. Neither row can enter the panel.
    grid.extend([("1", *coordinate(marker, 1)[1:], 90, 0, 0, 0.5),
                 ("1", *coordinate(marker, 3)[1:], 88, 2, 0, 0.5)])
    write_table(inputs / "grid.txt", header, reversed(grid))
    start = coordinate(marker, 1)
    write_table(inputs / "single.txt", (*header, "REF", "ALT"), [(*start, 89, 1, 0, 0.5, *alleles(marker))])
    write_table(inputs / "zero.txt", header, [(*start, 0, 90, 0, 0.5)])
    write_table(inputs / "no_support.txt", header, [(*start, 0, 0, 25, 0.5)])
    write_table(inputs / "empty.txt", header, [])
    return panel


@unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
class ContaminationOracles(unittest.TestCase):
    def test_imported_sample_values_are_not_rebound_to_matching_aliases(self):
        for order in ((2, 1), (1, 2)):
            with self.subTest(order=order), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                panel = root / "panel.tsv"
                write_table(panel, ("chr", "pos"), [("1", 37)])
                labels = {f"table_{i:04d}": f"table_{n:04d}.tsv" for i, n in enumerate(order, 1)}
                header = ("sample", "SourceID", "chr", "pos", "REF", "ALT", "N_REF", "N_ALT", "N_Other")
                samples = []
                for alias, n in zip(labels, order, strict=True):
                    source = root / labels[alias]
                    write_table(source, header, [(source.stem, f"S{n}", "1", 37, "A", "T", 97-n, 3+n, 0)])
                    self.assertEqual(require_count_input(source, "SNP", cpi=False), [])
                    samples.append({"path": str(source), "name": alias + ".txt"})
                originals = {p: p.read_bytes() for p in root.iterdir()}
                run = root / "run"
                result = execute_workflow("contamination", run, panel=str(panel), samples=samples,
                                          marker_type="SNP", presentation={"samples": labels, "pairs": {}})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(originals, {p: p.read_bytes() for p in originals})
                out, display = run / "output", run / "output/presentation"
                self.assertEqual(table(display / "sample-map.tsv"), [
                    {"internal_id": key, "original_name": name, "display_name": name} for key, name in labels.items()])
                self.assertEqual(table(display / "Contamination_summary.txt"), [
                    dict(row, individuo=labels[row["individuo"]]) for row in table(out / "contamination_summary.txt")])
                for alias, name in labels.items():
                    native, = table(out / f"contamination_{alias}.txt")
                    self.assertEqual({key: native[key] for key in header}, table(root / name)[0])
                    readable, = display.glob(f"*__{alias}_*_Contamination.txt")
                    row, = table(readable)
                    self.assertEqual(row.pop("Sample"), name)
                    row["sample"] = row.pop("Input_sample")
                    self.assertEqual(row, native)

    def test_reimport_readable_calls_preserves_both_sample_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            panel = root / "panel.tsv"
            write_table(panel, ("chr", "pos"), [("1", 37), ("1", 38)])
            calls, exported = root / "calls.txt", root / "Display_SNP.txt"
            write_table(calls, ("chr", "pos", "REF", "ALT", "N_REF", "N_ALT", "N_Other"),
                        [("1", 37, "A", "T", 97, 3, 0), ("1", 38, "A", "T", 96, 4, 0)])
            _copy_table(calls, exported, {}, sample="Display.bam")
            original = exported.read_bytes()
            self.assertEqual(require_count_input(exported, "SNP", cpi=False), [])
            run = root / "run"
            result = execute_workflow("contamination", run, panel=str(panel), marker_type="SNP",
                                      samples=[{"path": str(exported), "name": "table_0001.txt"}],
                                      presentation={"samples": {"table_0001": exported.name}, "pairs": {}})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(exported.read_bytes(), original)
            out = run / "output"
            self.assertEqual(table(out / "contamination_summary.txt")[0]["mean_contamination"], "0.035")
            native = table(out / "contamination_table_0001.txt")
            self.assertEqual([row["Sample"] for row in native], ["Display.bam", "Display.bam"])
            readable, = (out / "presentation").glob("*_Contamination.txt")
            rows = table(readable)
            for row in rows:
                self.assertEqual(row["Sample"], exported.name)
                row["Sample"] = row.pop("Input_Sample")
            self.assertEqual(rows, native)

    def check_sample(self, output, name, summary, expected):
        rows = table(output / f"contamination_{name}.txt")
        # Keep chromosome as a string and both DNP positions in the key.
        observed = {}
        for row in rows:
            positions = ("pos",) if "pos" in row else ("pos1", "pos2")
            key = (row["chr"], *(int(row[pos]) for pos in positions))
            self.assertNotIn(key, observed)
            observed[key] = (int(row["N_unexpected"]), float(row["contamination"]))
        self.assertEqual(observed.keys(), expected.keys())
        for locus, (unexpected, value) in expected.items():
            with self.subTest(sample=name, locus=locus):
                self.assertEqual(observed[locus][0], unexpected)
                self.assertAlmostEqual(observed[locus][1], float(value), places=12)
        values = [value for _, value in expected.values()]
        self.assertEqual(int(summary["informative_sites"]), len(values))
        for column, value in (("mean_contamination", statistics.mean(values) if values else None),
                              ("sd_contamination", statistics.stdev(values) if len(values) > 1 else None)):
            if value is None:
                self.assertEqual(summary[column], "NA")
            else:
                self.assertTrue(math.isclose(float(summary[column]), float(value), rel_tol=1e-12, abs_tol=1e-14),
                                (name, column, value, summary[column]))

    def test_identity_matches_omission_in_each_sample_and_roundtrips_as_one_table(self):
        for marker in ("SNP", "DNP"):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sites = [make_coordinate(marker, number, "chr1") for number in range(1, 5)]
                panel = root / "panel.tsv"
                write_table(panel, coordinate_header(marker), sites)
                header = (*coordinate_header(marker), "REF", "ALT", "N_REF", "N_ALT", "N_Other", "GT")
                # An ordinary no-call and a safely omitted group are informative.
                keep = [(*sites[0], *alleles(marker), 97, 3, 0, "NA"),
                        (*sites[1], *alleles(marker), 95, 5, 0, "0/0"),
                        (*sites[2], *alleles(marker), 100, 0, 0, "0/0")]
                partial = f"{sites[1][1] - 1}:repeated_qname:exclude_group"
                excluded = (*sites[-1], *alleles(marker), 0, 0, 0, "NA",
                            f"{sites[-1][-1] + 1}:missing_qname:exclude_marker")
                annotated = [(*keep[0], "NA"), (*keep[1], partial), (*keep[2], "NA"), excluded]
                source = root / "sample.txt"
                write_table(source, (*header, "read_identity"), annotated)
                exported = root / "readable.txt"
                _copy_table(source, exported, {}, sample="Original.bam")
                write_table(root / "empty.txt", (*header, "read_identity"), [excluded])
                write_table(root / "control.txt", header, keep)
                sources = [source, exported, root / "control.txt", root / "empty.txt"]
                original = {p: p.read_bytes() for p in sources}
                for include in (True, False):
                    run = root / str(include)
                    result = execute_workflow("contamination", run, panel=str(panel), marker_type=marker,
                                              samples=[{"name": p.name, "path": str(p)} for p in sources],
                                              scientific_settings={"include_zero": include})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    rows = table(run / "output/contamination_summary.txt")
                    expected = {key: (n, Fraction(n, 100)) for key, n in zip(sites, (3, 5, 0)) if n or include}
                    self.assertEqual({row["individuo"] for row in rows}, {p.stem for p in sources})
                    for row in rows:
                        name = row["individuo"]
                        self.check_sample(run / "output", name, row, {} if name == "empty" else expected)
                    report = json.loads((run / "work/scientific-validation.json").read_bytes())
                    events = table(run / report["artifacts"]["read-identity"]["path"])
                    self.assertCountEqual([(e["sample"], e["action"]) for e in events],
                        [(name, "exclude_marker") for name in ("sample", "readable", "empty")]
                        + [(name, "exclude_group") for name in ("sample", "readable")])
                    self.assertEqual({p: p.read_bytes() for p in sources}, original)

    def test_external_count_coordinates_match_the_same_two_panel_loci(self):
        for marker in ("SNP", "DNP"):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                panel = root / "panel.tsv"
                sites = [make_coordinate(marker, number, f"chr{number}") for number in (1, 2)]
                write_table(panel, coordinate_header(marker), sites)
                header = (*coordinate_header(marker), "REF", "ALT", "N_REF", "N_ALT", "N_Other")
                calls = [(*site, *alleles(marker), 100-alt, alt, 0) for site, alt in zip(sites, (1, 9))]
                source = root / "control.txt"
                write_table(source, header, calls)
                original = source.read_bytes()
                samples = [{"path": str(source), "name": source.name}]
                for name, old, new in (("pad", b"chr2", b" chr2 "), ("quoted", b"chr2", b'"chr2"'),
                                       ("position", b"\t20\t", b'\t"20"\t')):
                    path = root / f"{name}.txt"
                    path.write_bytes(original.replace(old, new))
                    self.assertNotEqual(path.read_bytes(), original)
                    samples.append({"path": str(path), "name": path.name})
                before = {p: p.read_bytes() for p in root.iterdir()}
                run = root / "run"
                result = execute_workflow("contamination", run, panel=str(panel), samples=samples, marker_type=marker)
                self.assertEqual(result.returncode, 0, result.stderr)
                summary = table(run / "output" / "contamination_summary.txt")
                self.assertEqual({row["individuo"] for row in summary}, {"control", "pad", "quoted", "position"})
                expected = {key: (n, Fraction(n, 100)) for key, n in zip(sites, (1, 9))}
                for row in summary:
                    self.check_sample(run / "output", row["individuo"], row, expected)
                self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_exact_grid_at_and_on_both_sides_of_cutoffs(self):
        # Truth given directly in integer grid coordinates. The baseline Other
        # boundary is 10/(90+10), not 10/90. The two relaxed genotype limits
        # are asymmetric to catch swapped or incorrectly shared cutoffs.
        profiles = (
            ({}, (0, 1), 9, 81, True),
            ({"other_fraction_max": .2, "homozygous_alt_max": .2,
              "homozygous_ref_min": .7, "include_zero": False}, (0, 1, 2), 18, 63, False),
            ({"other_fraction_max": 0, "homozygous_alt_max": .02,
              "homozygous_ref_min": .98, "include_zero": True}, (0,), 1, 89, True),
        )
        for marker in ("SNP", "DNP"):
            for settings, groups, alt_end, ref_begin, include_zero in profiles:
                with self.subTest(marker=marker, settings=settings), tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    inputs = root / "samples"
                    panel = root / "panel.tsv"
                    write_table(panel, coordinate_header(marker) if marker == "SNP" else None, write_samples(inputs, marker))
                    output = root / "output"
                    script = PAYLOAD / "scientific/vendor/NEWPAT/contamination/detect_contamination.R"
                    with settings_context("contamination", settings, root / "work"):
                        env = dict(os.environ, NEWPAT_PARALLEL_HELPER=str(HELPERS / "parallel.R"),
                                   NEWPAT_EXECUTION_MODE="serial")
                        process = subprocess.run(["Rscript", str(script), str(panel), str(inputs), str(output)],
                                                 env=env, text=True, capture_output=True, timeout=90)
                    self.assertEqual(process.returncode, 0, process.stderr)
                    expected = {}
                    for group in groups:
                        for ref in (*range(alt_end + 1), *range(ref_begin, 91)):
                            minor = min(ref, 90 - ref)
                            if include_zero or minor:
                                locus = 1 + 91 * group + ref
                                copies = 3 if 9 <= ref <= 70 else 1
                                expected[coordinate(marker, locus)] = (minor * copies, Fraction(minor, 90))
                    summaries = {row["individuo"]: row for row in table(output / "contamination_summary.txt")}
                    self.assertEqual(summaries.keys(), {"grid", "single", "zero", "empty", "no_support"})
                    single, = table(output / "contamination_single.txt")
                    self.assertEqual((single["REF"], single["ALT"]), alleles(marker))
                    start = coordinate(marker, 1)
                    for name, rows in (("grid", expected), ("single", {start: (1, Fraction(1, 90))}),
                                       ("zero", {start: (0, Fraction(0))} if include_zero else {}),
                                       ("empty", {}), ("no_support", {})):
                        self.check_sample(output, name, summaries[name], rows)

    def test_boolean_count_is_not_a_read(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            panel, sample, output = root / "panel.tsv", root / "sample.txt", root / "output"
            write_table(panel, ("chr", "pos"), [("chr1", 3)])
            write_table(sample, ("chr", "pos", "N_REF", "N_ALT", "N_Other"), [("chr1", 3, "T", 0, 0)])
            script = PAYLOAD / "scientific/vendor/NEWPAT/contamination/detect_contamination.R"
            with settings_context("contamination", {}, root / "work"):
                env = dict(os.environ, NEWPAT_PARALLEL_HELPER=str(HELPERS / "parallel.R"),
                           NEWPAT_EXECUTION_MODE="serial")
                proc = subprocess.run(["Rscript", str(script), str(panel), str(sample), str(output)],
                                      env=env, text=True, capture_output=True, timeout=90)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("counts must be finite nonnegative integers", proc.stderr)
            self.assertFalse((output / "contamination_summary.txt").exists())
