"""Scientific parity and resource fallbacks for whole-chromosome SNP mpileup."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from newpat_scientific import dnp_pileup, snp
from newpat_scientific.errors import ValidationError
from newpat_scientific.scratch import shared_input_indexes


FAKE_SAMTOOLS = r'''
import json, os, pathlib, sys, time
args = sys.argv[1:]
# Workers can overlap and the cancellation test reads while they are running.
# Publish one complete record per invocation before starting the simulated work.
log_dir = pathlib.Path(os.environ["SNP_ACQUISITION_LOG_DIR"])
log_dir.mkdir(exist_ok=True)
record = log_dir / f"{time.monotonic_ns():020d}-{os.getpid()}.json"
pending = record.with_suffix(".tmp")
pending.write_text(json.dumps({"args": args, "pid": os.getpid()}), encoding="utf-8")
pending.replace(record)
if "-X" in args:
    assert pathlib.Path(args[-1]).parent == pathlib.Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
    assert pathlib.Path(args[-1]).read_bytes() == b"private:" + pathlib.Path(args[-2]).read_bytes()
if args[0] == "view" and "-c" in args:
    if "-X" not in args:
        assert pathlib.Path(args[-1] + ".csi").is_file()
    print(os.environ.get("SNP_PAIRED_COUNT", "0"))
elif args[0] == "view":
    if "--write-index" not in args or "-M" in args or "-L" not in args:
        raise SystemExit("Unsafe target selection")
    target = pathlib.Path(args[args.index("-o") + 1])
    target.write_bytes(pathlib.Path(args[-1]).read_bytes())
    if os.environ.get("SNP_SCAN_SLEEP"):
        time.sleep(30)
    if os.environ.get("SNP_SCAN_FAIL"):
        raise SystemExit(13)
    pathlib.Path(str(target) + ".csi").write_bytes(b"private:" + target.read_bytes())
elif args[0] == "mpileup" and "-r" in args:
    if "-X" not in args:
        assert pathlib.Path(args[-1] + ".csi").read_bytes() == b"private:" + pathlib.Path(args[-1]).read_bytes()
    if os.environ.get("SNP_REGION_SLEEP"):
        time.sleep(30)
    if os.environ.get("SNP_REGION_FAIL"):
        print("partial")
        raise SystemExit(9)
    print(args[args.index("-r") + 1])
elif args[0] == "mpileup":
    if os.environ.get("SNP_CHECK_PRIVATE_GONE"):
        assert not list(pathlib.Path(args[-1]).parent.glob(".snp-acquisition-*/targets-*"))
    sys.stdout.buffer.write(b"complete\n")
    if os.environ.get("SNP_SERIAL_FAIL"):
        raise SystemExit(3)
else:
    raise SystemExit(99)
'''


@unittest.skipUnless(os.name == "posix", "private BAM index thread grants require POSIX")
class SnpIndexBudgetTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.bam = self.root / "sample.bam"
        with self.bam.open("wb") as stream:
            stream.truncate(dnp_pileup._SCAN_MIN_BYTES)
        self.metadata = self.root / "snp-acquisition.json"
        self.calls = []
        self.budget = dict(mode="auto", workers=1, worker_ceiling=6, cpu_limit=6, index_thread_limit=6)
        self.enterContext(patch.dict(os.environ, NEWPAT_EXECUTION_MODE="auto", NEWPAT_MAX_WORKERS="6",
                                     NEWPAT_PARALLEL_CHILD="0", NEWPAT_FIXED_RESOURCE_BUDGET=""))

    def plan(self, *, order="coordinate", background_length=200, failure=None):
        lengths = {"chr1": 200, "chr2": background_length}
        output = self.root / "pileup.txt"
        command = ["samtools", "mpileup", "-l", str(self.root / "panel.bed"), "-o", str(output), str(self.bam)]
        prep = snp.SnpPreparation(command, [], output, self.bam, {"chr1": 200}, lengths, self.root / "ref.fa")

        def run(argv):
            self.calls.append(argv)
            if argv[:2] == ["samtools", "view"]:
                Path(argv[-2]).write_text(f"@HD\tVN:1.6\tSO:{order}\n" +
                                          "".join(f"@SQ\tSN:{c}\tLN:{n}\n" for c, n in lengths.items()))
            elif argv[0] == "Rscript":
                self.assertEqual(argv[-3:-1], ["1", "256"])
                invalid = {"json": "{", "null": "null", "schema": "{}", "string": '"not-a-path"'}
                Path(argv[-1]).write_text(invalid.get(failure, json.dumps(self.budget)))
                return 17 if failure == "budget" else 0
            else:
                self.assertEqual(argv[:2], ["samtools", "index"])
                Path(argv[argv.index("-o") + 1]).write_bytes(b"private index")
                return 9 if failure == "index" else 0
            return 0

        return prep.plan_acquisition(run, self.root)

    def test_single_chromosome_grant_is_for_indexing_only_and_never_charged_on_reuse(self):
        for grant, expected in ((6, 4), (4, 2), (None, 0)):
            with self.subTest(grant=grant), shared_input_indexes(self.root):
                if grant is None:
                    del self.budget["index_thread_limit"]
                else:
                    self.budget["index_thread_limit"] = grant
                self.calls.clear()
                self.assertEqual(self.plan()[0], 0)
                header, query, index = self.calls
                self.assertEqual(header[:2], ["samtools", "view"])
                self.assertEqual(query[:3], ["Rscript", "--vanilla", "-e"])
                self.assertFalse(Path(query[-1]).exists())
                options = ["-@", str(expected)] if expected else []
                self.assertEqual(index[:index.index("-o")], ["samtools", "index", "-b", *options])
                doc = json.loads(self.metadata.read_text())
                self.assertEqual(doc["parallel"]["workers"], 1)
                self.assertEqual(doc["parallel"]["reason"], "single-chromosome")
                self.assertGreaterEqual(doc["alignment_index_seconds"], 0)
                built = doc["alignment_index"]
                self.assertEqual((built["action"], built["extra_threads"]), ("generated", expected))
                self.calls.clear()
                self.assertEqual(self.plan()[0], 0)
                self.assertEqual([argv[:2] for argv in self.calls], [["samtools", "view"]])
                repeat = json.loads(self.metadata.read_text())
                self.assertGreaterEqual(repeat["alignment_index_seconds"], 0)
                reused = repeat["alignment_index"]
                self.assertEqual((reused["action"], reused["path"]), ("reused", built["path"]))
                self.assertNotIn("extra_threads", reused)

    def test_ineligible_inputs_keep_the_original_index_command_without_an_early_budget_query(self):
        fixed = json.dumps({"interface": "newpat-fixed-resources-v1", "worker_ceiling": 1})
        for env, options, flag in (
                ({"NEWPAT_EXECUTION_MODE": "serial"}, {}, "-b"),
                ({"NEWPAT_PARALLEL_CHILD": "1"}, {}, "-b"),
                ({"NEWPAT_MAX_WORKERS": "1"}, {}, "-b"),
                ({"NEWPAT_FIXED_RESOURCE_BUDGET": fixed}, {}, "-b"),
                ({}, {"order": "unsorted"}, "-b"),
                ({}, {"background_length": 2**29 + 1}, "-c")):
            with self.subTest(env=env, options=options), shared_input_indexes(self.root), patch.dict(os.environ, env):
                self.calls.clear()
                self.assertEqual(self.plan(**options)[0], 0)
                _, index = self.calls
                self.assertEqual(index[:4], ["samtools", "index", flag, "-o"])
        with patch.dict(os.environ, NEWPAT_INPUT_INDEX_DIR=""):
            self.calls.clear()
            self.assertEqual(self.plan()[0], 0)
            self.assertEqual([argv[:2] for argv in self.calls], [["samtools", "view"]])
        for suffix, size in ((".cram", dnp_pileup._SCAN_MIN_BYTES), (".bam", dnp_pileup._SCAN_MIN_BYTES - 1)):
            with self.subTest(suffix=suffix), shared_input_indexes(self.root):
                self.bam = self.bam.with_suffix(suffix)
                with self.bam.open("wb") as stream:
                    stream.truncate(size)
                self.calls.clear()
                self.assertEqual(self.plan()[0], 0)
                _, index = self.calls
                self.assertEqual(index[:2], ["samtools", "index"])
                self.assertNotIn("-@", index)

    def test_budget_and_index_failures_do_not_publish_a_plan_or_cache_partial_indexes(self):
        with shared_input_indexes(self.root):
            for failure in ("budget", "json", "null", "schema", "string", "index"):
                with self.subTest(failure=failure):
                    self.calls.clear()
                    if failure == "budget":
                        self.assertEqual(self.plan(failure=failure), (17, None))
                    else:
                        with self.assertRaises(ValidationError):
                            self.plan(failure=failure)
                    self.assertEqual(len(self.calls), 3 if failure == "index" else 2)
                    self.assertFalse(Path(self.calls[1][-1]).exists())
                    self.assertFalse(self.metadata.exists())
                    cache = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
                    self.assertFalse([p for p in cache.iterdir() if p.suffix != ".lock"])


class SnpAcquisitionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.bam = self.root / "sample.bam"
        self.bam.write_bytes(b"synthetic alignments")
        self.index = Path(str(self.bam) + ".bai")
        self.index.touch()
        self.contigs = ("chr10", "chr2", "chr1")
        self.bed = self.root / "panel.bed"
        self.bed.write_text("".join(f"{contig}\t8\t11\n" for contig in self.contigs))
        self.output = self.root / "pileup.txt"
        self.command = ["samtools", "mpileup", "-l", str(self.bed), "-d", "0", "-o", str(self.output), str(self.bam)]
        self.metadata = self.root / "snp-acquisition.json"
        self.command_log = self.root / "commands"
        self.enterContext(patch.dict(os.environ, {"NEWPAT_EXECUTION_MODE": "auto", "NEWPAT_MAX_WORKERS": "3",
                                                "NEWPAT_PARALLEL_CHILD": "0", "SNP_ACQUISITION_LOG_DIR": str(self.command_log)}))
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.enterContext(patch.dict(os.environ, {"PATH": str(self.bin) + os.pathsep + os.environ["PATH"]}))
        self.budget = dict(mode="auto", workers=2, max_workers=2, cpu_limit=2, memory_worker_limit=2,
                           memory_budget_mib=4096, coordinator_rss_mib=64)
        self.executable("Rscript", f"print({json.dumps(self.budget)!r})")

    def commands(self):
        return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(self.command_log.glob("*.json"))]

    def executable(self, name, code):
        path = self.bin / name
        path.write_text(f"#!{sys.executable}\n" + code + "\n")
        path.chmod(0o755)

    def run_with_fixtures(self, command):
        # CreateProcess on Windows does not resolve extensionless shebang scripts.
        # Launch each fixture explicitly in the active interpreter, retaining
        # real child PIDs, exit codes, stdout handles and cleanup on every OS.
        spawn = subprocess.Popen

        def spawn_fixture(argv, **options):
            if argv[0] in {"samtools", "Rscript"}:
                fixture = self.bin / argv[0]
                if fixture.is_file():
                    argv = [sys.executable, str(fixture), *argv[1:]]
            return spawn(argv, **options)

        self.assertEqual(command[:2], [sys.executable, str(Path(snp.__file__).resolve())])
        with patch.object(subprocess, "Popen", new=spawn_fixture):
            snp._run_acquisition(Path(command[2]), command[3:])

    def planned(self, order="coordinate", background_length=200):
        lengths = {c: 200 for c in reversed(self.contigs)}
        prep = snp.SnpPreparation(self.command, [], self.output, self.bam, lengths, lengths)
        def prepare(argv):
            if argv[1] == "index":
                Path(argv[argv.index("-o") + 1]).write_bytes(b"private:" + self.bam.read_bytes())
            else:
                Path(argv[-2]).write_text(f"@HD\tVN:1.6\tSO:{order}\n" +
                                          "".join(f"@SQ\tSN:{c}\tLN:200\n" for c in self.contigs) +
                                          f"@SQ\tSN:background\tLN:{background_length}\n")
            return 0
        code, command = prep.plan_acquisition(prepare, self.root)
        self.assertEqual(code, 0)
        return command

    def test_direct_scan_records_the_real_child_on_success_and_failure(self):
        from newpat_scientific.executor import _Cancellation, _run_process
        from newpat_scientific.snp_parallel import _worker_process

        self.executable("samtools", FAKE_SAMTOOLS)
        spawn = subprocess.Popen

        def direct_child(argv, **kwargs):
            self.assertEqual(argv, self.command)
            return spawn([sys.executable, str(self.bin / "samtools"), *argv[1:]], **kwargs)

        with patch.dict(os.environ, {"NEWPAT_PARALLEL_CHILD": "1"}), patch.object(subprocess, "Popen", direct_child):
            for launch, result in ((_run_process, 0), (_run_process, 3), (_worker_process, 0), (_worker_process, 3)):
                outcome = "succeeded" if result == 0 else "failed"
                with self.subTest(launcher=launch.__name__, result=result):
                    os.environ["SNP_SERIAL_FAIL"] = "1" if result else ""
                    command = self.planned()
                    log = self.root / f"{launch.__name__}-{result}.log"
                    self.assertEqual(launch(command, self.root, log, _Cancellation()), result)
                    report = json.loads(self.metadata.read_text())
                    self.assertEqual(report["parallel"]["reason"], "shared-worker-limit")
                    self.assertEqual(report["parallel"]["observed_max_processes"], 1)
                    scan, = report["processes"]
                    self.assertEqual(scan["pid"], self.commands()[-1]["pid"])
                    self.assertEqual((scan["stage"], scan["returncode"], scan["outcome"]),
                                     ("mpileup-sequential", result, outcome))
                    self.assertLess(scan["started_at_unix"], scan["finished_at_unix"])
                    self.assertGreater(scan["elapsed_seconds"], 0)

    def test_direct_scan_distinguishes_a_missing_process_from_a_cancelled_process(self):
        from newpat_scientific.executor import _Cancellation, _run_process

        with patch.dict(os.environ, {"NEWPAT_EXECUTION_MODE": "serial"}):
            command = self.planned()
        cancellation = _Cancellation()
        with patch.object(subprocess, "Popen", side_effect=FileNotFoundError), self.assertRaises(FileNotFoundError):
            _run_process(command, self.root, self.root / "missing.log", cancellation)
        report = json.loads(self.metadata.read_text())
        self.assertIsNone(report["parallel"]["observed_max_processes"])
        self.assertEqual(report["processes"], [])

        spawn = subprocess.Popen

        def cancel_on_start(argv, **kwargs):
            child = spawn([sys.executable, "-c", "import time; time.sleep(10)"], **kwargs)
            cancellation.receive(signal.SIGTERM, None)
            return child

        with patch.object(subprocess, "Popen", cancel_on_start):
            self.assertEqual(_run_process(command, self.root, self.root / "cancel.log", cancellation),
                             128 + signal.SIGTERM)
        report = json.loads(self.metadata.read_text())
        self.assertEqual(report["status"], "cancelled")
        scan, = report["processes"]
        self.assertEqual(scan["outcome"], "cancelled")
        self.assertGreater(scan["pid"], 0)

    def test_dictionary_order_and_fallbacks(self):
        self.assertEqual(self.planned()[0], sys.executable)
        self.assertEqual(json.loads(self.metadata.read_text())["contigs"], list(self.contigs))
        with patch.dict(os.environ, {"NEWPAT_PARALLEL_CHILD": "1"}):
            self.assertEqual(self.planned(), self.command)
        with patch.dict(os.environ, {"NEWPAT_EXECUTION_MODE": "serial"}):
            self.assertEqual(self.planned(), self.command)
        self.assertEqual(self.planned("unsorted"), self.command)
        self.assertIsNone(json.loads(self.metadata.read_text())["parallel"]["observed_max_processes"])
        self.index.unlink()
        self.assertEqual(self.planned()[0], sys.executable)
        self.index.touch()
        os.utime(self.index, ns=(1, 1))
        self.assertEqual(self.planned()[0], sys.executable)
        self.index.touch()
        self.contigs = ("chr1", "chr1:5-8")
        self.assertEqual(self.planned(), self.command)

    def test_budget_and_failed_index_retry_full_scan_atomically(self):
        self.executable("samtools", FAKE_SAMTOOLS)
        with patch.dict(os.environ, SNP_REGION_FAIL="1", SNP_CHECK_PRIVATE_GONE="1"):
            self.run_with_fixtures(self.planned())
        self.assertEqual(self.output.read_bytes(), b"complete\n")
        diag = json.loads(self.metadata.read_text())
        self.assertEqual(diag["strategy"], "sequential-scan")
        self.assertEqual(diag["parallel"]["reason"], "regional-read-failed")
        self.assertIn("exit code 9", diag["fallback_detail"])
        self.assertEqual((diag["parallel"]["planned_workers"], diag["parallel"]["workers"]), (2, 1))
        self.assertEqual(self.commands()[-1]["args"][-1], str(self.bam))
        self.assertEqual(diag["status"], "completed")
        self.output.unlink()
        self.budget["memory_budget_mib"] = 400
        self.executable("Rscript", f"print({json.dumps(self.budget)!r})")
        self.run_with_fixtures(self.planned())
        diag = json.loads(self.metadata.read_text())
        self.assertEqual(diag["parallel"]["workers"], 1)
        self.assertEqual(diag["parallel"]["observed_max_processes"], 1)
        self.assertEqual([r["stage"] for r in diag["processes"]], ["mpileup-sequential"])

    def test_pool_rss_fallback_and_failure_leave_no_partial_pileup(self):
        self.executable("samtools", FAKE_SAMTOOLS)
        command = self.planned()
        with patch.dict(os.environ, SNP_SERIAL_FAIL="1"), patch.object(
                snp, "_check_pool_rss", side_effect=snp._PoolMemoryLimit("RSS test")):
            with self.assertRaises(snp.pileup_pool.PileupError):
                self.run_with_fixtures(command)
        self.assertFalse(self.output.exists())
        self.assertFalse(list(self.root.glob(".snp-acquisition-*")))
        result = json.loads(self.metadata.read_text())
        self.assertEqual(result["parallel"]["reason"], "memory-budget")
        self.assertEqual(result["fallback_detail"], "RSS test")

    def test_managed_bam_shares_only_the_original_index_with_overlap_and_regional_reads(self):
        self.executable("samtools", FAKE_SAMTOOLS)
        self.index.write_bytes(b"untrusted")
        for length, suffix in ((200, ".bai"), (2**29 + 1, ".csi")):
            with self.subTest(suffix=suffix), shared_input_indexes(self.root):
                self.run_with_fixtures(self.planned(background_length=length))
                report = json.loads(self.metadata.read_text())
                self.assertEqual(report["index_access"], "private-alignment-index")
                self.assertEqual(report["staged_bytes"], 0)
                self.assertEqual(report["parallel"]["workers"], 2)
                self.assertEqual(self.output.read_text().splitlines(), list(self.contigs))
                index = Path(report["alignment_index"]["path"])
                self.assertEqual(index.suffix, suffix)
                self.assertNotEqual(index, self.index)
                self.assertEqual(self.index.read_bytes(), b"untrusted")
                count, *regions = [c["args"] for c in self.commands()]
                self.assertEqual(count[0], "view")
                self.assertIn("-c", count)
                self.assertIn("-M", count)
                self.assertEqual(count[count.index("-L") + 1], str(self.bed))
                self.assertEqual(len(regions), len(self.contigs))
                for argv in [count, *regions]:
                    self.assertIn("-X", argv)
                    self.assertEqual(argv[-2:], [str(self.bam), str(index)])
                    self.assertNotIn("--write-index", argv)
                    self.assertNotIn("-o", argv)
                for argv in regions:
                    self.assertEqual(argv[0], "mpileup")
                    self.assertEqual(argv[argv.index("-d") + 1], "0")
                    self.assertEqual(argv[argv.index("-l") + 1], str(self.bed))
            self.assertFalse(index.exists())
            self.output.unlink()
            shutil.rmtree(self.command_log)

    def test_managed_retry_reads_the_original_without_an_index_or_partial_results(self):
        self.executable("samtools", FAKE_SAMTOOLS)
        cases = (({"SNP_PAIRED_COUNT": "2"}, "paired-read-overlap"),
                 ({"SNP_PAIRED_COUNT": "?"}, "overlap-check-unavailable"),
                 ({"SNP_REGION_FAIL": "1"}, "regional-read-failed"),
                 ({}, "memory-budget"))
        for env, reason in cases:
            rss_limit = snp._PoolMemoryLimit("RSS test") if reason == "memory-budget" else None
            with self.subTest(reason=reason), shared_input_indexes(self.root), patch.dict(os.environ, env), \
                    patch.object(snp, "_check_pool_rss", side_effect=rss_limit):
                self.run_with_fixtures(self.planned())
                result = json.loads(self.metadata.read_text())
                self.assertEqual(result["index_access"], "sequential-scan")
                self.assertEqual(result["staged_bytes"], 0)
                self.assertEqual(result["parallel"]["reason"], reason)
                self.assertEqual((result["parallel"]["workers"], result["parallel"]["planned_workers"]), (1, 2))
                commands = [c["args"] for c in self.commands()]
                self.assertFalse(any("--write-index" in c for c in commands))
                if "SNP_PAIRED_COUNT" in env:
                    self.assertFalse(any("-r" in c for c in commands))
                self.assertEqual(commands[-1], [*self.command[1:-3], str(self.bam)])
                self.assertEqual(self.output.read_bytes(), b"complete\n")
                self.assertFalse(list(self.root.glob(".snp-acquisition-*")))
                self.output.unlink()
                shutil.rmtree(self.command_log)

    def test_managed_shard_directory_failure_retries_without_reporting_an_index_build(self):
        self.executable("samtools", FAKE_SAMTOOLS)
        with shared_input_indexes(self.root):
            command = self.planned()
            staging = tempfile.TemporaryDirectory(dir=self.root)
            with patch.object(snp, "TemporaryDirectory", side_effect=[staging, OSError("no shard space")]):
                self.run_with_fixtures(command)
        result = json.loads(self.metadata.read_text())
        self.assertEqual(result["parallel"]["reason"], "regional-read-failed")
        self.assertEqual(result["fallback_detail"], "no shard space")
        self.assertEqual(result["staged_bytes"], 0)
        self.assertEqual([c["args"] for c in self.commands()], [[*self.command[1:-3], str(self.bam)]])
        self.assertEqual(self.output.read_bytes(), b"complete\n")

    def test_managed_index_mismatch_or_input_change_never_publishes_a_pileup(self):
        self.executable("samtools", FAKE_SAMTOOLS)
        with shared_input_indexes(self.root):
            command = self.planned()
            report = json.loads(self.metadata.read_text())
            report["alignment_index"]["path"] = str(self.index)
            self.metadata.write_text(json.dumps(report))
            with self.assertRaises(ValidationError):
                self.run_with_fixtures(command)
            self.assertFalse(self.commands())
            self.assertFalse(self.output.exists())

            def mutate(*args, **kwargs):
                self.bam.write_bytes(b"modified input")
                args[3].write(b"unpublishable")

            with patch.object(dnp_pileup, "_parallel_chromosomes", side_effect=mutate), self.assertRaises(ValidationError):
                self.run_with_fixtures(self.planned())
            self.assertEqual(json.loads(self.metadata.read_text())["status"], "failed")
            self.assertFalse(self.output.exists())
            self.assertFalse(list(self.root.glob(".snp-acquisition-*")))

    def test_external_sidecars_never_select_snp_reads_or_change_workers(self):
        self.executable("samtools", FAKE_SAMTOOLS)
        self.index.unlink()
        for timestamp in (None, 1, self.bam.stat().st_mtime_ns + 2_000_000_000):
            with self.subTest(timestamp=timestamp):
                if timestamp is not None:
                    self.index.write_bytes(b"an index from different BAM content")
                    os.utime(self.index, ns=(timestamp, timestamp))
                    before = self.index.read_bytes(), self.index.stat().st_mtime_ns
                self.run_with_fixtures(self.planned())
                result = json.loads(self.metadata.read_text())
                self.assertEqual(result["index_access"], "private-target-index")
                self.assertFalse(result["external_indexes_used"])
                self.assertEqual(result["parallel"]["workers"], 2)
                self.assertEqual(self.output.read_text().splitlines(), list(self.contigs))
                commands = [c["args"] for c in self.commands()]
                scan, = [c for c in commands if "--write-index" in c]
                target = Path(scan[scan.index("-o") + 1])
                self.assertEqual(scan[-1], str(self.bam))
                self.assertEqual(scan[scan.index("-L") + 1], str(self.bed))
                regions = [c for c in commands if "-r" in c]
                self.assertEqual(len(regions), len(self.contigs))
                self.assertTrue(all(c[-1] == str(target) for c in regions))
                self.assertFalse(target.exists())
                if timestamp is None:
                    self.assertFalse(self.index.exists())
                else:
                    self.assertEqual((self.index.read_bytes(), self.index.stat().st_mtime_ns), before)
            self.output.unlink()
            shutil.rmtree(self.command_log)

    def test_failed_target_selection_retries_whole_original(self):
        self.executable("samtools", FAKE_SAMTOOLS)
        with patch.dict(os.environ, SNP_SCAN_FAIL="1", SNP_CHECK_PRIVATE_GONE="1"):
            self.run_with_fixtures(self.planned())
        result = json.loads(self.metadata.read_text())
        self.assertEqual(result["parallel"]["reason"], "target-index-unavailable")
        self.assertEqual(result["index_access"], "sequential-scan")
        self.assertEqual(result["parallel"]["workers"], 1)
        self.assertEqual(self.output.read_bytes(), b"complete\n")
        commands = [c["args"] for c in self.commands()]
        self.assertFalse(any("-r" in c for c in commands))
        self.assertEqual(commands[-1][-1], str(self.bam))
        self.assertFalse(list(self.root.glob(".snp-acquisition-*")))

    @unittest.skipUnless(os.name == "posix", "Linux engine cancellation")
    def test_signal_cleans_workers_and_staged_output(self):
        self.executable("samtools", FAKE_SAMTOOLS)
        for stage, wait_switch, managed in (("--write-index", "SNP_SCAN_SLEEP", False),
                                            ("-r", "SNP_REGION_SLEEP", False),
                                            ("-r", "SNP_REGION_SLEEP", True)):
            indexes = shared_input_indexes(self.root) if managed else nullcontext()
            with self.subTest(stage=stage, managed=managed), patch.dict(os.environ, {wait_switch: "1"}), indexes:
                process = subprocess.Popen(self.planned(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                try:
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        if any(stage in record["args"] for record in self.commands()):
                            break
                        self.assertIsNone(process.poll(), "acquisition exited before starting the expected process")
                        time.sleep(.02)
                    else:
                        self.fail(f"samtools {stage} did not start")
                    process.send_signal(signal.SIGTERM)
                    _, stderr = process.communicate(timeout=7)
                    self.assertEqual(process.returncode, 128 + signal.SIGTERM, stderr.decode())
                    self.assertEqual(json.loads(self.metadata.read_text())["status"], "cancelled")
                    for record in self.commands():
                        with self.assertRaises(ProcessLookupError):
                            os.kill(record["pid"], 0)
                    self.assertFalse(self.output.exists())
                    self.assertFalse(list(self.root.glob(".snp-acquisition-*")))
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.communicate()
                shutil.rmtree(self.command_log)

    def test_cross_chromosome_overlap_risk_or_invalid_count_preserves_one_scan(self):
        self.executable("samtools", FAKE_SAMTOOLS)
        for count, reason in (("2", "paired-read-overlap"), ("?", "overlap-check-unavailable")):
            with self.subTest(count=count), patch.dict(os.environ, SNP_PAIRED_COUNT=count):
                self.run_with_fixtures(self.planned())
                result = json.loads(self.metadata.read_text())
                self.assertEqual(result["index_access"], "private-target-scan")
                self.assertEqual(result["parallel"]["reason"], reason)
                self.assertEqual((result["parallel"]["workers"], result["parallel"]["planned_workers"]), (1, 2))
                commands = [c["args"] for c in self.commands()]
                output = next(c[c.index("-o") + 1] for c in commands if "--write-index" in c)
                count_args, = [c for c in commands if "-c" in c]
                self.assertEqual(count_args[-1], output)
                self.assertEqual(commands[-1][-1], output)
                self.assertFalse(any("-r" in c for c in commands))
                self.assertEqual(self.output.read_text(), "complete\n")
                self.assertFalse(Path(output).exists())
                self.output.unlink()
                shutil.rmtree(self.command_log)

    def real_inputs(self, length=200):
        # Non-lexicographic BAM, reversed panel, overlapping target windows,
        # an uncovered chromosome, a discordant overlapping pair and depth cap.
        def samtools(*args):
            return subprocess.run(["samtools", *map(str, args)], check=True, capture_output=True)

        fa = self.root / "ref.fa"
        fa.write_text("".join(f">{c}\n{'A' * length}\n" for c in self.contigs))
        samtools("faidx", fa)
        lines = ["@HD\tVN:1.6\tSO:coordinate", *[f"@SQ\tSN:{c}\tLN:{length}" for c in self.contigs]]
        for c in self.contigs[:2]:
            for i in range(12):
                lines.append(f"read{i}\t0\t{c}\t1\t60\t40M\t*\t0\t0\t{'A'*19}C{'A'*20}\t{'I'*40}")
            lines.append(f"pair\t99\t{c}\t10\t60\t20M\t=\t15\t25\t{'A'*20}\t{'I'*20}")
            lines.append(f"pair\t147\t{c}\t15\t60\t20M\t=\t10\t-25\t{'A'*5}G{'A'*14}\t{'I'*20}")
        sam = self.root / "sample.sam"
        sam.write_text("\n".join(lines) + "\n")
        samtools("view", "-b", "-o", self.bam, sam)
        samtools("index", self.bam)
        panel = self.root / "SNP.tsv"
        panel.write_text("chr\tpos\tref\talt\n" + "".join(
            f"{c}\t{pos}\tA\tC\n" for c in reversed(self.contigs) for pos in (20, 21, 110)))
        return fa, panel

    @unittest.skipUnless(os.name == "posix" and shutil.which("samtools"), "real samtools and POSIX required")
    def test_multi_chromosome_scan_reuses_the_early_budget_and_preserves_real_pileup(self):
        fa, panel = self.real_inputs(length=1_000_200)
        work = self.root / "early-budget"
        prep = snp.prepare_snp(dict(schema_version=1, workflow="snp-call", mode="bam",
            bam=str(self.bam), reference=str(fa), pileup=None, panel=str(panel),
            work_dir=str(work), out_dir=str(self.root / "out"), scientific_settings={"max_depth": 3}))
        subprocess.run(prep.preparation_command, check=True, capture_output=True)
        expected = prep.generated_pileup.read_bytes()
        self.assertTrue(expected)
        prep.generated_pileup.unlink()
        budget = dict(self.budget, max_workers=4, cpu_limit=4, worker_ceiling=4, index_thread_limit=4)
        calls = []

        def run(argv):
            calls.append(argv)
            if argv[0] == "Rscript":
                self.assertEqual(argv[-3:-1], [str(len(self.contigs)), "256"])
                Path(argv[-1]).write_text(json.dumps(budget))
                return 0
            return subprocess.run(argv, capture_output=True).returncode

        with shared_input_indexes(work), patch.object(dnp_pileup, "_SCAN_MIN_BYTES", 0), \
                patch.dict(os.environ, NEWPAT_MAX_WORKERS="4", NEWPAT_FIXED_RESOURCE_BUDGET=""):
            code, command = prep.plan_acquisition(run, work)
            self.assertEqual(code, 0)
            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[-1][:5], ["samtools", "index", "-b", "-@", "2"])
            with patch.object(dnp_pileup, "_execute", side_effect=AssertionError("second R budget query")):
                snp._run_acquisition(Path(command[2]), command[3:])
        report = json.loads((work / "snp-acquisition.json").read_text())
        self.assertEqual(report["parallel"]["budget"], budget)
        self.assertEqual(report["parallel"]["workers"], 2)
        self.assertEqual(report["strategy"], "indexed-chromosomes")
        self.assertEqual(report["index_access"], "private-alignment-index")
        self.assertEqual(report["staged_bytes"], 0)
        regions = [p["region"] for p in report["processes"] if p["stage"] == "mpileup-chromosome"]
        self.assertEqual(regions, [f"{{{c}}}:19-111" for c in self.contigs])
        self.assertEqual(prep.generated_pileup.read_bytes(), expected)

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("samtools") and shutil.which("prlimit"),
                         "real samtools and Linux file limit required")
    def test_one_slot_uses_the_private_index_without_a_nested_budget_and_retries_clipped_reads(self):
        fa, panel = self.real_inputs()
        work = self.root / "one-slot"
        prep = snp.prepare_snp(dict(schema_version=1, workflow="snp-call", mode="bam",
            bam=str(self.bam), reference=str(fa), pileup=None, panel=str(panel),
            work_dir=str(work), out_dir=str(self.root / "out"), scientific_settings={"max_depth": 3}))
        subprocess.run(prep.preparation_command, check=True, capture_output=True)
        expected = prep.generated_pileup.read_bytes()
        self.assertTrue(expected)
        self.index.write_bytes(b"corrupt")
        with shared_input_indexes(work), patch.object(dnp_pileup, "_SCAN_MIN_BYTES", 0), \
                patch.dict(os.environ, NEWPAT_PARALLEL_CHILD="1"), patch.object(dnp_pileup, "_execute") as budget:
            for limit, access in ((65536, "private-target-scan"), (64, "sequential-scan")):
                prep.generated_pileup.unlink()
                code, command = prep.plan_acquisition(lambda a: subprocess.run(a, capture_output=True).returncode, work)
                self.assertEqual(code, 0)
                self.assertEqual(command[0], sys.executable)
                with patch.object(dnp_pileup, "_selection_limit", return_value=limit):
                    snp._run_acquisition(Path(command[2]), command[3:])
                budget.assert_not_called()
                report = json.loads((work / "snp-acquisition.json").read_text())
                self.assertEqual(report["index_access"], access)
                self.assertEqual(report["parallel"]["observed_max_processes"], 1)
                self.assertEqual("fallback_detail" in report, limit == 64)
                self.assertEqual(prep.generated_pileup.read_bytes(), expected)
                self.assertEqual(self.index.read_bytes(), b"corrupt")
                self.assertFalse(list(prep.generated_pileup.parent.glob(".snp-acquisition-*")))

    @unittest.skipUnless(shutil.which("samtools"), "real samtools required")
    def test_real_mpileup_is_byte_identical_in_header_order(self):
        fa, panel = self.real_inputs()
        for i, settings in enumerate(({}, {"max_depth": 3, "baq": False, "min_base_quality": 1},
                                      {"include_orphans": True})):
            with self.subTest(settings=settings):
                work = self.root / f"work{i}"
                prep = snp.prepare_snp(dict(schema_version=1, workflow="snp-call", mode="bam",
                    bam=str(self.bam), reference=str(fa), pileup=None, panel=str(panel),
                    work_dir=str(work), out_dir=str(self.root / f"out{i}"), scientific_settings=settings))
                subprocess.run(prep.preparation_command, check=True, capture_output=True)
                expected = prep.generated_pileup.read_bytes()
                self.assertTrue(expected)
                prep.generated_pileup.unlink()
                code, command = prep.plan_acquisition(lambda a: subprocess.run(a, capture_output=True).returncode, work)
                self.assertEqual(code, 0)
                if os.name == "nt":
                    self.run_with_fixtures(command)
                else:
                    subprocess.run(command, check=True, capture_output=True)
                self.assertEqual(prep.generated_pileup.read_bytes(), expected)
                diag = json.loads((work / "snp-acquisition.json").read_text())
                self.assertEqual(diag["strategy"], "indexed-chromosomes")
                self.assertEqual(diag["parallel"]["workers"], 2)
                self.assertEqual([r["contig"] for r in diag["processes"] if r["stage"] == "mpileup-chromosome"], list(self.contigs))
