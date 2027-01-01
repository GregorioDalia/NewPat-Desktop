"""Exercise bounded SNP worker processes, state ownership and descendant cleanup."""

import errno
import gzip
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest.mock import Mock, call, patch

from newpat_scientific.executor import _atomic_json, _Cancellation, execute_plan
from newpat_scientific.parallel import THREAD_LIMITS
from newpat_scientific.scratch import existing_alignment_index, prepare_alignment_index, shared_input_indexes
from newpat_scientific.snp_parallel import (
    _indexed_observations, _kill_group, _ProbeWindow, _query_budget, _sample_estimate, execute_independent_snp_steps,
)


FAKE_R = r'''
import json, os, pathlib, signal, subprocess, sys, time
args = sys.argv[1:]
if args[0] == "-e":
    assert "memory_mib=m, workload_observed=observed" in args[1]
    tasks = int(args[-2])
    estimate = None if args[-1] == "unknown" else int(args[-1])
    capacity = int(os.environ.get("SNP_FIXTURE_MEMORY_MIB", 16384))
    slots = max(1, capacity // estimate) if estimate else 1
    cap = int(os.environ.get("NEWPAT_MAX_WORKERS") or tasks)
    print(json.dumps({"mode":"auto", "max_workers":cap, "workers":min(tasks,cap,slots),
                      "tasks":tasks, "memory_budget_mib":capacity+60, "coordinator_rss_mib":60,
                      "memory_per_worker_mib":estimate, "reason":"controlled-test-budget"}))
    raise SystemExit(0)
if pathlib.Path(args[0]).name == "contamination.R":
    selected, output = pathlib.Path(args[2]), pathlib.Path(args[3])
    (output / "scientific-settings.json").write_bytes(pathlib.Path(os.environ["NEWPAT_SCIENTIFIC_SETTINGS"]).read_bytes())
    names = [source.stem for source in sorted(selected.iterdir())]
    for name in names:
        (output / ("contamination_" + name + ".txt")).write_text("chr\tpos\tcontamination\nchr1\t10\t0.01\n")
    (output / "contamination_summary.txt").write_text("individuo\tinformative_sites\tmean_contamination\tsd_contamination\n" +
        "".join(name + "\t1\t0.01\tNA\n" for name in names))
    raise SystemExit(0)
work = pathlib.Path.cwd()
(work / "observed-environment.json").write_text(json.dumps(dict(os.environ)))
mode = os.environ.get("SNP_FIXTURE_MODE", "normal")
if mode != "normal":
    child = subprocess.Popen([sys.executable, "-c", "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(120)"])
    (work / "descendant.pid").write_text(str(child.pid))
    if mode == "fail" and "snp0" in str(work):
        time.sleep(.4)
        raise SystemExit(17)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(120)
# Keep the first parallel jobs alive until the scheduler has actually admitted
# their peers. Interpreter startup can easily exceed a fixed sleep on a busy host.
# An exclusive job retains its own inner budget and must finish before this group.
peers = int(os.environ.get("SNP_FIXTURE_MIN_PARALLEL", "0"))
if peers and os.environ.get("NEWPAT_PARALLEL_CHILD") == "1":
    (work / "parallel-ready").touch()
    deadline = time.monotonic() + 10
    while len(list(work.parents[1].glob("*/work/parallel-ready"))) < peers:
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Expected {peers} concurrent SNP workers")
        time.sleep(.01)
out = pathlib.Path(args[args.index("--out")+1])
(out.parent / "scientific-settings.json").write_bytes(pathlib.Path(os.environ["NEWPAT_SCIENTIFIC_SETTINGS"]).read_bytes())
out.write_text("chr\tpos\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\tratio\tGL0\tGL1\tGL2\tGT\treads_discarded_for_indels\tratio_reads_discarded_for_indels\tcombined_bases\tcombined_counts\n"
               "chr1\t10\tA\tG\t1\t1\t0\t2\t0.5\t-9.21\t-1.386\t-9.21\t0/1\t0\t0\tA-G\t1-1\n")
summary = out.parent / "summary"
summary.mkdir()
(summary / "SNPcall_AllGenotypes.txt").write_text("chr\tpos\tREF\tALT\tGT_sample_0001\nchr1\t10\tA\tG\t0/1\n")
(summary / "resources.tsv").write_text("sample\tseconds\tresident_MB_start\tresident_MB_end\nsample_0001\t1\t10\t11\n")
(summary / "Unassigned_genotypes.pdf").write_bytes(b"%PDF-fixture\n")
plots = out.parent / "plots/sample_0001"
plots.mkdir(parents=True)
for name in ("N_genotypes", "Ref_read_count", "Alt_read_count", "Other_read_count"):
    (plots / f"sample_0001_{name}.pdf").write_bytes(b"%PDF-fixture\n")
'''


