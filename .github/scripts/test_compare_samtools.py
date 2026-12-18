"""Paired native runs must agree on individual files as well as oracle coverage."""

import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from compare_native_oracles import compare_reports
from compare_samtools import BASELINE, CANDIDATE, EXPECTED
from test_native_evidence import COMMIT, native_fixture


ROOT = Path(__file__).resolve().parents[2]


class CompareSamtoolsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        paths, sources, report = native_fixture()
        self.enterContext(patch("native_evidence.git_native_test_paths", return_value=paths))
        self.enterContext(patch("native_evidence.git_source", side_effect=lambda commit, path: sources[path]))
        for arch, machine in (("arm64", "aarch64"), ("amd64", "x86_64")):
            evidence = self.root / f"scientific-oracles-{arch}"
            evidence.mkdir()
            (evidence / "source-commit").write_text(COMMIT)
            (evidence / "architecture.txt").write_text(f"runner={machine}\nimage=linux/{arch}\nR={machine}\n")
            for folder, version, digest in ((evidence / "baseline", BASELINE, "b"), (evidence, CANDIDATE, "c")):
                snapshots = folder / "fingerprints"
                snapshots.mkdir(parents=True)
                (folder / "native-r.json").write_text(json.dumps(dict(report, samtools_version=version)))
                (folder / "image-id").write_text("sha256:" + "d" * 64)
                (folder / "samtools.sha256").write_text(digest * 64)
                for case, names in EXPECTED.items():
                    files = {key: {"bytes": 24, "sha256": "e" * 64} for key in names}
                    (snapshots / (case + ".json")).write_text(json.dumps(files))
        self.arm = self.root / "scientific-oracles-arm64"
        self.before = self.arm / "baseline"

    def compare(self):
        return compare_reports(self.root, COMMIT, samtools=True)

    def test_both_runners_need_independent_pairs(self):
        summary = self.compare()
        self.assertEqual(summary.count("fingerprints matched exactly"), 2)
        self.assertIn("AMD64 and ARM64 agreed on 31 input and 43 result fingerprints", summary)
        (self.before / "fingerprints/mixed.json").unlink()
        with self.assertRaisesRegex(ValueError, "case inventory"):
            self.compare()

    def test_equally_incomplete_captures_are_rejected(self):
        for folder in (self.arm, self.before):
            path = folder / "fingerprints/family.json"
            files = json.loads(path.read_bytes())
            del files["dnp_postnatal"]
            path.write_text(json.dumps(files))
        with self.assertRaisesRegex(ValueError, "Unexpected files"):
            self.compare()

    def test_different_input_pileup_or_numerical_output_fails_despite_equal_passing_tests(self):
        for case, name in (("alignment-inputs", "sample_0001.cram"), ("timing-snp", "pileup"),
                           ("family", "snp_prenatal"), ("gzip-dnp-call", "table")):
            with self.subTest(case=case):
                path = self.before / "fingerprints" / (case + ".json")
                original = path.read_bytes()
                files = json.loads(original)
                files[name]["sha256"] = "1" * 64
                path.write_text(json.dumps(files))
                with self.assertRaisesRegex(ValueError, case + "/" + name):
                    self.compare()
                path.write_bytes(original)

    def test_equal_pairs_cannot_hide_cross_architecture_differences(self):
        # Both versions agree on each runner. Only comparing the two runners exposes the drift.
        for case, name, field, value in (
            ("reference-inputs", "genome.zip", "sha256", "9" * 64),
            ("alignment-inputs", "sample_0001.cram", "bytes", 26),
            ("mixed", "snp-pileup-1", "sha256", "0" * 64),
            ("family", "dnp_prenatal", "bytes", 25),
        ):
            with self.subTest(case=case, field=field):
                paths = [root / "fingerprints" / (case + ".json") for root in (self.arm, self.before)]
                previous = [p.read_bytes() for p in paths]
                for path, data in zip(paths, previous, strict=True):
                    files = json.loads(data)
                    files[name][field] = value
                    path.write_text(json.dumps(files))
                with self.assertRaisesRegex(ValueError, "AMD64 and ARM64.*" + case + "/" + name):
                    self.compare()
                for path, data in zip(paths, previous, strict=True):
                    path.write_bytes(data)

    def test_changed_environment_duplicate_version_or_different_cases_fail(self):
        path = self.before / "native-r.json"
        original = json.loads(path.read_bytes())
        cases = [dict(row, case=row["case"] + " changed") for row in original["subcases"]]
        for change in ({"passed": False}, {"samtools_version": CANDIDATE}, {"r_version": "other"},
                       {"subcases": cases}):
            with self.subTest(change=change):
                path.write_text(json.dumps({**original, **change}))
                with self.assertRaises(ValueError):
                    self.compare()
        path.write_text(json.dumps(original))
        for name, value in (("image-id", "sha256:" + "f" * 64), ("samtools.sha256", "c" * 64)):
            path = self.before / name
            previous = path.read_bytes()
            path.write_text(value)
            with self.assertRaises(ValueError):
                self.compare()
            path.write_bytes(previous)

    def test_capture_and_replay_restore_identical_bytes_and_refuse_missing_inputs(self):
        spec = importlib.util.spec_from_file_location("native_helpers", ROOT / "tests/native_r_helpers.py")
        helpers = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helpers)
        shared = self.root / "inputs"
        shared.mkdir()
        source = self.root / "synthetic.bam"
        source.write_bytes(b"first header")
        files = {source.name: source}
        with patch.dict(os.environ, NEWPAT_SAMTOOLS_EVIDENCE=str(self.arm), NEWPAT_SAMTOOLS_INPUTS=str(shared),
                        NEWPAT_SAMTOOLS_MODE="capture"):
            helpers.comparison_files("case", files, share=True)
            source.write_bytes(b"second header")
            os.environ.update(NEWPAT_SAMTOOLS_EVIDENCE=str(self.before), NEWPAT_SAMTOOLS_MODE="replay")
            helpers.comparison_files("case", files, share=True)
            self.assertEqual(source.read_bytes(), b"first header")
            self.assertEqual((self.before / "case.json").read_bytes(), (self.arm / "case.json").read_bytes())
            with self.assertRaises(FileNotFoundError):
                helpers.comparison_files("other", files, share=True)
