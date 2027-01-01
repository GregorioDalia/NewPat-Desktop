"""Client contracts and guided flows for all five scientific modules."""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from itertools import combinations
import io
import json
import os
import shutil
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from newpat.analysis_forms import AnalysisForm
from newpat.cli import main
from newpat.errors import ValidationError
from newpat.experiments.workflows import Workflows
from newpat.paths import ProjectLayout
from newpat.preferences import Preferences, PreferencesStore
from newpat.scientific_options import load_scientific_config, edit_scientific_settings
from newpat.terminal import Terminal
from newpat.wizard import run_wizard
from newpat_scientific.settings import normalize_settings


class RecordingRunner:
    def __init__(self):
        self.records, self.calls = [], []

    def record_run(self, run_dir, **kwargs):
        self.records.append((run_dir, kwargs))
        return nullcontext()

    def run(self, command, **kwargs):
        self.calls.append((command, kwargs))


class FiveModuleClientTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        project = self.root / "project"
        project.mkdir()
        self.layout = ProjectLayout(project, self.root, self.root / "data", self.root / "runs", project / "compose.yaml")
        self.runner = RecordingRunner()
        self.workflows = Workflows(self.layout, self.runner)
        self.bams = [(name, self.file(name + " $ space.bam", name)) for name in ("Plasma", "Mother", "Father", "Child")]
        self.reference = self.file("ref.fa", ">chr1\nACGT\n")
        self.file("ref.fa.fai", "chr1\t4\t6\t4\t5\n")
        self.dnp_panel = self.file("dnp.tsv", "chr1\t2\t3\tCG\tAT\n")
        self.snp_panel = self.file("snp.tsv", "chr\tpos\tref\talt\nchr1\t2\tC\tA\n")
        self.dnp_freq = self.file("dnp-pop.tsv", "chr\tpos1\tpos2\tRef_f.pop\tAlt_f.pop\nchr1\t2\t3\t0.6\t0.4\n")
        self.snp_freq = self.file("snp-pop.tsv", "chr\tpos\tRef_f.pop\tAlt_f.pop\nchr1\t2\t0.6\t0.4\n")
        self.snp_tables = [(name, self.file("snp-" + name + ".txt",
            "chr\tpos\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\nchr1\t2\tC\tA\t50\t50\t0\t100\n"))
            for name in ("Plasma", "Mother", "Father", "Child")]
        self.dnp_tables = [(name, self.file("dnp-" + name + ".txt",
            "chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\nchr1\t2\t3\tCG\tAT\t50\t50\t0\t100\n"))
            for name in ("Plasma", "Mother", "Father", "Child")]

    def file(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def test_direct_cpi_rejects_cross_pair_role_conflicts_before_creating_a_run(self):
        for marker, tables, popfreq in (("SNP", self.snp_tables, self.snp_freq),
                                        ("DNP", self.dnp_tables, self.dnp_freq)):
            with self.subTest(marker=marker):
                inputs = self.root / f"conflicting-{marker}"
                inputs.mkdir()
                for name, (_, source) in zip(("A", "B", "C"), tables):
                    shutil.copyfile(source, inputs / f"{name}.txt")
                before = {path: path.read_bytes() for path in inputs.iterdir()}
                with self.assertRaisesRegex(ValidationError, "ruoli madre/padre incompatibili"):
                    self.workflows.cpi(input_dir=inputs, pairs="A:B,B:C",
                                       mother_prefix="", father_prefix="", popfreq=popfreq)
                self.assertFalse(self.layout.runs_dir.exists())
                self.assertEqual(self.runner.calls, [])
                self.assertEqual(self.runner.records, [])
                self.assertEqual({path: path.read_bytes() for path in inputs.iterdir()}, before)

    def arguments(self, caller="both", analyses=None):
        analyses = analyses if analyses is not None else ["contamination", "cpi", "cpin"]
        return dict(caller=caller, analyses=analyses,
                    samples=self.bams if caller != "tables" else None,
                    reference=self.reference if caller != "tables" else None,
                    dnp_tables=self.dnp_tables if caller == "tables" else None,
                    snp_tables=self.snp_tables if caller == "tables" else None,
                    dnp_panel=self.dnp_panel, snp_panel=self.snp_panel,
                    dnp_popfreq=self.dnp_freq, snp_popfreq=self.snp_freq,
                    dnp_contamination_panel=self.dnp_panel, snp_contamination_panel=self.snp_panel,
                    pairs=[("Prenatal", "Plasma", "Father")] if "cpi" in analyses else None,
                    trios=[("Postnatal", "Mother", "Father", "Child")] if "cpin" in analyses else None)

    def plan(self, run):
        return json.loads((run / "work" / "engine-plan.json").read_text())

    def test_explicit_invalid_alleles_stop_direct_and_guided_contamination_before_launch(self):
        form = AnalysisForm("1", Mock(), self.layout, 0.001)
        form.values.update(source="tables", marker="both", analyses="1")
        checks = {field.key: field.check for field in form.fields()}
        for marker, tables, panel, bad_row in (
                ("snp", self.snp_tables, self.snp_panel, "chr1\t3\tT\tt"),
                ("snp", self.snp_tables, self.snp_panel, "chr1\t3\tT\tA,G"),
                ("dnp", self.dnp_tables, self.dnp_panel, "chr1\t3\t4\tTA\tta"),
                ("dnp", self.dnp_tables, self.dnp_panel, "chr1\t3\t4\tTA\tC")):
            path = tables[-1][1]
            with self.subTest(row=bad_row):
                path.write_bytes(tables[0][1].read_bytes() + (bad_row + "\t0\t0\t0\t0\n").encode())
                original = path.read_bytes()
                for launch in (lambda: self.workflows.contamination(inputs=[path], panel=panel),
                               lambda: checks[marker + "_tables"](path),
                               lambda: self.workflows.analyze(**self.arguments("tables", ["contamination"]))):
                    with self.assertRaisesRegex(ValidationError, rf"{path.name}: riga 3, .*ALT"):
                        launch()
                self.assertEqual(path.read_bytes(), original)
                path.write_bytes(tables[0][1].read_bytes())
        self.assertFalse(self.runner.records or self.runner.calls or self.layout.runs_dir.exists())

    def test_only_callers_feeding_cpi_families_require_autosomal_markers(self):
        for marker, sex_row in (("dnp", "chrX\t2\t3\tAC\tGT"), ("snp", "Y\t2\tA\tT")):
            panel = getattr(self, marker + "_panel")
            panel.write_text(panel.read_text() + sex_row + "\n")
            for module in ("cpi", "cpin"):
                with self.subTest(marker=marker, module=module), self.assertRaisesRegex(
                        ValidationError, rf"{panel.name}: riga .*{sex_row.split()[0]}:2.*autosomes"):
                    self.workflows.analyze(**self.arguments(marker, [module]))
            self.workflows.analyze(**self.arguments(marker, []), run_name=marker + "-calling-only")

    def test_optional_cpi_panels_reject_sex_chromosomes_on_imported_count_tables(self):
        for marker, row in (("snp", "chrX:2\tC\tA\n"), ("dnp", "Y\t2\t3\tCG\tAT\n")):
            panel = self.file(marker + "-cutoff.tsv", row)
            for module, option in (("cpi", {marker + "_cpi_cutoffs": [("one", panel)]}),
                                   ("cpin", {marker + "_cpin_panel": panel})):
                with self.subTest(marker=marker, module=module), self.assertRaisesRegex(
                        ValidationError, rf"{panel.name}: riga 1.*autosomes"):
                    self.workflows.analyze(**self.arguments("tables", [module]), **option)

    def test_all_consumer_subsets_for_each_caller_and_imported_tables(self):
        for caller in ("dnp", "snp", "both", "tables"):
            for size in (1, 2, 3):
                for subset in combinations(("contamination", "cpi", "cpin"), size):
                    with self.subTest(caller=caller, analyses=subset):
                        run = self.workflows.analyze(**self.arguments(caller, list(subset)),
                                                     run_name=caller + "-" + "-".join(subset))
                        plan = self.plan(run)
                        branches = 2 if caller in {"both", "tables"} else 1
                        consumers = [step for step in plan["steps"] if step["workflow"] in subset]
                        self.assertEqual(len(consumers), branches * len(subset))
                        for step in consumers:
                            marker = step["parameters"]["marker_type"]
                            self.assertTrue(step["id"].startswith(marker.lower() + "_"))
                            self.assertEqual(step["parameters"]["scientific_settings"], normalize_settings(step["workflow"]))
                            if step["workflow"] == "contamination":
                                expected = (["Mother", "Father", "Child"] if "cpin" in subset else
                                            ["Father"] if "cpi" in subset else ["Plasma", "Mother", "Father", "Child"])
                                prefix = marker.lower() + "_" if caller == "tables" else ""
                                self.assertEqual([ref["sample"] for ref in step["inputs"]["samples"]],
                                                 [prefix + subject for subject in expected])
                        self.assertEqual(self.runner.records[-1][1]["bundled_workflow"], "workflow-plan-all")
                        self.assertTrue(all(item["read_only"] for item in self.runner.records[-1][1]["mounts"].mappings))
                        self.assertEqual(len(self.runner.calls), len(self.runner.records))

    def test_mixed_callers_keep_branch_specific_family_producers_and_mount_order(self):
        args = self.arguments("both")
        pileup = self.file("child.pileup", "chr1\t2\tC\t1\t.\tI\tread1\n")
        args.update(samples=self.bams[:3], pileups=[("Child", pileup)],
                    dnp_analyses=["cpi"], snp_analyses=["contamination", "cpin"])
        plan = self.plan(self.workflows.analyze(**args))
        steps = {step["id"]: step for step in plan["steps"]}
        self.assertEqual(list(steps), ["dnp", "dnp_cpi", "snp_0001", "snp_0002", "snp_0003",
                                       "snp_0004", "snp_contamination", "snp_cpin"])
        pair, = steps["dnp_cpi"]["inputs"]["pairs"]
        trio, = steps["snp_cpin"]["inputs"]["trios"]
        self.assertEqual(pair["father"], {"step": "dnp", "output": "dnp-tables", "sample": "Father"})
        self.assertEqual(trio["father"], {"step": "snp_0003", "output": "snp-tables", "sample": "Father"})
        self.assertEqual(steps["snp_contamination"]["inputs"]["samples"],
                         [trio[role] for role in ("mother", "father", "child")])
        self.assertEqual(steps["snp_0004"]["parameters"]["mode"], "pileup")
        self.assertIsNone(steps["snp_0004"]["inputs"]["reference"])
        self.assertNotIn("panel_region", steps["snp_0001"]["parameters"])
        for name in ("dnp", "snp_0002", "snp_0003", "snp_0004"):
            self.assertEqual(steps[name]["parameters"]["panel_region"], "autosomes")
        record = self.runner.records[-1][1]
        mounts = record["mounts"].mappings
        samples = {s["id"]: s["path"] for s in plan["samples"]}
        self.assertEqual([m["container_path"] for m in mounts[:4]],
                         [samples[s] for s in ("Plasma", "Mother", "Father", "Child")])
        self.assertTrue(all(m["read_only"] for m in mounts))
        self.assertEqual([m["sample_id"] for m in record["parameters"]["sample_mapping"]],
                         ["Plasma", "Mother", "Father", "Child"])

    def test_asymmetric_branches_execute_only_the_selected_analyses(self):
        cases = ((["cpi"], ["contamination"]), (["cpin"], ["cpi"]))
        for number, (dnp_analyses, snp_analyses) in enumerate(cases):
            with self.subTest(dnp=dnp_analyses, snp=snp_analyses):
                selected = list(set(dnp_analyses + snp_analyses))
                args = self.arguments("both", selected)
                args.update(dnp_analyses=dnp_analyses, snp_analyses=snp_analyses,
                            snp_popfreq=self.snp_freq if "cpi" in snp_analyses else None,
                            run_name=f"asymmetric-{number}")
                plan = self.plan(self.workflows.analyze(**args))
                consumers = {step["id"] for step in plan["steps"] if step["workflow"] in selected}
                self.assertEqual(consumers, {*("dnp_" + name for name in dnp_analyses),
                                             *("snp_" + name for name in snp_analyses)})

    def test_asymmetric_imports_do_not_require_unused_population_or_roles(self):
        args = self.arguments("tables", ["contamination"])
        unused = self.root / "unused-dnp.txt"
        args.update(dnp_analyses=[], snp_analyses=["contamination"], dnp_tables=[("Unused", unused)],
                    dnp_popfreq=None, snp_popfreq=None)
        plan = self.plan(self.workflows.analyze(**args))
        self.assertEqual([step["id"] for step in plan["steps"]], ["snp_contamination"])
        self.assertEqual({sample["kind"] for sample in plan["samples"]}, {"snp-table"})
        record = self.runner.records[-1][1]
        self.assertEqual(record["parameters"]["analyses_by_marker"], {"SNP": ["contamination"]})
        self.assertNotIn(unused, record["inputs"])

    def test_both_callers_run_when_only_snp_has_downstream_analyses(self):
        args = self.arguments("both", ["contamination"])
        args.update(dnp_analyses=[], snp_analyses=["contamination"])
        plan = self.plan(self.workflows.analyze(**args))
        self.assertEqual([step["workflow"] for step in plan["steps"]],
                         ["dnp-call", *["snp-call"] * len(self.bams), "contamination"])

    def test_guided_asymmetric_branches_expose_only_the_needed_files_and_roles(self):
        form = AnalysisForm("1", Mock(), self.layout, 0.001)
        form.values.update(source="bam", marker="both", analyses="8", dnp_analyses="3", snp_analyses="2")
        keys = {field.key for field in form.fields()}
        self.assertTrue({"pairs", "trios", "dnp_popfreq", "snp_popfreq", "dnp_cpin_panel", "snp_cpi_cutoffs"} <= keys)
        self.assertTrue({"dnp_cpi_cutoffs", "snp_cpin_panel", "dnp_contamination_panel"}.isdisjoint(keys))

    def test_editing_review_collects_new_fields_exposed_by_nested_choices(self):
        # Start with caller-only BAMs. Enabling per-marker analyses reveals two
        # switches; enabling SNP Contamination then reveals its optional panel.
        form = AnalysisForm("1", Mock(), self.layout, 0.001)
        form.values.update(source="bam", marker="both", analyses="0", samples=self.bams,
                           reference=self.reference, dnp_panel=self.dnp_panel,
                           snp_panel=self.snp_panel, run_name="reviewed")
        form.ui.menu.side_effect = ["8", "0", "1"]
        form.ui.prompt.return_value = ""
        index = next(i for i, field in enumerate(form.fields()) if field.key == "analyses")
        form.collect(index, single=True)
        self.assertEqual(form.arguments()["snp_analyses"], ["contamination"])
        self.assertTrue(all(field.key in form.values for field in form.fields()))
        self.assertIsNone(form.values["snp_contamination_panel"])

    def test_guided_table_workflow_only_passes_active_fields_and_samples(self):
        ui = Mock()
        form = AnalysisForm("1", ui, self.layout, 0.001)
        form.values.update(source="tables", marker="both", analyses="8", dnp_analyses="0", snp_analyses="1",
                           samples=[("Stale", self.bams[0][1])], dnp_tables=self.dnp_tables,
                           snp_tables=self.snp_tables, snp_contamination_panel=self.snp_panel, run_name="tables")
        args = form.arguments()
        self.assertNotIn("dnp_tables", args)
        self.assertNotIn("samples", args)
        self.assertEqual([step["id"] for step in self.plan(self.workflows.analyze(**args))["steps"]],
                         ["snp_contamination"])
        form._show_sample_names()
        listed_files = [call.args[0] for call in ui.message.call_args_list if call.args[0].startswith("  ")]
        self.assertEqual(listed_files, [f"  {identifier}: {path.name}" for identifier, path in self.snp_tables])

    def test_guided_review_rechecks_family_ids_after_a_branch_change(self):
        ui = Mock()
        form = AnalysisForm("1", ui, self.layout, 0.001)
        form.values.update(source="tables", marker="both", analyses="8", dnp_analyses="2", snp_analyses="2",
                           dnp_tables=self.dnp_tables[1:], snp_tables=self.snp_tables, dnp_popfreq=self.dnp_freq,
                           snp_popfreq=self.snp_freq, dnp_cpi_cutoffs=[], snp_cpi_cutoffs=[],
                           pairs=[("Prenatal", "Plasma", "Father")], run_name="tables")
        ui.menu.side_effect = ["1", "0"]
        self.assertFalse(form.review())
        ui.message.assert_any_call("Prenatal: campione Plasma non disponibile nel ramo DNP.", kind="error")
        # An inactive DNP branch does not constrain a prenatal SNP analysis.
        form.values["dnp_analyses"] = "0"
        ui.menu.side_effect = ["1"]
        self.assertTrue(form.review())

    def test_family_picker_offers_shared_ids_and_rechecks_the_retained_selection(self):
        ui = Mock()
        form = AnalysisForm("1", ui, self.layout, 0.001)
        form.values.update(source="tables", marker="both", analyses="2", dnp_tables=self.dnp_tables[1:],
                           snp_tables=self.snp_tables, pairs=[("Old", "Plasma", "Father")])
        field = next(field for field in form.fields() if field.key == "pairs")
        ui.menu.side_effect = ["1", "2"]
        ui.prompt.side_effect = ["New", "Mother", "Father", ""]
        self.assertEqual(form._read(field), [("New", "Mother", "Father")])
        ui.message.assert_any_call("ID validi nei rami selezionati: Child, Father, Mother")
        ui.message.assert_any_call("Old: campione Plasma non disponibile nel ramo DNP.", kind="error")

    def test_both_callers_share_bams_and_keep_family_roles_separate(self):
        run = self.workflows.analyze(**self.arguments())
        plan = self.plan(run)
        self.assertEqual(len(plan["samples"]), 4)
        steps = {step["id"]: step for step in plan["steps"]}
        for marker in ("dnp", "snp"):
            self.assertEqual(steps[marker + "_cpi"]["inputs"]["pairs"][0]["mother"]["sample"], "Plasma")
            self.assertEqual(steps[marker + "_cpin"]["inputs"]["trios"][0]["mother"]["sample"], "Mother")
            refs = steps[marker + "_contamination"]["inputs"]["samples"]
            self.assertEqual({ref["output"] for ref in refs}, {marker + "-tables"})

    def test_html_report_preserves_explicit_families_for_asymmetric_branches(self):
        from newpat.run_report import write_run_report
        arguments = self.arguments()
        arguments.update(dnp_analyses=["cpin"], snp_analyses=["cpi"])
        run = self.workflows.analyze(**arguments)
        metadata = {"schema_version": 1, "workflow": "analysis", "status": "planned",
                    "parameters": self.runner.records[-1][1]["parameters"]}
        (run / "run.json").write_text(json.dumps(metadata), encoding="utf-8")
        write_run_report(run)
        page = (run / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("Famiglie e ruoli dichiarati", page)
        for step, marker, family, role, sample in (
            ("dnp_cpin", "DNP", "Postnatal", "Madre", "Mother"),
            ("dnp_cpin", "DNP", "Postnatal", "Figlio", "Child"),
            ("snp_cpi", "SNP", "Prenatal", "cfDNA materno", "Plasma"),
            ("snp_cpi", "SNP", "Prenatal", "Padre", "Father"),
        ):
            expected = "</pre></td><td><pre>".join((step, marker, family, role, sample, sample + " $ space.bam"))
            self.assertIn(expected, page)
        self.assertNotIn("dnp_cpi</pre>", page)
        self.assertNotIn("snp_cpin</pre>", page)

    def test_html_report_does_not_infer_families_from_inconsistent_plan_metadata(self):
        from newpat.run_report import write_run_report
        run = self.workflows.analyze(**self.arguments())
        metadata = {"schema_version": 1, "workflow": "analysis", "status": "planned",
                    "parameters": self.runner.records[-1][1]["parameters"]}
        metadata["parameters"]["sample_mapping"][0]["container_path"] = "/unrelated/input.bam"
        (run / "run.json").write_text(json.dumps(metadata), encoding="utf-8")
        write_run_report(run)
        page = (run / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("Associazioni familiari non consultabili", page)
        self.assertNotIn("<th>Famiglia</th>", page)

    @unittest.skipIf(os.name == "nt", "Engine preflight uses Linux container paths; exercised on Linux")
    def test_generated_plan_passes_engine_file_preflight_with_arbitrary_biological_ids(self):
        from newpat_scientific.executor import _preflight
        run = self.workflows.analyze(**self.arguments())
        plan = self.plan(run)
        runtime = self.root / "runtime"
        runtime.mkdir()
        mounts = self.runner.records[-1][1]["mounts"].mappings
        for mount in mounts:
            destination = runtime / mount["container_path"].lstrip("/")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(mount["host_path"], destination)
        def translated(value):
            if isinstance(value, str) and value.startswith("/workspace/"):
                return str(runtime / value.lstrip("/"))
            if isinstance(value, dict):
                return {key: translated(item) for key, item in value.items()}
            if isinstance(value, list):
                return [translated(item) for item in value]
            return value
        local_plan = translated(plan)
        script = self.file("placeholder.R", "# preflight verifies presence, without executing R\n")
        report, _, _ = _preflight(local_plan, runtime / "new-analysis",
                                  {name: script for name in ("dnp-call", "snp-call", "cpi", "cpin", "contamination")})
        samples = {sample["id"]: sample for sample in report["plan"]["samples"]}
        dnp = next(step for step in report["plan"]["steps"] if step["workflow"] == "dnp-call")
        self.assertEqual(dnp["inputs"]["samples"], ["Plasma", "Mother", "Father", "Child"])
        for number, sample_id in enumerate(dnp["inputs"]["samples"], 1):
            self.assertEqual(Path(samples[sample_id]["path"]).name, f"sample_{number:04d}.bam")
        # A panel changed after plan creation is checked by the engine before any calling.
        with Path(dnp["inputs"]["panel"]).open("a") as out:
            out.write("chrX\t2\t3\tCG\tAT\n")
        scripts = {name: script for name in ("dnp-call", "snp-call", "cpi", "cpin", "contamination")}
        with self.assertRaisesRegex(ValidationError, "chrX:2-3.*autosomes"):
            _preflight(local_plan, runtime / "new-analysis", scripts)
        # Original archive plans predate the explicit scope and keep their input contract.
        for step in local_plan["steps"]:
            step["parameters"].pop("panel_region", None)
        _preflight(local_plan, runtime / "new-analysis", scripts)

    def test_scientific_overrides_arrive_in_every_matching_step_and_run_metadata(self):
        self.workflows.scientific_settings = {"snp-call": {"min_base_quality": 17}, "cpin": {"min_coverage": 8}}
        run = self.workflows.analyze(**self.arguments())
        for step in self.plan(run)["steps"]:
            if step["workflow"] == "snp-call":
                self.assertEqual(step["parameters"]["scientific_settings"]["min_base_quality"], 17)
            if step["workflow"] == "cpin":
                self.assertEqual(step["parameters"]["scientific_settings"]["min_coverage"], 8)
        record = self.runner.records[-1][1]["parameters"]
        self.assertEqual(record["scientific_settings_requested"], self.workflows.scientific_settings)
        self.assertEqual(record["scientific_settings_effective"]["cpin"]["min_coverage"], 8)

    def test_snp_pileup_can_feed_all_consumers_without_reference(self):
        arguments = self.arguments("snp")
        arguments.update(samples=None, reference=None,
                         pileups=[(name, self.file(name + ".pileup", "chr1\t2\tC\t1\t.\tI\tread1\n")) for name, _ in self.bams])
        plan = self.plan(self.workflows.analyze(**arguments))
        self.assertTrue(all(sample["kind"] == "snp-pileup" for sample in plan["samples"]))
        self.assertEqual({step["workflow"] for step in plan["steps"]}, {"snp-call", "contamination", "cpi", "cpin"})

    def test_invalid_roles_and_wrong_population_fail_before_run_allocation(self):
        for change in ({"trios": [("T", "Mother", "Father", "Mother")]},
                       {"pairs": [("P", "Missing", "Father")]},
                       {"snp_popfreq": self.dnp_freq}, {"samples": [("A", self.bams[0][1]), ("B", self.bams[0][1])]}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.workflows.analyze(**(self.arguments() | change))
        self.assertEqual(self.runner.records, [])
        self.assertFalse(self.layout.runs_dir.exists())

    def test_standalone_snp_consumers_and_cpin_native_contract(self):
        table_dir = self.root / "native"
        table_dir.mkdir()
        for role, identifier in (("Mother", "M"), ("Father", "F"), ("Child", "C")):
            (table_dir / (role + identifier + ".txt")).write_text(self.snp_tables[0][1].read_text())
        cpin = self.workflows.cpin(input_dir=table_dir, trios="M:F:C", popfreq=self.snp_freq)
        req = json.loads((cpin / "work" / "engine-request.json").read_text())
        self.assertEqual(req["workflow"], "cpin")
        self.assertEqual([sample["name"] for sample in req["samples"]], ["MotherM.txt", "FatherF.txt", "ChildC.txt"])
        cpi = self.workflows.cpi(input_dir=table_dir, pairs="M:F", mother_prefix="Mother", father_prefix="Father", popfreq=self.snp_freq)
        req = json.loads((cpi / "work" / "engine-request.json").read_text())
        self.assertEqual(req["marker_type"], "SNP")
        self.assertNotIn("err_const", req)
        contam = self.workflows.contamination(inputs=[self.snp_tables[0][1]], panel=self.snp_panel)
        req = json.loads((contam / "work" / "engine-request.json").read_text())
        self.assertEqual(req["marker_type"], "SNP")

    def test_settings_cli_exports_valid_config_without_runtime(self):
        export = self.root / "science.json"
        with patch("newpat.cli.DockerComposeRunner") as runner, redirect_stdout(io.StringIO()):
            result = main(["--set", "snp-call.min_base_quality=23", "settings", "--export", str(export)])
        self.assertEqual(result, 0)
        runner.assert_not_called()
        config = load_scientific_config(export)
        self.assertEqual(set(config), {"dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex"})
        self.assertEqual(config["snp-call"]["min_base_quality"], 23)

    def test_scientific_config_rejects_silently_overwritten_modules_and_parameters(self):
        for number, document in enumerate((
            '{"cpin":{"min_coverage":9},"cpin":{"min_parent_reads":7}}',
            '{"snp-call":{"min_base_quality":23,"min_base_quality":0}}',
        )):
            with self.subTest(document=document):
                path = self.file(f"duplicate-settings-{number}.json", document)
                with self.assertRaisesRegex(ValidationError, "Chiave duplicata"):
                    load_scientific_config(path)

    def test_cli_scientific_config_and_generic_roles_dispatch(self):
        config = self.file("config.json", '{"cpin":{"min_coverage":9}}')
        with patch("newpat.cli.ProjectLayout.discover", return_value=self.layout), \
                patch("newpat.cli.DockerComposeRunner"), patch("newpat.cli.Workflows") as workflows, redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--scientific-config", str(config), "--set", "snp-call.min_base_quality=21",
                "workflow", "analyze", "--caller", "snp", "--analyses", "cpi,cpin", "--sample", "M", "m.bam",
                "--pair", "P", "M", "F", "--trio", "T", "M", "F", "C"]), 0)
        self.assertEqual(workflows.call_args.kwargs["scientific_settings"],
                         {"cpin": {"min_coverage": 9}, "snp-call": {"min_base_quality": 21}})
        call = workflows.return_value.analyze.call_args.kwargs
        self.assertEqual(call["pairs"], [["P", "M", "F"]])
        self.assertEqual(call["trios"], [["T", "M", "F", "C"]])

    def test_cli_analyze_preserves_named_cpi_panels_in_each_branch(self):
        argv = ["workflow", "analyze", "--caller", "tables", "--analyses", "cpi",
                "--pair", "Family", "Mother", "Father", "--run-name", "panels"]
        for marker in ("dnp", "snp"):
            for name, path in getattr(self, marker + "_tables")[1:3]:
                argv.extend([f"--{marker}-table", name, str(path)])
            argv.extend([f"--{marker}-popfreq", str(getattr(self, marker + "_freq"))])
            for index, label in enumerate(("Full panel", "First"), 1):
                position = "chr1\t2" + ("\t3" if marker == "dnp" else "")
                panel = self.file(f"{marker} panel,part={index}.tsv", position + "\n")
                argv.extend([f"--{marker}-cpi-cutoff", label, str(panel)])
        with patch("newpat.cli.ProjectLayout.discover", return_value=self.layout), \
                patch("newpat.cli.DockerComposeRunner", return_value=self.runner), redirect_stdout(io.StringIO()):
            self.assertEqual(main(argv), 0)
        steps = self.plan(self.layout.runs_dir / "panels")["steps"]
        self.assertEqual([step["id"] for step in steps], ["dnp_cpi", "snp_cpi"])
        sources = {item["container_path"]: Path(item["host_path"])
                   for item in self.runner.records[-1][1]["mounts"].mappings}
        for marker, step in zip(("dnp", "snp"), steps, strict=True):
            self.assertEqual(step["parameters"]["cutoff_mode"], "named")
            self.assertEqual([(panel["label"], sources[panel["path"]]) for panel in step["inputs"]["cutoffs"]],
                             [(label, self.root.resolve() / f"{marker} panel,part={index}.tsv")
                              for index, label in enumerate(("Full panel", "First"), 1)])

    def test_cli_missing_cpi_panel_reports_input_error_before_starting_a_run(self):
        argv = ["workflow", "analyze", "--caller", "tables", "--analyses", "cpi",
                "--pair", "Family", "Mother", "Father", "--snp-popfreq", str(self.snp_freq),
                "--snp-cpi-cutoff", "Missing", str(self.root / "missing panel.tsv")]
        for name, path in self.snp_tables[1:3]:
            argv.extend(["--snp-table", name, str(path)])
        errors = io.StringIO()
        with patch("newpat.cli.ProjectLayout.discover", return_value=self.layout), \
                patch("newpat.cli.DockerComposeRunner", return_value=self.runner), redirect_stderr(errors):
            self.assertEqual(main(argv), 2)
        self.assertIn("missing panel.tsv", errors.getvalue())
        self.assertFalse(self.layout.runs_dir.exists() or self.runner.calls or self.runner.records)

    def test_invalid_scientific_overrides_fail_before_runtime(self):
        for override in ("cpin.unknown=2", "cpi.err_const_snp=0", "snp-call.min_base_quality=true"):
            with self.subTest(override=override), self.assertRaises(ValidationError):
                load_scientific_config(overrides=[override])

    def test_guided_full_workflow_collects_roles_and_keeps_optional_fields(self):
        answers = ["1", "3", "7"]  # BAM, both callers, all consumers
        for name, path in self.bams:
            answers += [name, str(path)]
        answers += ["", str(self.reference), str(self.dnp_panel), str(self.snp_panel),
                    "Prenatal", "Plasma", "Father", "", "Postnatal", "Mother", "Father", "Child", "",
                    str(self.dnp_freq), "", "", "", str(self.snp_freq), "", "", "", "guided"]
        form = AnalysisForm("1", Terminal(read=Mock(side_effect=answers), write=lambda _: None), self.layout, 0.001)
        form.collect()
        arguments = form.arguments()
        self.assertEqual(arguments["caller"], "both")
        self.assertEqual(arguments["pairs"], [("Prenatal", "Plasma", "Father")])
        self.assertEqual(arguments["trios"], [("Postnatal", "Mother", "Father", "Child")])
        self.assertIsNone(arguments["dnp_cpi_cutoffs"])
        self.workflows.analyze(**arguments)

    def test_guided_cpin_dispatch_and_scientific_setting_persistence(self):
        run = self.layout.runs_dir / "result"
        (run / "output").mkdir(parents=True)
        workflows = Mock()
        workflows.cpin.return_value = run
        workflows.scientific_settings = {}
        store = PreferencesStore(self.root / "preferences.json")
        store.save(Preferences(scientific_settings={"cpin": {"min_coverage": 12}}))
        seen = []
        workflows.cpin.side_effect = lambda **kwargs: seen.append(dict(workflows.scientific_settings)) or run
        answers = ["N", str(self.root), "M:F:C", "", "", "", str(self.snp_freq), "", "", "1", "0", "0"]
        status = run_wizard(workflows, self.layout, err_const=0.001, preferences_store=store,
                            read=Mock(side_effect=answers), write=lambda _: None)
        self.assertEqual(status, 0)
        workflows.cpin.assert_called_once()
        self.assertEqual(seen, [{"cpin": {"min_coverage": 12}}])

    def test_editor_checks_combined_thresholds_and_failed_default_reset_is_atomic(self):
        ui = Mock()
        ui.menu.side_effect = ["4", "9"]
        ui.prompt.side_effect = ["heterozygous_min=0.7", "heterozygous_max=:default", ""]
        original = {"cpi": {"heterozygous_max": 0.8}}
        result = edit_scientific_settings(ui, original)
        self.assertEqual(result, {"cpi": {"heterozygous_min": 0.7, "heterozygous_max": 0.8}})
        self.assertEqual(original, {"cpi": {"heterozygous_max": 0.8}})
        self.assertTrue(any(call.kwargs.get("kind") == "error" for call in ui.message.call_args_list))

    def test_advanced_editor_validates_and_reverts_settings(self):
        ui = Mock()
        ui.menu.side_effect = ["5", "9"]
        ui.prompt.side_effect = ["min_coverage=11", "min_coverage=-1", ""]
        result = edit_scientific_settings(ui, {})
        self.assertEqual(result, {"cpin": {"min_coverage": 11}})
        self.assertTrue(any(call.kwargs.get("kind") == "error" for call in ui.message.call_args_list))
