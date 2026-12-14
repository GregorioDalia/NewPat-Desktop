"""Desktop stop after calling, including a new session over the saved results."""
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from newpat.desktop import references
from newpat.desktop.jobs import GuiRunner, JobManager
from newpat.desktop.plan import prepare_analysis
from newpat.errors import ValidationError
from newpat.experiments.result_receipts import receipt_database, record_receipt
from test_gui_igv import create_alignment_fixture
from test_gui_service import GuiRuntimeFixture


class CallingReviewTests(GuiRuntimeFixture):
    def stage(self, draft):
        def factory(prepared, job):
            runner = GuiRunner(prepared, job)
            runner.dry_run = True
            return runner

        prepared = prepare_analysis({**draft, "review_after_calling": True}, self.layout)
        jobs = JobManager(runner_factory=factory)
        outcome = jobs.wait(jobs.start(prepared)["id"], 10)
        self.assertEqual(outcome["status"], "planned", outcome)
        root = self.layout.runs_dir / outcome["run_id"]
        metadata = json.loads((root / "run.json").read_bytes())
        plan = json.loads((root / "work/engine-plan.json").read_bytes())
        self.assertEqual(plan["steps"], prepared.preview["steps"])
        self.assertTrue(prepared.preview["after_review"])
        self.assertFalse(any(metadata["parameters"]["analyses_by_marker"].values()))
        # Complete just the validated producers with deterministic count tables.
        workflow = root / "output/workflow"
        steps = []
        for step in plan["steps"]:
            self.assertIn(step["workflow"], ("dnp-call", "snp-call"))
            marker = step["workflow"][:3].upper()
            fields = step["inputs"]
            ids = fields["samples"] if marker == "DNP" else [fields["sample"]]
            artifacts = []
            for sid in ids:
                filename = f"full_output_{sid}.txt" if marker == "DNP" else "SNPcall_output.txt"
                rel = f"steps/{step['id']}/output/{filename}"
                dest = workflow / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                table = next(x for x in self.tables[marker] if x["id"] == sid)
                data = Path(table["path"]).read_bytes()
                if step["id"].startswith("fetal_"):
                    data = data.replace(b"chr1", ("chr" + step["id"][6].upper()).encode())
                dest.write_bytes(data)
                artifacts.append({"sample": sid, "path": rel, "sha256": hashlib.sha256(data).hexdigest()})
            steps.append({"id": step["id"], "workflow": step["workflow"], "status": "succeeded",
                          "artifacts": {marker.lower() + "-tables": artifacts}})
            if marker == "SNP":
                path = next(x["path"] for x in plan["samples"] if x["id"] == ids[0])
                steps[-1]["sample_mapping"] = {"mode": "bam", "sample": ids[0], "path": path}
        state = {"schema_version": 1, "interface": "workflow-plan-execution-v2",
                 "status": "succeeded", "steps": steps}
        (workflow / "workflow-state.json").write_text(json.dumps(state), encoding="utf-8")
        metadata.update(result_receipt=1, status="succeeded")
        (root / "run.json").write_text(json.dumps(metadata), encoding="utf-8")
        record_receipt(receipt_database(self.layout.data_dir), root, metadata)
        return root

    def test_declared_list_assembly_survives_review_without_the_alignment_or_fasta(self):
        draft = self.draft("dnp", ["contamination"])
        alignment = create_alignment_fixture(self.root / "sample", chromosomes=("chr1",))
        bam = alignment["tracks"][0]["path"]
        draft["samples"] = [{"kind": "bam", "id": "Mother", "path": bam}]
        draft["reference"] = alignment["reference"]["fasta"]
        draft["custom_panel_assembly"] = "grch37"
        with patch.dict(references._PRIMARY, grch37=(1000,) + references._PRIMARY["grch37"][1:]):
            root = self.stage(draft)
        Path(bam).unlink()
        Path(draft["reference"]).unlink()
        service = self.service()
        resumed = service.call("run.review_calling", {"run_id": root.name})
        self.assertEqual(resumed["custom_panel_assembly"], "grch37")
        self.assertNotIn("reference", resumed)
        self.assertEqual(service.plan_preview(resumed)["custom_panel_assembly"], "grch37")

    def test_resume_reuses_counts_with_the_selected_families_settings_and_cutoffs(self):
        draft = self.draft("both", ["contamination", "cpi", "cpin"], ["cpi"])
        draft["scientific_settings"] = {"cpin": {"mismatch_probability_snp": 0.003}}
        dnp = draft["resources"]["DNP"]
        dnp.pop("contamination_panel")
        dnp["cpi_cutoffs"] = [{"label": "Full", "path": dnp["panel"]}]
        root = self.stage(draft)
        for row in draft["samples"]:
            Path(row["path"]).unlink()
        service = self.service()
        resumed = service.call("run.review_calling", {"run_id": root.name})
        self.assertEqual(resumed["calling_run"], root.name)
        self.assertNotIn("review_after_calling", resumed)
        self.assertEqual(resumed["families"], draft["families"])
        self.assertEqual(resumed["resources"]["DNP"]["contamination_panel"], dnp["panel"])
        self.assertEqual(resumed["scientific_settings"]["cpin"]["mismatch_probability_snp"], 0.003)
        preview = service.plan_preview(resumed)
        self.assertCountEqual([s["id"] for s in preview["steps"]],
                              ["dnp_contamination", "dnp_cpi", "dnp_cpin", "snp_cpi"])
        self.assertEqual({s["marker"] for s in preview["reviewable_tables"]}, {"DNP", "SNP"})

    def test_maternal_regional_callers_keep_independent_tables(self):
        for marker in ("DNP", "SNP"):
            with self.subTest(marker=marker):
                draft = self.draft(marker.lower(), **{marker.lower(): ["cpi"]})
                panel = self.dnp_panel if marker == "DNP" else self.snp_panel
                x = self.file("x" + marker, panel.read_text().replace("chr1", "chrX"))
                y = self.file("y" + marker, self.snp_panel.read_text().replace("chr1", "chrY"))
                draft["fetal_sex"] = {"id": "Plasma", "source": "bam", "panels": {
                    "autosomes": marker, "x": {"marker": marker, "path": str(x)},
                    "y": {"marker": "SNP", "path": str(y)}}}
                root = self.stage(draft)
                resumed = self.service().review_calling(root.name)
                sex = resumed["fetal_sex"]
                self.assertIn("fetal_x_", sex["x"])
                self.assertIn("fetal_y_snp", sex["y"])
                self.assertEqual({s["path"] for s in resumed["samples"] if s.get("fetal_only")}, {sex["x"], sex["y"]})
                preview = self.service().plan_preview(resumed)
                self.assertCountEqual([s["workflow"] for s in preview["steps"]], ["cpi", "fetal-sex"])

                service = self.service()
                separate = service.run_prepare(root.name, "fetal-sex", from_calling_tables=True)
                for role in ("id", "autosomes", "x", "y"):
                    self.assertEqual(separate["fetal_sex"][role], sex[role])
                only_sex = service.plan_preview(separate)
                self.assertEqual([step["workflow"] for step in only_sex["steps"]], ["fetal-sex"])

    def test_linked_counts_rechecked_between_open_preview_and_launch(self):
        for caller in ("dnp", "snp"):
            with self.subTest(caller=caller):
                root = self.stage(self.draft(caller, **{caller: ["cpi"]}))
                service = self.service()
                alternate = service.run_prepare(root.name, "cpi", from_calling_tables=True)
                table = Path(next(s["path"] for s in alternate["samples"] if s["id"] == "Plasma"))
                original = table.read_bytes()
                replacement = original.replace(b"50\t50", b"51\t49")
                self.assertNotEqual(original, replacement)
                table.write_bytes(replacement)
                with self.assertRaises((ValidationError, ValueError)):
                    service.plan_preview(alternate)
                table.write_bytes(original)
                preview = service.plan_preview(alternate)
                # Change the parent archive without touching any input of the child.
                gui = root / "gui.json"
                gui.write_bytes(gui.read_bytes().replace(b"Prenatal", b"Altered"))
                with patch.object(service.jobs, "start") as launch:
                    with self.assertRaises((ValidationError, ValueError)):
                        service.analysis_start(preview["preview_id"])
                    launch.assert_not_called()

    def test_linked_tables_cannot_exchange_biological_identities(self):
        root = self.stage(self.draft("dnp", ["cpi"]))
        service = self.service()
        for draft in (service.review_calling(root.name),
                      service.run_prepare(root.name, "cpi", from_calling_tables=True)):
            first, second = draft["samples"][:2]
            first["id"], second["id"] = second["id"], first["id"]
            with self.assertRaisesRegex(ValidationError, "identificativi|identities"):
                service.plan_preview(draft)

    def test_detected_build_survives_both_routes_even_after_original_files_are_removed(self):
        draft = self.draft("dnp", ["contamination"])
        alignment = create_alignment_fixture(self.root / "sample", chromosomes=("chr1",))
        bam = alignment["tracks"][0]["path"]
        draft["samples"] = [{"kind": "bam", "id": "Mother", "path": bam}]
        draft["reference"] = alignment["reference"]["fasta"]
        panel = self.file("list_GRCh37.tsv", self.dnp_panel.read_text())
        other = self.file("list_GRCh38.tsv", self.dnp_panel.read_text())
        draft["resources"]["DNP"] = {"panel": str(panel)}
        with patch.dict(references._PRIMARY, grch37=(1000,) + references._PRIMARY["grch37"][1:]):
            root = self.stage(draft)
        Path(bam).unlink()
        Path(draft["reference"]).unlink()
        service = self.service()
        for resumed in (service.review_calling(root.name),
                        service.run_prepare(root.name, "contamination", from_calling_tables=True)):
            self.assertEqual(resumed["custom_panel_assembly"], "grch37")
            self.assertEqual(service.plan_preview(resumed)["custom_panel_assembly"], "grch37")
            resource = resumed["resources"]["DNP"]
            resource["contamination_panel"] = str(other)
            with self.assertRaises(ValidationError):
                service.plan_preview(resumed)
            resource["contamination_panel"] = str(self.dnp_panel)
            for changed in ("grch38", None):
                if changed:
                    resumed["custom_panel_assembly"] = changed
                else:
                    resumed.pop("custom_panel_assembly")
                with self.assertRaises(ValidationError):
                    service.plan_preview(resumed)

    def test_changed_draft_or_caller_output_blocks_resumption(self):
        root = self.stage(self.draft("dnp", ["cpi"]))
        gui = root / "gui.json"
        original = gui.read_bytes()
        gui.write_bytes(original.replace(b"Prenatal", b"Altered"))
        with self.assertRaises(ValidationError):
            self.service().review_calling(root.name)
        gui.write_bytes(original)
        self.service().review_calling(root.name)
        next(root.rglob("full_output*")).write_text("changed")
        with self.assertRaises(ValidationError):
            self.service().review_calling(root.name)

    def test_review_rechecks_original_evidence_after_opening_a_draft(self):
        root = self.stage(self.draft("dnp", ["cpi"]))
        service = self.service()
        resumed = service.review_calling(root.name)
        table = Path(resumed["samples"][0]["path"])
        table.write_bytes(table.read_bytes() + b"\n")
        with self.assertRaises((ValidationError, ValueError)):
            service.plan_preview(resumed)

    def test_review_requires_both_stages_and_a_valid_full_plan(self):
        invalid = self.draft("dnp", ["cpi"])
        del invalid["resources"]["DNP"]["popfreq"]
        for draft in (self.draft(), self.draft("tables", ["cpi"]), invalid):
            with self.assertRaises(ValidationError):
                prepare_analysis({**draft, "review_after_calling": True}, self.layout)