@unittest.skipUnless(os.name == "posix", "Scientific batch execution runs inside Linux")
class SnpParallelTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="newpat-snp-batch-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        executable = self.bin / "Rscript"
        executable.write_text(f"#!{sys.executable}\n" + textwrap.dedent(FAKE_R), encoding="utf-8")
        executable.chmod(0o755)
        self.script = self.root / "SNPcall.R"
        self.script.write_text("# fixture executable is supplied by PATH\n")
        panel = self.root / "panel.tsv"
        panel.write_text("chr\tpos\tref\talt\nchr1\t10\tA\tG\n")
        self.plan = {"schema_version": 1, "samples": [], "steps": []}
        for index in range(3):
            pileup = self.root / f"sample{index}.pileup"
            pileup.write_text("chr1\t10\tA\t2\t.G\tII\tread1,read2\n")
            self.plan["samples"].append({"id": f"sample{index}", "kind": "snp-pileup", "path": str(pileup)})
            self.plan["steps"].append({"id": f"snp{index}", "workflow": "snp-call",
                "inputs": {"sample": f"sample{index}", "panel": str(panel), "reference": None},
                "parameters": {"mode": "pileup"}})
        self.environment = {"PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
                            "NEWPAT_PARALLEL_CHILD": "", "NEWPAT_EXECUTION_MODE": "auto", "NEWPAT_MAX_WORKERS": ""}

    def execute(self, run, **environment):
        with patch.dict(os.environ, {**self.environment, **environment}), \
                patch("newpat_scientific.snp_summary.finalize_snp_summaries", return_value=[]):
            return execute_plan(self.plan, run_dir=run, script_paths={"snp-call": self.script})

    def table_values(self, state, run):
        return {record["id"]: (run / record["artifacts"]["snp-tables"][0]["path"]).read_bytes()
                for record in state["steps"]}

    def test_three_samples_auto_and_manual_two_equal_serial_without_nested_workers(self):
        serial_dir = self.root / "serial"
        serial = self.execute(serial_dir, NEWPAT_EXECUTION_MODE="serial")
        self.assertEqual(serial["status"], "succeeded", serial)
        expected = self.table_values(serial, serial_dir)
        self.assertFalse((serial_dir / "parallel/snp").exists())
        for mode, cap, expected_workers in (("auto", "", 3), ("manual", "2", 2)):
            run = self.root / mode
            state = self.execute(run, NEWPAT_MAX_WORKERS=cap, SNP_FIXTURE_MIN_PARALLEL=str(expected_workers))
            self.assertEqual(state["status"], "succeeded", state)
            self.assertEqual(expected, self.table_values(state, run))
            self.assertEqual(state, json.loads((run / "workflow-state.json").read_text()))
            self.assertEqual(state["snp_parallel"]["workers"], expected_workers)
            events = [json.loads(line) for file in (run / "parallel/snp").glob("worker-*.jsonl")
                      for line in file.read_text().splitlines()]
            intervals = sorted((row["observed_at_unix"], 1 if row["event"] == "task-start" else -1)
                               for row in events if row["event"] in {"task-start", "task-end"})
            active = maximum = 0
            for _timestamp, change in intervals:
                active += change
                maximum = max(maximum, active)
            self.assertEqual(active, 0)
            self.assertEqual(maximum, expected_workers)
            for record in state["steps"]:
                observed = json.loads((run / record["work_dir"] / "observed-environment.json").read_text())
                self.assertEqual(observed["NEWPAT_PARALLEL_CHILD"], "1")
                self.assertEqual(observed["NEWPAT_MAX_WORKERS"], "1")
                self.assertTrue(all(observed[key] == "1" for key in THREAD_LIMITS))
                worker_state = json.loads((run / "parallel/snp" / f"state-{record['id']}.json").read_text())
                self.assertEqual(record, worker_state)

    def test_mixed_costs_limit_the_active_sum_and_keep_small_samples_parallel(self):
        run = self.root / "low-memory"
        # The fake R budget enforces the passed MiB, a CPU cap of 3 would
        # otherwise admit three samples. Changing input size affects admission.
        pileup = Path(self.plan["samples"][2]["path"])
        with pileup.open("a") as stream:
            for position in range(11, 8211):
                read_name = f"read{position:06d}" + "x" * 230
                stream.write(f"chr1\t{position}\tA\t1\t.\tI\t{read_name}\n")
        state = self.execute(run, NEWPAT_MAX_WORKERS="3", SNP_FIXTURE_MEMORY_MIB="3200", SNP_FIXTURE_MIN_PARALLEL="2")
        self.assertEqual(state["status"], "succeeded", state)
        self.assertEqual(state["snp_parallel"]["workers"], 2)
        directory = run / "parallel/snp"
        estimates = json.loads((directory / "sample-estimates.json").read_text())
        self.assertGreater(estimates["snp2"]["memory_mib"], 1600)
        self.assertLess(estimates["snp0"]["memory_mib"], 1000)
        active = self.active_sets(directory)
        self.assertIn({1, 2}, active)
        for tasks in active:
            self.assertLessEqual(sum(estimates[f"snp{i-1}"]["charge_mib"] for i in tasks), 3200)

    @staticmethod
    def active_sets(directory):
        events = [json.loads(line) for path in directory.glob("worker-*.jsonl")
                  for line in path.read_text().splitlines()]
        intervals = sorted((event["observed_at_unix"], event["event"] == "task-start", event["task_index"])
                           for event in events if event["event"] in {"task-start", "task-end"})
        active = set()
        observed = []
        for _, started, index in intervals:
            if started:
                active.add(index)
            else:
                active.remove(index)
            if active:
                observed.append(active.copy())
        return observed

    def test_later_small_jobs_fill_capacity_without_overlapping_two_heavy_jobs(self):
        sizes = [1400, 1400, 400, 400, 400]
        for index in (3, 4):
            self.plan["steps"].append({**self.plan["steps"][2], "id": f"snp{index}"})
        def estimate(step, source, directory, probe, *, admission_indexes):
            return sizes[int(step["id"][-1])] * 1024**2, {"basis": "fixture"}
        run = self.root / "weighted"
        with patch("newpat_scientific.snp_parallel._sample_estimate", side_effect=estimate):
            state = self.execute(run, NEWPAT_MAX_WORKERS="4", SNP_FIXTURE_MEMORY_MIB="1900", SNP_FIXTURE_MIN_PARALLEL="2")
        self.assertEqual(state["status"], "succeeded", state)
        self.assertEqual(state["snp_parallel"]["workers"], 3)
        observed = self.active_sets(run / "parallel/snp")
        self.assertTrue(any(1 in jobs and any(i > 2 for i in jobs) for jobs in observed))
        self.assertTrue(all(sum(sizes[i - 1] for i in jobs) <= 1900 for jobs in observed))
        self.assertEqual([step["id"] for step in state["steps"]], [f"snp{i}" for i in range(len(sizes))])

    def test_unknown_first_preserves_inner_budget_and_runs_apart_from_two_small_samples(self):
        run = self.root / "heterogeneous"
        def estimate(step, source, directory, probe, *, admission_indexes):
            size = None if step["id"] == "snp0" else 800 * 1024**2
            return size, {"basis": "fixture"}
        with patch("newpat_scientific.snp_parallel._sample_estimate", side_effect=estimate):
            state = self.execute(run, NEWPAT_MAX_WORKERS="3", SNP_FIXTURE_MEMORY_MIB="2200", SNP_FIXTURE_MIN_PARALLEL="2")
        self.assertEqual(state["status"], "succeeded", state)
        self.assertEqual(state["snp_parallel"]["workers"], 2)
        directory = run / "parallel/snp"
        observed = self.active_sets(directory)
        self.assertIn({1}, observed)
        self.assertIn({2, 3}, observed)
        self.assertTrue(all(1 not in tasks or len(tasks) == 1 for tasks in observed))
        self.assertEqual([s["id"] for s in state["steps"]], ["snp0", "snp1", "snp2"])
        for index, record in enumerate(state["steps"]):
            env = json.loads((run / record["work_dir"] / "observed-environment.json").read_text())
            self.assertEqual(env["NEWPAT_PARALLEL_CHILD"], "" if index == 0 else "1")
            self.assertEqual(env["NEWPAT_MAX_WORKERS"], "3" if index == 0 else "1")

    def test_bam_estimate_uses_decompressed_records_or_bounded_depth_then_real_panel_count(self):
        reference = self.root / "reference.fa"
        Path(str(reference) + ".fai").write_text("chr1\t5000\t0\t5000\t5001\n")
        source = self.root / "reads.bam"
        source.write_bytes(gzip.compress(b"BAM\1" + bytes(396)))
        step = {**self.plan["steps"][0], "inputs": {**self.plan["steps"][0]["inputs"],
                "reference": str(reference)}, "parameters": {"mode": "bam"}}
        size, observation = _sample_estimate(step, source, self.root, _Cancellation())
        self.assertGreater(size, 0)
        self.assertEqual(observation["observations"], 3 * (400 // 36))
        self.assertEqual(observation["largest_target_contig"], 5000)
        # A highly compressible large workload is not admitted as a small BAM.
        source.write_bytes(gzip.compress(b"BAM\1" + bytes(1024 * 1024)))
        with patch("newpat_scientific.executor._run_process", return_value=1):
            self.assertIsNone(_sample_estimate(step, source, self.root, _Cancellation())[0])
        step["parameters"]["scientific_settings"] = {"max_depth": 200}
        _, bounded = _sample_estimate(step, source, self.root, _Cancellation())
        self.assertEqual((bounded["basis"], bounded["observations"]), ("configured-bam-depth", 600))
        step["parameters"].pop("scientific_settings")
        def count(command, directory, path, cancellation):
            if "-H" in command:
                self.assertEqual(command[:5], ["samtools", "view", "--no-PG", "-H", "-o"])
                Path(command[-2]).write_text("@HD\tSO:coordinate\n@SQ\tSN:chr1\tLN:5000\n")
                self.assertEqual(command[-1], str(source))
            elif "--write-index" in command:
                self.assertNotIn("-M", command)
                self.assertEqual(command[-1], str(source))
                target = Path(command[command.index("-o") + 1])
                self.assertTrue(target.is_relative_to(directory))
                target.write_bytes(b"selected")
                Path(str(target) + ".csi").write_bytes(b"private")
            else:
                self.assertEqual(command[:6], ["samtools", "bedcov", "-g", "0x704", "-c", "--max-depth"])
                self.assertEqual(command[-4], "-X")
                self.assertEqual(Path(command[-3]).read_text(), "chr1\t8\t11\n")
                self.assertEqual(Path(command[-2]).read_bytes(), b"selected")
                self.assertEqual(Path(command[-1]).read_bytes(), b"private")
                path.write_text("chr1\t8\t11\t31\t12\n")
            return 0

        index = source.with_suffix(".bai")
        for timestamp in (None, 1, source.stat().st_mtime_ns + 2_000_000_000):
            with self.subTest(timestamp=timestamp):
                directory = self.root / str(timestamp)
                directory.mkdir()
                if timestamp is not None:
                    index.write_bytes(b"stale content")
                    os.utime(index, ns=(timestamp, timestamp))
                with patch("newpat_scientific.executor._run_process", side_effect=count):
                    _, counted = _sample_estimate(step, source, directory, _Cancellation())
                self.assertEqual((counted["basis"], counted["observations"]), ("indexed-window-coverage", 31))
                self.assertEqual((counted["index_access"], counted["peak_depth_bound"]), ("private-target-index", 12))
                self.assertFalse(any(directory.glob(".coverage-targets-*")))
        panel = Path(step["inputs"]["panel"])
        panel.write_text("chr\tpos\tref\talt\n" + "".join(f"chr1\t{i}\tA\tG\n" for i in range(10, 2059)))
        with patch("newpat_scientific.executor._run_process") as probe:
            self.assertIsNone(_sample_estimate(step, source, self.root, _Cancellation())[0])
            probe.assert_not_called()

    def test_unusable_bam_header_or_probe_io_reverts_to_normal_calling(self):
        reference = self.root / "ref.fa"
        Path(str(reference) + ".fai").write_text("chr1\t50\t0\t50\t51\n")
        path = self.root / "large.bam"
        with path.open("wb") as handle:
            handle.truncate(2 * 1024 * 1024)
        path.with_suffix(".bai").touch()
        steps = [{**step, "inputs": {**step["inputs"], "reference": str(reference)},
                  "parameters": {"mode": "bam"}} for step in self.plan["steps"]]
        source = {step["inputs"]["sample"]: str(path) for step in steps}
        from newpat_scientific.executor import _run_process
        for case in ("header-length", "unsorted", "selection-failed", "selection-incomplete", "empty-index",
                     "samtools-error", "wrong-region", "io"):
            with self.subTest(case=case):
                directory = self.root / case
                directory.mkdir()

                def run(command, work, log, cancellation):
                    if command[0] == "Rscript":
                        return _run_process(command, work, log, cancellation)
                    if case == "io":
                        raise OSError("temporary input error")
                    if "-H" in command:
                        header = "@HD\tSO:" + ("unsorted" if case == "unsorted" else "coordinate")
                        length = 51 if case == "header-length" else 50
                        Path(command[-2]).write_text(header + f"\n@SQ\tSN:chr1\tLN:{length}\n")
                    elif "--write-index" in command:
                        target = Path(command[command.index("-o") + 1])
                        target.write_bytes(b"selected")
                        if case == "selection-failed":
                            return 1
                        if case != "selection-incomplete":
                            Path(str(target) + ".csi").write_bytes(b"" if case == "empty-index" else b"private")
                    elif case == "samtools-error":
                        return 1
                    else:
                        log.write_text("chr1\t9\t12\t10\t4\n")
                    return 0

                with patch.dict(os.environ, self.environment), patch(
                        "newpat_scientific.executor._run_process", side_effect=run):
                    result, _ = _query_budget(steps, source, directory, _Cancellation())
                self.assertEqual(result["workers"], 1)
                estimates = json.loads((directory / "sample-estimates.json").read_text())
                self.assertIsNone(estimates["snp0"]["memory_mib"])
                self.assertFalse(any(directory.glob(".coverage-targets-*")))

    @unittest.skipUnless(shutil.which("samtools"), "requires real samtools")
    def test_real_indexed_projection_counts_overlaps_indels_skips_and_flagged_reads(self):
        sam = self.root / "reads.sam"
        source = self.root / "reads.bam"
        header = "@HD\tVN:1.6\tSO:coordinate\n@SQ\tSN:chr1\tLN:10000\n"
        sam.write_text(header + "".join(
            f"read{i}\t{flag}\tchr1\t10\t60\t{cigar}\t*\t0\t0\t{'A' * length}\t{'I' * length}\n"
            for i, (flag, cigar, length) in enumerate(((0, "4M2D4M", 8), (0, "3M4N3M", 6),
                                                       (0, "2M3I3M", 8), (1024, "5M", 5)))))
        subprocess.run(["samtools", "view", "-b", "-o", str(source), str(sam)], check=True)
        # A newer, fully readable index for the empty BAM hides all four records.
        empty_sam = self.root / "empty.sam"
        empty_sam.write_text(header)
        empty = self.root / "empty.bam"
        subprocess.run(["samtools", "view", "-b", "-o", str(empty), str(empty_sam)], check=True)
        index = Path(str(source) + ".bai")
        subprocess.run(["samtools", "index", "-o", str(index), str(empty)], check=True)
        newer = source.stat().st_mtime_ns + 2_000_000_000
        os.utime(index, ns=(newer, newer))
        before = index.read_bytes(), index.stat().st_mtime_ns
        bed = self.root / "direct.bed"
        bed.write_text("chr1\t11\t15\n")
        external = subprocess.run(["samtools", "bedcov", "-g", "0x704", "-c", "-X", str(bed),
                                   str(source), str(index)], check=True, capture_output=True, text=True)
        self.assertEqual(external.stdout.split()[-2:], ["0", "0"])
        positions = [("chr1", 13), ("chr1", 14)] + [("chr1", i) for i in range(30, 1030)]
        self.assertEqual(_indexed_observations(source, positions, {"chr1": 10000}, self.root,
                                               "sparse", _ProbeWindow(_Cancellation())), ((22, 4), "measured"))
        with shared_input_indexes(self.root):
            prepared = {}
            self.assertEqual(_indexed_observations(source, positions, {"chr1": 10000}, self.root, "admit",
                                                   _ProbeWindow(_Cancellation()), admission_indexes=prepared),
                             ((22, 4), "measured"))
            self.assertEqual(prepared["admit"]["action"], "generated")
            self.assertFalse((self.root / "coverage-admit-selection.log").exists())
            reused = prepare_alignment_index(source, {"chr1": 10000}, lambda args: self.fail("duplicate indexing"))
            self.assertEqual((reused["action"], reused["path"]), ("reused", prepared["admit"]["path"]))
            with existing_alignment_index(source) as private:
                self.assertIsNotNone(private)
                self.assertEqual(_indexed_observations(source, positions, {"chr1": 10000}, self.root,
                                                       "cached", _ProbeWindow(_Cancellation()), source_index=private),
                                 ((22, 4), "measured"))
            self.assertEqual((self.root / "coverage-cached.tsv").read_bytes(),
                             (self.root / "coverage-sparse.tsv").read_bytes())
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before)
        self.assertFalse(any(self.root.glob(".coverage-targets-*")))

        sam.write_text(header + "".join(
            f"high{i}\t0\tchr1\t10\t60\t10M\t*\t0\t0\tAAAAAAAAAA\tIIIIIIIIII\n"
            for i in range(2100)))
        subprocess.run(["samtools", "view", "-b", "-o", str(source), str(sam)], check=True)
        subprocess.run(["samtools", "index", str(source)], check=True)
        self.assertEqual(_indexed_observations(source, positions[:1], {"chr1": 10000}, self.root,
                                                "saturated", _ProbeWindow(_Cancellation())), (None, "coverage-outside-qualified-range"))

    @unittest.skipUnless(shutil.which("samtools"), "requires real samtools")
    def test_sample_probe_reuses_private_bai_csi_and_offline_crai(self):
        def run(*args, check=True):
            return subprocess.run(["samtools", *map(str, args)], check=check, capture_output=True)

        reference = self.root / "selected.fa"
        reference.write_text(">chr1\n" + "ACGT" * 2500 + "\n")
        run("faidx", reference)
        panel = self.root / "aliases.tsv"
        panel.write_text("chr\tpos\tref\talt\n1\t13\tA\tC\n1\t14\tC\tA\n1\t300\tT\tG\n")
        step = {"id": "probe", "inputs": {"reference": str(reference), "panel": str(panel)},
                "parameters": {"mode": "bam", "scientific_settings": {"max_depth": 0}}}
        offline = {key: str(self.root / "offline" / "%s") for key in ("REF_PATH", "REF_CACHE")}
        for fmt in ("bai", "csi", "crai"):
            with self.subTest(fmt=fmt), shared_input_indexes(self.root), patch.dict(os.environ, offline):
                work = self.root / fmt
                work.mkdir()
                lengths = {"chr1": 10000}
                if fmt == "csi":
                    lengths["long"] = 2 ** 29 + 10
                header = "@HD\tVN:1.6\tSO:coordinate\n" + "".join(
                    f"@SQ\tSN:{chrom}\tLN:{length}\n" for chrom, length in lengths.items())
                sam = work / "reads.sam"
                sam.write_text(header + "".join(
                    f"r{i}\t{flag}\tchr1\t10\t60\t{cigar}\t*\t0\t0\t{'A' * length}\t{'I' * length}\n"
                    for i, (flag, cigar, length) in enumerate(((0, "4M2D4M", 8), (0, "3M4N3M", 6),
                                                                (0, "2M3I3M", 8), (1024, "5M", 5)))))
                source = work / ("reads.cram" if fmt == "crai" else "reads.bam")
                if fmt == "crai":
                    encoding = work / "unavailable.fa"
                    shutil.copyfile(reference, encoding)
                    run("faidx", encoding)
                    run("view", "-C", "-T", encoding, "--output-fmt-option", "embed_ref=0", "-o", source, sam)
                    encoding.unlink()
                    Path(str(encoding) + ".fai").unlink()
                    self.assertNotEqual(run("view", source, check=False).returncode, 0)
                else:
                    run("view", "-b", "-o", source, sam)

                def measure(route, *, admission=None):
                    directory = work / ("admission" if admission is not None else route)
                    directory.mkdir()
                    with patch("newpat_scientific.snp_parallel._small_bam_records", return_value=None):
                        estimate, evidence = _sample_estimate(step, source, directory, _ProbeWindow(_Cancellation()),
                                                              admission_indexes=admission)
                    self.assertEqual(evidence["index_access"], route)
                    self.assertEqual((evidence["observations"], evidence["peak_depth_bound"]), (22, 4))
                    self.assertEqual((directory / "coverage-probe-selection.log").exists(), route == "private-target-index")
                    return estimate, (directory / "coverage-probe.tsv").read_bytes()

                scanned = measure("private-target-index")
                indexes = {}
                self.assertEqual(measure("private-alignment-index", admission=indexes), scanned)
                self.assertEqual((indexes["probe"]["format"], indexes["probe"]["action"]), (fmt.upper(), "generated"))
                self.assertEqual(measure("private-alignment-index"), scanned)

                # Ordinary sample scheduling can prepare the same required index
                # without overlap admission, then lend it to the caller.
                directory = work / "batch"
                directory.mkdir()
                steps = [{**step, "id": name, "inputs": {**step["inputs"], "sample": name}}
                         for name in ("first", "second")]
                samples = {item["id"]: str(source) for item in steps}
                with shared_input_indexes(work), patch.dict(os.environ, self.environment), patch(
                        "newpat_scientific.snp_parallel._small_bam_records", return_value=None):
                    budget, _ = _query_budget(steps, samples, directory, _Cancellation())
                    self.assertEqual(budget["workers"], 2)
                    estimates = json.loads((directory / "sample-estimates.json").read_text())
                    for name, result in estimates.items():
                        self.assertEqual(result["index_access"], "private-alignment-index")
                        self.assertEqual((result["observations"], result["peak_depth_bound"]), (22, 4))
                        self.assertEqual((directory / f"coverage-{name}.tsv").read_bytes(), scanned[1])
                        self.assertFalse((directory / f"coverage-{name}-selection.log").exists())
                    first = estimates["first"]
                    self.assertEqual(first["index_action"], "generated")
                    self.assertGreater(first["index_seconds"], 0)
                    self.assertLessEqual(first["index_seconds"], first["estimate_seconds"])
                    self.assertNotIn("index_seconds", estimates["second"])
                    reused = prepare_alignment_index(source, lengths, lambda args: self.fail("duplicate indexing"))
                    self.assertEqual((reused["format"], reused["action"]), (fmt.upper(), "reused"))

    def pending_bams(self):
        samples = {}
        for item in self.plan["samples"]:
            source = self.root / (item["id"] + ".bam")
            with source.open("wb") as stream:
                stream.truncate(16 * 1024**2)
            samples[item["id"]] = str(source)
        return [{**step, "parameters": {"mode": "bam"}} for step in self.plan["steps"]], samples

    def test_index_pair_reuses_one_r_budget_but_real_charges_decide_sample_concurrency(self):
        steps, samples = self.pending_bams()
        directory = self.root / "paired"
        directory.mkdir()
        barrier = threading.Barrier(2, timeout=5)
        threads = {}
        limits = {}

        def estimate(step, source, work, probe, *, admission_indexes):
            name = step["id"]
            threads[name] = threading.get_ident()
            limits[name] = probe.deadline - time.monotonic()
            if name != "snp2":
                barrier.wait()
            # Each worker fits by itself. A pair exceeds the 2,000 MiB budget.
            return 1100 * 1024**2, {"basis": "fixture"}

        with shared_input_indexes(self.root), patch.dict(os.environ, {
                **self.environment, "SNP_FIXTURE_MEMORY_MIB": "2000"}), \
                patch("newpat_scientific.snp_parallel._sample_estimate", side_effect=estimate), \
                patch("newpat_scientific.executor._run_process") as runner:
            def grant(command, cwd, target, cancellation):
                self.assertEqual(command[-2:], ["3", "768"])
                target.write_text(json.dumps({"workers": 2, "tasks": 3, "memory_budget_mib": 2060,
                                              "coordinator_rss_mib": 60, "memory_per_worker_mib": 768}))
                return 0
            runner.side_effect = grant
            budget, _ = _query_budget(steps, samples, directory, _Cancellation())
        runner.assert_called_once()
        self.assertNotEqual(threads["snp0"], threads["snp1"])
        self.assertLessEqual(max(limits["snp0"], limits["snp1"]), 2.5)
        self.assertLessEqual(limits["snp2"], 5)
        self.assertEqual(budget["estimate_worker_limit"], 2)
        self.assertEqual(budget["workers"], 1)
        self.assertEqual(budget["reason"], "workload-memory-budget")
        self.assertEqual(list(json.loads((directory / "sample-estimates.json").read_text())),
                         ["snp0", "snp1", "snp2"])

    def test_unknown_probe_or_insufficient_budget_never_admits_unmeasured_pair(self):
        steps, samples = self.pending_bams()
        for capacity, width in ((1500, 1), (2500, 2)):
            directory = self.root / str(capacity)
            directory.mkdir()
            with self.subTest(capacity=capacity), shared_input_indexes(self.root), \
                    patch.dict(os.environ, {**self.environment, "SNP_FIXTURE_MEMORY_MIB": str(capacity)}), \
                    patch("newpat_scientific.snp_parallel._sample_estimate", side_effect=OSError("probe")):
                budget, costs = _query_budget(steps, samples, directory, _Cancellation())
                self.assertEqual(budget["estimate_worker_limit"], width)
                self.assertEqual(budget["workers"], 1)
                self.assertFalse(costs)
                self.assertTrue(all(item["memory_mib"] is None for item in
                                    json.loads((directory / "sample-estimates.json").read_text()).values()))

    def test_pair_deadline_counts_both_checks_excludes_index_time_and_stops_before_next_pair(self):
        steps, samples = self.pending_bams()
        from newpat_scientific.snp_parallel import _estimate_batches
        cancel = _Cancellation()
        allowances = {}

        def measured(step, samples, directory, probe, *, keep_index=False):
            allowances[step["id"]] = probe.deadline
            return {"estimate_seconds": 19.5, "index_seconds": 18.0}

        with patch("newpat_scientific.snp_parallel.time.monotonic", return_value=100), \
                patch("newpat_scientific.snp_parallel._estimate_step", side_effect=measured):
            list(_estimate_batches(steps, samples, self.root, cancel, width=2))
        self.assertEqual(allowances, {"snp0": 102.5, "snp1": 102.5, "snp2": 102.0})

        def stop(step, samples, directory, probe, *, keep_index=False):
            cancel.receive(signal.SIGTERM, None)
            return measured(step, samples, directory, probe)

        allowances.clear()
        with patch("newpat_scientific.snp_parallel._estimate_step", side_effect=stop), \
                self.assertRaises(KeyboardInterrupt):
            list(_estimate_batches(steps, samples, self.root, cancel, width=2))
        self.assertNotIn("snp2", allowances)

    def test_failed_required_index_never_admits_a_sample_or_uses_an_external_index(self):
        source = self.root / "unusable.bam"
        source.touch()
        Path(str(source) + ".bai").write_bytes(b"untrusted")
        reference = self.root / "ref.fa"
        Path(str(reference) + ".fai").write_text("chr1\t10000\t0\t60\t61\n")
        steps = [{**s, "inputs": {**s["inputs"], "reference": str(reference)}, "parameters": {"mode": "bam"}}
                 for s in self.plan["steps"][:2]]
        samples = {s["inputs"]["sample"]: str(source) for s in steps}
        from newpat_scientific.executor import _run_process

        def run(command, work, log, cancellation):
            if command[0] == "Rscript":
                return _run_process(command, work, log, cancellation)
            if "-H" in command:
                Path(command[-2]).write_text("@HD\tSO:coordinate\n@SQ\tSN:chr1\tLN:10000\n")
                return 0
            self.assertEqual(command[:2], ["samtools", "index"])
            self.assertIsInstance(cancellation, _Cancellation)
            return 1

        work = self.root / "failed-index"
        work.mkdir()
        with shared_input_indexes(work), patch.dict(os.environ, self.environment), patch(
                "newpat_scientific.executor._run_process", side_effect=run):
            budget, _ = _query_budget(steps, samples, work, _Cancellation())
            self.assertEqual(budget["workers"], 1)
            with existing_alignment_index(source) as private:
                self.assertIsNone(private)
        estimates = json.loads((work / "sample-estimates.json").read_text())
        self.assertEqual(len(estimates), 2)
        for item in estimates.values():
            self.assertIsNone(item["memory_mib"])
            self.assertEqual(item["index_action"], "unavailable")
            self.assertLessEqual(item["index_seconds"], item["estimate_seconds"])
        self.assertEqual(Path(str(source) + ".bai").read_bytes(), b"untrusted")

    def test_required_indexing_preserves_remaining_probe_time_and_parent_cancellation(self):
        cancel = _Cancellation()
        with patch("newpat_scientific.snp_parallel.time.monotonic", side_effect=[10, 12, 72, 74, 76]), \
                patch("newpat_scientific.snp_parallel.prepare_alignment_index", return_value=None):
            probe = _ProbeWindow(cancel)
            probe.prepare_required_index(self.root / "reads.bam", {}, self.root, "sample")
            self.assertEqual(probe.index_seconds, 60)
            self.assertIsNone(probe.signum)
            self.assertEqual(probe.signum, signal.SIGTERM)
        with patch("newpat_scientific.snp_parallel.prepare_alignment_index") as build:
            def cancel_index(src, lengths, run_command, *, cancelled, extra_threads=0):
                cancel.receive(signal.SIGTERM, None)
                self.assertTrue(cancelled())
                raise KeyboardInterrupt
            build.side_effect = cancel_index
            probe = _ProbeWindow(cancel)
            with self.assertRaises(KeyboardInterrupt):
                probe.prepare_required_index(self.root / "reads.bam", {}, self.root, "sample")
            self.assertEqual(probe.signum, signal.SIGTERM)

    def test_expiring_optional_probe_reaps_a_stubborn_descendant_and_does_not_cancel_analysis(self):
        source = self.root / "reads.bam"
        source.touch()
        source.with_suffix(".bai").touch()
        fake = self.bin / "samtools"
        ext = self.root / "descendant.pid"
        fake.write_text(f"#!{sys.executable}\n" + textwrap.dedent("""
            import os, pathlib, signal, subprocess, sys, time
            if "-H" in sys.argv:
                pathlib.Path(sys.argv[-2]).write_text("@HD\\tSO:coordinate\\n@SQ\\tSN:chr1\\tLN:100\\n")
            elif sys.argv[1] == "descendant":
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                marker = pathlib.Path("descendant.tmp")
                marker.write_text(str(os.getpid()))
                marker.replace("descendant.pid")
                time.sleep(20)
            else:
                subprocess.Popen([sys.executable, __file__, "descendant"])
                time.sleep(20)
        """))
        fake.chmod(0o755)
        real = _Cancellation()
        # Allow for interpreter startup. Only advance the probe's clock once the
        # descendant ignores SIGTERM. The runner's wait and escalation stay real.
        probe = _ProbeWindow(real, seconds=10)
        with patch.dict(os.environ, self.environment), patch("newpat_scientific.snp_parallel.time", wraps=time) as clock:
            clock.monotonic.side_effect = lambda: probe.deadline if ext.exists() else time.monotonic()
            self.assertEqual(_indexed_observations(source, [("chr1", 12)], {"chr1": 100}, self.root,
                                                    "timeout", probe), (None, "selection-timeout"))
        self.assertIsNone(real.signum)
        self.assertFalse(any(self.root.glob(".coverage-targets-*")))
        self.assertTrue(ext.exists())
        self.assert_descendants_stopped(self.root)

    def test_all_unknown_inputs_are_recorded_and_request_only_one_worker(self):
        directory = self.root / "admission"
        directory.mkdir()
        paths = {item["id"]: item["path"] for item in self.plan["samples"]}
        with patch.dict(os.environ, self.environment), patch(
                "newpat_scientific.snp_parallel._sample_estimate", return_value=(None, {"basis": "unknown"})
        ) as estimate:
            budget, _ = _query_budget(self.plan["steps"], paths, directory, _Cancellation())
        self.assertEqual(estimate.call_count, 3)
        self.assertEqual(budget["workers"], 1)

    def test_only_a_fixed_single_worker_skips_sample_estimates(self):
        fixed = {"interface": "newpat-fixed-resources-v1", "worker_ceiling": 1}
        paths = {item["id"]: item["path"] for item in self.plan["samples"]}
        for n, (grant, skip) in enumerate(((fixed, True), ({**fixed, "worker_ceiling": 2}, False),
                                            ({**fixed, "worker_ceiling": True}, False),
                                            ({**fixed, "interface": "unknown"}, False), (None, False))):
            with self.subTest(grant=grant), patch.dict(os.environ, {
                    **self.environment, "NEWPAT_FIXED_RESOURCE_BUDGET": json.dumps(grant)}), patch(
                    "newpat_scientific.snp_parallel._sample_estimate", wraps=_sample_estimate) as estimate:
                directory = self.root / str(n)
                directory.mkdir()
                budget, _ = _query_budget(self.plan["steps"], paths, directory, _Cancellation())
                self.assertEqual(estimate.call_count, 0 if skip else len(self.plan["steps"]))
                self.assertEqual(budget["workers"], 1 if skip else len(self.plan["steps"]))
                if skip:
                    self.assertEqual(budget["reason"], "fixed-capacity-serial")
                    evidence = json.loads((directory / "sample-estimates.json").read_text())
                    self.assertEqual(set(evidence), set(step["id"] for step in self.plan["steps"]))
                    self.assertTrue(all(entry["memory_mib"] is None for entry in evidence.values()))

    def test_mixed_plan_batches_ready_snp_samples_and_registers_each_result_for_downstream(self):
        panel = self.root / "contamination_panel.tsv"
        panel.write_text("chr\tpos\nchr1\t10\n")
        script = self.root / "contamination.R"
        script.write_text("# fake Rscript fixture dispatch\n")
        self.plan["steps"].append({"id": "analysis", "workflow": "contamination", "inputs": {
            "samples": [{"sample": "sample2", "step": "snp2", "output": "snp-tables"},
                        {"sample": "sample0", "step": "snp0", "output": "snp-tables"}],
            "panel": str(panel)}, "parameters": {}})
        with patch.dict(os.environ, {**self.environment, "NEWPAT_MAX_WORKERS": "2"}), \
                patch("newpat_scientific.snp_summary.finalize_snp_summaries", return_value=[]):
            run = self.root / "mixed"
            state = execute_plan(self.plan, run_dir=run,
                script_paths={"snp-call": self.script, "contamination": script})
        self.assertEqual(state["status"], "succeeded", state)
        self.assertEqual(state["snp_parallel"]["workers"], 2)
        self.assertEqual(state["snp_parallel"]["tasks"], 3)
        result = next(row for row in state["steps"] if row["id"] == "analysis")
        self.assertEqual([row["sample"] for row in result["artifacts"]["contamination-tables"]], ["sample2", "sample0"])
        request = json.loads((run / result["request"]).read_text())
        self.assertIn("steps/snp2/output/SNPcall_output.txt", request["samples"][0]["path"])
        self.assertIn("steps/snp0/output/SNPcall_output.txt", request["samples"][1]["path"])
        self.assertTrue(all(row["status"] == "succeeded" for row in state["steps"]))

    def test_ineligible_plans_never_query_a_budget_or_launch_workers(self):
        scenarios = [({"NEWPAT_EXECUTION_MODE": "serial"}, self.plan),
                     ({"NEWPAT_MAX_WORKERS": "1"}, self.plan),
                     ({"NEWPAT_PARALLEL_CHILD": "1"}, self.plan),
                     ({}, {"steps": self.plan["steps"][:1]})]
        with patch("newpat_scientific.snp_parallel._query_budget") as budget:
            for environment, plan in scenarios:
                with self.subTest(environment=environment, plan=plan), patch.dict(os.environ, {**self.environment, **environment}):
                    self.assertFalse(execute_independent_snp_steps(plan, {"steps": [{"id": step["id"], "status": "pending"} for step in plan["steps"]]}, self.root / "unused", {}, _Cancellation(),
                                     atomic_json=_atomic_json))
            budget.assert_not_called()

    def test_darwin_exited_group_permission_error_does_not_mask_the_primary_failure(self):
        for platform, returncode in (("darwin", 0), ("darwin", 17), ("darwin", None), ("linux", 0)):
            with self.subTest(platform=platform, returncode=returncode):
                worker = Mock(pid=123, poll=Mock(return_value=returncode))
                with patch("newpat_scientific.snp_parallel.sys.platform", platform), \
                        patch("newpat_scientific.snp_parallel.os.killpg", side_effect=PermissionError(errno.EPERM, "no signalable members")):
                    if platform == "darwin" and returncode is not None:
                        _kill_group(worker, signal.SIGTERM)
                    else:
                        with self.assertRaises(PermissionError):
                            _kill_group(worker, signal.SIGTERM)

    def test_state_replacement_during_worker_execution_cannot_abort_the_batch(self):
        # A host-mounted filesystem need not let the coordinator open a record
        # while its worker is replacing it. Model that condition at the read
        # boundary, with real worker processes and independently checked tables.
        original_popen = subprocess.Popen
        original_read = Path.read_text
        workers = {}

        def start(command, *args, **kwargs):
            process = original_popen(command, *args, **kwargs)
            if "--worker" in command:
                identifier = Path(command[-1]).stem.removeprefix("job-")
                workers[f"state-{identifier}.json"] = process
            return process

        def read(path, *args, **kwargs):
            process = workers.get(path.name)
            if process is not None and process.poll() is None:
                raise PermissionError(errno.EACCES, "record is being replaced", str(path))
            return original_read(path, *args, **kwargs)

        run = self.root / "concurrent-replacement"
        with patch("newpat_scientific.snp_parallel.subprocess.Popen", side_effect=start), \
                patch.object(Path, "read_text", read):
            state = self.execute(run)
        self.assertEqual(state["status"], "succeeded", state)
        self.assertEqual(len(self.table_values(state, run)), 3)
        self.assertTrue(all(process.poll() == 0 for process in workers.values()))

    def test_final_state_visibility_recovers_without_restarting_workers(self):
        original_read = Path.read_text
        failures = {}

        def read(path, *args, **kwargs):
            if path.name.startswith("state-snp"):
                attempt = failures.get(path.name, 0)
                failures[path.name] = attempt + 1
                if attempt == 0:
                    raise FileNotFoundError(errno.ENOENT, "record temporarily unavailable", str(path))
                if attempt == 1:
                    return ""  # temporarily incomplete content must not be merged
            return original_read(path, *args, **kwargs)

        run = self.root / "delayed-visibility"
        with patch.object(Path, "read_text", read):
            state = self.execute(run)
        self.assertEqual(state["status"], "succeeded", state)
        self.assertEqual(len(self.table_values(state, run)), 3)
        self.assertEqual(len(list((run / "parallel/snp").glob("job-*.json"))), 3)
        self.assertEqual(set(failures), {"state-snp0.json", "state-snp1.json", "state-snp2.json"})

    def test_unreadable_final_state_fails_with_details_and_preserves_cleanup(self):
        original_read = Path.read_text
        for failure in ("missing", "malformed", "wrong-identity"):
            with self.subTest(failure=failure):
                def read(path, *args, **kwargs):
                    if path.name == "state-snp0.json":
                        if failure == "missing":
                            raise FileNotFoundError(errno.ENOENT, "record never became readable", str(path))
                        if failure == "malformed":
                            return "{broken"
                        record = json.loads(original_read(path, *args, **kwargs))
                        record["id"] = "another-sample"
                        return json.dumps(record)
                    return original_read(path, *args, **kwargs)

                run = self.root / failure
                with patch.object(Path, "read_text", read):
                    state = self.execute(run, NEWPAT_MAX_WORKERS="2")
                self.assertEqual(state["status"], "failed", state)
                self.assertEqual(state["error"]["code"], "execution.worker_state", state["error"])
                self.assertIn("state-snp0.json", state["error"]["message"])
                if failure != "wrong-identity":
                    self.assertIn("FileNotFoundError" if failure == "missing" else "JSONDecodeError",
                                  state["error"]["message"])
                self.assertEqual(state, json.loads((run / "workflow-state.json").read_text()))
                self.assertTrue(all(item["status"] not in {"pending", "running"}
                                    for item in state["steps"]))
                self.assertFalse((run / "snp_summary").exists())

    def test_insufficient_shared_budget_falls_back_to_serial_execution(self):
        run = self.root / "limited"
        with patch("newpat_scientific.snp_parallel._query_budget", return_value=({"workers": 1, "tasks": 3, "reason": "memory"}, {})):
            state = self.execute(run)
        self.assertEqual(state["status"], "succeeded", state)
        self.assertFalse(list((run / "parallel/snp").glob("job-*.json")))

    def assert_descendants_stopped(self, run):
        descendants = [int(file.read_text()) for file in run.rglob("descendant.pid")]
        self.assertGreaterEqual(len(descendants), 1)
        for pid in descendants:
            # A killed child can briefly remain a zombie until the host reaps it.
            status = Path(f"/proc/{pid}/stat")
            deadline = time.monotonic() + 3
            while True:
                try:
                    if sys.platform == "linux":
                        # The kernel may reap the process during the read.
                        record = status.read_text()
                        if record.rsplit(")", 1)[1].split()[0] == "Z":
                            break
                    else:
                        # macOS has no /proc. Signal zero checks existence only.
                        os.kill(pid, 0)
                except (FileNotFoundError, ProcessLookupError):
                    break
                self.assertLess(time.monotonic(), deadline, f"Live orphan {pid}")
                time.sleep(.05)

    @patch("sys.platform", "linux")
    def test_descendant_check_accepts_reaping_but_rejects_a_live_worker(self):
        (self.root / "descendant.pid").write_text("12345")
        for missing in (FileNotFoundError, ProcessLookupError):
            with self.subTest(missing=missing), patch.object(Path, "read_text", side_effect=["12345", missing()]):
                self.assert_descendants_stopped(self.root)
        with patch.object(Path, "read_text", side_effect=["12345", "12345 (R worker) Z 1"]):
            self.assert_descendants_stopped(self.root)
        with patch.object(Path, "read_text", side_effect=["12345", "12345 (R worker) S 1"]), \
                patch("time.monotonic", side_effect=[10, 14]):
            with self.assertRaisesRegex(AssertionError, "Live orphan 12345"):
                self.assert_descendants_stopped(self.root)

    @patch("sys.platform", "darwin")
    def test_descendant_check_without_proc_waits_for_exit_and_rejects_a_live_worker(self):
        (self.root / "descendant.pid").write_text("12345")
        with patch("os.kill", side_effect=[None, ProcessLookupError()]) as check, patch("time.sleep"):
            self.assert_descendants_stopped(self.root)
            self.assertEqual(check.call_args_list, [call(12345, 0), call(12345, 0)])
        with patch("os.kill", return_value=None), patch("time.monotonic", side_effect=[10, 14]):
            with self.assertRaisesRegex(AssertionError, "Live orphan 12345"):
                self.assert_descendants_stopped(self.root)

    def test_failure_stops_running_siblings_and_does_not_start_pending_sample(self):
        run = self.root / "failed"
        state = self.execute(run, NEWPAT_MAX_WORKERS="2", SNP_FIXTURE_MODE="fail")
        self.assertEqual(state["status"], "failed", state)
        self.assertEqual(state["exit_code"], 17)
        self.assertEqual(state["steps"][0]["status"], "failed")
        self.assertEqual(state["steps"][0]["exit_code"], 17)
        self.assertEqual(state["steps"][1]["status"], "cancelled")
        self.assertEqual(state["steps"][2]["status"], "blocked")
        self.assertFalse((run / "steps/snp2").exists())
        self.assert_descendants_stopped(run)

    def test_killed_worker_keeps_signal_code_in_step_and_batch(self):
        run = self.root / "killed"
        original_poll = subprocess.Popen.poll
        killed = []

        def poll(process):
            if (not killed and "--worker" in process.args
                    and Path(process.args[-1]).name == "job-snp0.json"
                    and (run / "steps/snp0/work/descendant.pid").is_file()):
                killed.append(process)
                process.kill()
            return original_poll(process)

        with patch.object(subprocess.Popen, "poll", poll):
            state = self.execute(run, NEWPAT_MAX_WORKERS="2", SNP_FIXTURE_MODE="fail")
        self.assertEqual([p.returncode for p in killed], [-signal.SIGKILL])
        self.assertEqual(state["exit_code"], 137)
        self.assertEqual(state["steps"][0]["exit_code"], 137)
        self.assertEqual(state["steps"][0]["error"]["code"], "execution.worker")
        self.assertEqual([s["status"] for s in state["steps"]], ["failed", "cancelled", "blocked"])
        self.assertEqual(state, json.loads((run / "workflow-state.json").read_text()))
        self.assert_descendants_stopped(run)

    def test_cleanup_read_error_preserves_original_worker_failure_and_stops_siblings(self):
        original_read = Path.read_text

        def read(path, *args, **kwargs):
            if path.name == "state-snp1.json":
                raise PermissionError(errno.EACCES, "cancelled sibling state unavailable", str(path))
            return original_read(path, *args, **kwargs)

        run = self.root / "failed-with-unreadable-sibling"
        with patch.object(Path, "read_text", read):
            state = self.execute(run, NEWPAT_MAX_WORKERS="2", SNP_FIXTURE_MODE="fail")
        self.assertEqual(state["status"], "failed", state)
        self.assertEqual(state["exit_code"], 17)
        self.assertEqual(state["error"]["code"], "execution.process")
        self.assertEqual([item["status"] for item in state["steps"]], ["failed", "cancelled", "blocked"])
        diagnostic = state["steps"][1]["state_read_error"]
        self.assertEqual(diagnostic["code"], "execution.worker_state")
        self.assertIn("PermissionError", diagnostic["message"])
        self.assertEqual(state, json.loads((run / "workflow-state.json").read_text()))
        self.assertFalse((run / "steps/snp2").exists())
        self.assert_descendants_stopped(run)

    def test_cancellation_persists_state_and_kills_stubborn_grandchildren(self):
        run = self.root / "cancelled"
        config = self.root / "config.json"
        config.write_text(json.dumps({"plan": self.plan, "run": str(run), "script": str(self.script)}))
        code = ("import json,sys; from pathlib import Path; from unittest.mock import patch; "
                "from newpat_scientific.executor import execute_plan; c=json.load(open(sys.argv[1])); "
                "p=patch('newpat_scientific.snp_summary.finalize_snp_summaries',return_value=[]); p.start(); "
                "execute_plan(c['plan'],run_dir=Path(c['run']),script_paths={'snp-call':Path(c['script'])})")
        environment = {**os.environ, **self.environment, "NEWPAT_MAX_WORKERS": "2", "SNP_FIXTURE_MODE": "cancel"}
        with (self.root / "coordinator.log").open("wb") as log:
            coordinator = subprocess.Popen([sys.executable, "-c", code, str(config)], env=environment, stdout=log, stderr=log)
            try:
                deadline = time.monotonic() + 10
                while len(list(run.rglob("descendant.pid"))) < 2 and coordinator.poll() is None and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertEqual(len(list(run.rglob("descendant.pid"))), 2)
                coordinator.send_signal(signal.SIGTERM)
                coordinator.wait(timeout=10)
            finally:
                if coordinator.poll() is None:
                    coordinator.kill()
                    coordinator.wait()
        state = json.loads((run / "workflow-state.json").read_text())
        self.assertEqual(state["status"], "cancelled", state)
        self.assertEqual(state["exit_code"], 143)
        self.assertEqual([item["status"] for item in state["steps"]], ["cancelled", "cancelled", "blocked"])
        self.assert_descendants_stopped(run)

    def test_admission_splits_bai_threads_per_pair_and_releases_slots_for_the_last_sample(self):
        steps, samples = self.pending_bams()
        reference = self.root / "ref.fa"
        Path(str(reference) + ".fai").write_text("chr1\t5000\t0\t5000\t5001\n")
        for step in steps:
            step["inputs"]["reference"] = str(reference)
            step["parameters"]["scientific_settings"] = {"max_depth": 0}
        grant = dict(mode="auto", workers=2, tasks=3, worker_ceiling=8, cpu_limit=8,
                     memory_budget_mib=4096, coordinator_rss_mib=60, memory_per_worker_mib=768)
        for overrides, expected in [
                ({"index_thread_limit": 8}, (2, 2, 4)),
                ({"index_thread_limit": 6}, (0, 0, 4)),
                ({"index_thread_limit": 4}, (0, 0, 2)),
                ({"index_thread_limit": 8, "max_workers": 2}, (0, 0, 0)),
                ({"index_thread_limit": 8, "mode": "serial", "workers": 1}, (0, 0, 0)),
                ({"index_thread_limit": 8.5}, (0, 0, 0)), ({}, (0, 0, 0))]:
            with self.subTest(overrides=overrides), shared_input_indexes(self.root), \
                    patch.dict(os.environ, self.environment), tempfile.TemporaryDirectory(dir=self.root) as tmp:
                work = Path(tmp)
                cancel = _Cancellation()
                calls = {}

                def run(command, directory, output, cancellation):
                    if "-H" in command:
                        Path(command[-2]).write_text("@HD\tSO:coordinate\n@SQ\tSN:chr1\tLN:5000\n")
                    elif command[1] == "index":
                        self.assertIs(cancellation, cancel)
                        self.assertEqual(command[:3], ["samtools", "index", "-b"])
                        calls[command[-1]] = command[3:command.index("-o")]
                        Path(command[command.index("-o") + 1]).write_bytes(b"private")
                    else:
                        self.assertEqual(command[:2], ["samtools", "bedcov"])
                        self.assertEqual(Path(command[-1]).read_bytes(), b"private")
                        output.write_text("chr1\t8\t11\t3\t1\n")
                    return 0

                with patch("newpat_scientific.snp_parallel._r_budget", return_value={**grant, **overrides}) as planner, \
                        patch("newpat_scientific.executor._run_process", side_effect=run):
                    budget, _ = _query_budget(steps, samples, work, cancel)
                planner.assert_called_once_with(3, "768", work, cancel)
                self.assertEqual(budget["estimate_worker_limit"], overrides.get("workers", 2))
                estimates = json.loads((work / "sample-estimates.json").read_text())
                for step, extra in zip(steps, expected, strict=True):
                    item = estimates[step["id"]]
                    self.assertEqual(calls[samples[step["inputs"]["sample"]]], ["-@", str(extra)] if extra else [])
                    self.assertEqual((item["index_action"], item["index_extra_threads"]), ("generated", extra))
                    self.assertEqual((item["index_access"], item["observations"]), ("private-alignment-index", 3))

    def test_admission_never_threads_small_bams_csi_or_cram_and_reuses_the_private_index(self):
        for name, length, size, fmt in [("small.bam", 5000, 128, "BAI"),
                                        ("long.bam", 2**29 + 1, 16 * 1024**2, "CSI"),
                                        ("reads.cram", 5000, 16 * 1024**2, "CRAI")]:
            with self.subTest(name=name), shared_input_indexes(self.root):
                source = self.root / name
                with source.open("wb") as stream:
                    stream.truncate(size)

                def build(command, directory, output, cancellation):
                    self.assertEqual(command[:2], ["samtools", "index"])
                    self.assertNotIn("-@", command)
                    Path(command[command.index("-o") + 1]).write_bytes(b"private")
                    return 0

                probe = _ProbeWindow(_Cancellation(), extra_threads=4)
                with patch("newpat_scientific.executor._run_process", side_effect=build) as runner:
                    for action in ("generated", "reused"):
                        record = probe.prepare_required_index(source, {"chr1": length}, self.root, name)
                        self.assertEqual((record["format"], record["action"]), (fmt, action))
                runner.assert_called_once()


if __name__ == "__main__":
    unittest.main()
