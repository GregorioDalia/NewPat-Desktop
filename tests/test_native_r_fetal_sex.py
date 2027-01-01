"""Check the installed fetal-sex program against published tables and hand-worked cases."""

import csv
from datetime import datetime
import json
from itertools import product
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from native_engine_helpers import execute_workflow
from native_r_helpers import NATIVE_R_AVAILABLE, NATIVE_R_REASON, comparison_files
from test_native_r_edge_cases import HELPERS, PAYLOAD, ROOT, table


FIXTURE = ROOT / "tests/fixtures/fetal_sex"
PROGRAM = PAYLOAD / "scientific/vendor/NEWPAT/Fetal_sex/Fetal_sex.R"


def example(sample):
    return {key: str(FIXTURE / "inputs" / f"{sample}_{suffix}.txt")
            for key, suffix in (("autosomes", "autosomes"), ("x", "X"), ("y", "Y"))}


def combined_example(sample, root):
    inputs = example(sample)
    autosomes = Path(inputs["autosomes"])
    header, *a_rows = autosomes.read_text(encoding="utf-8").splitlines()
    _, *x_rows = Path(inputs["x"]).read_text(encoding="utf-8").splitlines()
    path = root / autosomes.name
    path.write_text("\n".join([header, *x_rows[:1], *a_rows, *x_rows[1:]]) + "\n", encoding="utf-8")
    return {"dnp": str(path), "y": inputs["y"]}


def ratio_inputs(root, marker, sites, reads):
    """Spread integer read totals over informative sites, retaining uncovered Y sites."""
    root.mkdir()
    inputs = {}
    regions = (("autosomes", "chr1"), ("x", "chrX"), ("y", "chrY"))
    for (role, chrom), count, total in zip(regions, sites, reads, strict=True):
        source = root / f"{role}.tsv"
        inputs[role] = str(source)
        dnp = role != "y" and marker == "DNP"
        with source.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            positions = ["pos1", "pos2"] if dnp else ["pos"]
            writer.writerow(["chr", *positions, "REF", "ALT", "N_REF", "N_ALT", "N_Other", "total_count"])
            base, extra = divmod(total, count)
            for index in range(count):
                pos = 2 * index + 1
                locus = [pos, pos + 1, "GA", "TT"] if dnp else [pos, "A", "G"]
                depth = base + (index < extra)
                counts = [depth, 0, 0, depth] if role == "y" else [400 - depth, depth, 0, 400]
                writer.writerow([chrom, *locus, *counts])
    return inputs


