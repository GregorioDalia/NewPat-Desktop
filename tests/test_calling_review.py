"""Desktop stop after calling, including a new session over the saved results."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
from unittest.mock import patch

from newpat.desktop import references
from newpat.desktop.analysis_report import report_cases
from newpat.desktop.jobs import GuiRunner, JobManager
from newpat.desktop.plan import prepare_analysis
from newpat.errors import DesktopMessageError, InputValidationError, RuntimeExecutionError, ValidationError
from newpat.experiments.result_receipts import check_receipt, receipt_database, record_receipt
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.transport import DockerTransport
from test_gui_igv import create_alignment_fixture
from test_gui_marker_panels import entry
from test_gui_service import GuiRuntimeFixture


class CallingReviewTests(GuiRuntimeFixture):
    def stage(self, draft, *, pause=True):
        def factory(prepared, job):
            runner = GuiRunner(prepared, job)
            runner.dry_run = True
            return runner

        prepared = prepare_analysis({**draft, "review_after_calling": pause}, self.layout)
        jobs = JobManager(runner_factory=factory)
        outcome = jobs.wait(jobs.start(prepared)["id"], 10)
        self.assertEqual(outcome["status"], "planned", outcome)
        root = self.layout.runs_dir / outcome["run_id"]
        metadata = json.loads((root / "run.json").read_bytes())
        plan = json.loads((root / "work/engine-plan.json").read_bytes())
        self.assertEqual(plan["steps"], prepared.preview["steps"])
        self.assertEqual(bool(prepared.preview.get("after_review")), pause)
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
                alias = Path(next(x["path"] for x in plan["samples"] if x["id"] == sid)).stem
                filename = f"individual_outputs/full_output_{alias}.txt" if marker == "DNP" else "SNPcall_output.txt"
                rel = f"steps/{step['id']}/output/{filename}"
                dest = workflow / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                table = next(x for x in self.tables[marker] if x["id"] == sid)
                data = Path(table["path"]).read_bytes()
                if step["id"].startswith("fetal_"):
                    data = data.replace(b"chr1", ("chr" + step["id"][6].upper()).encode())
                dest.write_bytes(data)
                artifacts.append({"sample": sid, "path": rel, "sha256": hashlib.sha256(data).hexdigest(),
                                  **({"native_name": alias} if marker == "DNP" else {})})
            steps.append({"id": step["id"], "workflow": step["workflow"], "status": "succeeded", "exit_code": 0,
                          "artifacts": {marker.lower() + "-tables": artifacts}})
            if marker == "SNP":
                path = next(x["path"] for x in plan["samples"] if x["id"] == ids[0])
                steps[-1]["sample_mapping"] = {"mode": "bam", "sample": ids[0], "path": path}
        state = {"schema_version": 1, "interface": "workflow-plan-execution-v2",
                 "status": "succeeded", "exit_code": 0, "steps": steps}
        (workflow / "workflow-state.json").write_text(json.dumps(state), encoding="utf-8")
        metadata.update(result_receipt=1, status="succeeded")
        (root / "run.json").write_text(json.dumps(metadata), encoding="utf-8")
        record_receipt(receipt_database(self.layout.data_dir), root, metadata)
        return root

    def test_first_cpi_from_archived_counts_has_no_implicit_panel_removals(self):
        source = self.draft("both", ["contamination"], ["contamination"])
        source["resources"]["DNP"].pop("popfreq")
        root = self.stage(source)
        service = self.service()
        for module in ("cpi", "cpin"):
            with self.subTest(module=module):
                draft = service.run_prepare(root.name, module, from_calling_tables=True)
                self.assertEqual(draft["resources"]["DNP"], {})
                self.assertEqual(draft["resources"]["SNP"], {"popfreq": str(self.snp_freq)})

    def test_partial_calling_requires_verified_inputs_even_after_other_failures(self):
        source = self.stage(self.draft("dnp", ["contamination"]))
        template = json.loads((source / "run.json").read_bytes())
        path = Path(self.samples[0]["path"])
        original = path.read_bytes()
        service = self.service()
        store = service._results()
        for case in ("changed", "missing", "later-error", "changed-and-error"):
            with self.subTest(case=case):
                path.write_bytes(original)
                run = self.layout.new_run_dir("test", case)
                runner = DockerComposeRunner(self.layout, transport=DockerTransport())
                runner._image_id = "sha256:" + "a" * 64
                later_failure = case.endswith("error")
                with (patch.object(runner, "_prepare_runtime"), patch.object(runner, "_record_resource_snapshot"),
                      patch.object(runner, "_describe_bundled_engine"),
                      self.assertRaises(RuntimeExecutionError if later_failure else InputValidationError),
                      runner.record_run(run, workflow=template["workflow"], parameters=template["parameters"],
                                        inputs=[Path(row["path"]) for row in template["inputs"]],
                                        bundled_workflow=template["bundled_workflow"])):
                    runner._verify_inputs("before_execution")
                    shutil.copytree(source / "output", run / "output", dirs_exist_ok=True)
                    shutil.copy(source / "gui.json", run / "gui.json")
                    if case == "missing":
                        path.unlink()
                    elif case.startswith("changed"):
                        path.write_bytes(b"changed")
                    if later_failure:
                        raise RuntimeExecutionError("independent step failed")
                record = store.get_run(case)
                self.assertEqual(record["status"], "failed")
                if later_failure:
                    self.assertIn("independent step", record["error"]["message"])
                if case == "later-error":
                    self.assertEqual(len(service.run_prepare(case, "contamination")["samples"]), 4)
                    self.assertFalse(any(w["code"] == "archive.integrity" for w in record["warnings"]))
                    continue
                self.assertTrue(any(w.get("source") == "inputs" for w in record["warnings"]))
                self.assertEqual(report_cases(store, case), [])
                for module in ("cpi", "cpin", "contamination", "fetal-sex"):
                    with self.assertRaisesRegex(ValidationError, "input"):
                        service.run_prepare(case, module)
                # The raw results remain available, but deleting the diagnostics
                # from run.json cannot turn them into verified results.
                self.assertTrue(store.files(case))
                metadata = store.metadata(case)
                self.assertIn("input_verification_error", metadata)
                del metadata["input_verification_error"], metadata["error"]
                (run / "run.json").write_text(json.dumps(metadata), encoding="utf-8")
                self.assertTrue(any(w["code"] == "archive.integrity" for w in store.get_run(case)["warnings"]))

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

    def test_unpaused_calling_assembly_survives_import_and_is_checked_again_at_start(self):
        alignment = create_alignment_fixture(self.root / "sample", chromosomes=("chr1",))
        for marker in ("SNP", "DNP"):
            draft = self.draft(marker.lower())
            draft["samples"] = [{"kind": "bam", "id": "Mother", "path": alignment["tracks"][0]["path"]}]
            draft["reference"] = alignment["reference"]["fasta"]
            draft["custom_panel_assembly"] = "grch37"
            with patch.dict(references._PRIMARY, grch37=(1000,) + references._PRIMARY["grch37"][1:]):
                root = self.stage(draft, pause=False)
            moved = shutil.copytree(root, self.root / f"imported-{marker}")
            gui = moved / "gui.json"
            snapshot = json.loads(gui.read_bytes())
            for key in ("custom_panel_assembly", "detected_panel_assembly"):
                del snapshot["draft"][key]
            gui.unlink()
            key, = self.service().call("runs.import", {"path": str(moved)})["imported"]
            for case in ("missing", "truncated", "omitted"):
                with self.subTest(marker=marker, case=case):
                    if case == "truncated":
                        gui.write_text('{"draft":', encoding="utf-8")
                    elif case == "omitted":
                        gui.write_text(json.dumps(snapshot), encoding="utf-8")
                    service = self.service()
                    linked = service.run_prepare(key, "contamination", from_calling_tables=True)
                    self.assertEqual(linked["calling_source"]["assembly"], "grch37")
                    self.assertEqual(linked["custom_panel_assembly"], "grch37")
                    self.assertEqual(service.run_reuse(key)["custom_panel_assembly"], "grch37")
                    preview = service.plan_preview(linked)
                    with patch.object(service.jobs, "start") as launch:
                        service.analysis_start(preview["preview_id"])
                        launch.assert_called_once()
                    linked["resources"][marker]["contamination_panel"] = entry(marker, "autosomes", "0.3", "grch38")["path"]
                    with self.assertRaisesRegex(ValidationError, "[Aa]ssembly"):
                        service.plan_preview(linked)
            linked = service.run_prepare(key, "contamination", from_calling_tables=True)
            preview = service.plan_preview(linked)
            snapshot["draft"].update(custom_panel_assembly="grch38", detected_panel_assembly="grch38")
            gui.write_text(json.dumps(snapshot), encoding="utf-8")
            with patch.object(service.jobs, "start") as launch:
                with self.assertRaisesRegex(ValidationError, "[Aa]ssembly"):
                    service.analysis_start(preview["preview_id"])
                launch.assert_not_called()
            with self.assertRaisesRegex(ValidationError, "[Aa]ssembly"):
                service.run_prepare(key, "contamination", from_calling_tables=True)
            # Editing both files to agree still invalidates the original receipt.
            metadata = json.loads((moved / "run.json").read_bytes())
            metadata["parameters"].update(custom_panel_assembly="grch38", detected_panel_assembly="grch38")
            (moved / "run.json").write_text(json.dumps(metadata), encoding="utf-8")
            with self.assertRaises(ValidationError):
                service.run_prepare(key, "contamination", from_calling_tables=True)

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

    def test_unrun_fetal_analysis_rechecks_counts_from_both_archive_actions(self):
        # A combined autosome/X table and a Y table for one maternal sample.
        dnp = Path(self.tables["DNP"][0]["path"])
        snp = Path(self.tables["SNP"][0]["path"])
        dnp.write_text(dnp.read_text() + "chrX\t2\t3\tCG\tAT\t50\t50\t0\t100\n")
        snp.write_text(snp.read_text().replace("chr1", "chrY"))
        original = self.draft("both", ["contamination"], ["contamination"])
        original["samples"] = original["samples"][:1]
        root = self.stage(original)
        service = self.service()
        drafts = [service.run_prepare(root.name, "fetal-sex", from_calling_tables=explicit)
                  for explicit in (False, True)]
        self.assertEqual(drafts[0], drafts[1])
        self.assertEqual(drafts[0]["calling_source"]["run_id"], root.name)
        counts = {row["kind"]: row["path"] for row in drafts[0]["samples"]}
        for draft in drafts:
            draft["fetal_sex"].update(id="Plasma", dnp=counts["dnp-table"], y=counts["snp-table"])

        table = Path(counts["dnp-table"])
        saved = table.read_bytes()
        table.write_bytes(saved.replace(b"50\t50", b"51\t49"))
        self.assertNotEqual(table.read_bytes(), saved)
        for draft in drafts:
            with self.assertRaisesRegex(ValidationError, "Integrità"):
                service.plan_preview(draft)
        table.write_bytes(saved)
        with patch.object(service.jobs, "start") as launch:
            for draft in drafts:
                preview = service.plan_preview(draft)
                self.assertEqual([s["workflow"] for s in preview["steps"]], ["fetal-sex"])
                service.analysis_start(preview["preview_id"])
            self.assertEqual(launch.call_count, 2)
            launch.reset_mock()
            previews = [service.plan_preview(draft) for draft in drafts]
            receipt_database(self.layout.data_dir).unlink()
            for preview in previews:
                with self.assertRaisesRegex(ValidationError, "Integrità"):
                    service.analysis_start(preview["preview_id"])
            launch.assert_not_called()
        for explicit in (False, True):
            with self.assertRaisesRegex(ValidationError, "Integrità"):
                service.run_prepare(root.name, "fetal-sex", from_calling_tables=explicit)

    def test_maternal_bam_recalculation_does_not_depend_on_archived_counts(self):
        self.dnp_panel.write_text("chr1\t2\t3\tCG\tAT\nchrX\t2\t3\tCG\tAT\n")
        self.snp_panel.write_text("chr\tpos\tref\talt\nchrY\t2\tC\tA\n")
        original = self.draft("both")
        original["fetal_sex"] = {"source": "bam", "id": "Plasma"}
        root = self.stage(original)
        service = self.service()
        receipt_database(self.layout.data_dir).unlink()
        with self.assertRaisesRegex(ValidationError, "Integrità"):
            service.run_prepare(root.name, "fetal-sex", from_calling_tables=True)
        draft = service.run_prepare(root.name, "fetal-sex")
        self.assertNotIn("calling_source", draft)
        self.assertEqual(draft["samples"], [original["samples"][0]])
        preview = service.plan_preview(draft)
        self.assertEqual([s["workflow"] for s in preview["steps"]], ["dnp-call", "snp-call", "fetal-sex"])
        with patch.object(service.jobs, "start") as launch:
            service.analysis_start(preview["preview_id"])
            launch.assert_called_once()

    def test_review_pins_the_parent_uuid_even_with_identical_paths_and_count_files(self):
        root = self.stage(self.draft("dnp", ["cpi"]))
        service = self.service()
        resumed = service.review_calling(root.name)
        original = (root / "run.json").read_bytes()
        plan = service.plan_preview(resumed)
        # A second valid receipt for the very same inventory. No input file,
        # directory, timestamp or label used by the draft has changed.
        other = {**json.loads(original), "run_id": "b" * 32}
        (root / "run.json").write_text(json.dumps(other), encoding="utf-8")
        record_receipt(receipt_database(self.layout.data_dir), root, other)
        self.assertFalse(service.call("runs.get", {"run_id": root.name})["warnings"])
        with self.assertRaises(DesktopMessageError) as changed:
            service.plan_preview(resumed)
        self.assertEqual(changed.exception.code, "archive_changed")
        with self.assertRaises(DesktopMessageError) as changed:
            service.analysis_start(plan["preview_id"])
        self.assertEqual(changed.exception.code, "archive_changed")
        self.assertFalse(service.jobs.list())
        reselected = service.review_calling(root.name)
        self.assertTrue(service.plan_preview(reselected)["steps"])
        unbound = dict(resumed)
        unbound.pop("calling_run_token")
        with self.assertRaises(ValidationError):
            service.plan_preview(unbound)
        (root / "run.json").write_bytes(original)
        with patch.object(service.jobs, "start") as launch:
            service.analysis_start(service.plan_preview(resumed)["preview_id"])
            launch.assert_called_once()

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

    def test_only_consistent_success_can_resume_with_old_or_current_receipt(self):
        db = receipt_database(self.layout.data_dir)
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                run = self.stage(self.draft("dnp", ["cpi"]))
                original = json.loads((run / "run.json").read_bytes())
                if legacy:
                    # Recreate the exact pre-v2 digest independently of the current writer.
                    fields = ("run_id", "workflow", "started_at", "parameters", "source", "inputs")
                    value = json.dumps({k: original.get(k) for k in fields}, ensure_ascii=False,
                                       sort_keys=True, separators=(",", ":")).encode()
                    with closing(sqlite3.connect(db)) as connection, connection:
                        connection.execute("UPDATE receipts SET identity=? WHERE id=?",
                                           (hashlib.sha256(value).hexdigest(), original["run_id"]))
                service = self.service()
                self.assertEqual(check_receipt(db, run, original), (True, None))
                draft = service.review_calling(run.name)
                preview = service.plan_preview(draft)
                altered = dict(original, error={"type": "KeyboardInterrupt"})
                (run / "run.json").write_text(json.dumps(altered), encoding="utf-8")
                self.assertEqual(check_receipt(db, run, altered), (True, "run.json"))
                self.assertEqual(service._results().get_run(run.name)["status"], "unreadable")
                self.assertFalse(report_cases(service._results(), run.name))
                with self.assertRaises(ValidationError):
                    service.review_calling(run.name)
                with self.assertRaises(ValidationError):
                    service.analysis_start(preview["preview_id"])
                self.assertFalse(service.jobs.list())

    def test_promoting_a_recorded_interruption_fails_even_if_the_error_is_removed(self):
        run = self.stage(self.draft("dnp", ["cpi"]))
        metadata = json.loads((run / "run.json").read_bytes())
        db = receipt_database(self.layout.data_dir)
        stopped = dict(metadata, run_id="late-stop", status="interrupted", error={"type": "KeyboardInterrupt"})
        with self.assertRaises(RuntimeExecutionError) as error:
            record_receipt(db, run, {**stopped, "status": "succeeded"})
        self.assertEqual(error.exception.code, "unverified")
        record_receipt(db, run, stopped)
        self.assertEqual(check_receipt(db, run, stopped), (True, None))
        for change in ({"status": "succeeded"}, {"status": "succeeded", "error": None},
                       {"error": {"type": "SystemExit"}}):
            altered = {**stopped, **change}
            (run / "run.json").write_text(json.dumps(altered), encoding="utf-8")
            self.assertEqual(check_receipt(db, run, altered), (True, "run.json"))
            with self.assertRaises(ValidationError):
                self.service().review_calling(run.name)
