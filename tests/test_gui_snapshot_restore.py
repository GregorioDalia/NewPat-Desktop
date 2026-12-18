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
        view = service.call("runs.open", selected)
        self.assertEqual(view["run"], service.call("runs.get", selected))
        self.assertEqual(view["overview"], service.call("runs.overview", selected))
        self.assertEqual(view["files"], service.call("runs.files", selected))
        a.rename(self.root / "backup")
        b.rename(a)
        with self.assertRaises(DesktopMessageError) as stale:
            service.call("runs.open", selected)
        self.assertEqual(stale.exception.code, "archive_changed")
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
        view = service.call("runs.open", {"run_id": a.name})
        self.assertEqual(view["run"]["warnings"], [warning])
        self.assertTrue(view["files"])
        self.assertTrue(view["overview"]["modules"])
        self.assertTrue(all(not group["entries"] and group["warnings"] for group in view["overview"]["modules"]))
        self.assertIn("Referto bloccato", warning["message"])
        with self.assertRaises(ValidationError):
            service.run_prepare(a.name, "cpin", from_calling_tables=True)
        with self.assertRaises(ValidationError):
            service.run_reuse(a.name)

    def test_restore_requires_unambiguous_recorded_mounts_across_receipt_versions(self):
        from contextlib import closing
        import hashlib
        import sqlite3

        run = self._run_trio("Resources", 4.1)
        service = self.service()
        db = service._results().receipts
        record = run / "run.json"
        original = json.loads(record.read_bytes())
        alternate = self.file("alternative.tsv", self.snp_freq.read_text().replace("0.6\t0.4", "0.3\t0.7"))
        self.assertNotEqual(alternate.read_bytes(), self.snp_freq.read_bytes())
        (run / "gui.json").unlink()

        def linked():
            return service.run_prepare(run.name, "cpin", from_calling_tables=True)

        def repeat():
            return service.run_reuse(run.name)

        for version in (3, 2, 1):
            # Recompute older identities without using the current writer.
            write_json(record, original)
            with closing(sqlite3.connect(db)) as connection, connection:
                if version == 3:
                    identity, = connection.execute("SELECT identity FROM receipts WHERE id=?",
                                                   (original["run_id"],)).fetchone()
                    self.assertTrue(identity.startswith("v3:"))
                else:
                    fields = ("run_id", "workflow", "started_at", "parameters", "source", "inputs")
                    if version == 2:
                        fields += ("status", "error")
                    encoded = json.dumps({k: original.get(k) for k in fields}, ensure_ascii=False,
                                         sort_keys=True, separators=(",", ":")).encode()
                    identity = ("v2:" if version == 2 else "") + hashlib.sha256(encoded).hexdigest()
                    connection.execute("UPDATE receipts SET identity=? WHERE id=?", (identity, original["run_id"]))
            for load in (repeat, linked):
                draft = load()
                self.assertEqual(draft["resources"]["SNP"]["popfreq"], str(self.snp_freq))
                service.plan_preview(draft)
            for change in ("foreign", "duplicate", "missing", "swapped"):
                with self.subTest(version=version, change=change):
                    metadata = json.loads(json.dumps(original))
                    bindings = metadata["input_mounts"]
                    row, = [item for item in bindings if item["host_path"] == str(self.snp_freq)]
                    if change == "foreign":
                        row["host_path"] = str(alternate)
                    elif change == "duplicate":
                        bindings.append(row.copy())
                    elif change == "missing":
                        bindings.remove(row)
                    else:
                        other = bindings[0]
                        row["host_path"], other["host_path"] = other["host_path"], row["host_path"]
                    write_json(record, metadata)
                    warnings = service._results().get_run(run.name)["warnings"]
                    if version == 3:
                        self.assertEqual(warnings[0]["source"], "run.json")
                    else:
                        self.assertFalse(warnings)
                    for load in (repeat, linked):
                        with self.assertRaises(ValidationError) as caught:
                            load()
                        if version < 3:
                            self.assertEqual(caught.exception.code, "reuse_missing")

    def test_restore_with_original_alignment_and_reference_indexes(self):
        from test_gui_igv import create_alignment_fixture

        fixture = create_alignment_fixture(self.root / "indexed", chromosomes=("chr1",))
        track, = fixture["tracks"]
        reference = fixture["reference"]
        draft = self.draft("dnp")
        draft["samples"] = [{"id": "Mother", "kind": "bam", "path": track["path"]}]
        draft["reference"] = reference["fasta"]
        manager = JobManager(runner_factory=OfflineRunner)
        service = self.service(jobs=manager)
        preview = service.plan_preview(draft)
        job = service.analysis_start(preview["preview_id"])
        outcome = manager.wait(job["id"], 10)
        self.assertEqual(outcome["status"], "succeeded", outcome)
        run = self.layout.runs_dir / outcome["run_id"]
        restored = shutil.copytree(run, self.root / "restored")
        (restored / "gui.json").unlink()
        metadata = json.loads((restored / "run.json").read_bytes())
        expected = {track["path"], track["index"], reference["fasta"], reference["index"], str(self.dnp_panel)}
        self.assertEqual({row["path"] for row in metadata["inputs"]}, expected)
        self.assertEqual({row["host_path"] for row in metadata["input_mounts"]}, expected)
        key, = service.call("runs.import", {"path": str(restored)})["imported"]
        reopened = self.service()
        self.assertFalse(reopened._results().get_run(key)["warnings"])
        repeat = reopened.run_reuse(key)
        self.assertEqual(repeat["reference"], reference["fasta"])
        self.assertEqual(repeat["samples"], draft["samples"])
        self.assertEqual(reopened.plan_preview(repeat)["steps"], preview["steps"])
        followup = reopened.run_prepare(key, "contamination", from_calling_tables=True)
        self.assertEqual(followup["samples"][0]["id"], "Mother")
        self.assertEqual(followup["resources"]["DNP"]["contamination_panel"], str(self.dnp_panel))