class NativeFetalSex(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = shutil.which("Rscript")
        if r and subprocess.run(
            [r, "--vanilla", "-e", 'stopifnot(requireNamespace("optparse"), requireNamespace("dplyr"))'],
            capture_output=True, timeout=45,
        ).returncode == 0:
            return
        message = "R with optparse and dplyr is required for fetal-sex regressions"
        if "NEWPAT_NATIVE_TEST_PAYLOAD_ROOT" in os.environ:
            raise RuntimeError(message)
        raise unittest.SkipTest(message)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def invoke(self, name, inputs, *options):
        out = self.root / name
        result = subprocess.run(
            ["Rscript", "--vanilla", str(PROGRAM), "--autosomes", inputs["autosomes"],
             "--X", inputs["x"], "--Y", inputs["y"], "--out", str(out), *options],
            capture_output=True, text=True, timeout=60,
        )
        return result, out

    def summary(self, name, inputs, *options):
        result, out = self.invoke(name, inputs, *options)
        self.assertEqual(result.returncode, 0, result.stderr)
        with (out / "Fetal_sex_summary.txt").open(encoding="utf-8") as stream:
            row, = csv.DictReader(stream, delimiter="\t")
        return row

    def test_engine_matches_published_tables_for_both_samples(self):
        for sample in ("Female_fetus", "Male_fetus"):
            with self.subTest(sample=sample):
                run = self.root / sample
                result = execute_workflow("fetal-sex", run, **example(sample))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                expected = sorted((FIXTURE / "outputs" / sample).glob("*.txt"))
                self.assertEqual(len(expected), 4)
                for source in expected:
                    actual = run / "output" / source.name
                    self.assertEqual(actual.read_text(encoding="utf-8"), source.read_text(encoding="utf-8"),
                                     source.name)

    def test_combined_dnp_matches_all_four_reference_tables_and_indeterminate_case(self):
        for sample in ("Female_fetus", "Male_fetus"):
            with self.subTest(sample=sample):
                combined = combined_example(sample, self.root)
                run = self.root / (sample + "-combined")
                result = execute_workflow("fetal-sex", run, **combined)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                for source in (FIXTURE / "outputs" / sample).glob("*.txt"):
                    self.assertEqual((run / "output" / source.name).read_text(encoding="utf-8"),
                                     source.read_text(encoding="utf-8"), source.name)
        settings = {"a_threshold": 0.125}
        for name, inputs in (("split", example("Male_fetus")), ("combined", combined_example("Male_fetus", self.root))):
            run = self.root / name
            result = execute_workflow("fetal-sex", run, **inputs, scientific_settings=settings)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        baseline = self.root / "split/output"
        with (baseline / "Fetal_sex_summary.txt").open() as stream:
            row, = csv.DictReader(stream, delimiter="\t")
        self.assertEqual(row["Fetal_sex"], "Undetermined")
        for source in baseline.glob("*.txt"):
            self.assertEqual((self.root / "combined/output" / source.name).read_bytes(), source.read_bytes())

    def test_all_regional_marker_combinations_keep_counts_and_only_apply_qualified_rules(self):
        roles = ("autosomes", "x", "y")
        sources = {}
        for role, chrom, counts in zip(roles, ("chr1", "NC_000023.11", "Y"),
                                      ("98\t2\t0\t100", "98\t2\t0\t100", "0\t0\t0\t0"), strict=True):
            for marker in ("DNP", "SNP"):
                path = self.root / f"{role}_{marker}.tsv"
                positions = "pos1\tpos2" if marker == "DNP" else "pos"
                locus = "10\t11\tAC\tGT" if marker == "DNP" else "10\tA\tT"
                path.write_text(f"chr\t{positions}\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n"
                                f"{chrom}\t{locus}\t{counts}\n")
                sources[role, marker] = str(path)
        for combination in product(("DNP", "SNP"), repeat=3):
            markers = dict(zip(roles, combination, strict=True))
            with self.subTest(markers=markers):
                run = self.root / "-".join(combination)
                result = execute_workflow("fetal-sex", run, region_markers=markers,
                                          **{role: sources[role, marker] for role, marker in markers.items()})
                self.assertEqual(result.returncode, 0, result.stderr)
                summary, = table(run / "output/Fetal_sex_summary.txt")
                self.assertEqual([summary[key] for key in ("N_A_sites", "N_X_sites", "N_Y_sites",
                                 "Fetal_reads_A", "Fetal_reads_X", "Reads_Y", "Ratio_A", "Ratio_B", "Ratio_C")],
                                 ["1", "1", "1", "2", "2", "0", "1", "0", "0"])
                for role, filename in zip(roles, ("Autosomal_informative_sites.txt", "X_informative_sites.txt",
                                                 "Y_sites.txt"), strict=True):
                    row, = table(run / "output" / filename)
                    self.assertEqual(row["ALT"], "GT" if markers[role] == "DNP" else "T")
                    self.assertIn("pos1" if markers[role] == "DNP" else "pos", row)
                if combination == ("DNP", "DNP", "SNP"):
                    self.assertEqual(summary["Fetal_sex"], "F")
                else:
                    self.assertEqual(summary["Fetal_sex"], "Not classified")
                    self.assertEqual(summary["Classification_status"], "unqualified_marker_combination")
                    self.assertEqual([summary["Marker_" + role] for role in roles], list(combination))
                    self.assertEqual({summary[key] for key in ("A_threshold", "B_female_max", "B_male_min",
                                                               "C_female_max", "C_male_min")}, {"NA"})

    def test_shared_maternal_dnp_feeds_contamination_and_fetal_sex(self):
        for layout in ("split", "combined", "registered-combined", "registered-split"):
            with self.subTest(layout=layout):
                self.check_shared_maternal_dnp(layout)

    def check_shared_maternal_dnp(self, layout):
        combined = layout.endswith("combined")
        registered = layout.startswith("registered")
        inputs = (combined_example("Female_fetus", self.root) if combined
                  else example("Female_fetus"))
        maternal = "dnp_Maternal"
        panel = self.root / "panel.tsv"
        panel.write_text("chr\tpos1\tpos2\nchr1\t3010000\t3010001\nchr1\t3020000\t3020001\n",
                         encoding="utf-8")
        role_ids = {"autosomes": maternal, "x": "fsx_Maternal", "y": "fsy_Maternal"}
        if combined:
            role_ids = {"dnp": maternal, "y": "fsy_Maternal"}
        if registered and combined:
            with Path(inputs["dnp"]).open("a", encoding="utf-8") as stream:
                stream.write("chrY\t61\t62\tGC\tTT\t7\t0\t0\t7\n")
        if registered:
            snp = self.root / "maternal_snp.tsv"
            snp.write_text(Path(inputs["y"]).read_text() + "chr1\t21\tG\tT\t1\t0\t0\t1\n")
            inputs["y"] = str(snp)
        originals = {role: Path(path).read_bytes() for role, path in inputs.items()}
        plan = {"schema_version": 1,
                "samples": [{"id": identifier, "kind": "snp-table" if role == "y" else "dnp-table",
                             "path": inputs[role]} for role, identifier in role_ids.items()],
                "steps": [{"id": "contamination", "workflow": "contamination",
                           "inputs": {"samples": [{"sample": maternal}], "panel": str(panel)}, "parameters": {}},
                          {"id": "sex", "workflow": "fetal-sex", "inputs": role_ids,
                           "parameters": {"project_regions": True} if registered else {}}]}
        plan["presentation"] = {"samples": {sid: Path(inputs[role]).name for role, sid in role_ids.items()},
                                "pairs": {}}
        manifest = self.root / "plan.json"
        manifest.write_text(json.dumps(plan), encoding="utf-8")
        run = self.root / layout
        result = subprocess.run(
            [sys.executable, str(PAYLOAD / "engine/main.py"), "execute-plan",
             "--plan", str(manifest), "--run-dir", str(run)],
            env=dict(os.environ, NEWPAT_PARALLEL_HELPER=str(HELPERS / "parallel.R")),
            capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = json.loads((run / "workflow-state.json").read_text(encoding="utf-8"))
        self.assertEqual([step["status"] for step in state["steps"]], ["succeeded", "succeeded"])
        sex = run / "steps/sex/output"
        expected = sorted((FIXTURE / "outputs/Female_fetus").glob("*.txt"))
        self.assertEqual(len(expected), 4)
        for source in expected:
            self.assertEqual((sex / source.name).read_text(encoding="utf-8"),
                             source.read_text(encoding="utf-8"), source.name)
        self.assertEqual({role: Path(path).read_bytes() for role, path in inputs.items()}, originals)
        self.assertEqual((run / "steps/contamination/work/inputs/table_0001.txt").read_bytes(),
                         originals["dnp" if combined else "autosomes"])
        with (run / "steps/contamination/output/contamination_summary.txt").open(encoding="utf-8") as stream:
            row, = csv.DictReader(stream, delimiter="\t")
        self.assertEqual(row["informative_sites"], "2")
        self.assertAlmostEqual(float(row["mean_contamination"]), 0.02)

    def maternal_bam(self, *, stored_baq=False, repeat_xy=False):
        fasta = self.root / "genome.fa"
        sam = self.root / "reads.sam"
        bam = self.root / "sample_0001.bam"
        recipe = (("chr1", 94, 6), ("chrX", 98, 2), ("chrY", 12, 0))
        fasta.write_text("".join(f">{chrom}\nGACT\n" for chrom, _, _ in recipe))
        with sam.open("w") as stream:
            # A zero Phred adjustment preserves the known counts when BAQ is enabled.
            tag = "\tBQ:Z:@@@@" if stored_baq else ""
            stream.write("@HD\tVN:1.6\tSO:coordinate\n")
            for chrom, _, _ in recipe:
                stream.write(f"@SQ\tSN:{chrom}\tLN:4\n")
            for chrom, n_ref, n_alt in recipe:
                for index, allele in enumerate(["AC"] * n_ref + ["GT"] * n_alt):
                    read_id = 0 if repeat_xy and chrom in ("chrX", "chrY") and index == 1 else index
                    stream.write(f"{chrom}_{read_id}\t0\t{chrom}\t1\t60\t4M\t*\t0\t0\tG{allele}T\tIIII{tag}\n")
        for args in (["faidx", fasta], ["view", "--no-PG", "-bo", bam, sam], ["index", bam]):
            subprocess.run(["samtools", *args], check=True, capture_output=True)
        return fasta, bam

    @unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
    @unittest.skipUnless(shutil.which("samtools"), "samtools required to build a synthetic maternal BAM")
    def test_identity_exclusions_reach_fetal_sex_from_bam_and_portable_tables(self):
        from unittest.mock import patch
        from test_native_r_locus_review import run_plan

        fasta, bam = self.maternal_bam(repeat_xy=True)
        dnp, snp = self.root / "dnp.tsv", self.root / "snp.tsv"
        dnp.write_text("chr1\t2\t3\tAC\tGT\nchrX\t2\t3\tAC\tGT\n")
        snp.write_text("chr\tpos\tref\talt\nchrY\t2\tA\tG\n")
        settings = {"scientific_settings": {"baq": False}}
        plan = {"schema_version": 1, "samples": [{"id": "mother", "kind": "bam", "path": str(bam)}],
                "steps": [
                    {"id": "dnp", "workflow": "dnp-call", "inputs": {
                        "samples": ["mother"], "reference": str(fasta), "panel": str(dnp)},
                     "parameters": {"parallel": False, **settings}},
                    {"id": "snp", "workflow": "snp-call", "inputs": {
                        "sample": "mother", "reference": str(fasta), "panel": str(snp)},
                     "parameters": {"mode": "bam", **settings}},
                    {"id": "sex", "workflow": "fetal-sex", "inputs": {
                        "dnp": {"step": "dnp", "output": "dnp-tables", "sample": "mother"},
                        "y": {"step": "snp", "output": "snp-tables", "sample": "mother"}}, "parameters": {}},
                ]}
        with patch.dict(os.environ, NEWPAT_DNP_PILEUP_HELPER=str(HELPERS / "dnp_pileup.py"),
                        NEWPAT_DNP_BLOCKS_HELPER=str(HELPERS / "dnp_blocks.R")):
            steps = run_plan(self.root, "from-bam", plan) / "steps"
        actual = steps / "sex/output"
        row, = table(actual / "Fetal_sex_summary.txt")
        self.assertEqual([row[key] for key in ("N_A_sites", "N_X_original", "N_Y_sites", "MFF_A", "MFF_X",
                                               "MFF_Y", "Fetal_sex")], ["1", "0", "0", "6", "NA", "NA", "Undetermined"])
        events = table(actual / "read_identity.tsv")
        self.assertEqual({e["sample"] for e in events}, {"mother"})
        self.assertCountEqual([(e["chr"], e["position"]) for e in events],
                              [(c, str(i)) for c, size in (("chrX", 4), ("chrY", 3)) for i in range(1, size + 1)])
        # Only the two count tables travel to this invocation.
        copies = {}
        for role, filename in (("dnp", "dnp/output/individual_outputs/full_output_sample_0001.txt"),
                               ("y", "snp/output/SNPcall_output.txt")):
            folder = self.root / role
            folder.mkdir()
            copies[role] = shutil.copyfile(steps / filename, folder / "mother.txt").as_posix()
        rerun = self.root / "portable"
        result = execute_workflow("fetal-sex", rerun, **copies)
        self.assertEqual(result.returncode, 0, result.stderr)
        for source in [*actual.glob("*.txt"), actual / "read_identity.tsv"]:
            self.assertEqual(source.read_bytes(), (rerun / "output" / source.name).read_bytes(), source.name)

    @unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
    @unittest.skipUnless(shutil.which("samtools"), "samtools required to build a synthetic maternal BAM")
    def test_regional_callers_keep_the_same_maternal_bam_and_skip_unqualified_classification(self):
        fasta, bam = self.maternal_bam()
        # The maternal alignment is the second global sample. Its regional DNPcall
        # steps each receive this one BAM and must retain that same alias.
        first_bam = bam
        bam = self.root / "sample_0002.bam"
        first_bam.rename(bam)
        Path(str(first_bam) + ".bai").rename(str(bam) + ".bai")
        subprocess.run(["samtools", "view", "-b", "-o", str(first_bam), str(bam), "chrY"], check=True)
        inputs, steps = {}, []
        markers = {"autosomes": "SNP", "x": "DNP", "y": "DNP"}
        for role, chrom in zip(markers, ("chr1", "chrX", "chrY"), strict=True):
            marker = markers[role].lower()
            panel = self.root / f"{role}.tsv"
            panel.write_text(f"chr\tpos\tref\talt\n{chrom}\t2\tA\tG\n" if marker == "snp"
                             else f"{chrom}\t2\t3\tAC\tGT\n")
            kind = {"mode": "bam"} if marker == "snp" else {"parallel": False}
            subject = {"sample": "maternal"} if marker == "snp" else {"samples": ["maternal"]}
            steps.append({"id": role, "workflow": marker + "-call",
                          "inputs": {**subject, "reference": str(fasta), "panel": str(panel)},
                          "parameters": {**kind, "scientific_settings": {"baq": False}}})
            inputs[role] = {"step": role, "output": marker + "-tables", "sample": "maternal"}
        steps.append({"id": "sex", "workflow": "fetal-sex", "inputs": inputs,
                      "parameters": {"region_markers": markers}})
        plan = {"schema_version": 1, "samples": [{"id": "first", "kind": "bam", "path": str(first_bam)},
                                                  {"id": "maternal", "kind": "bam", "path": str(bam)}],
                "steps": steps, "presentation": {"samples": {"first": first_bam.name, "maternal": bam.name}, "pairs": {}}}
        manifest, run = self.root / "plan.json", self.root / "regional"
        manifest.write_text(json.dumps(plan))
        result = subprocess.run([sys.executable, str(PAYLOAD / "engine/main.py"), "execute-plan",
                                 "--plan", str(manifest), "--run-dir", str(run)],
                                env=dict(os.environ, NEWPAT_PARALLEL_HELPER=str(HELPERS / "parallel.R"),
                                         NEWPAT_SETTINGS_HELPER=str(HELPERS / "settings.R"),
                                         NEWPAT_PLOTS_HELPER=str(HELPERS / "plots.R"),
                                         NEWPAT_DNP_PILEUP_HELPER=str(HELPERS / "dnp_pileup.py"),
                                         NEWPAT_DNP_BLOCKS_HELPER=str(HELPERS / "dnp_blocks.R")),
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr +
                         "".join(log.read_text()[-2000:] for log in run.glob("steps/*/command.log")))
        summary, = table(run / "steps/sex/output/Fetal_sex_summary.txt")
        self.assertEqual([summary[key] for key in ("Sample", "Fetal_reads_A", "Fetal_reads_X", "Reads_Y",
                                                   "Fetal_sex")], ["maternal", "6", "2", "12", "Not classified"])
        self.assertEqual([summary["Marker_" + role] for role in markers], list(markers.values()))

    @unittest.skipUnless(NATIVE_R_AVAILABLE, NATIVE_R_REASON)
    @unittest.skipUnless(shutil.which("samtools"), "samtools required to build a synthetic maternal BAM")
    def test_maternal_bam_to_fetal_sex_matches_reimported_tables(self):
        evidence_path = os.environ.get("NEWPAT_NATIVE_OVERLAP_REPORT")
        fasta, bam = self.maternal_bam(stored_baq=bool(evidence_path))
        dnp, snp = self.root / "dnp.tsv", self.root / "snp.tsv"
        dnp.write_text("chr1\t2\t3\tAC\tGT\nchrX\t2\t3\tAC\tGT\n")
        snp.write_text("chr\tpos\tref\talt\nchr1\t2\tA\tG\nchrX\t2\tA\tG\nchrY\t2\tA\tG\n")
        settings = {"scientific_settings": {"baq": bool(evidence_path)}}
        plan = {"schema_version": 1, "samples": [{"id": "mother", "kind": "bam", "path": str(bam)}],
                "steps": [
                    {"id": "dnp", "workflow": "dnp-call", "inputs": {
                        "samples": ["mother"], "reference": str(fasta), "panel": str(dnp)},
                     "parameters": {"parallel": True, **settings}},
                    {"id": "snp", "workflow": "snp-call", "inputs": {
                        "sample": "mother", "reference": str(fasta), "panel": str(snp)},
                     "parameters": {"mode": "bam", **settings}},
                    {"id": "sex", "workflow": "fetal-sex", "inputs": {
                        "dnp": {"step": "dnp", "output": "dnp-tables", "sample": "mother"},
                        "y": {"step": "snp", "output": "snp-tables", "sample": "mother"}}, "parameters": {}}]}
        # The same maternal caller outputs must retain X for fetal sex and
        # exclude it from the two paternity analyses, even with an X frequency.
        for marker, positions, key, alleles in (("dnp", "pos1\tpos2", "2\t3", "AC\tGT"),
                                                ("snp", "pos", "2", "A\tG")):
            frequency = self.root / (marker + "-frequencies.tsv")
            frequency.write_text(f"chr\t{positions}\tRef_f.pop\tAlt_f.pop\n" +
                                 "".join(f"{chrom}\t{key}\t0.5\t0.5\n" for chrom in ("chr1", "chrX")))
            autosomal_site = self.root / (marker + "-contamination.tsv")
            autosomal_site.write_text(f"chr\t{positions}\nchr1\t{key}\n")
            family = {"mother": {"step": marker, "output": marker + "-tables", "sample": "mother"}}
            for role, counts in (("father", "0\t100"), ("child", "50\t50")):
                identifier = marker + "_" + role
                path = self.root / (identifier + ".tsv")
                path.write_text(f"chr\t{positions}\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n" +
                                "".join(f"{chrom}\t{key}\t{alleles}\t{counts}\t0\t100\n" for chrom in ("chr1", "chrX")))
                plan["samples"].append({"id": identifier, "kind": marker + "-table", "path": str(path)})
                family[role] = {"sample": identifier}
            pair = {role: family[role] for role in ("mother", "father")}
            plan["steps"].extend([
                {"id": marker + "_contamination", "workflow": "contamination", "inputs": {
                    "samples": [family["mother"]], "panel": str(autosomal_site)}, "parameters": {"marker_type": marker.upper()}},
                {"id": marker + "_prenatal", "workflow": "cpi", "inputs": {
                    "pairs": [{"id": "p", **pair}], "popfreq": str(frequency), "cutoffs": []},
                 "parameters": {"cutoff_mode": "all"}},
                {"id": marker + "_postnatal", "workflow": "cpin", "inputs": {
                    "trios": [{"id": "t", **family}], "popfreq": str(frequency), "markers": None}, "parameters": {}},
            ])
        plan["presentation"] = {"samples": {sample["id"]: Path(sample["path"]).name for sample in plan["samples"]},
                                "pairs": {}}
        manifest = self.root / "plan.json"
        manifest.write_text(json.dumps(plan))
        comparison_files("family-inputs", {p.name: p for p in (fasta, bam, bam.with_suffix(".bam.bai"),
                                                               *self.root.glob("*.tsv"))}, share=True)
        run = self.root / "generated"
        environment = dict(os.environ, NEWPAT_PARALLEL_HELPER=str(HELPERS / "parallel.R"),
                           NEWPAT_PLOTS_HELPER=str(HELPERS / "plots.R"),
                           NEWPAT_DNP_BLOCKS_HELPER=str(HELPERS / "dnp_blocks.R"))
        if evidence_path:
            from newpat.resources import fixed_execution_budget, host_resources
            available = host_resources()
            measured = {"cpus": available["effective_cpus"], "memory_mib": available["effective_memory_mib"]}
            requested_memory = int(os.environ["NEWPAT_NATIVE_QUALIFICATION_MEMORY_MIB"])
            configured = {"cpus": int(os.environ["NEWPAT_NATIVE_QUALIFICATION_CPUS"]), "memory_mib": requested_memory}
            grant = fixed_execution_budget({"host": available, "runtime": {"effective": measured, "configured": configured}})
            environment.update(NEWPAT_EXECUTION_MODE="auto", NEWPAT_EXPERIMENTAL_CALLER_OVERLAP="1",
                               NEWPAT_CALLER_BENCHMARK="1",
                               NEWPAT_FIXED_RESOURCE_BUDGET=json.dumps(grant))
        result = subprocess.run([sys.executable, str(PAYLOAD / "engine/main.py"), "execute-plan",
                                 "--plan", str(manifest), "--run-dir", str(run)],
                                env=environment, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr +
                         "".join(log.read_text()[-2000:] for log in run.glob("steps/*/command.log")))
        state = json.loads((run / "workflow-state.json").read_text())
        steps = {s["id"]: s for s in state["steps"]}
        dnp_counts = run / steps["dnp"]["artifacts"]["dnp-tables"][0]["path"]
        snp_counts = run / steps["snp"]["artifacts"]["snp-tables"][0]["path"]
        with snp_counts.open() as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            rows = list(reader)
        self.assertEqual({r["chr"] for r in rows}, {"chr1", "chrX", "chrY"})
        for marker in ("dnp", "snp"):
            contamination = run / f"steps/{marker}_contamination/output"
            row, = table(contamination / "contamination_summary.txt")
            self.assertEqual(row["informative_sites"], "1")
            self.assertAlmostEqual(float(row["mean_contamination"]), 6 / 100)
            prenatal = run / f"steps/{marker}_prenatal/output"
            row, = table(prenatal / "Summary_FetalFraction_CPI.csv", ",")
            self.assertEqual((row["N_sites_HET_child"], row["CPI_medianFF"], row["Median_fetal_fraction_percent"]),
                             ("1", "0.301", "12"))
            self.assertEqual([r["chr"] for r in table(prenatal / "CPI_excluded_X.tsv")], ["chrX"])
            readable = prenatal / "presentation"
            self.assertEqual(table(readable / "CPI_excluded_X.tsv"), table(prenatal / "CPI_excluded_X.tsv"))
            self.assertEqual([r["chr"] for r in table(next(readable.glob("*_HET_child_sites.txt")))], ["chr1"])
            postnatal = run / f"steps/{marker}_postnatal/output"
            row, = table(postnatal / "Summary_Postnatal_CPI.txt")
            self.assertEqual((row["N_sites"], row["CPI"]), ("1", "2"))
            sites = table(next(postnatal.glob("*_sites.txt")))
            self.assertEqual([r["chr"] for r in sites if r["Status"] == "excluded_chromosome_X"], ["chrX"])
        y_counts = self.root / "maternal_Y.txt"
        with y_counts.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=reader.fieldnames, delimiter="\t")
            writer.writeheader()
            writer.writerows(row for row in rows if row["chr"] == "chrY")
        # Standalone table mode derives the biological sample name from the DNP filename.
        named_dnp = self.root / "full_output_mother.txt"
        shutil.copyfile(dnp_counts, named_dnp)
        direct = self.root / "imported"
        result = execute_workflow("fetal-sex", direct, dnp=str(named_dnp), y=str(y_counts))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        observed = run / "steps/sex/output"
        with (observed / "Fetal_sex_summary.txt").open() as stream:
            summary, = csv.DictReader(stream, delimiter="\t")
        self.assertEqual([summary[k] for k in ("Fetal_reads_A", "Fetal_reads_X", "Reads_Y", "Fetal_sex")],
                         ["6", "2", "12", "M"])
        outputs = {"dnp": dnp_counts, "snp": snp_counts, "sex": observed / "Fetal_sex_summary.txt"}
        for marker in ("dnp", "snp"):
            for name, file in (("contamination", "contamination_summary.txt"),
                               ("prenatal", "Summary_FetalFraction_CPI.csv"), ("postnatal", "Summary_Postnatal_CPI.txt")):
                step = f"{marker}_{name}"
                outputs[step] = run / "steps" / step / "output" / file
        comparison_files("family", outputs)
        for source in (FIXTURE / "outputs/Male_fetus").glob("*.txt"):
            self.assertEqual((observed / source.name).read_bytes(), (direct / "output" / source.name).read_bytes(),
                             source.name)
        if evidence_path:
            self.record_caller_overlap(run, state, steps, grant, requested_memory, Path(evidence_path))

    def record_caller_overlap(self, run, state, steps, grant, requested_memory, destination):
        metrics = json.loads((run / "parallel/caller-metrics.json").read_bytes())
        self.assertEqual(metrics["scope"], "engine-cgroup-at-plan-completion")
        peak = metrics["memory_peak_bytes"]
        self.assertTrue(peak is None or (type(peak) is int and peak > 0))
        callers = [steps["dnp"], steps["snp"]]
        start = max(datetime.fromisoformat(step["started_utc"]) for step in callers)
        finish = min(datetime.fromisoformat(step["finished_utc"]) for step in callers)
        seconds = max(0.0, (finish - start).total_seconds())
        admitted = "caller_overlap" in state
        self.assertEqual(admitted, seconds > 0)
        if grant["worker_ceiling"] >= 2 and grant["memory_capacity_mib"] == requested_memory:
            self.assertTrue(admitted, "The qualification fixture should fit the assigned profile")
        decision = run / "parallel/caller-admission/decision.json"
        reason = json.loads(decision.read_text())["reason"] if decision.is_file() else "insufficient-fixed-capacity"
        self.assertEqual(admitted, reason == "admitted")
        if admitted:
            evidence = json.loads(decision.read_bytes())
            self.assertGreaterEqual(evidence["admission_seconds"], 0)
            for kind, child in state["caller_overlap"]["allocations"].items():
                self.assertGreater(evidence["site_samples"][kind], 0)
                self.assertGreaterEqual(child["memory_capacity_mib"], evidence["minimum_capacity_mib"][kind])
            joined = max(datetime.fromisoformat(step["finished_utc"]) for step in callers)
            for step in steps.values():
                if step["id"] not in ("dnp", "snp"):
                    self.assertGreaterEqual(datetime.fromisoformat(step["started_utc"]), joined)
        dnp = json.loads((run / steps["dnp"]["work_dir"] / "dnp-pileup.json").read_text())
        snp = json.loads((run / steps["snp"]["work_dir"] / "snp-acquisition.json").read_text())
        actions = sorted(row["alignment_index"]["action"] for row in [*dnp["samples"], snp])
        self.assertEqual(actions, ["generated", "reused"])
        destination.write_text(json.dumps({"schema_version": 1, "admitted": admitted, "reason": reason,
                                          "overlap_seconds": seconds, "index_actions": actions,
                                          "worker_ceiling": grant["worker_ceiling"],
                                          "memory_capacity_mib": grant["memory_capacity_mib"]}) + "\n",
                               encoding="utf-8")

    def test_classification_uses_all_three_exact_boundaries(self):
        # Published male input gives A=1/8, B=3/2 and C=12. A equality is
        # female-inclusive, male-exclusive; the B and C comparisons include equality.
        inputs = example("Male_fetus")
        cases = (
            ("M", ("--B_male_min", "1.5", "--C_male_min", "12")),
            ("Undetermined", ("--A_threshold", "0.125")),
            ("Undetermined", ("--C_male_min", "12.01")),
            ("F", ("--A_threshold", "0.125", "--B_female_max", "1.5", "--B_male_min", "2",
                   "--C_female_max", "12", "--C_male_min", "13")),
        )
        for idx, (expected, options) in enumerate(cases):
            with self.subTest(expected=expected, options=options):
                row = self.summary(f"threshold-{idx}", inputs, *options)
                self.assertEqual(row["Fetal_sex"], expected)
                self.assertEqual([row[f"Ratio_{key}"] for key in "ABC"], ["0.125", "1.5", "12"])

    def test_native_ratio_precision_through_desktop_and_both_reports(self):
        # A = 1 and B = C = Y / 250. At 25 reads the exact ratios are 1/10,
        # although the native division of rounded means can exceed that maximum.
        # With the custom minimum A = X / 90, 30 reads give exactly 1/3, above
        # 0.3333333333333333 even though write.table prints 0.333333333333333.
        cases = (
            ("y-below", 625, 250, 24, None, ("1", "0.096", "0.096"), "F"),
            ("y-limit", 625, 250, 25, None, ("1", "0.1", "0.1"), "F"),
            ("y-above", 625, 250, 26, None, ("1", "0.104", "0.104"), "Undetermined"),
            ("x-below", 270, 29, 0, 0.3333333333333333, ("0.322222222222222", "0", "0"), "Undetermined"),
            ("x-third", 270, 30, 0, 0.3333333333333333, ("0.333333333333333", "0", "0"), "F"),
            ("x-above", 270, 31, 0, 0.3333333333333333, ("0.344444444444444", "0", "0"), "F"),
            # 5/6 and this threshold round to the same double in R, but the
            # exact ratio falls below the decimal minimum saved by the client.
            ("x-sixths", 180, 50, 0, 0.8333333333333334, ("0.833333333333333", "0", "0"), "Undetermined"),
        )
        for name, autosomes, x, y, threshold, ratios, expected in cases:
            sites = (30, 12, 12) if threshold is None else (30, 10, 10)
            reads = (autosomes, x, y)
            settings = {} if threshold is None else {"a_threshold": threshold}
            markers = ("DNP", "SNP") if name in ("y-limit", "x-third") else ("DNP",)
            for marker in markers:
                # The parity checks compare subtest IDs across architectures.
                with self.subTest(case=name, marker=marker, ratios=ratios, desktop=expected):
                    run = self.root / f"{name}-{marker}"
                    inputs = ratio_inputs(self.root / f"{run.name}-inputs", marker, sites, reads)
                    result = execute_workflow("fetal-sex", run, **inputs, scientific_settings=settings)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    summary = run / "output/Fetal_sex_summary.txt"
                    original = summary.read_bytes()
                    row, = table(summary)
                    self.assertEqual(tuple(row[f"Ratio_{key}"] for key in "ABC"), ratios)
                    self.assertEqual(tuple(int(row[key]) for key in ("N_A_sites", "N_X_sites", "N_Y_sites_used")), sites)
                    self.assertEqual(tuple(int(row[key]) for key in ("Fetal_reads_A", "Fetal_reads_X", "Reads_Y")), reads)
                    native = row["Fetal_sex"]
                    if marker == "SNP":
                        self.assertEqual(native, "Not classified")
                    elif name == "y-limit":
                        self.assertIn(native, ("F", "Undetermined"))
                    else:
                        self.assertEqual(native, "F" if name == "x-sixths" else expected)
                    policy = json.loads((run / "output/scientific-settings.json").read_bytes())["parameters"]
                    self.assertEqual(policy["a_threshold"], settings.get("a_threshold", 0.5))
                    self.check_ratio_reports(run, native, expected, {625: "10.5", 270: "4.5", 180: "3"}[autosomes])
                    self.assertEqual(summary.read_bytes(), original)

    def check_ratio_reports(self, run, native, expected, fraction):
        from newpat.desktop.analysis_report import report_cases
        from newpat.desktop.report_bundle import build_bundle
        from newpat.desktop.results import ResultsStore
        from newpat.experiments.result_receipts import receipt_database, record_receipt

        # Reopen the actual engine inventory and settings, including their digests.
        metadata = {"schema_version": 1, "workflow": "fetal-sex", "status": "succeeded",
                    "run_id": run.name, "result_receipt": 1, "parameters": {}}
        (run / "run.json").write_text(json.dumps(metadata), encoding="utf-8")
        data = self.root / "data"
        record_receipt(receipt_database(data), run, metadata)
        store = ResultsStore(run.parent, language="en", data_dir=data)
        entry, = store.overview(run.name)["modules"][0]["entries"]
        verdict = entry["summary"]["conclusion"]
        print(f"{run.name} native={native}, desktop={verdict['value']}, expected={expected}", flush=True)
        self.assertEqual(entry["metrics"][0]["raw_value"], native)
        self.assertEqual(verdict["value"], expected)
        self.assertEqual(verdict["fraction_percent"], fraction)
        self.assertEqual("The native R result" in verdict["explanation"], native not in (expected, "Not classified"))
        case, = report_cases(store, run.name)
        bundle = build_bundle(store, run.name, [case["id"]], "combined")
        headline = "Estimated fetal sex: female" if expected == "F" else "Fetal sex undetermined"
        for key in ("summary_results", "results"):
            result, = bundle[key]
            self.assertEqual(result["headline"], headline)
            self.assertEqual(result["explanation"], verdict["explanation"])
            if native not in (expected, "Not classified"):
                self.assertIn(verdict["native_note"], result["notes"])
                self.assertTrue(result["explanation"].startswith(verdict["native_note"]))

    def test_read_and_percent_filters_apply_independently_or_together(self):
        inputs = example("Male_fetus")
        x = self.root / "thresholds-X.txt"
        x.write_text(
            "chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n"
            "chrX\t11\t12\tAA\tCC\t99\t1\t0\t100\n"
            "chrX\t21\t22\tAA\tCC\t998\t2\t0\t1000\n"
            "chrX\t31\t32\tAA\tCC\t97\t3\t0\t100\n", encoding="utf-8")
        inputs["x"] = str(x)
        cases = (
            ((), "2", "5", "2", "NA"),
            (("--min_fetal_percent", "1"), "2", "4", "NA", "1"),
            (("--min_fetal_reads", "2", "--min_fetal_percent", "1"), "1", "3", "2", "1"),
            (("--min_fetal_reads", "4"), "0", "0", "4", "NA"),
        )
        for idx, (options, sites, reads, minimum, percent) in enumerate(cases):
            with self.subTest(options=options):
                row = self.summary(f"filter-{idx}", inputs, *options)
                self.assertEqual([row[key] for key in ("N_X_sites", "Fetal_reads_X", "Min_fetal_reads",
                                                      "Min_fetal_percent")], [sites, reads, minimum, percent])
                if sites == "0":
                    self.assertEqual([row[key] for key in ("MFF_X", "Ratio_A", "Ratio_C", "Fetal_sex")],
                                     ["NA", "NA", "NA", "Undetermined"])

    def test_effect_of_uncovered_y_markers(self):
        inputs = example("Female_fetus")
        row = self.summary("no-covered", inputs, "--include_zero_coverage_Y", "FALSE")
        self.assertEqual([row[key] for key in ("N_Y_sites_used", "MFF_Y", "Fetal_sex")], ["0", "0", "F"])
        y = self.root / "mixed-Y.txt"
        y.write_text("chr\tpos\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n"
                     "Y\t10\tA\tG\t0\t0\t0\t0\nY\t20\tA\tG\t3\t1\t0\t4\n", encoding="utf-8")
        inputs["y"] = str(y)
        for flag, used, mean, outcome in (("TRUE", "2", "2", "F"), ("FALSE", "1", "4", "Undetermined")):
            with self.subTest(flag=flag):
                row = self.summary(flag, inputs, "--include_zero_coverage_Y", flag)
                self.assertEqual([row[key] for key in ("N_Y_covered_sites", "N_Y_sites_used", "MFF_Y", "Fetal_sex")],
                                 ["1", used, mean, outcome])

    def identity_inputs(self, name, *, combined=False, control=False, empty=False, zero=False):
        root = self.root / name
        root.mkdir()
        sources = {}
        for role, chromosomes in (("dnp", ("chr1", "chrX")), ("autosomes", ("chr1",)), ("x", ("chrX",)), ("y", ("Y",))):
            if role != "y" and (role == "dnp") != combined:
                continue
            path = root / ("Mother.txt" if role in {"dnp", "autosomes"} else role + ".txt")
            sources[role] = str(path)
            y = role == "y"
            positions = "pos" if y else "pos1\tpos2"
            header = f"chr\t{positions}\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\tGT"
            lines = [header + ("" if control else "\tread_identity")]
            for chrom in chromosomes:
                if not empty:
                    # An ordinary missing genotype and an incomplete group are both usable.
                    key = "10\tA\tG" if y else "10\t11\tAC\tGT"
                    counts = {"chr1": "94\t6\t0\t100", "chrX": "98\t2\t0\t100", "Y": "12\t0\t0\t12"}
                    lines.append(f"{chrom}\t{key}\t{counts[chrom]}\tNA" +
                                 ("" if control else "\t9:repeated_qname:exclude_group"))
                if y and (not empty or zero):
                    lines.append("Y\t20\tA\tG\t0\t0\t0\t0\tNA" + ("" if control else "\tNA"))
                if chrom == "chr1" and not empty:
                    # A zero-read DNP from DNPcall has a missing total even
                    # when the exclusion applies only to another marker.
                    lines.append("chr1\t20\t21\tAC\tGT\t0\t0\t0\t" + ("0\tNA" if control else "NA\tNA\tNA"))
                if not control:
                    key = "30\tA\tG" if y else "30\t31\tAC\tGT"
                    total = "0" if y else "NA"
                    lines.append(f"{chrom}\t{key}\t0\t0\t0\t{total}\tNA\t"
                                 "29:repeated_qname:exclude_group|31:missing_qname:exclude_marker")
            path.write_text("\n".join(lines) + "\n")
        return sources

    def test_identity_matches_omitted_rows_including_real_zero_coverage_y_and_both_dnp_layouts(self):
        for include in (True, False):
            with self.subTest(include=include):
                settings = {"include_zero_coverage_y": include}
                outputs = []
                for control in (True, False):
                    name = f"rows-{include}-{control}"
                    inputs = self.identity_inputs(name, combined=include, control=control)
                    original = {key: Path(path).read_bytes() for key, path in inputs.items()}
                    run = self.root / ("run-" + name)
                    result = execute_workflow("fetal-sex", run, **inputs, scientific_settings=settings)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual({key: Path(path).read_bytes() for key, path in inputs.items()}, original)
                    outputs.append({p.name: p.read_bytes() for p in (run / "output").glob("*.txt")})
                self.assertEqual(outputs[0], outputs[1])
                row, = table(run / "output/Fetal_sex_summary.txt")
                self.assertEqual([row[k] for k in ("N_A_original", "N_X_original", "N_Y_sites", "N_Y_sites_used",
                                                    "MFF_A", "MFF_X", "MFF_Y", "Fetal_sex")],
                                 ["2", "1", "2", "2" if include else "1", "6", "2", "6" if include else "12", "M"])
                report = json.loads((run / "work/input-validation.json").read_text())
                self.assertEqual([(w["code"], w["count"]) for w in report["warnings"]],
                                 [("fetal_sex.no_retained_reads", 1)])
                evidence = report["read_identity"]
                self.assertCountEqual([(e[0], e[1], e[4]) for e in evidence if e[-1] == "exclude_marker"],
                                      [("dnp" if include else "autosomes", "chr1", 31),
                                       ("dnp" if include else "x", "chrX", 31), ("y", "Y", 31)])

    def test_identity_without_eligible_markers_does_not_impute_zero_or_classify(self):
        for zero in (False, True):
            with self.subTest(remaining_y_uncovered=zero):
                name = "empty-" + str(zero)
                inputs = self.identity_inputs(name, empty=True, zero=zero)
                if zero:
                    inputs.update({role: path for role, path in example("Female_fetus").items() if role != "y"})
                run = self.root / ("run-" + name)
                result = execute_workflow("fetal-sex", run, **inputs,
                                          scientific_settings={"include_zero_coverage_y": not zero})
                self.assertEqual(result.returncode, 0, result.stderr)
                summary, = table(run / "output/Fetal_sex_summary.txt")
                self.assertEqual(summary["Fetal_sex"], "Undetermined")
                self.assertEqual([summary[key] for key in ("N_Y_sites", "N_Y_sites_used")],
                                 ["1" if zero else "0", "0"])
                self.assertEqual({summary[key] for key in ("Reads_Y", "MFF_Y", "Ratio_B", "Ratio_C")}, {"NA"})
                if not zero:
                    self.assertEqual({summary[key] for key in ("N_A_original", "N_X_original", "N_A_sites",
                                                               "N_X_sites")}, {"0"})
                    self.assertEqual({summary[key] for key in ("Fetal_reads_A", "Fetal_reads_X", "MFF_A", "MFF_X",
                                                               "Ratio_A")}, {"NA"})

    def test_imported_y_preserves_text_identifiers_and_counts_each_site_once(self):
        inputs = example("Male_fetus")
        for chromosome, ref, alt in (("Y", "T", "C"), ("chrY", "A", "T")):
            with self.subTest(chromosome=chromosome):
                source = self.root / (chromosome + ".tsv")
                source.write_text("chr\tpos\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\tID\n"
                                  f"{chromosome}\t0010\t{ref}\t{alt}\t30\t0\t0\t30\t0007\n"
                                  f"{chromosome}\t0020\t{ref}\t{alt}\t6\t0\t0\t6\t0008\n")
                run = self.root / chromosome
                result = execute_workflow("fetal-sex", run, **dict(inputs, y=str(source)))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                with (run / "output/Fetal_sex_summary.txt").open() as stream:
                    summary, = csv.DictReader(stream, delimiter="\t")
                self.assertEqual([summary[key] for key in ("N_Y_sites", "Reads_Y", "MFF_Y", "Ratio_B", "Fetal_sex")],
                                 ["2", "36", "18", "0.9", "Undetermined"])
                with (run / "output/Y_sites.txt").open() as stream:
                    rows = list(csv.DictReader(stream, delimiter="\t"))
                self.assertEqual([(r["chr"], r["pos"], r["REF"], r["ALT"], r["ID"]) for r in rows],
                                 [(chromosome, "0010", ref, alt, "0007"), (chromosome, "0020", ref, alt, "0008")])

    def test_native_entrypoint_rejects_ambiguous_marker_tables(self):
        inputs = example("Male_fetus")
        cases = (("y", "chrY\t10\tC\tT", "Y\t010\tC\tG", "data rows 1 and 2"),
                 ("y", "chrY\t10\tC\tT", "chrY\t20\tA\tC,G", "distinct single SNP bases"),
                 ("x", "X\t10\t11\tAC\tGT", "chrX\t10\t11\tAC\tGT", "data rows 1 and 2"))
        for index, (role, first, second, reason) in enumerate(cases):
            with self.subTest(role=role, second=second):
                source = self.root / f"ambiguous-{index}.tsv"
                header = Path(inputs[role]).read_text().splitlines()[0]
                source.write_text(f"{header}\n{first}\t30\t0\t0\t30\n{second}\t6\t0\t0\t6\n")
                result, out = self.invoke(f"reject-{index}", dict(inputs, **{role: str(source)}))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(reason, result.stderr)
                self.assertFalse(out.exists())

    def test_native_entrypoint_checks_dnp_alleles_on_all_regions(self):
        inputs = example("Female_fetus")
        cases = (("autosomes", "chr1", "GA", "ga"), ("autosomes", "chr1", "GA", "A"),
                 ("x", "chrX", "GA", "TT,CC"), ("x", "chrX", "NN", "TT"),
                 ("y", "chrY", "GA", "GA"), ("y", "chrY", "GA", "NA"))
        for index, (role, chrom, ref, alt) in enumerate(cases):
            with self.subTest(role=role, ref=ref, alt=alt):
                source = self.root / f"dnp-{index}.tsv"
                source.write_text("chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n"
                                  f"{chrom}\t10\t11\tga\tTt\t98\t2\t0\t100\n"
                                  f"{chrom}\t20\t21\t{ref}\t{alt}\t99\t1\t0\t100\n")
                result, out = self.invoke(f"reject-{index}", dict(inputs, **{role: str(source)}))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(source.name, result.stderr)
                self.assertIn("data row 2", result.stderr)
                self.assertIn("Missing marker identifiers" if alt == "NA" else "distinct two-base DNP alleles",
                              result.stderr)
                self.assertFalse(out.exists())

    def test_mixed_case_dnp_alleles_are_preserved_by_r_and_combined_input(self):
        inputs = example("Female_fetus")
        combined = combined_example("Female_fetus", self.root)
        source = self.root / "mixed.tsv"
        source.write_text(Path(inputs["autosomes"]).read_text().replace("GA\tTT", "ga\tTt"))
        result, separate = self.invoke("separate", dict(inputs, autosomes=str(source)))
        self.assertEqual(result.returncode, 0, result.stderr)
        merged = Path(combined["dnp"])
        merged.write_text(merged.read_text().replace("GA\tTT", "ga\tTt"))
        run = self.root / "combined"
        result = execute_workflow("fetal-sex", run, **combined)
        self.assertEqual(result.returncode, 0, result.stderr)
        for output in (separate, run / "output"):
            first = table(output / "Autosomal_informative_sites.txt")[0]
            self.assertEqual((first["REF"], first["ALT"]), ("ga", "Tt"))
            summary, = table(output / "Fetal_sex_summary.txt")
            self.assertEqual((summary["N_A_sites"], summary["Fetal_sex"]), ("16", "F"))

    def test_rejects_wrong_chromosomes_and_inconsistent_thresholds(self):
        inputs = example("Male_fetus")
        for name, source, options, reason in (
            ("swapped", dict(inputs, x=inputs["autosomes"]), (), "Non-X markers"),
            ("ranges", inputs, ("--B_female_max", "1"), "Invalid fetal sex classification thresholds"),
        ):
            with self.subTest(name=name):
                result, out = self.invoke(name, source, *options)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(reason, result.stderr)
                self.assertFalse(out.exists())
