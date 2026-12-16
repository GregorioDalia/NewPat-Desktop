"""A partial restore must not mix an experiment with a different desktop draft."""
import json
import shutil

from newpat.desktop.analysis_report import build_report, report_cases
from newpat.desktop.jobs import JobManager
from newpat.errors import DesktopMessageError, ValidationError
from test_gui_job_recovery import OfflineRunner
from test_gui_results import artifact, table, write_json
from test_gui_service import GuiRuntimeFixture


class TrioRunner(OfflineRunner):
    def _run_command(self, command, *, working_dir=None):
        super()._run_command(command, working_dir=working_dir)
        root = self.last_run_dir / "output" / "workflow"
        state = json.loads((root / "workflow-state.json").read_bytes())
        step, = state["steps"]
        family, = step["inputs"]["trios"]
        summary = f"steps/{step['id']}/output/Summary_Postnatal_CPI.txt"
        table(root / summary, ["Trio", "Marker_type", "CPI", "Log10_CPI", "N_sites", "Matching_sites",
                               "Mismatching_sites", "Mismatch_probability"],
              [["trio", "SNP", "8", "0.903089986991944", "3", "3", "0", "0.001"]])
        sites = f"steps/{step['id']}/output/trio_sites.txt"
        table(root / sites, ["chr", "pos"], [["chr1", i] for i in range(1, 4)])
        step["artifacts"] = {"summary": artifact(root, summary), "cpin-trios": [
            {"trio": family["id"], "native_trio": "trio", "sites": artifact(root, sites),
             **{role: family[role] for role in ("mother", "father", "child")}}]}
        write_json(root / "workflow-state.json", state)


class SnapshotRestoreTests(GuiRuntimeFixture):
    def test_activity_and_archive_removals_only_affect_the_original_run(self):
        jobs = JobManager(runner_factory=TrioRunner)
        service = self.service(jobs=jobs)
        draft = self.draft("tables", snp=["cpin"])
        draft["name"] = "Project A"
        job = service.analysis_start(service.plan_preview(draft)["preview_id"])
        completed = jobs.wait(job["id"], 10)
        self.assertEqual(completed["status"], "succeeded", completed)
        a = self.layout.runs_dir / completed["run_id"]
        b = self._run_trio("Project B", 1.1, swap=True)
        selected = service.job_result_id(job["id"])
        self.assertEqual(service.call("runs.get", selected)["name"], "Project A")
        a.rename(self.root / "backup")
        b.rename(a)
        with self.assertRaises(DesktopMessageError) as changed:
            service.job_result_id(job["id"])
        self.assertEqual(changed.exception.code, "archive_changed")
        # Dismissing B from the archive must leave A in the activity list.
        service.run_remove(a.name)
        self.assertEqual(jobs.get(job["id"])["name"], "Project A")
        self.assertEqual(service.call("runs.list")["total"], 0)
        service.call("runs.import", {"path": str(a)})
        # Dismissing A from activity must leave B in the archive.
        result = service.job_remove(job["id"])
        self.assertIsNone(result["archive_id"])
        self.assertIsNone(result["run_id"])
        self.assertFalse(jobs.list())
        remaining, = self.service().call("runs.list")["runs"]
        self.assertEqual(remaining["name"], "Project B")
        self.assertTrue(all((p / "run.json").is_file() for p in (a, self.root / "backup")))

    def _run_trio(self, name, limit, swap=False):
        manager = JobManager(runner_factory=TrioRunner)
        service = self.service(jobs=manager)
        draft = self.draft("tables", snp=["cpin"])
        draft["name"] = name
        draft["scientific_settings"] = {"cpin": {"log_cpi_upper": limit}}
        if swap:
            family, = draft["families"]["cpin"]
            family["mother"], family["father"] = family["father"], family["mother"]
        job = service.analysis_start(service.plan_preview(draft)["preview_id"])
        outcome = manager.wait(job["id"], 10)
        self.assertEqual(outcome["status"], "succeeded", outcome)
        return self.layout.runs_dir / outcome["run_id"]

    def test_import_mixed_restore_recovers_title_roles_and_threshold_from_receipted_parameters(self):
        a = self._run_trio("Project A", 4.1)
        b = self._run_trio("Project B", 1.1, swap=True)
        copy = shutil.copytree(a, self.root / "restored")
        key, = self.service().call("runs.import", {"path": str(copy)})["imported"]
        service = self.service()
        store = service._results()
        for source in (a, b, None, a):
            with self.subTest(source=source):
                if source is None:
                    (copy / "gui.json").unlink()
                else:
                    shutil.copyfile(source / "gui.json", copy / "gui.json")
                run = store.get_run(key)
                self.assertEqual(run["name"], "Project A")
                self.assertEqual(run["configuration_source"], "gui" if source == a else "run")
                self.assertEqual([w["code"] for w in run["warnings"]],
                                 ["archive.configuration"] if source == b else [])
                self.assertEqual(store.list_runs(query="Project B")["total"], 1)
                self.assertEqual("gui.json" in {name for _, name in store.export_paths(key)}, source == a)
                case, = report_cases(store, key)
                self.assertEqual(build_report(store, key, case["id"])["run_name"], "Project A")
                for draft in (service.run_reuse(key), service.run_prepare(key, "cpin", from_calling_tables=True)):
                    self.assertTrue(draft["name"].startswith("Project A"))
                    self.assertEqual(draft["families"]["cpin"][0]["mother"], "Mother")
                    step, = service.plan_preview(draft)["steps"]
                    self.assertEqual(step["parameters"]["scientific_settings"]["log_cpi_upper"], 4.1)

    def test_replacing_both_snapshot_and_binding_contradicts_original_receipt(self):
        a = self._run_trio("Project A", 4.1)
        b = self._run_trio("Project B", 1.1, swap=True)
        shutil.copyfile(b / "gui.json", a / "gui.json")
        metadata = json.loads((a / "run.json").read_bytes())
        metadata["parameters"]["gui_snapshot"] = json.loads((b / "run.json").read_bytes())["parameters"]["gui_snapshot"]
        write_json(a / "run.json", metadata)
        service = self.service()
        self.assertEqual(report_cases(service._results(), a.name), [])
        warning, = service._results().get_run(a.name)["warnings"]
        self.assertEqual(warning["source"], "run.json")
        self.assertIn("Referto bloccato", warning["message"])
        with self.assertRaises(ValidationError):
            service.run_prepare(a.name, "cpin", from_calling_tables=True)
        with self.assertRaises(ValidationError):
            service.run_reuse(a.name)
