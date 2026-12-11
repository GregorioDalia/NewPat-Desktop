"""Compare the released R entry points on reviewed counts and independently edited rows."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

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
                        audit = step["locus_reviews"]["mother"]
                        self.assertEqual((audit["total"], audit["retained"], audit["loci"]), (3, 2, [key]))
                        self.assertEqual(audit["source_sha256"], reviews["mother"]["source_sha256"])
                        self.assertEqual(audit["filtered_sha256"], hashlib.sha256(independent["mother"].read_bytes()).hexdigest())
                self.assertEqual(before, {name: path.read_bytes() for name, path in paths.items()})
