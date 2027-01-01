"""Family-local read identity exclusions against independent omission controls."""

import json
from pathlib import Path
import tempfile
import unittest

from downstream_oracle_tables import alleles, coordinate, coordinate_header, write_table
from native_engine_helpers import execute_workflow
from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON
from test_native_r_edge_cases import table
from test_native_r_locus_review import make_plan, run_plan


def fixture(root, marker, prenatal):
    header = (*coordinate_header(marker), "REF", "ALT")

    def site(i, chrom="chr1"):
        return (*coordinate(marker, i, chrom), *alleles(marker))

    pop = root / "population.tsv"
    panel = root / "panel.tsv"
    write_table(pop, (*header, "Ref_f.pop", "Alt_f.pop"), [(*site(i), .9, .1) for i in (1, 2, 3)])
    write_table(panel, header, [site(i) for i in (1, 2, 3)])
    roles = ("Mother", "Father") if prenatal else ("Mother", "Father", "Child")
    # Consecutive pairs/trios share parents. The affected role alternates,
    # including a healthy family immediately after a paternal exclusion.
    groups = ["AE", "AA", "EA", "DD", "AX", "AZ", "AU", "DO"] if prenatal else [
        "AEA", "AAA", "EAA", "DDD", "AXA", "AZA", "AAE", "AAX"]
    samples = []
    for role, tag in sorted({item for group in groups for item in zip(roles, group, strict=True)}):
        path = root / f"{role}{tag}.txt"
        rows = []
        for i in (1, 2, 3):
            if tag in ("D", "O") and i == 1:  # Physically omit site 1 from all members of the control.
                continue
            alt = {"Mother": (4, 8, 6)[i - 1], "Father": 100, "Child": 50}[role]
            counts = (100 - alt, alt, 0, 100)
            decision = "NA"
            if tag == "X" or (i == 1 and tag in ("E", "Z", "U")):
                counts = (0, 0, 0, "NA" if marker == "DNP" else 0)
                if tag != "Z":  # Ordinary zero coverage is not an explicit exclusion.
                    decision = f"{10*i-1}:repeated_qname:exclude_group|{10*i+1}:missing_qname:exclude_marker"
            elif i == 2 and role == "Mother" and tag == "A":
                decision = "19:repeated_qname:exclude_group"
            elif i == 3 and role == "Father" and tag in ("U", "O"):
                counts = (0, 0, 100, 100)  # Requires reconciliation of N_sites_father.
            # A missing GT must not suppress otherwise informative counts.
            row = (*site(i, "1" if role == "Father" else "chr1"), *counts, "NA")
            rows.append(row if tag == "D" else (*row, decision))
        names = (*header, "N_REF", "N_ALT", "N_Other", "total_count", "GT")
        write_table(path, names if tag == "D" else (*names, "read_identity"), rows)
        samples.append({"name": path.name, "path": str(path)})
    selection = ",".join(":".join(group) for group in groups)
    fields = dict(samples=samples, marker_type=marker, popfreq=str(pop), mother_prefix="Mother",
                  father_prefix="Father")
    if prenatal:
        fields.update(pairs=selection, cutoff_mode="all", cutoffs=[], scientific_settings={"other_fraction_max": 1})
    else:
        fields.update(trios=selection, child_prefix="Child", markers=str(panel) if marker == "DNP" else None)
    return groups, fields


@unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
class FamilyReadIdentity(unittest.TestCase):
    def test_generated_snp_shared_by_three_consumers_preserves_logical_sample(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        plan, paths = make_plan("SNP")
        plan["samples"] = [s for s in plan["samples"] if s["id"] not in ("x", "y")]
        plan["steps"] = [s for s in plan["steps"] if s["workflow"] != "fetal-sex"]
        steps = {step["workflow"]: step["inputs"] for step in plan["steps"]}
        # Reproduce the imported mother's counts, adding just one duplicate
        # observation in the left flank of the first marker.
        pileup = root / "observations.tsv"
        with pileup.open("w", newline="\n") as out:
            for row in table(paths["mother"]):
                position = int(row["pos"])
                for pos in (position - 1, position, position + 1):
                    alt = int(row["N_ALT"]) if pos == position else 0
                    names = [f"q{i}" for i in range(int(row["total_count"]))]
                    if pos == 49:
                        names.append(names[0])
                    depth = len(names)
                    bases = "." * (depth - alt) + row["ALT"] * alt
                    ref = row["REF"] if pos == position else "A"
                    out.write(f"chr1\t{pos}\t{ref}\t{depth}\t{bases}\t{'I' * depth}\t{','.join(names)}\n")
        sample = "plasma_duplicate"
        plan["samples"].append({"id": sample, "kind": "snp-pileup", "path": str(pileup)})
        plan["steps"].append({"id": "caller", "workflow": "snp-call", "parameters": {"mode": "pileup"},
                              "inputs": {"sample": sample, "reference": None, "panel": steps["contamination"]["panel"]}})
        ref = {"sample": sample, "step": "caller", "output": "snp-tables"}
        for workflow, field in (("cpi", "pairs"), ("cpin", "trios")):
            families = steps[workflow][field]
            families.append({**families[0], "id": workflow + "_affected", "mother": ref})
        steps["contamination"]["samples"].append(ref)

        run = run_plan(root, "workflow", plan)
        outputs = {step["id"]: run / "steps" / step["id"] / "output" for step in plan["steps"]}
        calls = {int(row["pos"]): row for row in table(outputs["caller"] / "SNPcall_output.txt")}
        first = calls.pop(50)
        self.assertEqual((first["GT"], first["read_identity"]), ("NA", "49:repeated_qname:exclude_marker"))
        self.assertEqual({pos: row["N_ALT"] for pos, row in calls.items()}, {140: "4", 230: "4"})
        for name in ("caller", "cpi", "cpin", "contamination"):
            event, = table(outputs[name] / "read_identity.tsv")
            expected_id = "sample_0001" if name == "caller" else sample
            self.assertEqual(event, {"sample": expected_id, "chr": "chr1", "pos1": "50", "pos2": "50",
                                     "position": "49", "reason": "repeated_qname", "action": "exclude_marker"})
        prenatal = table(outputs["cpi"] / "Summary_FetalFraction_CPI.csv", ",")
        postnatal = table(outputs["cpin"] / "Summary_Postnatal_CPI.txt")
        contamination = table(outputs["contamination"] / "contamination_summary.txt")
        self.assertEqual({row["Pair"]: row["N_sites_mother"] for row in prenatal},
                         {"Mothers0001-Fathers0002_SNPs": "3", "Mothers0003-Fathers0002_SNPs": "2"})
        self.assertEqual({row["Trio"]: (row["N_sites"], row["CPI"]) for row in postnatal},
                         {"Mothers0001-Fathers0002-Childs0003_SNPs": ("3", "8"),
                          "Mothers0004-Fathers0002-Childs0003_SNPs": ("2", "4")})
        self.assertEqual({row["individuo"]: row["informative_sites"] for row in contamination},
                         {"table_0001": "3", "table_0002": "2"})

    def test_prenatal(self):
        for marker in ("SNP", "DNP"):
            with self.subTest(marker=marker):
                self.compare(marker, True)

    def test_postnatal(self):
        for marker in ("SNP", "DNP"):
            with self.subTest(marker=marker):
                self.compare(marker, False)

    def compare(self, marker, prenatal):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        groups, fields = fixture(root, marker, prenatal)
        original = {p: p.read_bytes() for p in root.iterdir()}
        run = root / "run"
        result = execute_workflow("cpi" if prenatal else "cpin", run, timeout=180, **fields)
        self.assertEqual(result.returncode, 0, result.stderr[-2500:])
        self.assertEqual({p: p.read_bytes() for p in original}, original)
        events = json.loads((run / "work/input-validation.json").read_text())["read_identity"]
        self.assertIn(["FatherE.txt", "1", 10, 10 if marker == "SNP" else 11, 11,
                       "missing_qname", "exclude_marker"], events)
        self.assertFalse(any(e[0] == "FatherZ.txt" for e in events))
        out = run / "output"
        report = table(out / "read_identity.tsv")
        self.assertCountEqual(
            [(e["sample"], e["chr"], int(e["pos1"]), int(e["pos2"]), int(e["position"]),
              e["reason"], e["action"]) for e in report],
            [(Path(sample).stem, *event) for sample, *event in events])
        summaries = (table(out / "Summary_FetalFraction_CPI.csv", ",") if prenatal
                     else table(out / "Summary_Postnatal_CPI.txt"))
        key = "Pair" if prenatal else "Trio"
        roles = ("Mother", "Father") if prenatal else ("Mother", "Father", "Child")
        names = {group: "-".join(role + tag for role, tag in zip(roles, group, strict=True)) + f"_{marker}s"
                 for group in groups}
        self.assertCountEqual([row[key] for row in summaries], names.values())
        by_name = {row.pop(key): row for row in summaries}
        rows = {group: by_name[name] for group, name in names.items()}

        def compare_outputs(group, control):
            self.assertEqual(rows[group], rows[control])
            suffixes = (("_panel_1.tsv", "_CPI_iterations.csv", "_HET_child_sites.txt", "_HOM_child_sites.txt")
                        if prenatal else ("_sites.txt",))
            for suffix in suffixes:
                directory = out / "curves" if suffix == "_panel_1.tsv" else out
                actual = directory / (names[group] + suffix)
                expected = directory / (names[control] + suffix)
                if not prenatal and fields["markers"]:
                    # The external panel restores the omitted position as a missing
                    # call in the control. It cannot restore an excluded marker.
                    omitted, *retained = table(expected)
                    self.assertEqual((omitted["pos1"], omitted["Status"]), ("10", "missing_call"))
                    self.assertEqual(table(actual), retained)
                else:
                    self.assertEqual(actual.read_bytes(), expected.read_bytes())

        if prenatal:
            compare_outputs("AE", "DD")
            compare_outputs("EA", "DD")
            compare_outputs("AU", "DO")
            for family, sites, fraction in (("AA", "3", "0.12"), ("AZ", "3", "0.12"),
                                             ("AE", "2", "0.14"), ("AX", "0", "NA")):
                self.assertEqual((rows[family]["N_sites_mother"], rows[family]["Median_fetal_fraction_raw"]),
                                 (sites, fraction))
            self.assertEqual(rows["AX"]["CPI_medianFF"], "NA")
            self.assertEqual(rows["AX"]["Log10_CPI_medianFF"], "NA")
        else:
            for family in ("AEA", "EAA", "AAE"):
                compare_outputs(family, "DDD")
            self.assertEqual((rows["AAA"]["N_sites"], rows["DDD"]["N_sites"]), ("3", "2"))
            for family in ("AXA", "AAX"):
                self.assertEqual((rows[family]["N_sites"], rows[family]["Log10_CPI"], rows[family]["CPI"]),
                                 ("0", "NA", "NA"))
                self.assertEqual(table(out / (names[family] + "_sites.txt")), [])
