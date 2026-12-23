from __future__ import annotations

from copy import deepcopy
import csv
import hashlib
import json
import math
from pathlib import Path
import tempfile
import unittest

from newpat_scientific.cpi import normalize_pairs, prepare_cpi, publish_cpi_summary
from newpat_scientific.errors import ValidationError


class CpiEngineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="newpat CPI engine ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.inputs = self.root / "original inputs ,= è"
        self.inputs.mkdir()
        self.panel = self.inputs / "panel ,=.tsv"
        self.panel.write_bytes(b"chr\tpos1\tpos2\r\nchr1\t100\t101\r\nchr1\t200\t201\r\n")
        self.popfreq = self.inputs / "population ,=.tsv"
        self.popfreq.write_bytes(b"chr\tpos1\tpos2\tRef_f.pop\tAlt_f.pop\r\nchr1\t100\t101\t0,8\t0,2\r\n")
        self.sample_bytes = b"chr pos1 pos2 REF ALT N_REF N_ALT N_Other total_count\r\nchr1 100 101 AC GT 98 2 0 100\r\n"
        samples = []
        for number, name in enumerate(("MotherA.txt", "FatherB.txt", "FatherC.txt")):
            path = self.inputs / f"alias_{number:04d}.txt"
            path.write_bytes(self.sample_bytes)
            samples.append({"path": str(path), "name": name})
        self.run = self.root / "run è"
        self.request = {
            "schema_version": 1, "workflow": "cpi", "samples": samples,
            "pairs": " A : B , A:C ", "mother_prefix": "Mother", "father_prefix": "Father",
            "popfreq": str(self.popfreq), "cutoff_mode": "all", "cutoffs": [],
            "err_const": 0.00008923, "work_dir": str(self.run / "work"),
            "out_dir": str(self.run / "output"),
        }

    def snapshot(self):
        return {str(path.relative_to(self.root)): (
            ("symlink", str(path.readlink())) if path.is_symlink()
            else ("directory", None) if path.is_dir() else ("file", path.read_bytes())
        ) for path in self.root.rglob("*")}

    def reject(self, request):
        before = self.snapshot()
        with self.assertRaises(ValidationError):
            prepare_cpi(request)
        self.assertEqual(self.snapshot(), before)

    def panel_request(self):
        return {**self.request, "cutoff_mode": "panel",
                "cutoffs": [{"label": "", "path": str(self.panel)}]}

    def test_population_alias_only_changes_chr_and_records_both_hashes(self):
        population = ("pos1\tchr\tpos2\tRef_f.pop\tAlt_f.pop\tannotation\n"
                      "100\t1\t101\t0,80\t0,20\t1\n"
                      "200\tNC_000001.11\t201\t0.5\t0.5\tchr1\n")
        self.popfreq.write_bytes(population.encode("utf-8-sig"))
        original = self.popfreq.read_bytes()
        argv = prepare_cpi(self.request)
        staged = Path(argv[argv.index("--popfreq") + 1])
        self.assertEqual(staged.read_text(), population.replace("100\t1\t", "100\tchr1\t"))
        self.assertEqual(self.popfreq.read_bytes(), original)
        report = json.loads((self.run / "work/input-validation.json").read_text(encoding="utf-8"))
        self.assertEqual(report["normalizations"], [{
            "source": str(self.popfreq), "prepared": str(staged),
            "source_sha256": hashlib.sha256(original).hexdigest(),
            "prepared_sha256": hashlib.sha256(staged.read_bytes()).hexdigest(),
        }])

    def test_only_confirmed_missing_paternal_counts_are_published(self):
        request = {**self.request, "marker_type": "DNP", "scientific_settings": {"other_fraction_max": 1},
                   "cutoff_mode": "named", "cutoffs": [{"label": "Group A", "path": str(self.panel)}]}
        prepare_cpi(request)
        summary = self.run / "output/Summary_FetalFraction_CPI.csv"
        original = (b'"Pair","Cutoff","N_sites_mother","N_sites_father","CPI_medianFF"\n'
                    b'"MotherA-FatherB_DNPs","Group A",1,NA,NA\n'
                    b'"MotherA-FatherC_DNPs","Group A",1,1,1.255\n')
        summary.write_bytes(original)
        with self.assertRaisesRegex(ValidationError, "unable to reconcile"):
            publish_cpi_summary(request)
        self.assertEqual(summary.read_bytes(), original)
        father = self.run / "work/inputs/FatherB.txt"
        father.write_bytes(self.sample_bytes.replace(b"98 2 0", b"0 0 100"))
        summary.write_bytes(original.replace(b",1,NA,", b",2,NA,"))
        with self.assertRaisesRegex(ValidationError, "unable to reconcile"):
            publish_cpi_summary(request)
        summary.write_bytes(original)
        publish_cpi_summary(request)
        self.assertEqual(summary.read_bytes(), original.replace(b",1,NA,", b",1,1,"))
        self.assertEqual((self.run / "work/native-Summary_FetalFraction_CPI.csv").read_bytes(), original)

    def test_population_quotes_are_decoded_once_for_native_tsv(self):
        population = ('"chr"\tpos1\t"pos2"\t"Ref_f.pop"\tAlt_f.pop\t"source pos label"\r\n'
                      '"chr1"\t"100"\t101\t"0,80"\t0,20\t"label ""A"""\r\n'
                      'chr1\t200\t201\t1\t"1e-400"\tother\r\n').encode("utf-8-sig")
        self.popfreq.write_bytes(population)
        argv = prepare_cpi(self.request)
        staged = Path(argv[argv.index("--popfreq") + 1])
        self.assertNotEqual(staged, self.popfreq)
        self.assertEqual(staged.read_bytes(),
                         b'chr\tpos1\tpos2\tRef_f.pop\tAlt_f.pop\tsource pos label\n'
                         b'chr1\t100\t101\t0,80\t0,20\tlabel "A"\n'
                         b'chr1\t200\t201\t1\t1e-400\tother\n')
        self.assertEqual(self.popfreq.read_bytes(), population)
        report = json.loads((self.run / "work/input-validation.json").read_text(encoding="utf-8"))
        copy, = report["normalizations"]
        self.assertEqual(copy["source_sha256"], hashlib.sha256(population).hexdigest())
        self.assertEqual(copy["prepared_sha256"], hashlib.sha256(staged.read_bytes()).hexdigest())

    def test_unrepresentable_population_fields_rejected_before_staging(self):
        for separator in ("\t", "\n", "\r", "\0"):
            for header in (True, False):
                with self.subTest(separator=separator, header=header):
                    unsafe = f'"one{separator}two"'
                    name, value = (unsafe, "data") if header else ("annotation", unsafe)
                    self.popfreq.write_bytes((f"chr\tpos1\tpos2\tRef_f.pop\tAlt_f.pop\t{name}\n"
                                              f"chr1\t100\t101\t0.8\t0.2\t{value}\n").encode())
                    self.reject(self.request)

    def test_ambiguous_chromosome_quotes_rejected_before_staging(self):
        original = self.popfreq.read_bytes()
        for chromosome in (b"'chr1'", b'chr1"', b'"""chr1"""'):
            with self.subTest(chromosome=chromosome):
                self.popfreq.write_bytes(original.replace(b"chr1", chromosome))
                self.reject(self.request)

    def test_frequency_duplicates_rejected_without_panel_before_staging(self):
        self.popfreq.write_bytes(self.popfreq.read_bytes() + b"1\t100\t101\t0.8\t0.2\n")
        self.reject(self.request)

    def test_mixed_sample_spellings_are_resolved_without_changing_loci_or_originals(self):
        source = Path(self.request["samples"][0]["path"])
        original = self.sample_bytes.replace(b"chr1", b"1") + b"chr1 200 201 AA TT 25 75 0 100\r\n"
        source.write_bytes(original)
        argv = prepare_cpi(self.panel_request())
        self.assertEqual(Path(argv[argv.index("--popfreq") + 1]), self.popfreq)
        staged = self.run / "work/inputs/MotherA.txt"
        with staged.open() as handle:
            rows = list(csv.reader(handle, delimiter="\t"))
        self.assertEqual(rows[1:], [["chr1", "100", "101", "AC", "GT", "98", "2", "0", "100"],
                                    ["chr1", "200", "201", "AA", "TT", "25", "75", "0", "100"]])
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual((staged.parent / "FatherB.txt").read_bytes(), self.sample_bytes)

    def test_all_stages_reused_samples_once_without_modifying_any_input(self):
        before = {path: path.read_bytes() for path in self.inputs.iterdir()}
        argv = prepare_cpi(self.request)
        self.assertEqual(argv, [
            "--pileup_dir", str(self.run / "work/inputs"), "--out_dir", str(self.run / "output"),
            "--pairs=A:B,A:C", "--mother_prefix=Mother", "--father_prefix=Father",
            "--popfreq", str(self.popfreq), "--err_const", str(self.request["err_const"]),
            "--min_fetal_reads", "2",
        ])
        staged = self.run / "work/inputs"
        self.assertEqual({path.name for path in staged.iterdir()}, {"MotherA.txt", "FatherB.txt", "FatherC.txt"})
        self.assertTrue(all(path.read_bytes() == self.sample_bytes for path in staged.iterdir()))
        self.assertEqual({path: path.read_bytes() for path in self.inputs.iterdir()}, before)
        self.assertEqual({path.name for path in (self.run / "work").iterdir()}, {"inputs", "input-validation.json"})
        self.assertEqual(list((self.run / "output").iterdir()), [])

    def test_single_panel_preserves_native_path_label_and_normalization(self):
        original = self.panel.read_bytes()
        argv = prepare_cpi(self.panel_request())
        normalized = self.run / "work/DNPpanel.txt"
        self.assertEqual(argv[-1], f"--cutoff_map={normalized}")
        self.assertEqual(normalized.read_text(encoding="utf-8"),
                         "n°DNP\tchr\tpos1\tpos2\nDNP001\tchr1\t100\t101\nDNP002\tchr1\t200\t201\n")
        self.assertEqual(self.panel.read_bytes(), original)

    def test_named_cutoffs_keep_order_and_labels_with_spaces_unicode_and_hyphen(self):
        request = {**self.request, "cutoff_mode": "named", "cutoffs": [
            {"label": " -First è ", "path": str(self.panel)},
            {"label": "Second", "path": str(self.panel)},
        ]}
        argv = prepare_cpi(request)
        self.assertEqual(argv[-1], f"--cutoff_map=-First è={self.run / 'work/cutoff_001.tsv'},"
                         f"Second={self.run / 'work/cutoff_002.tsv'}")
        self.assertEqual((self.run / "work/cutoff_001.tsv").read_bytes(),
                         (self.run / "work/cutoff_002.tsv").read_bytes())

    def test_prefixes_can_be_empty_or_start_with_a_hyphen(self):
        request = deepcopy(self.request)
        request.update(pairs="A:B", mother_prefix="", father_prefix="--father=è", err_const=0.01)
        request["samples"] = [
            {**request["samples"][0], "name": "A.txt"},
            {**request["samples"][1], "name": "--father=èB.txt"},
        ]
        argv = prepare_cpi(request)
        self.assertIn("--mother_prefix=", argv)
        self.assertIn("--father_prefix=--father=è", argv)
        self.assertEqual(argv[argv.index("--err_const") + 1], "0.01")
        self.assertTrue((self.run / "work/inputs/--father=èB.txt").is_file())

    def test_exact_shared_mother_father_filename_is_rejected(self):
        request = deepcopy(self.request)
        request.update(pairs="A:A", mother_prefix="", father_prefix="")
        request["samples"] = [{**request["samples"][0], "name": "A.txt"}]
        self.reject(request)

    def test_sample_roles_are_consistent_across_all_pairs(self):
        for pairs, mother, father in (("A:B,B:C", "", ""), ("B:C,A:B", "", ""),
                                      ("A:B,XB:C", "", "X")):
            with self.subTest(pairs=pairs, prefixes=(mother, father)):
                with self.assertRaisesRegex(ValidationError, "ruoli madre/padre incompatibili"):
                    normalize_pairs(pairs, mother, father)
        self.assertEqual(normalize_pairs("A:B,A:C,D:B", "", ""),
                         ("A:B,A:C,D:B", ["A.txt", "B.txt", "C.txt", "D.txt"]))
        self.assertEqual(normalize_pairs("A:B,B:C", "Mother", "Father"),
                         ("A:B,B:C", ["MotherA.txt", "FatherB.txt", "MotherB.txt", "FatherC.txt"]))

    def test_cross_pair_role_conflict_fails_before_staging(self):
        request = deepcopy(self.request)
        request.update(pairs="A:B,B:C", mother_prefix="", father_prefix="")
        for sample, name in zip(request["samples"], ("A.txt", "B.txt", "C.txt")):
            sample["name"] = name
        before = self.snapshot()
        with self.assertRaisesRegex(ValidationError, "ruoli madre/padre incompatibili"):
            prepare_cpi(request)
        self.assertEqual(self.snapshot(), before)

    def test_same_file_cannot_impersonate_distinct_samples_through_paths_or_hardlinks(self):
        source = Path(self.request["samples"][0]["path"])
        linked = self.inputs / "same-sample-hardlink.txt"
        linked.hardlink_to(source)
        for path in (source, linked):
            request = deepcopy(self.request)
            request["samples"][1]["path"] = str(path)
            before = self.snapshot()
            with self.assertRaises(ValidationError) as failure:
                prepare_cpi(request)
            for sample in request["samples"][:2]:
                self.assertIn(sample["name"], str(failure.exception))
            self.assertEqual(self.snapshot(), before)

    def test_schema_types_and_error_constant_reject_before_writes(self):
        cases = [None, [], "request", {}, {**self.request, "extra": 1}]
        for field in self.request:
            if field == "err_const":
                continue  # The detected marker type now selects its own default.
            cases.append({key: value for key, value in self.request.items() if key != field})
        for value in (True, False, "1", 1.0, 2, None):
            cases.append({**self.request, "schema_version": value})
        for value in (True, False, "0.1", [], 0, -1, math.nan, math.inf, -math.inf, 10**1000):
            cases.append({**self.request, "err_const": value})
        for value in ("dnp-call", [], None):
            cases.append({**self.request, "workflow": value})
        for value in (None, [], {}, "sample", [None], [{}]):
            cases.append({**self.request, "samples": value})
        for number, request in enumerate(cases):
            with self.subTest(number=number):
                self.reject(request)

    def test_invalid_pairs_prefixes_and_output_collisions_reject_before_writes(self):
        for pairs in (None, [], "", "A", "A:", ":B", "A:B:C", "A:B,", "A:B, A:B",
                      "A/B:C", "A:B\\C", "A\nB:C", "A-FatherB:C,A:B-FatherC"):
            with self.subTest(pairs=pairs):
                self.reject({**self.request, "pairs": pairs})
        for field in ("mother_prefix", "father_prefix"):
            for value in (None, [], 1, "../", "x\\y", "x\ny", "x\x7fy"):
                with self.subTest(field=field, value=value):
                    self.reject({**self.request, field: value})
        # Both output names and required sample names must be unambiguous on Windows.
        with self.assertRaises(ValidationError):
            normalize_pairs("A:B,a:b", "", "")

    def test_missing_extra_duplicate_or_misnamed_sample_rejects_before_writes(self):
        cases = []
        for samples in (self.request["samples"][:2], self.request["samples"] * 2,
                        [*self.request["samples"], {"name": "Unexpected.txt", "path": str(self.panel)}]):
            cases.append({**self.request, "samples": samples})
        for value in (None, [], "", "../A.txt", "Mothera.txt", "MotherA.TXT"):
            case = deepcopy(self.request)
            case["samples"][0]["name"] = value
            cases.append(case)
        case = deepcopy(self.request)
        case["samples"][0]["extra"] = True
        cases.append(case)
        for number, case in enumerate(cases):
            with self.subTest(number=number):
                self.reject(case)

    def test_cutoff_mode_shape_labels_and_duplicates_reject_before_writes(self):
        valid = {"label": "First", "path": str(self.panel)}
        cases = [(None, []), ([], []), ("other", []), ("all", [valid]), ("panel", []),
                 ("panel", [valid]), ("panel", [valid, valid]), ("named", []), ("named", None),
                 ("named", [{}]), ("named", [{**valid, "extra": 1}]), ("named", [valid, valid])]
        for label in (None, [], "", "A=B", "A,B", '"Group A"', 'Group "A"', "A\nB", "A\x7fB"):
            cases.append(("named", [{**valid, "label": label}]))
        for mode, cutoffs in cases:
            with self.subTest(mode=mode, cutoffs=cutoffs):
                self.reject({**self.request, "cutoff_mode": mode, "cutoffs": cutoffs})

    def test_paths_require_absolute_strings_without_control_characters(self):
        for field in ("popfreq", "work_dir", "out_dir", "sample_path", "panel_path"):
            for value in (None, [], 1, "", "relative.txt", str(self.root) + "\0"):
                case = deepcopy(self.panel_request())
                if field == "sample_path":
                    case["samples"][0]["path"] = value
                elif field == "panel_path":
                    case["cutoffs"][0]["path"] = value
                else:
                    case[field] = value
                with self.subTest(field=field, value=value):
                    self.reject(case)

    def test_missing_and_malformed_sources_reject_before_writes(self):
        paths = [self.popfreq, self.panel, Path(self.request["samples"][0]["path"])]
        for path in paths:
            original = path.read_bytes()
            for contents in (None, b"", b"wrong columns\n"):
                if contents is None:
                    path.unlink()
                else:
                    path.write_bytes(contents)
                with self.subTest(path=path, contents=contents):
                    self.reject(self.panel_request())
            path.write_bytes(original)

    def test_work_output_overlap_and_sources_inside_destinations_reject(self):
        for work, output in ((self.run, self.run), (self.run, self.run / "output"),
                             (self.run / "work", self.run)):
            self.reject({**self.request, "work_dir": str(work), "out_dir": str(output)})
        for name in ("work", "output"):
            location = self.run / name
            location.mkdir(parents=True, exist_ok=True)
            for field in ("popfreq", "sample_path", "panel_path"):
                case = deepcopy(self.panel_request())
                original = self.popfreq if field == "popfreq" else self.panel if field == "panel_path" else Path(case["samples"][0]["path"])
                target = location / original.name
                target.write_bytes(original.read_bytes())
                if field == "popfreq":
                    case[field] = str(target)
                elif field == "sample_path":
                    case["samples"][0]["path"] = str(target)
                else:
                    case["cutoffs"][0]["path"] = str(target)
                with self.subTest(directory=name, field=field):
                    self.reject(case)
                target.unlink()

    def test_preexisting_staging_outputs_and_destination_files_are_preserved(self):
        for name in ("work/inputs", "work/DNPpanel.txt", "output/previous.txt"):
            target = self.run / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"preserve")
            self.reject(self.panel_request())
            target.unlink()
        for name in ("work", "output"):
            target = self.run / name
            target.rmdir()
            target.write_bytes(b"preserve")
            self.reject(self.request)
            target.unlink()

    def test_dangling_staging_symlinks_are_not_overwritten(self):
        for name in ("inputs", "DNPpanel.txt"):
            target = self.run / "work" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                target.symlink_to(self.root / "missing")
            except (NotImplementedError, OSError):
                self.skipTest("Creating symbolic links is unavailable on this platform.")
            self.reject(self.panel_request())
            target.unlink()

    def test_existing_request_metadata_is_preserved(self):
        (self.run / "work").mkdir(parents=True)
        metadata = self.run / "work/engine-request.json"
        metadata.write_bytes(b"request metadata")
        prepare_cpi(self.request)
        self.assertEqual(metadata.read_bytes(), b"request metadata")

    def test_unrepresentable_cutoff_paths_reject_but_all_mode_remains_valid(self):
        for name in ("comma,run", "equal=run"):
            paths = {"work_dir": str(self.root / name / "work"), "out_dir": str(self.root / name / "output")}
            with self.subTest(name=name):
                self.reject({**self.panel_request(), **paths})
                argv = prepare_cpi({**self.request, **paths})
                self.assertFalse(any(value.startswith("--cutoff_map") for value in argv))


if __name__ == "__main__":
    unittest.main()
