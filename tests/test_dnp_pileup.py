"""Exercise DNP acquisition, process limits and cleanup using a fake samtools."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from newpat_scientific import dnp_pileup
from newpat_scientific.settings import settings_context


FAKE_SAMTOOLS = r'''
import json, os, pathlib, signal, sys, time
signal.signal(signal.SIGPIPE, signal.SIG_DFL)
args = sys.argv[1:]
stage = args[0]
inputs = []
if stage == 'mpileup':
    inputs = pathlib.Path(args[args.index('-b') + 1]).read_text().splitlines() if '-b' in args else [args[-1]]
with open(os.environ['FAKE_LOG'], 'a') as log:
    log.write(json.dumps({'stage': stage, 'args': args, 'inputs': inputs, 'pid': os.getpid()}) + '\n')
if stage == 'view':
    if os.environ.get('VIEW_FAIL'):
        raise SystemExit(13)
    if '-H' in args:
        header = pathlib.Path(args[-1] + '.header')
        sys.stdout.write(header.read_text() if header.exists() else
            '@HD\tVN:1.6\tSO:coordinate\n@SQ\tSN:chr2\tLN:1000\n'
            '@SQ\tSN:chr1\tLN:1000\n@SQ\tSN:chr10\tLN:1000\n@SQ\tSN:chr3\tLN:1000\n')
        raise SystemExit(0)
    if '-c' in args:
        assert pathlib.Path(args[-1] + '.csi').is_file()
        print(os.environ.get('DNP_PAIRED_COUNT', '0'))
        raise SystemExit(0)
    if '-M' in args or '--write-index' not in args or '-L' not in args:
        raise SystemExit('Target selection must scan its source without a region index')
    selected = pathlib.Path(args[args.index('-o') + 1])
    selected.write_bytes(pathlib.Path(args[-1]).read_bytes())
    if os.environ.get('SCAN_FAIL') == args[-1]:
        raise SystemExit(13)
    if os.environ.get('SCAN_OMIT_INDEX') == args[-1]:
        raise SystemExit(0)
    if os.environ.get('SCAN_SLEEP'):
        time.sleep(60)
    pathlib.Path(str(selected) + '.csi').write_bytes(b'private:' + selected.read_bytes())
elif stage == 'mpileup':
    if os.environ.get('MPILEUP_FAIL') or inputs[0] == os.environ.get('FAIL_SAMPLE'):
        sys.stdout.buffer.write(b'partial pileup\n')
        raise SystemExit(17)
    if os.environ.get('MPILEUP_SLEEP'):
        time.sleep(60)
    contig = args[args.index('-r') + 1] if '-r' in args else None
    if contig and contig == os.environ.get('FAIL_LIMITED_CONTIG') or inputs[0] == os.environ.get('FAIL_LIMITED_SAMPLE'):
        import resource
        ceiling = resource.getrlimit(resource.RLIMIT_AS)[0]
        if ceiling == int(os.environ['EXPECTED_WORKER_CAP']):
            sys.stdout.buffer.write(b'partial under the limit\n')
            raise SystemExit(86)
    if os.environ.get('MPILEUP_EMPTY'):
        raise SystemExit(0)
    if contig == os.environ.get('MPILEUP_FAIL_CONTIG', ''):
        sys.stdout.buffer.write(b'partial chromosome\n')
        raise SystemExit(19)
    if contig == 'chr2' and os.environ.get('MPILEUP_RELEASE_FILE'):
        deadline = time.monotonic() + 10
        while not pathlib.Path(os.environ['MPILEUP_RELEASE_FILE']).exists():
            if time.monotonic() >= deadline:
                raise SystemExit('Timed out waiting for the test to observe chr1 completion')
            time.sleep(0.01)
    if contig:
        time.sleep(json.loads(os.environ.get('MPILEUP_DELAYS', '{}')).get(contig, 0.1))
    data = []
    for name in inputs:
        content = pathlib.Path(name).read_bytes()
        if contig and pathlib.Path(name + '.csi').read_bytes() != b'private:' + content:
            raise SystemExit('Unexpected index used for chromosome access')
        data.append(content)
    sys.stdout.buffer.write((contig.encode() + b':' + b'|'.join(data) + b'\n') if contig else
                            (b'pileup\n' + b'|'.join(data)))
else:
    raise SystemExit(99)
'''


@unittest.skipUnless(os.name == 'posix', 'The scientific helper runs in the Linux engine')
class DnpPileupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.scratch = self.root / 'scratch'
        self.scratch.mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.samtools = self.bin / 'samtools'
        self.samtools.write_text('#!' + sys.executable + '\n' + FAKE_SAMTOOLS)
        self.samtools.chmod(0o755)
        self.log = self.root / 'commands.jsonl'
        self.bed = self.root / 'same.bed'
        self.bed.write_text('chr1\t0\t10\n')
        self.reference = self.root / 'ref.fa'
        self.reference.write_text('>chr1\n' + 'A' * 1000 + '\n')
        self.reference.with_suffix('.fa.fai').write_text(
            ''.join(f'{name}\t1000\t0\t1000\t1001\n'
                    for name in ('chr2', 'chr1', 'chr10', 'chr3', 'chr1:2', '.')))
        self.bamlist = self.root / 'bamlist.txt'
        self.output = self.scratch / 'pileup.txt'
        self.metadata = self.root / 'dnp-pileup.json'
        self.enterContext(patch.dict(os.environ, {'FAKE_LOG': str(self.log),
                           'PATH': str(self.bin) + os.pathsep + os.environ.get('PATH', '')}, clear=False))
        for key in ('VIEW_FAIL', 'SCAN_FAIL', 'SCAN_OMIT_INDEX', 'SCAN_SLEEP', 'MPILEUP_FAIL', 'MPILEUP_SLEEP',
                    'MPILEUP_EMPTY', 'MPILEUP_FAIL_CONTIG', 'MPILEUP_DELAYS', 'MPILEUP_RELEASE_FILE'):
            os.environ.pop(key, None)

    def samples(self, indexed):
        paths = []
        for i, has_index in enumerate(indexed):
            directory = self.root / str(i)
            directory.mkdir()
            # Repeated basenames must remain distinct inputs in the list.
            bam = directory / 'sample.bam'
            bam.write_bytes(f'reads-{i}'.encode())
            if has_index:
                Path(str(bam) + '.bai').write_bytes(b'index')
            paths.append(bam)
        self.bamlist.write_text(''.join(str(path) + '\n' for path in paths))
        return paths

    def generate(self, budget=None, *, per_sample=False):
        return dnp_pileup.generate_pileup(self.bamlist, self.bed, self.reference,
                                        self.output, self.scratch, self.metadata,
                                        samtools=str(self.samtools), budget=budget, per_sample=per_sample)

    def commands(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def assert_no_intermediates(self):
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_target_scan_requires_managed_bam_large_enough_and_a_file_limit(self):
        bam = self.samples([True])[0]
        index = {"path": "managed.bai"}
        with patch.object(sys, "platform", "linux"), patch.object(shutil, "which", return_value="prlimit") as limiter:
            self.assertFalse(dnp_pileup.can_select_for_scan(bam, index))
            with bam.open("r+b") as handle:
                handle.truncate(16 * 1024**2)
            self.assertFalse(dnp_pileup.can_select_for_scan(bam, None))
            self.assertTrue(dnp_pileup.can_select_for_scan(bam, index))
            self.assertEqual(dnp_pileup._selection_limit(bam), 2 * 1024**2)
            with patch.object(dnp_pileup, "_SCAN_MAX_TARGET_BYTES", 1024):
                self.assertEqual(dnp_pileup._selection_limit(bam), 1024)
            self.assertFalse(dnp_pileup.can_select_for_scan(bam.with_suffix(".cram"), index))
            limiter.return_value = None
            self.assertFalse(dnp_pileup.can_select_for_scan(bam, index))

    def test_per_sample_outputs_are_distinct_with_duplicate_basenames_and_no_source_index_access(self):
        bams = self.samples([True, False, True])
        for budget, workers in ((None, 1), ({"mode": "auto", "workers": 2}, 2),
                                ({"mode": "auto", "workers": 3, "verify_depth_limit": 8000}, 1)):
            with self.subTest(budget=budget), patch.object(dnp_pileup, "_probe_rows") as probe:
                result = self.generate(budget, per_sample=True)
                probe.assert_not_called()
                self.assertEqual(result["strategy"], "per-sample")
                self.assertEqual(result["index_access"], "sequential-scan")
                self.assertEqual(result["output_bytes"], sum(p.stat().st_size for p in self.output.iterdir()))
                for i, sample in enumerate(result["samples"], 1):
                    self.assertEqual(sample["pileup"], f"sample-{i:04d}.pileup")
                    self.assertEqual((self.output / sample["pileup"]).read_bytes(), f"pileup\nreads-{i-1}".encode())
                if budget is not None:
                    self.assertEqual(result["parallel"]["workers"], workers)
                    self.assertEqual(result["parallel"]["observed_max_processes"], workers)
                commands = [c for c in self.commands() if c["stage"] == "mpileup"]
                self.assertCountEqual([c["inputs"] for c in commands], [[str(bam)] for bam in bams])
                self.assertTrue(all("-r" not in c["args"] for c in commands))
                shutil.rmtree(self.output)
                self.metadata.unlink()
                self.log.unlink()

    def test_partial_sample_failure_preserves_diagnostics_without_publishing_any_samples(self):
        bams = self.samples([False, True])
        with patch.dict(os.environ, FAIL_SAMPLE=str(bams[-1])):
            with self.assertRaises(dnp_pileup.PileupError):
                self.generate({"mode": "serial", "workers": 1}, per_sample=True)
        self.assert_no_intermediates()
        document = json.loads(self.metadata.read_text())
        self.assertEqual(document["status"], "failed")
        pileups = [record for record in document["processes"] if record["stage"] == "mpileup-sample"]
        self.assertEqual([record["outcome"] for record in pileups], ["succeeded", "failed"])

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("prlimit"), "needs the Linux memory guard")
    def test_guarded_sample_failure_retries_that_sample_only_before_publication(self):
        bams = self.samples([False, False, False])
        budget = {"mode": "auto", "workers": 2, "verify_depth_limit": 8000,
                  "memory_per_worker_mib": 256, "acquisition_pool_budget_mib": 768}
        with patch.dict(os.environ, FAIL_LIMITED_SAMPLE=str(bams[1]), EXPECTED_WORKER_CAP=str(384 * 2**20)):
            result = self.generate(budget, per_sample=True)
        self.assertEqual([record["task_index"] for record in result["processes"]
                          if record.get("attempt") == "serial-retry"], [2])
        self.assertEqual(result["parallel"]["observed_max_processes"], 2)
        self.assertEqual((self.output / "sample-0002.pileup").read_bytes(), b"pileup\nreads-1")

    def test_no_budget_reads_the_original_without_index_and_preserves_scientific_options(self):
        bams = self.samples([True])
        result = self.generate()
        self.assertEqual(result['strategy'], 'sequential')
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(self.output.read_bytes(), b'pileup\nreads-0')
        commands = {x['stage']: x['args'] for x in self.commands()}
        self.assertEqual(commands['view'], ['view', '--no-PG', '-H', str(bams[0])])
        self.assertEqual(commands['mpileup'][:-1], ['mpileup', '-l', str(self.bed), '-f', str(self.reference),
                                                   *dnp_pileup.MPILEUP_OPTIONS, '-d', '0', '--ff', '3844', '-b'])
        self.assertEqual(self.commands()[-1]['inputs'], [str(bams[0])])
        self.assertEqual([x['returncode'] for x in result['processes']], [0, 0])
        self.assertIsNone(result['samples'][0]['selected_bytes'])
        self.assertEqual(result['staged_bytes'], 0)
        self.assertEqual(list(self.scratch.iterdir()), [self.output])
        self.assertEqual(json.loads(self.metadata.read_text()), result)

    def test_depth_probe_uses_all_inputs_and_falls_back_without_changing_scientific_depth(self):
        bams = self.samples([False, False])
        samples = [{}, {}]
        targets = {"chr1": 100, "chr2": 100}
        windows = [("chr1", 21, 24), ("chr2", 31, 34)]
        at_limit = [["chr1", "20", "24", "16000", "4000"], ["chr2", "30", "34", "0", "0"]]
        oversized = [["chr1", "20", "24", "16004", "4001"], at_limit[1]]
        for other, workers in ((at_limit, 2), (oversized, 1), ([], 1), (at_limit[::-1], 1)):
            with self.subTest(other=other):
                parallel = {"budget": {"verify_depth_limit": 8000}, "workers": 2}
                with patch.object(dnp_pileup, "_probe_rows", side_effect=[at_limit, other]) as probe:
                    dnp_pileup._verify_depth_budget(bams, samples, self.bed, windows, targets,
                                                    "samtools", dnp_pileup.Cancellation(), parallel)
                self.assertEqual(probe.call_count, 2)
                for call, bam in zip(probe.call_args_list, bams, strict=True):
                    self.assertEqual(call.args[0][-2:], [str(bam), str(bam) + ".csi"])
                self.assertEqual(parallel["workers"], workers)
                self.assertEqual(samples[0]["depth_evidence"]["upper_bound"], 8000)

    def test_large_panel_uses_one_indexed_count_and_honours_the_probe_deadline(self):
        bam, = self.samples([False])
        index = Path(str(bam) + ".csi")
        windows = [("chr1", 21, 24)] * 2049
        cancel = dnp_pileup.Cancellation()
        with patch.object(dnp_pileup, "_probe_rows", return_value=[["8500"]]) as probe:
            self.assertEqual(dnp_pileup._sample_depth_evidence(bam, index, self.bed, windows,
                             8000, "samtools", time.monotonic() + 5, cancel), ("indexed-panel-count", 8500))
            self.assertEqual(probe.call_args.args[0][1:], ["view", "-c", "-M", "-L", str(self.bed),
                                                           "-X", str(bam), str(index)])
        with patch.object(dnp_pileup.subprocess, "run") as run:
            self.assertEqual(dnp_pileup._probe_rows(["samtools"], time.monotonic() - 1, cancel), [])
            run.assert_not_called()

    @unittest.skipUnless(sys.platform == 'linux' and shutil.which("prlimit"), "needs the Linux memory guard")
    def test_full_r_budget_guards_unbounded_depth_and_retries_only_unpublished_output(self):
        self.samples([True])
        self.bed.write_text('chr1\t0\t10\nchr2\t0\t10\n')
        budget = {"mode": "auto", "workers": 2, "verify_depth_limit": 8000,
                  "memory_per_worker_mib": 256, "acquisition_pool_budget_mib": 768}
        release = self.root / "observed-rss"
        watch = dnp_pileup._watch_guarded_pool

        def release_after_sample(active, parallel):
            watch(active, parallel)
            if parallel["sampled_pool_rss_peak_bytes"] > 0:
                release.touch()

        for fail_contig in ('', 'chr1'):
            # Keep chr2 alive until the real Linux monitor samples resident memory.
            # A short-lived child can finish before the next poll on a busy runner.
            release.unlink(missing_ok=True)
            with self.subTest(fail=fail_contig), patch.dict(os.environ, FAIL_LIMITED_CONTIG=fail_contig,
                    EXPECTED_WORKER_CAP=str(384 * 2**20), MPILEUP_RELEASE_FILE=str(release)), patch.object(
                    dnp_pileup, "_watch_guarded_pool", side_effect=release_after_sample), patch.object(
                    dnp_pileup, "_probe_rows") as probe:
                result = self.generate(budget)
                probe.assert_not_called()
                parallel = result["parallel"]
                self.assertEqual(parallel["depth_budget"], "limited-address-space")
                self.assertEqual(parallel["worker_address_limit_bytes"], 384 * 2**20)
                self.assertEqual(parallel["observed_max_processes"], 2)
                self.assertGreater(parallel["sampled_pool_rss_peak_bytes"], 0)
                self.assertEqual("serial_retry" in parallel, bool(fail_contig))
                if fail_contig:
                    self.assertEqual(parallel["serial_retry"], {"workers": 1, "tasks": 1})
                    failed = [p for p in result["processes"] if p.get("retry_reason")]
                    self.assertEqual([(p["contig"], p["returncode"]) for p in failed], [("chr1", 86)])
                    retries = [p for p in result["processes"] if p.get("attempt") == "serial-retry"]
                    self.assertEqual([p["contig"] for p in retries], ["chr1"])
                    first_wave = [p for p in result["processes"] if p not in retries]
                    self.assertLessEqual(max(p["finished_at_unix"] for p in first_wave), retries[0]["started_at_unix"])
                self.assertEqual(self.output.read_bytes(), b'chr2:reads-0\nchr1:reads-0\n')
                self.assertEqual(list(self.scratch.iterdir()), [self.output])
                self.output.unlink()
                self.metadata.unlink()

    @unittest.skipUnless(sys.platform == 'linux', "needs Linux process memory counters")
    def test_live_guard_stops_a_worker_approaching_its_limit(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
        try:
            parallel = {"worker_address_limit_bytes": 1024}
            record = {}
            dnp_pileup._watch_guarded_pool({0: (child, time.monotonic(), record)}, parallel)
            self.assertEqual(record["retry_reason"], "near-address-space-limit")
            self.assertIsNotNone(child.poll())
            self.assertGreater(parallel["sampled_worker_vm_peak_bytes"], 1024)
        finally:
            child.kill()
            child.wait()

    def test_live_guard_rechecks_briefly_missing_memory_before_stopping_worker(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
        try:
            record = {}
            started = time.monotonic()
            active = {0: (child, started, record)}
            parallel = {"worker_address_limit_bytes": 64 * 1024 * 1024}
            valid = "VmPeak: 4096 kB\nVmRSS: 512 kB\n"
            with (patch.object(Path, "read_text", side_effect=["", valid, "", "", ""]),
                  patch.object(dnp_pileup, "time", wraps=time) as clock):
                # A valid reading resets the interval. Another worker exiting
                # can trigger a second poll well before the supervision tick.
                for elapsed in (0.0, 0.01, 0.08, 0.081):
                    clock.monotonic.return_value = started + elapsed
                    dnp_pileup._watch_guarded_pool(active, parallel)
                    self.assertIsNone(child.poll())
                    self.assertNotIn("retry_reason", record)
                self.assertEqual(parallel["sampled_pool_rss_peak_bytes"], 512 * 1024)
                clock.monotonic.return_value = started + 0.131
                dnp_pileup._watch_guarded_pool(active, parallel)
                self.assertEqual(record["retry_reason"], "memory-readings-unavailable")
                self.assertIsNotNone(child.poll())
        finally:
            child.kill()
            child.wait()

    def test_custom_acquisition_settings_apply_with_and_without_budget(self):
        self.samples([True, True])
        settings = {"min_base_quality": 21, "min_mapping_quality": 17, "max_depth": 500,
                    "baq": False, "count_overlaps": True, "include_orphans": True}
        for budget in (None, {"schema_version": 1, "interface": "newpat-parallel-v1",
                             "mode": "serial", "workers": 1}):
            with self.subTest(budget=budget), settings_context("dnp-call", settings, self.root / "settings"):
                result = self.generate(budget)
                command = [entry["args"] for entry in self.commands() if entry["stage"] == "mpileup"][-1]
                for flag, expected in (("-Q", "21"), ("-q", "17"), ("-d", "500")):
                    self.assertEqual(command[command.index(flag) + 1], expected)
                for flag in ("-B", "-x", "-A"):
                    self.assertIn(flag, command)
                    self.assertIn(flag, result["mpileup_options"])
                self.assertEqual(result["scientific_settings"]["min_base_quality"], 21)
            self.output.unlink()
            self.metadata.unlink()

    def test_multiple_inputs_keep_order_duplicate_names_and_avoid_serial_staging(self):
        bams = self.samples([True, False, True])
        result = self.generate()
        self.assertEqual(result['strategy'], 'sequential')
        self.assertEqual(self.output.read_bytes(), b'pileup\nreads-0|reads-1|reads-2')
        self.assertEqual(result['staged_bytes'], 0)
        self.assertEqual([x['indexed'] for x in result['samples']], [True, False, True])
        self.assertEqual([x['stage'] for x in self.commands()], ['view'] * 3 + ['mpileup'])
        self.assertEqual(self.commands()[-1]['inputs'], list(map(str, bams)))
        self.assertEqual(list(self.scratch.iterdir()), [self.output])

    def test_missing_index_checks_header_then_scans_originals(self):
        self.samples([False])
        result = self.generate()
        self.assertEqual(result['strategy'], 'sequential')
        self.assertEqual([x['stage'] for x in self.commands()], ['view', 'mpileup'])
        self.assertEqual(self.output.read_bytes(), b'pileup\nreads-0')

    def test_private_selections_use_the_index_allocation_and_preserve_input_order(self):
        bams = self.samples([False] * 5)
        for limit in (1, 2):
            samples = [{"sample_id": str(i), "alignment_index": {"path": "private"}} for i in range(5)]
            document = {"index_worker_limit": 2} if limit == 2 else {}
            pairs = threading.Barrier(2, timeout=5)
            finished = threading.Event()
            visits = []

            def select_input(bam, _index, _bed, target, _tool, _cancel, _document, sample_id):
                number = int(sample_id)
                self.assertEqual(bam, bams[number])
                visits.append(number)
                if limit == 2 and number < 4:
                    pairs.wait()
                    if number == 0:
                        self.assertTrue(finished.wait(5))
                    elif number == 1:
                        finished.set()
                target.write_bytes(bam.read_bytes())
                return target.stat().st_size

            with self.subTest(limit=limit), patch.object(dnp_pileup, "can_select_for_scan", return_value=True), \
                    patch.object(dnp_pileup, "select_for_scan", side_effect=select_input):
                paths, access = dnp_pileup._scan_inputs(bams, samples, self.bed, self.scratch, "samtools",
                                                        dnp_pileup.Cancellation(), document)
                self.assertEqual(document["selection_worker_limit"], limit)
                self.assertEqual(access, "private-target-scan")
                self.assertEqual([p.read_bytes() for p in paths], [p.read_bytes() for p in bams])
                self.assertEqual([s["selected_bytes"] for s in samples], [p.stat().st_size for p in bams])
                self.assertEqual([sorted(visits[i:i + limit]) for i in range(0, 5, limit)],
                                 [list(range(i, min(i + limit, 5))) for i in range(0, 5, limit)])
                for path in paths:
                    path.unlink()

    def test_failed_selection_waits_for_peer_then_discards_pair_without_starting_next(self):
        bams = self.samples([False] * 4)
        samples = [{"sample_id": str(i), "alignment_index": {}} for i in range(4)]
        document = {"index_worker_limit": 2}
        start = threading.Barrier(2, timeout=5)
        failed = threading.Event()
        visits = []

        def select_input(_bam, _index, _bed, target, _tool, _cancel, _document, sample_id):
            visits.append(sample_id)
            start.wait()
            if sample_id == "0":
                target.write_bytes(b"partial")
                failed.set()
                raise dnp_pileup.PileupError("selection failed")
            self.assertTrue(failed.wait(5))
            target.write_bytes(b"peer")
            return 4

        with patch.object(dnp_pileup, "can_select_for_scan", return_value=True), \
                patch.object(dnp_pileup, "select_for_scan", side_effect=select_input):
            paths, access = dnp_pileup._scan_inputs(bams, samples, self.bed, self.scratch, "samtools",
                                                    dnp_pileup.Cancellation(), document)
        self.assertEqual(sorted(visits), ["0", "1"])
        self.assertEqual(document["selection_fallback"], "selection failed")
        self.assertEqual((paths, access), (bams, "sequential-scan"))
        self.assert_no_intermediates()

    def test_target_scan_failure_discards_all_private_files_and_rescans_every_original(self):
        first, second = self.samples([True, False])
        self.bed.write_text('chr1\t0\t10\nchr2\t0\t10\n')
        for preparation_error, code, fallback_fails in (('SCAN_FAIL', 13, False), ('SCAN_FAIL', 13, True),
                                                        ('SCAN_OMIT_INDEX', 0, False)):
            with self.subTest(error=preparation_error, fallback_fails=fallback_fails), patch.dict(
                    os.environ, {preparation_error: str(second), 'MPILEUP_FAIL': '1' if fallback_fails else ''}):
                budget = {'mode': 'auto', 'workers': 2}
                if fallback_fails:
                    with self.assertRaises(dnp_pileup.PileupError):
                        self.generate(budget)
                    self.assert_no_intermediates()
                else:
                    self.generate(budget)
                    self.assertEqual(self.output.read_bytes(), b'pileup\nreads-0|reads-1')
                    self.assertEqual(list(self.scratch.iterdir()), [self.output])
                    self.output.unlink()
                result = json.loads(self.metadata.read_text())
                self.assertEqual(result['status'], 'failed' if fallback_fails else 'succeeded')
                self.assertTrue(result['preparation_error'])
                self.assertEqual(result['index_access'], 'sequential-scan')
                self.assertEqual(result['parallel']['reason'], 'target-index-unavailable')
                self.assertEqual(result['parallel']['planned_workers'], 2)
                self.assertEqual(result['parallel']['workers'], 1)
                scans = [p for p in result['processes'] if p['stage'] == 'scan-targets']
                self.assertEqual([p['returncode'] for p in scans], [0, code])
                joint = [c for c in self.commands() if c['stage'] == 'mpileup']
                self.assertEqual(len(joint), 1)
                self.assertEqual(joint[0]['inputs'], [str(first), str(second)])
                self.assertNotIn('-r', joint[0]['args'])
                self.metadata.unlink()
                self.log.unlink()

    def test_sequential_mpileup_failure_reaps_child(self):
        self.samples([True])
        os.environ['MPILEUP_FAIL'] = '1'
        with self.assertRaises(dnp_pileup.PileupError):
            self.generate()
        self.assertEqual(json.loads(self.metadata.read_text())['status'], 'failed')
        self.assert_no_intermediates()
        for command in self.commands():
            with self.assertRaises(ProcessLookupError):
                os.kill(command['pid'], 0)

    def test_single_child_is_cancelled_and_reaped_when_pidfds_are_unavailable(self):
        ready = self.root / "ready"
        cancellation = dnp_pileup.Cancellation()
        check = cancellation.check

        def cancel_running_child():
            if ready.exists():
                cancellation.receive(signal.SIGTERM, None)
            check()

        command = [sys.executable, "-c", "import pathlib,sys,time; pathlib.Path(sys.argv[1]).touch(); time.sleep(5)",
                   str(ready)]
        record = {"stage": "header"}
        with patch.object(os, "pidfd_open", side_effect=OSError, create=True) as unavailable, \
                patch.object(cancellation, "check", side_effect=cancel_running_child), \
                self.assertRaises(dnp_pileup.Cancelled):
            dnp_pileup._tracked_execute(command, subprocess.DEVNULL, cancellation, {"processes": []}, record)
        unavailable.assert_called_once_with(record["pid"])
        self.assertEqual(record["outcome"], "cancelled")
        self.assertNotEqual(record["returncode"], 0)
        with self.assertRaises(ProcessLookupError):
            os.kill(record["pid"], 0)

    def test_group_cancellation_reaps_partial_target_scan_and_removes_owned_files(self):
        self.samples([True, False])
        self.bed.write_text('chr1\t0\t10\nchr2\t0\t10\n')
        os.environ['SCAN_SLEEP'] = '1'
        budget = self.root / 'budget.json'
        budget.write_text(json.dumps({'mode': 'auto', 'workers': 2}))
        arguments = [sys.executable, str(Path(dnp_pileup.__file__)), '--bamlist', str(self.bamlist),
                     '--bed', str(self.bed), '--reference', str(self.reference), '--output', str(self.output),
                     '--scratch-dir', str(self.scratch), '--metadata', str(self.metadata), '--budget', str(budget)]
        process = subprocess.Popen(arguments, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if self.log.exists() and any('--write-index' in c['args'] for c in self.commands()):
                    break
                time.sleep(0.02)
            else:
                self.fail('Target scan did not start')
            os.killpg(process.pid, signal.SIGTERM)
            _, stderr = process.communicate(timeout=5)
            self.assertEqual(process.returncode, 143, stderr.decode())
            self.assertEqual(json.loads(self.metadata.read_text())['status'], 'cancelled')
            self.assert_no_intermediates()
            for command in self.commands():
                with self.assertRaises(ProcessLookupError):
                    os.kill(command['pid'], 0)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()

    def test_existing_output_and_outside_scratch_are_never_overwritten(self):
        self.samples([False])
        self.output.write_bytes(b'preserve')
        with self.assertRaises(dnp_pileup.PileupError):
            self.generate()
        self.assertEqual(self.output.read_bytes(), b'preserve')
        self.output = self.root / 'outside.txt'
        with self.assertRaises(dnp_pileup.PileupError):
            self.generate()
        self.assertFalse(self.output.exists())
        self.assertFalse(self.metadata.exists())

    def test_budgeted_chromosomes_preserve_order_and_bound_actual_processes(self):
        self.samples([True, True])
        self.bed.write_text('chr3\t0\t10\nchr10\t0\t10\nchr1\t0\t10\nchr2\t0\t10\n')
        release = self.root / 'release-chr2'
        os.environ['MPILEUP_RELEASE_FILE'] = str(release)
        finish_record = dnp_pileup._finish_record

        def observe_completion(record, process, started, cancellation):
            finish_record(record, process, started, cancellation)
            if record.get('contig') == 'chr1' and record['returncode'] == 0:
                release.touch()

        # Completion timestamps record when the parent polls a child. Hold chr2
        # until chr1 has been observed; sleeps cannot guarantee this under load.
        with patch.object(dnp_pileup, '_finish_record', side_effect=observe_completion):
            result = self.generate({'mode': 'auto', 'workers': 8, 'max_workers': 2})
        self.assertEqual(result['strategy'], 'indexed-chromosomes')
        self.assertEqual(result['parallel']['workers'], 2)
        self.assertEqual(result['parallel']['observed_max_processes'], 2)
        tasks = [item for item in result['processes'] if item['stage'] == 'mpileup-chromosome']
        self.assertEqual([item['contig'] for item in tasks], ['chr2', 'chr1', 'chr10', 'chr3'])
        self.assertEqual([item['task_index'] for item in tasks], [1, 2, 3, 4])
        self.assertEqual(self.output.read_bytes(), b''.join(
            name + b':reads-0|reads-1\n' for name in (b'chr2', b'chr1', b'chr10', b'chr3')))
        self.assertLess(tasks[1]['finished_at_unix'], tasks[0]['finished_at_unix'])
        events = [(item['started_at_unix'], 1) for item in tasks]
        events += [(item['finished_at_unix'], -1) for item in tasks]
        active, maximum = 0, 0
        for _, change in sorted(events):
            active += change
            maximum = max(maximum, active)
        self.assertEqual(maximum, 2)
        self.assertTrue(all(item['outcome'] == 'succeeded' and item['returncode'] == 0 for item in tasks))
        self.assertEqual(list(self.scratch.iterdir()), [self.output])
        self.assertEqual(json.loads(self.metadata.read_text()), result)
        for item in self.commands():
            if item['stage'] == 'mpileup':
                for option in dnp_pileup.MPILEUP_OPTIONS:
                    self.assertIn(option, item['args'])
                self.assertNotIn('-B', item['args'])
                self.assertNotIn('-@', item['args'])

    def test_serial_budget_scans_originals_in_one_process_even_with_an_index(self):
        bams = self.samples([True])
        self.bed.write_text('chr1\t0\t10\nchr2\t0\t10\n')
        result = self.generate({'mode': 'serial', 'workers': 4})
        self.assertEqual(result['parallel']['workers'], 1)
        self.assertEqual(result['parallel']['observed_max_processes'], 1)
        self.assertEqual(result['index_access'], 'sequential-scan')
        self.assertEqual(result['staged_bytes'], 0)
        self.assertEqual([item['stage'] for item in self.commands()], ['view', 'mpileup'])
        self.assertEqual(self.commands()[-1]['inputs'], list(map(str, bams)))
        self.assertNotIn('-r', self.commands()[-1]['args'])
        self.assertEqual(self.output.read_bytes(), b'pileup\nreads-0')

    def test_preserves_outputs_and_empty_selections_in_serial_and_parallel(self):
        self.samples([True, True])
        self.bed.write_text('chr1\t0\t10\nchr2\t0\t10\n')
        for empty in ('', '1'):
            for workers in (1, 2):
                with self.subTest(empty=empty, workers=workers), patch.dict(os.environ, MPILEUP_EMPTY=empty):
                    result = self.generate({'mode': 'auto', 'workers': workers})
                    self.assertEqual(result['parallel']['workers'], workers)
                    expected = (b'pileup\nreads-0|reads-1' if workers == 1 else
                                b'chr2:reads-0|reads-1\nchr1:reads-0|reads-1\n')
                    self.assertEqual(self.output.read_bytes(), b'' if empty else expected)
                    self.output.unlink()
                    self.metadata.unlink()

    def test_bounds_only_large_contigs_with_clustered_targets(self):
        bam, = self.samples([True])
        sizes = {"cluster": 2_000_000, "spread": 2_000_000, "tiny": 1000}
        self.reference.with_suffix(".fa.fai").write_text(
            "".join(f"{name}\t{size}\t0\t1000\t1001\n" for name, size in sizes.items()))
        Path(str(bam) + ".header").write_text("@HD\tSO:coordinate\n" + "".join(
            f"@SQ\tSN:{name}\tLN:{size}\n" for name, size in sizes.items()))
        self.bed.write_text("tiny\t5\t10\nspread\t100\t110\ncluster\t1000040\t1000050\n"
                            "spread\t1800000\t1800004\ncluster\t50\t54\n")
        expected = "{cluster}:51-1000050"
        result = self.generate({"mode": "auto", "workers": 2})
        args = [item["args"] for item in self.commands() if item["stage"] == "mpileup"]
        self.assertCountEqual([cmd[cmd.index("-r") + 1] for cmd in args], [expected, "spread", "tiny"])
        tasks = [item for item in result["processes"] if item["stage"] == "mpileup-chromosome"]
        self.assertEqual([item["contig"] for item in tasks], list(sizes))
        self.assertEqual([item["region"] for item in tasks if "region" in item], [expected])
        self.assertGreater(result["staged_bytes"], result["samples"][0]["selected_bytes"])

    def test_depth_probe_failure_scans_prepared_targets_sequentially(self):
        paths = self.samples([True, False])
        self.bed.write_text('chr2\t0\t10\nchr1\t0\t10\n')
        with patch.object(dnp_pileup, '_probe_rows', return_value=[]) as probe:
            result = self.generate({'mode': 'auto', 'workers': 4, 'verify_depth_limit': 8000})
        self.assertEqual(result['index_access'], 'private-target-scan')
        self.assertEqual(result['parallel']['reason'], 'depth-budget')
        self.assertEqual(result['parallel']['planned_workers'], 2)
        self.assertEqual(result['parallel']['workers'], 1)
        stage_files = [item['args'][item['args'].index('-o') + 1]
                       for item in self.commands() if '--write-index' in item['args']]
        self.assertEqual(len(stage_files), len(paths))
        self.assertEqual(probe.call_args.args[0][-2:], [stage_files[0], stage_files[0] + '.csi'])
        self.assertEqual(self.commands()[-1]['inputs'], stage_files)
        self.assertNotIn('-r', self.commands()[-1]['args'])
        self.assertEqual(self.output.read_bytes(), b'pileup\nreads-0|reads-1')

    def test_cross_chromosome_overlap_risk_and_unreadable_check_scan_targets_once(self):
        self.samples([True])
        self.bed.write_text('chr2\t0\t10\nchr1\t0\t10\n')
        for count, reason in (('1', 'paired-read-overlap'), ('bad', 'overlap-check-unavailable')):
            with self.subTest(count=count), patch.dict(os.environ, DNP_PAIRED_COUNT=count):
                result = self.generate({'mode': 'auto', 'workers': 2})
                self.assertEqual(result['index_access'], 'private-target-scan')
                self.assertEqual(result['parallel']['reason'], reason)
                self.assertEqual((result['parallel']['workers'], result['parallel']['planned_workers']), (1, 2))
                commands = self.commands()
                scan, = [c['args'] for c in commands if '--write-index' in c['args']]
                target = scan[scan.index('-o') + 1]
                check, = [c['args'] for c in commands if '-c' in c['args']]
                self.assertEqual(check[-1], target)
                self.assertEqual(commands[-1]['inputs'], [target])
                self.assertNotIn('-r', commands[-1]['args'])
                self.assertEqual(self.output.read_bytes(), b'pileup\nreads-0')
                self.assertFalse(Path(target).exists())
                self.output.unlink()
                self.metadata.unlink()
                self.log.unlink()

    def test_reordered_dictionaries_fail_before_joint_pileup_with_or_without_index(self):
        bams = self.samples([True, False])
        Path(str(bams[1]) + '.header').write_text(
            '@HD\tSO:coordinate\n@SQ\tSN:chr1\tLN:1000\n@SQ\tSN:chr2\tLN:1000\n'
            '@SQ\tSN:chr10\tLN:1000\n@SQ\tSN:chr3\tLN:1000\n')
        for label, index, budget in (
            ('unbudgeted', False, None),
            ('mixed indices', False, {'mode': 'serial', 'workers': 1}),
            ('indexed', True, {'mode': 'auto', 'workers': 4}),
        ):
            with self.subTest(label=label):
                if index:
                    Path(str(bams[1]) + '.bai').write_bytes(b'index')
                with self.assertRaisesRegex(dnp_pileup.PileupError, 'Dizionari BAM incompatibili'):
                    self.generate(budget)
                self.assertEqual(json.loads(self.metadata.read_text())['status'], 'failed')
                self.assertEqual([item['args'][0:3] for item in self.commands()],
                                 [['view', '--no-PG', '-H']] * 2)
                self.assert_no_intermediates()
                self.metadata.unlink()
                self.log.unlink()

    def test_region_ambiguous_contig_uses_original_stream(self):
        bams = self.samples([True])
        Path(str(bams[0]) + '.header').write_text('@HD\tSO:coordinate\n@SQ\tSN:chr1:2\tLN:1000\n@SQ\tSN:chr2\tLN:1000\n')
        self.bed.write_text('chr1:2\t0\t10\nchr2\t0\t10\n')
        result = self.generate({'mode': 'auto', 'workers': 4})
        self.assertEqual(result['parallel']['reason'], 'ambiguous-contig')
        self.assertEqual(self.output.read_bytes(), b'pileup\nreads-0')

    def test_dot_contig_is_not_interpreted_as_samtools_special_region(self):
        bams = self.samples([True])
        Path(str(bams[0]) + '.header').write_text('@HD\tSO:coordinate\n@SQ\tSN:.\tLN:1000\n@SQ\tSN:chr2\tLN:1000\n')
        self.bed.write_text('.\t0\t10\nchr2\t0\t10\n')
        result = self.generate({'mode': 'auto', 'workers': 4})
        self.assertEqual(result['parallel']['reason'], 'ambiguous-contig')
        self.assertEqual(self.output.read_bytes(), b'pileup\nreads-0')
        self.assertTrue(all('-r' not in item['args'] for item in self.commands()))

    def test_budget_validation_rejects_invalid_values_before_claiming_outputs(self):
        for budget in ({'mode': 'invalid', 'workers': 1}, {'mode': 'auto', 'workers': True},
                       {'mode': 'auto', 'workers': 0}, {'mode': 'auto', 'workers': 1.5},
                       {'mode': 'auto', 'workers': 2, 'max_workers': -1},
                       {'mode': 'auto', 'workers': 2, 'cpu_limit': float('nan')}):
            with self.subTest(budget=budget), self.assertRaises(dnp_pileup.PileupError):
                self.generate(budget)
        self.assertFalse(self.metadata.exists())
        limited = dnp_pileup._budget({'mode': 'auto', 'workers': 10, 'cpu_limit': 2.9,
                                     'max_workers': 4, 'memory_worker_limit': 3})
        self.assertEqual(limited['workers'], 2)

    def test_index_threads_respect_the_grant_and_never_request_one_decoder(self):
        budget = dict(mode="auto", workers=1, worker_ceiling=12, cpu_limit=12, index_thread_limit=12)
        for overrides, expected in [
                ({"mode": "serial"}, 0), ({"index_thread_limit": None}, 0),
                ({"index_thread_limit": True}, 0), ({"index_thread_limit": 4.5}, 0),
                ({"worker_ceiling": None}, 0), ({"cpu_limit": 3.9}, 0),
                ({"max_workers": 2}, 0), ({"worker_ceiling": 4}, 2),
                ({"cpu_limit": 5.9}, 3), ({"index_thread_limit": 6}, 4), ({}, 4)]:
            with self.subTest(overrides=overrides):
                plan = dnp_pileup._budget({**budget, **overrides})
                limit = dnp_pileup._index_thread_limit(plan)
                self.assertEqual(dnp_pileup._index_extra_threads(limit, 1), expected)
        for slots in range(1, 33):
            for concurrent in range(1, min(2, slots) + 1):
                extra = dnp_pileup._index_extra_threads(slots, concurrent)
                self.assertIn(extra, (0, 2, 3, 4))
                self.assertLessEqual(concurrent * (extra + 2 if extra else 1), slots)

    def test_index_batches_split_threads_and_return_the_full_grant_to_an_odd_tail(self):
        from newpat_scientific.scratch import shared_input_indexes

        bams = self.samples([True, False, True])
        size = dnp_pileup._SCAN_MIN_BYTES
        for slots, concurrency, expected in [
                (4, 2, (0, 0, 2)), (5, 1, (3, 3, 3)), (6, 1, (4, 4, 4)),
                (7, 1, (4, 4, 4)), (8, 2, (2, 2, 4)), (12, 2, (4, 4, 4)),
                (None, 2, (0, 0, 0))]:
            with self.subTest(slots=slots), shared_input_indexes(self.root):
                calls = {}
                staging = self.scratch / str(slots)
                staging.mkdir()

                def execute(command, output, cancellation, document, record):
                    if record["stage"] == "header":
                        output.write(b"@HD\tVN:1.6\tSO:coordinate\n@SQ\tSN:chr1\tLN:1000\n")
                        return
                    self.assertEqual(command[:3], ["samtools", "index", "-b"])
                    extra = int(command[command.index("-@") + 1]) if "-@" in command else 0
                    self.assertEqual(record["extra_threads"], extra)
                    calls[Path(command[-1])] = extra
                    Path(command[command.index("-o") + 1]).write_bytes(b"private")

                parallel = dnp_pileup._budget(dict(mode="auto", workers=2, worker_ceiling=12,
                                                    cpu_limit=12, index_thread_limit=slots))
                doc = {"parallel": parallel}
                samples = [dict(sample_id=str(i), input_bytes=size) for i in range(len(bams))]
                with patch.object(dnp_pileup, "_tracked_execute", side_effect=execute):
                    dnp_pileup._validated_targets(bams, samples, self.bed, self.reference, staging,
                                                   "samtools", dnp_pileup.Cancellation(), doc)
                self.assertEqual(doc["index_worker_limit"], concurrency)
                self.assertEqual(doc.get("selection_worker_limit", concurrency), 2)
                self.assertEqual(tuple(calls[b] for b in bams), expected)
                self.assertEqual(parallel["workers"], 2)

    def test_header_failure_is_not_silently_replaced_by_sequential_execution(self):
        self.samples([True])
        os.environ['VIEW_FAIL'] = '1'
        with self.assertRaises(dnp_pileup.PileupError):
            self.generate({'mode': 'auto', 'workers': 2})
        self.assertEqual([item['stage'] for item in self.commands()], ['view'])
        self.assertEqual(json.loads(self.metadata.read_text())['status'], 'failed')
        self.assert_no_intermediates()

    def test_copied_stale_or_missing_external_indexes_cannot_select_reads_or_limit_workers(self):
        first, second = self.samples([True, False])
        external = Path(str(first) + '.bai')
        Path(str(first) + '.csi').write_bytes(b'corrupt external CSI')
        self.bed.write_text('chr2\t0\t10\nchr1\t0\t10\n')

        def originals():
            return {p: (p.read_bytes(), p.stat().st_mtime_ns)
                    for directory in (first.parent, second.parent) for p in directory.iterdir()}

        for timestamp in (1, first.stat().st_mtime_ns + 2_000_000_000):
            with self.subTest(index_mtime_ns=timestamp):
                os.utime(external, ns=(timestamp, timestamp))
                before = originals()
                result = self.generate({'mode': 'auto', 'workers': 8, 'cpu_limit': 2.5,
                                        'memory_worker_limit': 3})
                self.assertEqual(result['index_access'], 'private-target-index')
                self.assertEqual(result['parallel']['planned_workers'], 2)
                self.assertEqual(result['parallel']['workers'], 2)
                commands = self.commands()
                self.assertNotIn('index', [item['stage'] for item in commands])
                scans = [item['args'] for item in commands if '--write-index' in item['args']]
                self.assertEqual([cmd[-1] for cmd in scans], [str(first), str(second)])
                private = [cmd[cmd.index('-o') + 1] for cmd in scans]
                self.assertEqual(len(set(private)), 2)
                for cmd, output in zip(scans, private, strict=True):
                    self.assertTrue(Path(output).is_relative_to(self.scratch))
                    self.assertEqual(cmd[cmd.index('-L') + 1], str(self.bed))
                    self.assertNotIn('-M', cmd)
                regional = [item for item in commands if '-r' in item['args']]
                self.assertEqual(len(regional), 2)
                self.assertTrue(all(item['inputs'] == private for item in regional))
                self.assertEqual(self.output.read_bytes(), b'chr2:reads-0|reads-1\nchr1:reads-0|reads-1\n')
                self.assertEqual(originals(), before)
            self.output.unlink()
            self.metadata.unlink()
            self.log.unlink()

    def test_parallel_task_failure_reaps_siblings_and_never_commits_output(self):
        self.samples([True])
        self.bed.write_text('chr1\t0\t10\nchr2\t0\t10\n')
        os.environ.update(MPILEUP_FAIL_CONTIG='chr2', MPILEUP_DELAYS=json.dumps({'chr1': 60}))
        started = time.monotonic()
        with self.assertRaises(dnp_pileup.PileupError):
            self.generate({'mode': 'auto', 'workers': 2})
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(json.loads(self.metadata.read_text())['status'], 'failed')
        self.assert_no_intermediates()
        for item in self.commands():
            with self.assertRaises(ProcessLookupError):
                os.kill(item['pid'], 0)

    def test_completed_and_partial_chromosomes_are_discarded_together_on_late_failure(self):
        self.samples([False])
        self.bed.write_text('chr1\t0\t10\nchr2\t0\t10\nchr10\t0\t10\n')
        with patch.dict(os.environ, MPILEUP_FAIL_CONTIG='chr10'), self.assertRaises(dnp_pileup.PileupError):
            self.generate({'mode': 'auto', 'workers': 2})
        result = json.loads(self.metadata.read_text())
        tasks = [p for p in result['processes'] if p['stage'] == 'mpileup-chromosome']
        self.assertIn('succeeded', [p['outcome'] for p in tasks])
        self.assertEqual([(p['contig'], p['returncode']) for p in tasks if p['outcome'] == 'failed'], [('chr10', 19)])
        self.assertEqual(result['status'], 'failed')
        self.assert_no_intermediates()

    def test_serial_scan_cancellation_discards_output_and_reaps_child(self):
        self.check_chromosome_cancellation(1)

    def test_parallel_cancellation_reaps_all_children_and_records_partial_evidence(self):
        self.check_chromosome_cancellation(2)

    def check_chromosome_cancellation(self, workers):
        self.samples([True])
        self.bed.write_text('chr1\t0\t10\nchr2\t0\t10\n')
        os.environ['MPILEUP_SLEEP'] = '1'
        budget = self.root / 'budget.json'
        budget.write_text(json.dumps({'mode': 'auto', 'workers': workers}))
        arguments = [sys.executable, str(Path(dnp_pileup.__file__)), '--bamlist', str(self.bamlist),
                     '--bed', str(self.bed), '--reference', str(self.reference), '--output', str(self.output),
                     '--scratch-dir', str(self.scratch), '--metadata', str(self.metadata), '--budget', str(budget)]
        process = subprocess.Popen(arguments, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if self.log.exists() and sum(item['stage'] == 'mpileup' for item in self.commands()) == workers:
                    break
                time.sleep(0.02)
            else:
                self.fail('Parallel children did not start')
            process.send_signal(signal.SIGTERM)
            _, stderr = process.communicate(timeout=5)
            self.assertEqual(process.returncode, 143, stderr.decode())
            result = json.loads(self.metadata.read_text())
            self.assertEqual(result['status'], 'cancelled')
            self.assertEqual(result['parallel']['observed_max_processes'], workers)
            tasks = [item for item in result['processes'] if item['stage'].startswith('mpileup')]
            self.assertEqual(len(tasks), workers)
            self.assertTrue(all(item['outcome'] == 'cancelled' for item in tasks))
            self.assert_no_intermediates()
            for item in self.commands():
                with self.assertRaises(ProcessLookupError):
                    os.kill(item['pid'], 0)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()


@unittest.skipUnless(sys.platform == "linux" and shutil.which("samtools") and shutil.which("prlimit"),
                     "requires Linux, samtools and prlimit")
class ManagedSelectionTests(unittest.TestCase):
    def test_parallel_selection_matches_each_original_bam_with_private_indexes(self):
        from newpat_scientific.scratch import shared_input_indexes

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        reference = root / "ref.fa"
        reference.write_text(">chr1\n" + "ACGT" * 250 + "\n")
        subprocess.run(["samtools", "faidx", str(reference)], check=True)
        bed = root / "panel.bed"
        bed.write_text("chr1\t48\t53\n")
        bams = []
        # Uncompressed, off-panel auxiliary data exercise the real 16 MiB
        # threshold while keeping the selected subset and the oracle tiny.
        for number in (1, 2):
            sam = root / f"sample{number}.sam"
            with sam.open("w") as stream:
                stream.write("@HD\tVN:1.6\tSO:coordinate\n@SQ\tSN:chr1\tLN:1000\n")
                stream.write(f"hit{number}\t0\tchr1\t20\t60\t80M\t*\t0\t0\t{'TACG' * 20}\t{'I' * 80}\n")
                padding = "A" * 4096
                for i in range(4096):
                    stream.write(f"off{i}\t0\tchr1\t700\t60\t4M\t*\t0\t0\tTACG\tIIII\tZZ:Z:{padding}\n")
            bam = sam.with_suffix(".bam")
            subprocess.run(["samtools", "view", "-u", "-o", str(bam), str(sam)], check=True)
            sam.unlink()
            self.assertGreater(bam.stat().st_size, 16 * 1024**2)
            Path(str(bam) + ".bai").write_bytes(b"stale")
            bams.append(bam)
        listing = root / "inputs.txt"
        listing.write_text("".join(f"{bam}\n" for bam in bams))
        with shared_input_indexes(root):
            for workers in (2, 1):
                output = root / f"pileups-{workers}"
                details = dnp_pileup.generate_pileup(
                    listing, bed, reference, output, root, root / f"metadata-{workers}.json",
                    budget={"mode": "auto" if workers == 2 else "serial", "workers": 2,
                            "cpu_limit": 8, "worker_ceiling": 8, "index_thread_limit": 8}, per_sample=True)
                builds = [item for item in details["processes"] if item["stage"] == "alignment-index"]
                self.assertEqual([item["extra_threads"] for item in builds], [2, 2] if workers == 2 else [])
                self.assertEqual(details["index_access"], "private-target-scan")
                self.assertGreaterEqual(details["alignment_index_seconds"], 0)
                self.assertLessEqual(details["alignment_index_seconds"], details["elapsed_seconds"])
                for build in builds:
                    self.assertLessEqual(build["elapsed_seconds"], details["alignment_index_seconds"])
                self.assertEqual(details["selection_worker_limit"], workers)
                self.assertEqual(details["parallel"]["workers"], workers)
                for i, bam in enumerate(bams, 1):
                    sample = details["samples"][i - 1]
                    self.assertEqual(sample["alignment_index"]["action"], "generated" if workers == 2 else "reused")
                    expected = subprocess.check_output(["samtools", "mpileup", "-l", str(bed), "-f",
                                                        str(reference), *details["mpileup_options"], str(bam)])
                    self.assertIn(f"hit{i}".encode(), expected)
                    self.assertEqual((output / f"sample-{i:04d}.pileup").read_bytes(), expected)
                    self.assertEqual(Path(str(bam) + ".bai").read_bytes(), b"stale")


if __name__ == '__main__':
    unittest.main()
