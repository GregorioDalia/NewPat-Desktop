import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from newpat.run_report import phase_resource_summary, sample_rows, write_run_report


class RunReportTests(unittest.TestCase):
    def parallel_events(self, directory, *, label="dnp-blocks", workers=3):
        directory.mkdir(parents=True)
        base = {"schema_version": 1, "interface": "newpat-parallel-v1",
                "label": label, "coordinator_pid": 8, "workers": workers}
        (directory / "worker-8.jsonl").write_text(json.dumps({**base, "event": "plan"}) + "\n")
        for pid, index, start, finish in ((23, 1, 10, 15), (24, 2, 11, 14), (25, 3, 16, 20)):
            (directory / f"worker-{pid}.jsonl").write_text("\n".join(json.dumps({
                **base, "pid": pid, "task_index": index, "event": event, "observed_at_unix": when,
            }) for event, when in (("task-start", start), ("task-end", finish))) + "\n")

    def test_report_write_error_allows_retry_without_removing_scientific_files(self):
        self.save()
        from newpat.run_report import _write_exclusive

        def fail_page(path, content):
            if path.name == "run-report.html":
                raise OSError("simulated write failure")
            _write_exclusive(path, content)

        with mock.patch("newpat.run_report._write_exclusive", side_effect=fail_page):
            with self.assertRaisesRegex(OSError, "simulated write failure"):
                write_run_report(self.root)
        self.assertFalse((self.root / "sample-map.tsv").exists())
        self.assertTrue((self.root / "run.json").is_file())
        report = write_run_report(self.root)
        self.assertTrue(all((self.root / name).is_file() for name in report["files"]))

    def test_effective_scientific_parameters_and_model_constants_are_readable(self):
        work = self.root / "output/workflow/steps/snp_cpin/work"
        work.mkdir(parents=True)
        (work / "effective-scientific-settings.json").write_text(json.dumps({"schema_version": 1,
            "workflow": "cpin", "parameters": {"min_child_reads": 5, "site_selection": "both"},
            "constants": {"heterozygous_transmission": {"value": 0.5, "description": "Trasmissione mendeliana"}}}))
        self.save()
        write_run_report(self.root)
        page = (self.root / "run-report.html").read_text()
        self.assertIn("Parametri scientifici e costanti", page)
        self.assertIn("min_child_reads</pre></td><td><pre>5", page)
        self.assertIn("Trasmissione mendeliana", page)
        self.assertIn("output/workflow/steps/snp_cpin/work/effective-scientific-settings.json", page)

    def test_modern_execution_settings_replace_legacy_flag_and_distinguish_observed_tasks(self):
        self.metadata["execution_options"] = {"execution_mode": "auto", "max_workers": 4,
            "dnp_block_mib": 32, "dnp_block_loci": 64, "performance_diagnostics": False}
        self.parallel_events(self.root / "work/parallel")
        self.save()
        write_run_report(self.root)
        page = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("Automatica", page)
        self.assertIn("Dimensione obiettivo dei blocchi DNP (MiB)</pre></td><td><pre>32", page)
        self.assertIn("Massimo di loci per blocco DNP</pre></td><td><pre>64", page)
        self.assertNotIn("Opzione parallela del codice storico", page)
        self.assertNotIn("Elaborazione parallela", page)
        self.assertIn("dnp-blocks</pre></td><td><pre>3</pre></td><td><pre>2", page)
        self.assertIn("non misurano il numero di core", page)
        self.assertNotIn("Diagnostica delle prestazioni", page)

    def test_snp_only_and_imported_tables_omit_dnp_block_tuning(self):
        self.metadata["execution_options"] = {"execution_mode": "auto", "max_workers": 3,
                                             "dnp_block_mib": 32, "dnp_block_loci": 64}
        for workflow, caller in (("snp-call", None), ("snp-batch", None), ("analysis", "snp"),
                                 ("analysis", "tables")):
            with self.subTest(workflow=workflow, caller=caller):
                self.metadata["workflow"] = workflow
                self.metadata["parameters"]["caller"] = caller
                self.save()
                report = write_run_report(self.root)
                page = (self.root / report["summary"]).read_text(encoding="utf-8")
                self.assertIn("Massimo di processi di calcolo", page)
                self.assertNotIn("blocchi DNP", page)
                for name in report["files"]:
                    (self.root / name).unlink()

    def test_compound_run_reports_acquisition_and_r_separately(self):
        self.metadata["execution_options"] = {"execution_mode": "serial", "max_workers": 4,
                                             "dnp_block_mib": 32, "dnp_block_loci": 64}
        work = self.root / "output/workflow/steps/dnp/work"
        self.parallel_events(work / "parallel", workers=3)
        (work / "dnp-pileup.json").write_text(json.dumps({"status": "succeeded",
            "strategy": "indexed-chromosomes", "parallel": {"workers": 4, "tasks": 22,
                "observed_max_processes": 4, "reason": "indexed-compatible-contigs"}}))
        self.save()
        write_run_report(self.root)
        page = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("Seriale", page)
        self.assertIn("dnp-blocks</pre></td><td><pre>3</pre></td><td><pre>2", page)
        self.assertIn("indexed-chromosomes</pre></td><td><pre>4</pre></td><td><pre>4", page)
        self.assertIn("Massimo di processi samtools osservati", page)
        self.assertIn("valori di fasi diverse non vanno sommati", page)

    def test_direct_snp_scan_does_not_invent_observed_or_planned_workers(self):
        work = self.root / "output/workflow/steps/snp_01/work"
        work.mkdir(parents=True)
        (work / "snp-acquisition.json").write_text(json.dumps({
            "strategy": "sequential-scan", "index_access": "sequential-scan",
            "parallel": {"workers": 1, "reason": "requested-serial", "observed_max_processes": None}}))
        self.save()
        write_run_report(self.root)
        page = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("SNPcall</pre></td><td><pre>sequential-scan</pre></td><td><pre>1</pre></td><td><pre>Non registrato", page)
        self.assertIn("requested-serial</pre></td><td><pre>sequential-scan</pre></td><td><pre>Non registrato", page)

    def test_chromosome_access_distinguishes_original_bams_from_selected_reads(self):
        for step, filename, method in (
            ("dnp", "dnp-pileup.json", "private-alignment-index"),
            ("snp_01", "snp-acquisition.json", "private-alignment-index"),
            ("snp_02", "snp-acquisition.json", "private-target-index"),
            ("snp_03", "snp-acquisition.json", "unrecognised-method"),
        ):
            work = self.root / "output/workflow/steps" / step / "work"
            work.mkdir(parents=True)
            (work / filename).write_text(json.dumps({
                "strategy": "indexed-chromosomes", "index_access": method,
                "alignment_index": {"path": "private-file.bai"},
                "parallel": {"workers": 2, "planned_workers": 2, "reason": "indexed-chromosomes"}}))
        self.save()
        phases = phase_resource_summary(self.root, self.metadata)["phases"]
        self.assertEqual([p["access"] for p in phases], [
            "private-alignment-index", "private-alignment-index", "private-target-index", None])
        write_run_report(self.root)
        page = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertEqual(page.count("private-alignment-index"), 2)
        self.assertEqual(page.count("private-target-index"), 1)
        for value in ("unrecognised-method", "private-file.bai"):
            self.assertNotIn(value, page)
            self.assertNotIn(value, json.dumps(phases))

    def test_unreadable_acquisitions_are_named_without_discarding_other_measured_steps(self):
        for step, filename, data in (
            ("broken&SNP", "snp-acquisition.json", b'{"parallel":'),
            ("large-DNP", "dnp-pileup.json", b" " * (1024 * 1024 + 1)),
            ("unrecognised", "dnp-pileup.json", b"{}"),
            ("planning", "dnp-pileup.json", b'{"schema_version":1,"strategy":"planning","status":"running"}'),
            ("direct-SNP", "snp-acquisition.json", b'{"strategy":"sequential-scan","parallel":{"workers":1}}'),
        ):
            work = self.root / "output/workflow/steps" / step / "work"
            work.mkdir(parents=True)
            (work / filename).write_bytes(data)
        self.parallel_events(self.root / "work/parallel")
        self.save()
        write_run_report(self.root)
        page = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("Diagnostica di acquisizione non consultabile per broken&amp;SNP (SNPcall), "
                      "large-DNP (DNPcall), unrecognised (DNPcall)", page)
        self.assertIn("SNPcall</pre></td><td><pre>sequential-scan</pre></td><td><pre>1</pre></td>"
                      "<td><pre>Non registrato", page)
        self.assertIn("DNPcall</pre></td><td><pre>planning</pre></td><td><pre>Non registrato</pre></td>"
                      "<td><pre>Non registrato</pre></td><td><pre>running", page)
        self.assertIn("dnp-blocks</pre></td><td><pre>3</pre></td><td><pre>2", page)

    def test_legacy_report_distinguishes_optional_absent_from_invalid_acquisition(self):
        work = self.root / "work"
        work.mkdir()
        for present in (False, True):
            with self.subTest(present=present):
                if present:
                    (work / "snp-acquisition.json").write_text("[")
                self.save()
                report = write_run_report(self.root)
                page = (self.root / report["summary"]).read_text(encoding="utf-8")
                self.assertEqual("Diagnostica di acquisizione non consultabile per Analisi (SNPcall)" in page, present)
                self.assertEqual("Parallelismo effettivamente registrato" in page, present)
                for name in report["files"]:
                    (self.root / name).unlink()

    def test_phase_details_keep_assignments_separate_from_observed_peaks(self):
        work = self.root / "work"
        events = work / "parallel"
        self.parallel_events(events)
        p = events / "worker-8.jsonl"
        plan = json.loads(p.read_bytes())
        plan.update(worker_ceiling=6, memory_budget_mib=4800, tasks=3, reason="fixed-capacity-task-budget")
        p.write_text(json.dumps(plan) + "\n")
        (work / "snp-acquisition.json").write_text(json.dumps({"parallel": {
            "workers": 1, "reason": "requested-serial", "observed_max_processes": None,
            "budget": {"interface": "newpat-parallel-v1", "worker_ceiling": 2, "cpu_limit": 2,
                       "memory_budget_mib": 1920, "private_path": "do-not-export"}}}))
        summary = phase_resource_summary(self.root, {"resource_budget": {"cpu_limit": 6, "worker_ceiling": 6}})
        self.assertEqual(summary["budget"]["cpu_limit"], 6)
        self.assertFalse(summary["incomplete"])
        acquisition, tasks = summary["phases"]
        self.assertEqual((acquisition["workers"], acquisition["observed"]), (1, None))
        self.assertEqual((acquisition["ceiling"], acquisition["cpu"], acquisition["memory_mib"]), (2, 2, 1920))
        self.assertNotIn("do-not-export", json.dumps(summary))
        self.assertEqual((tasks["ceiling"], tasks["workers"], tasks["observed"]), (6, 3, 2))
        self.assertEqual((tasks["reason"], tasks["memory_mib"]), ("task-count", 4800))
        with p.open("a") as out:
            out.write('{"event":')
        summary = phase_resource_summary(self.root, {})
        self.assertTrue(summary["incomplete"])
        self.assertTrue(summary["phases"][-1]["lower_bound"])
        self.assertEqual(summary["phases"][-1]["observed"], 2)

    def test_snp_blocks_can_reuse_process_and_task_numbers_without_losing_the_peak(self):
        events = self.root / "work/parallel"
        self.parallel_events(events, label="snp-read-groups")
        plan = events / "worker-8.jsonl"
        block = {**json.loads(plan.read_bytes()), "tasks": 3, "reason": "fixed-capacity-task-budget"}
        plan.write_text((json.dumps(block) + "\n") * 2)
        for pid in (23, 24, 25):
            trace = events / f"worker-{pid}.jsonl"
            records = [json.loads(line) for line in trace.read_bytes().splitlines()]
            with trace.open("a") as out:
                # The second block runs serially. Its final records cannot replace the first peak.
                for i, record in enumerate(records):
                    out.write(json.dumps({**record, "observed_at_unix": 2 * pid + i}) + "\n")
        summary = phase_resource_summary(self.root, {})
        self.assertFalse(summary["incomplete"])
        phase, = summary["phases"]
        self.assertEqual((phase["workers"], phase["observed"], phase["reason"]), (3, 2, "task-count"))
        self.assertFalse(phase["lower_bound"])
        trace.write_bytes(b"\n".join(trace.read_bytes().splitlines()[:-1]) + b"\n")
        summary = phase_resource_summary(self.root, {})
        self.assertTrue(summary["incomplete"])
        self.assertTrue(summary["phases"][0]["lower_bound"])
        self.assertEqual(summary["phases"][0]["observed"], 2)

    def test_snp_blocks_with_new_workers_accumulate_planned_tasks(self):
        events = self.root / "work/parallel"
        self.parallel_events(events, label="snp-read-groups")
        plan = events / "worker-8.jsonl"
        block = {**json.loads(plan.read_bytes()), "tasks": 3, "reason": "fixed-capacity-task-budget"}
        plan.write_text(json.dumps(block) + "\n" + json.dumps({**block, "tasks": 1, "workers": 1}) + "\n")
        (events / "worker-26.jsonl").write_text("".join(json.dumps({
            **block, "pid": 26, "task_index": 1, "event": event, "observed_at_unix": when, "workers": 1
        }) + "\n" for event, when in (("task-start", 22), ("task-end", 23))))
        summary = phase_resource_summary(self.root, {})
        self.assertFalse(summary["incomplete"])
        phase, = summary["phases"]
        self.assertEqual((phase["workers"], phase["observed"], phase["reason"]), (3, 2, "task-count"))

    def test_missing_all_tasks_differs_from_a_serial_snp_plan_without_a_pool(self):
        events = self.root / "work/parallel"
        events.mkdir(parents=True)
        for label, workers, incomplete in (("snp-samples", 1, False), ("snp-samples", 2, True),
                                           ("snp-read-groups", 1, True)):
            (events / "worker-8.jsonl").write_text(json.dumps({
                "schema_version": 1, "interface": "newpat-parallel-v1", "coordinator_pid": 8,
                "event": "plan", "label": label, "workers": workers, "tasks": 2}))
            summary = phase_resource_summary(self.root, {})
            self.assertEqual(summary["incomplete"], incomplete)
            self.assertIsNone(summary["phases"][0]["observed"])

    def test_missing_whole_task_trace_only_establishes_a_lower_bound(self):
        events = self.root / "work/parallel"
        self.parallel_events(events)
        p = events / "worker-8.jsonl"
        p.write_text(json.dumps({**json.loads(p.read_bytes()), "tasks": 3}) + "\n")
        (events / "worker-25.jsonl").unlink()
        summary = phase_resource_summary(self.root, {})
        self.assertTrue(summary["incomplete"])
        self.assertTrue(summary["phases"][0]["lower_bound"])
        self.assertEqual(summary["phases"][0]["observed"], 2)

    def test_incomplete_worker_events_only_establish_lower_bound(self):
        self.parallel_events(self.root / "work/parallel")
        with (self.root / "work/parallel/worker-25.jsonl").open("a") as handle:
            handle.write('{"event":')
        self.save()
        write_run_report(self.root)
        page = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("Almeno 2 (eventi incompleti)", page)
        self.assertIn("osservazioni mostrate possono essere incomplete", page)

    def test_snp_batch_overlap_is_reported_separately_from_serial_inner_r_tasks(self):
        self.metadata["execution_options"] = {"execution_mode": "auto", "max_workers": 3}
        self.parallel_events(self.root / "output/workflow/parallel/snp", label="snp-samples", workers=3)
        inner = self.root / "output/workflow/steps/snp0/work/parallel"
        self.parallel_events(inner, label="snp-reads", workers=1)
        for pid in (24, 25):
            (inner / f"worker-{pid}.jsonl").unlink()
        self.save()
        write_run_report(self.root)
        page = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("Campioni SNP</pre></td><td><pre>snp-samples</pre></td><td><pre>3</pre></td><td><pre>2", page)
        self.assertIn("snp0</pre></td><td><pre>snp-reads</pre></td><td><pre>1</pre></td><td><pre>1", page)
        self.assertIn("batch SNP possono eseguire campioni indipendenti in parallelo", page)
        self.assertNotIn("I passaggi del workflow sono sequenziali", page)

    def test_integrated_caller_events_report_observed_overlap(self):
        events = self.root / "output/workflow/parallel/callers"
        self.parallel_events(events, label="caller-overlap", workers=2)
        self.save()
        write_run_report(self.root)
        page = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("DNPcall e SNPcall</pre></td><td><pre>caller-overlap</pre></td>"
                      "<td><pre>2</pre></td><td><pre>2", page)

    def test_caller_memory_fallback_is_explained_without_worker_events(self):
        decision = self.root / "output/workflow/parallel/caller-admission/decision.json"
        decision.parent.mkdir(parents=True)
        decision.write_text(json.dumps({"interface": "caller-overlap-admission-v1",
                                        "reason": "caller-minimum-exceeds-share"}))
        self.save()
        write_run_report(self.root)
        page = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("la memoria stimata supera la quota assegnata a un caller", page)
        self.assertNotIn("ha ammesso DNPcall e SNPcall in parallelo", page)

    def test_snp_batch_diagnostics_never_follow_an_external_symlink(self):
        outside = self.root / "outside"
        self.parallel_events(outside, label="SECRET_SNP_BATCH")
        parent = self.root / "output/workflow/parallel"
        parent.mkdir(parents=True)
        try:
            (parent / "snp").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("Creating symbolic links is unavailable on this platform")
        self.metadata["execution_options"] = {"execution_mode": "auto"}
        self.save()
        write_run_report(self.root)
        page = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertNotIn("SECRET_SNP_BATCH", page)
        self.assertIn("Decisioni e attività dei processi non disponibili", page)

    def test_worker_evidence_budget_prevents_unbounded_read_and_no_concurrency_is_invented(self):
        self.metadata["execution_options"] = {"execution_mode": "auto"}
        self.parallel_events(self.root / "work/parallel")
        self.save()
        with mock.patch("newpat.run_report._MAX_PARALLEL_BYTES", 8):
            write_run_report(self.root)
        page = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("Decisioni e attività dei processi non disponibili", page)
        self.assertNotIn("Task simultanei osservati", page)
        self.assertIn("supera i limiti del resoconto", page)

    def test_parallel_evidence_does_not_follow_linked_work_directory(self):
        self.metadata["execution_options"] = {"execution_mode": "auto"}
        elsewhere = self.root / "elsewhere"
        self.parallel_events(elsewhere / "parallel", label="SECRET_LABEL")
        try:
            (self.root / "work").symlink_to(elsewhere, target_is_directory=True)
        except OSError:
            self.skipTest("Creating symbolic links is unavailable on this platform")
        self.save()
        write_run_report(self.root)
        page = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertNotIn("SECRET_LABEL", page)
        self.assertIn("Decisioni e attività dei processi non disponibili", page)

    def test_historical_parallel_flag_is_not_reinterpreted_as_modern_execution_policy(self):
        self.save()
        write_run_report(self.root)
        page = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("Opzione parallela del codice storico</pre></td><td><pre>No", page)
        self.assertNotIn("Modalità e blocchi richiesti", page)
        self.assertNotIn("Parallelismo effettivamente registrato", page)

    def test_optional_performance_report_separates_memory_meanings_and_partial_phases(self):
        self.metadata["execution_options"] = {"performance_diagnostics": True}
        engine = self.root / "performance" / "engine"
        engine.mkdir(parents=True)
        (engine.parent / "summary.json").write_text(json.dumps({
            "status": "completed", "sample_count": 5,
            "sampled_maxima": {"memory_cache_adjusted_bytes": 2 * 1024 * 1024},
        }), encoding="utf-8")
        (engine / "summary.json").write_text(json.dumps({
            "status": "partial", "samples": 10,
            "sampled_memory_max_bytes": 3 * 1024 * 1024,
            "observed_kernel_memory_peak_bytes": None,
        }), encoding="utf-8")
        (engine / "phases.jsonl").write_text(json.dumps({
            "event": "end", "phase": "R <script>", "workflow": "dnp-call",
            "duration_seconds": 1.25, "outcome": "returned",
        }) + '\n{"event":', encoding="utf-8")
        self.save()
        write_run_report(self.root)
        html = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("2.00 MiB", html)
        self.assertIn("3.00 MiB", html)
        self.assertIn("Non disponibile", html)
        self.assertIn("cache inattiva sottratta", html)
        self.assertIn("R &lt;script&gt;", html)
        self.assertIn("1.25", html)
        self.assertIn("performance/engine/phases.jsonl", html)

    def test_unrequested_or_linked_performance_is_not_read(self):
        self.save()
        write_run_report(self.root)
        html = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertNotIn("Diagnostica delle prestazioni", html)
        (self.root / "run-report.html").unlink()
        (self.root / "sample-map.tsv").unlink()
        self.metadata["execution_options"] = {"performance_diagnostics": True}
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "summary.json").write_text('{"status":"SECRET_STATUS"}', encoding="utf-8")
        try:
            (self.root / "performance").symlink_to(elsewhere, target_is_directory=True)
        except OSError:
            return
        self.save()
        write_run_report(self.root)
        html = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertNotIn("SECRET_STATUS", html)
        self.assertNotIn("href='performance/", html)
        self.assertIn("resoconto non disponibile", html)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.metadata = {
            "schema_version": 1, "run_name": "Prova <&>", "workflow": "dnp-call", "status": "failed",
            "error": "Comando terminato con codice 137; causa non confermata",
            "source": {"newpat_version": "0.8.2"},
            "parameters": {"parallel": False, "sample_mapping": [
                {"sample_id": "sample_0001", "original_path": r'C:\ricerca\mamma <&> è.bam',
                 "container_path": "/workspace/inputs/bams/sample_0001.bam"},
                {"sample_id": "sample_0002", "original_path": "/input/=SUM(A1).bam"},
            ]},
            "resource_snapshot": {
                "backend": "wsl", "host": {"memory_mib": 32768, "cpus": 16},
                "runtime": {"configured": {"memory_mib": 8192, "cpus": 4},
                            "effective": {"memory_mib": 7800, "cpus": 4}},
                "container": {"memory_mib": 4096, "cpus": 2}, "warnings": [],
            },
            "commands": [{"container_diagnostics": {"diagnosis": {
                "kind": "exit-137-unconfirmed", "message": "Causa del codice 137 non confermata."}}}],
        }

    def save(self):
        (self.root / "run.json").write_text(json.dumps(self.metadata), encoding="utf-8")

    def test_failed_run_keeps_readable_names_status_resources_and_diagnosis(self):
        self.save()
        report = write_run_report(self.root)
        html = (self.root / report["summary"]).read_text(encoding="utf-8")
        self.assertIn("Non riuscita", html)
        self.assertIn("mamma &lt;&amp;&gt; è.bam", html)
        self.assertNotIn("mamma <&>", html)
        self.assertIn("sample_0001", html)
        self.assertIn("32 GiB", html)
        self.assertIn("8 GiB", html)
        self.assertIn("4 GiB", html)
        self.assertIn("Causa del codice 137 non confermata.", html)
        self.assertIn("default-src 'none'", html)
        with (self.root / report["sample_map"]).open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))
        self.assertEqual(rows[0]["original_name"], "mamma <&> è.bam")
        self.assertEqual(rows[1]["original_name"], "'=SUM(A1).bam")
        self.assertIn("=SUM(A1).bam", html)

    def test_existing_files_and_linked_metadata_are_not_replaced_or_followed(self):
        self.save()
        (self.root / "sample-map.tsv").write_text("existing evidence")
        with self.assertRaises(FileExistsError):
            write_run_report(self.root)
        self.assertEqual((self.root / "sample-map.tsv").read_text(), "existing evidence")
        self.assertFalse((self.root / "run-report.html").exists())
        (self.root / "sample-map.tsv").unlink()
        (self.root / "run.json").rename(self.root / "elsewhere.json")
        (self.root / "run.json").symlink_to(self.root / "elsewhere.json")
        with self.assertRaises(ValueError):
            write_run_report(self.root)

    def test_workflow_report_links_only_owned_presentation_and_records_phase_failures(self):
        self.save()
        workflow = self.root / "output/workflow"
        (workflow / "presentation").mkdir(parents=True)
        (workflow / "presentation/index.html").write_text("presentation")
        (workflow / "workflow-state.json").write_text(json.dumps({"steps": [
            {"id": "dnp", "workflow": "dnp-call", "status": "succeeded"},
            {"id": "cpi", "workflow": "cpi", "status": "blocked"},
        ]}))
        write_run_report(self.root)
        html = (self.root / "run-report.html").read_text()
        self.assertIn("output/workflow/presentation/index.html", html)
        self.assertIn("Non avviata", html)

    def test_report_uses_the_effective_status_of_the_workflow(self):
        # Isolate a workflow failure from a contradictory client error.
        self.metadata.update(workflow="dnp-contamination", status="succeeded", error=None)
        self.save()
        workflow = self.root / "output/workflow"
        workflow.mkdir(parents=True)
        (workflow / "workflow-state.json").write_text(json.dumps({
            "schema_version": 1, "interface": "workflow-plan-execution-v2", "status": "failed", "steps": [
                {"id": "dnp", "workflow": "dnp-call", "status": "failed"},
                {"id": "contamination", "workflow": "contamination", "status": "blocked"},
            ],
        }), encoding="utf-8")
        write_run_report(self.root)
        html = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("Stato</pre></td><td><pre>Non riuscita", html)
        self.assertNotIn("Stato</pre></td><td><pre>Completata", html)

    def test_report_does_not_promote_a_success_with_a_recorded_error(self):
        self.metadata["status"] = "succeeded"
        self.save()
        write_run_report(self.root)
        html = (self.root / "run-report.html").read_text(encoding="utf-8")
        self.assertIn("Stato</pre></td><td><pre>Non verificabile", html)
        self.assertNotIn("Stato</pre></td><td><pre>Completata", html)

    def test_legacy_metadata_remains_readable_and_has_no_invented_sample_identity(self):
        self.metadata["parameters"] = {"bam": "/old/one.bam"}
        self.metadata["status"] = "planned"
        self.save()
        self.assertEqual(sample_rows(self.metadata), [])
        write_run_report(self.root)
        html = (self.root / "run-report.html").read_text()
        self.assertIn("Pianificata: analisi non eseguita", html)
        self.assertIn("non registra una corrispondenza", html)


if __name__ == "__main__":
    unittest.main()
