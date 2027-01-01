"""Compare the released R entry points on reviewed counts and independently edited rows."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
import zipfile

from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON
from test_native_r_edge_cases import HELPERS, PAYLOAD, ROOT


def make_plan(marker):
    example = ROOT / "examples/synthetic-trio"
    paths = {role: example / "counts" / marker.lower() / (role + ".txt") for role in ("mother", "father", "child")}
    for role, suffix in (("x", "X"), ("y", "Y")):
        paths[role] = ROOT / f"tests/fixtures/fetal_sex/inputs/Female_fetus_{suffix}.txt"
    samples = [{"id": role, "kind": {"x": "dnp", "y": "snp"}.get(role, marker.lower()) + "-table", "path": str(path)}
               for role, path in paths.items()]
    family = {role: {"sample": role} for role in ("mother", "father")}
    frequencies = str(example / "frequencies" / (marker.lower() + ".tsv"))
    panel = str(example / "panels" / (marker.lower() + ".tsv"))
    inputs = {
        "cpi": {"pairs": [{"id": "p", **family}], "popfreq": frequencies, "cutoffs": []},
        "cpin": {"trios": [{"id": "t", **family, "child": {"sample": "child"}}], "popfreq": frequencies, "markers": None},
        "contamination": {"samples": [{"sample": "mother"}], "panel": panel},
        "fetal-sex": {"autosomes": "mother", "x": "x", "y": "y"},
    }
    parameters = {"cpi": {"cutoff_mode": "all"}, "fetal-sex": {
        "region_markers": {"autosomes": marker, "x": "DNP", "y": "SNP"}}}
    steps = [{"id": workflow, "workflow": workflow, "inputs": fields, "parameters": parameters.get(workflow, {})}
             for workflow, fields in inputs.items()]
    return {"schema_version": 1, "samples": samples, "steps": steps}, paths


def run_plan(root, name, plan):
    manifest = root / (name + ".json")
    manifest.write_text(json.dumps(plan))
    run = root / name
    env = dict(os.environ, NEWPAT_EXECUTION_MODE="serial", NEWPAT_PARALLEL_HELPER=str(HELPERS / "parallel.R"))
    result = subprocess.run([sys.executable, str(PAYLOAD / "engine/main.py"), "execute-plan",
                             "--plan", str(manifest), "--run-dir", str(run)],
                            env=env, capture_output=True, text=True, timeout=180)
    if result.returncode:
        logs = [file.read_text()[-2000:] for file in run.glob("steps/*/command.log")]
        raise AssertionError((result.stderr[-3000:], logs))
    return run


def scientific_tables(run, step):
    output = run / "steps" / step / "output"
    return {path.name: path.read_bytes() for path in output.iterdir() if path.suffix in {".txt", ".csv"}}


@unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
class ManualLocusReview(unittest.TestCase):
    def test_manual_review_of_an_unavailable_site_preserves_both_reasons_in_all_four_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan, paths = make_plan("DNP")
            annotated = root / paths["mother"].name
            header, first, *others = paths["mother"].read_text().splitlines()
            excluded = first.rsplit("\t", 4)[0] + "\t0\t0\t0\tNA\t49:repeated_qname:exclude_marker"
            annotated.write_text("\n".join([header + "\tread_identity", excluded,
                                            *(row + "\tNA" for row in others)]) + "\n")
            paths["mother"] = annotated
            plan["samples"][0]["path"] = str(annotated)
            for step in plan["steps"]:
                roles = {"cpi": ("mother", "father"), "cpin": ("mother", "father", "child")}.get(
                    step["workflow"], ("mother",))
                step["parameters"]["locus_reviews"] = {
                    role: {"source_sha256": hashlib.sha256(paths[role].read_bytes()).hexdigest(),
                           "loci": [["chr1", 50, 51]], "reasons": ["panel review"]} for role in roles}
            actual = run_plan(root, "overlap", plan)
            state = json.loads((actual / "workflow-state.json").read_text())
            self.assertEqual(len(state["steps"]), 4)
            for step in state["steps"]:
                with self.subTest(workflow=step["id"]):
                    self.assertEqual(step["locus_reviews"]["mother"]["reasons"], ["panel review"])
                    audit = actual / "steps" / step["id"] / "output" / "read_identity.tsv"
                    self.assertEqual(audit.read_text().splitlines()[1:], [
                        "mother\tchr1\t50\t51\t49\trepeated_qname\texclude_marker"])

    def test_snp_and_dnp_exclusion_matches_independent_native_inputs_for_every_module(self):
        for marker in ("SNP", "DNP"):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                original, paths = make_plan(marker)
                before = {name: path.read_bytes() for name, path in paths.items()}
                reviewed, manual = deepcopy(original), deepcopy(original)
                key = ["chr1", 50] if marker == "SNP" else ["chr1", 50, 51]
                directory = root / "independent"
                directory.mkdir()
                reviews, independent = {}, {}
                for index, role in enumerate(("mother", "father", "child")):
                    lines = before[role].splitlines(keepends=True)
                    self.assertEqual(lines[1].split(b"\t")[1], b"50")
                    # Fetal Sex derives its sample name from the autosomal filename.
                    independent[role] = directory / paths[role].name
                    independent[role].write_bytes(b"".join([lines[0], *lines[2:]]))
                    manual["samples"][index]["path"] = str(independent[role])
                    reviews[role] = {"source_sha256": hashlib.sha256(before[role]).hexdigest(), "loci": [key]}
                for step in reviewed["steps"]:
                    roles = {"cpi": ("mother", "father"), "cpin": ("mother", "father", "child")}.get(step["workflow"], ("mother",))
                    step["parameters"]["locus_reviews"] = {role: reviews[role] for role in roles}
                baseline = run_plan(root, "unfiltered", original)
                actual = run_plan(root, "reviewed", reviewed)
                reference = run_plan(root, "independent-run", manual)
                state = json.loads((actual / "workflow-state.json").read_text())
                for step in state["steps"]:
                    name = step["id"]
                    with self.subTest(workflow=name):
                        tables = scientific_tables(actual, name)
                        self.assertTrue(tables)
                        self.assertEqual(tables, scientific_tables(reference, name))
                        self.assertNotEqual(tables, scientific_tables(baseline, name))
                        expected = next(s for s in reviewed["steps"] if s["id"] == name)
                        self.assertEqual(set(step["locus_reviews"]), set(expected["parameters"]["locus_reviews"]))
                        for role, audit in step["locus_reviews"].items():
                            self.assertEqual((audit["total"], audit["retained"], audit["loci"]), (3, 2, [key]))
                            self.assertEqual(audit["source_sha256"], reviews[role]["source_sha256"])
                            self.assertEqual(audit["filtered_sha256"], hashlib.sha256(independent[role].read_bytes()).hexdigest())
                self.check_export(root, actual, reviewed, state)
                self.assertEqual(before, {name: path.read_bytes() for name, path in paths.items()})

    def check_export(self, root, actual, reviewed, state):
        """Exercise the desktop ZIP path with the four existing native results."""
        from newpat.desktop.app import DesktopApplication
        from newpat.desktop.results import ResultsStore
        from newpat.experiments.result_receipts import receipt_database, record_receipt
        from newpat_scientific.plan import validate_plan

        plan = validate_plan(reviewed)["plan"]
        run = root / "runs" / "example"
        shutil.copytree(actual, run / "output/workflow")
        metadata = {
            "schema_version": 1, "workflow": "analysis", "status": "succeeded",
            "run_id": "reviewed-run", "result_receipt": 1, "run_name": "Reviewed",
            "parameters": {
                "plan": plan,
                "expected_steps": [{"id": s["id"], "workflow": s["workflow"]} for s in plan["steps"]],
                "sample_mapping": [{"sample_id": s["id"], "original_path": s["path"],
                                    "container_path": s["path"]} for s in plan["samples"]],
            },
        }
        (run / "run.json").write_text(json.dumps(metadata), encoding="utf-8")
        record_receipt(receipt_database(root / "data"), run, metadata)
        store = ResultsStore(run.parent, data_dir=root / "data")
        target = root / "reviewed.zip"
        app = DesktopApplication.__new__(DesktopApplication)
        app.host = SimpleNamespace(save_file=lambda *_: target)
        app.service = SimpleNamespace(_results=lambda: store)
        saved = app.export_run({"run_id": run.name})
        restored = root / "copy" / run.name
        with zipfile.ZipFile(target) as archive:
            self.assertEqual(len(set(archive.namelist())), saved["files"])
            for name in archive.namelist():
                self.assertFalse({"work", "inputs", "receipts.sqlite3"} & set(Path(name).parts))
                self.assertEqual(archive.read(name), (run / name).read_bytes())
            archive.extractall(restored)
        expected = {s["id"]: s["locus_reviews"] for s in state["steps"]}
        for language in ("it", "en"):
            with self.subTest(language=language):
                self.check_reopened(run, restored, expected, language, root / "data")

    def check_reopened(self, run, restored, expected, language, data):
        from newpat.desktop.analysis_report import report_cases
        from newpat.desktop.report_bundle import build_bundle
        from newpat.desktop.results import ResultsStore
        from newpat.errors import ValidationError

        source = ResultsStore(run.parent, language=language, data_dir=data)
        copy = ResultsStore(restored.parent, language=language, data_dir=data)
        self.assertEqual(copy.get_run(restored.name)["locus_reviews"], expected)
        cases = report_cases(source, run.name)
        self.assertEqual({case["step_id"] for case in cases}, set(expected))
        ids = [case["id"] for case in cases]
        self.assertEqual(build_bundle(copy, restored.name, ids, "combined"),
                         build_bundle(source, run.name, ids, "combined"))

        # A ZIP carries the inventory, never the independent local receipt.
        unverified = ResultsStore(restored.parent, language=language, data_dir=data.parent / "other")
        record = unverified.get_run(restored.name)
        self.assertNotIn("locus_reviews", record)
        self.assertTrue(any(w["code"] == "archive.integrity" for w in record["warnings"]))
        self.assertEqual(report_cases(unverified, restored.name), [])
        with self.assertRaises(ValidationError):
            build_bundle(unverified, restored.name, ids, "combined")
