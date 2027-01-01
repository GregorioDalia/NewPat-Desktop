"""The real-container check must reject missing or inconsistent measurement evidence."""

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("verify_performance", SCRIPTS / "verify_performance.py")
verification = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verification)


class PerformanceVerificationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value) + "\n", encoding="utf-8")

    def test_only_verified_caller_summaries_outlive_the_large_synthetic_runs(self):
        layout = verification.ProjectLayout(self.root / "client", self.root, self.root / "data",
                                            self.root / "runs", self.root / "compose.yaml")
        previous = layout.runs_dir / "baseline/run.json"
        self.write(previous, {"status": "succeeded"})
        summary = [{"profile": "ordinary", "decision": "ordinary"}]

        def verify(trial_layout, timing):
            self.assertNotEqual(trial_layout.runs_dir, layout.runs_dir)
            path = trial_layout.runs_dir / "callers-ordinary/work/pileup.txt"
            path.parent.mkdir(parents=True)
            with path.open("wb") as stream:
                stream.truncate(9_117_876)  # Actual SNP intermediate from the bundled timing BAM.
            self.assertTrue(path.is_file())
            return summary

        with patch.object(verification, "verify_caller_profiles", side_effect=verify):
            self.assertEqual(verification.caller_evidence(layout, self.root / "timing"), summary)
        self.assertEqual(list(self.root.rglob("pileup.txt")), [])
        self.assertEqual(verification.document(previous), {"status": "succeeded"})

    def test_caller_container_limits_match_the_real_docker_inspection(self):
        memory = 3072 * 2**20
        for nano, period, quota, size, valid in (
                (2_000_000_000, 0, 0, memory, True), (0, 100000, 200000, memory, True),
                (0, 0, 0, memory, False), (1_000_000_000, 0, 0, memory, False),
                (0, 100000, 150000, memory, False), (2_000_000_000, 0, 0, memory * 2, False)):
            limits = {"nano_cpus": nano, "cpu_period": period, "cpu_quota": quota, "memory_bytes": size}
            with self.subTest(limits=limits):
                if valid:
                    verification.check_container_limits(limits, cpus=2, memory=3072)
                else:
                    with self.assertRaisesRegex(ValueError, "Inspected Docker"):
                        verification.check_container_limits(limits, cpus=2, memory=3072)

    def test_each_caller_profile_preserves_the_kernel_peak_or_an_explicit_absence(self):
        trial = {"budget": {"worker_ceiling": 2, "cpu_limit": 2, "memory_capacity_mib": 6144},
                 "decision": "ordinary", "cgroup_peak_mib": None}
        metric = self.root / "parallel/caller-metrics.json"
        for peak, measured, valid in ((None, None, True), (2**19, 0.5, True), (2**19, None, False),
                                      (0, 0, False), (True, 1, False), (None, 0, False)):
            with self.subTest(peak=peak, measured=measured):
                self.write(metric, {"scope": "engine-cgroup-at-plan-completion", "memory_peak_bytes": peak})
                trial["cgroup_peak_mib"] = measured
                if valid:
                    verification.check_caller_profile(self.root, trial, experimental=False, memory=6144)
                else:
                    with self.assertRaisesRegex(ValueError, "cgroup peak"):
                        verification.check_caller_profile(self.root, trial, experimental=False, memory=6144)

    def test_limited_profile_rejects_probes_or_indexes_even_if_it_eventually_falls_back(self):
        trial = {"budget": {"worker_ceiling": 2, "cpu_limit": 2, "memory_capacity_mib": 3072},
                 "decision": "fallback", "cgroup_peak_mib": None}
        self.write(self.root / "parallel/caller-metrics.json",
                   {"scope": "engine-cgroup-at-plan-completion", "memory_peak_bytes": None})
        path = self.root / "parallel/caller-admission/decision.json"
        decision = {"reason": "caller-minimum-exceeds-share", "snp_task_estimates_mib": {},
                    "snp_probes": {}, "alignment_indexes": {}}
        self.write(path, decision)
        verification.check_caller_profile(self.root, trial, experimental=True, memory=3072)
        for key in ("snp_task_estimates_mib", "snp_probes", "alignment_indexes"):
            self.write(path, {**decision, key: {"sample": 1}})
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "optional SNP probes"):
                verification.check_caller_profile(self.root, trial, experimental=True, memory=3072)
        trial["budget"]["memory_capacity_mib"] = 6144
        with self.assertRaisesRegex(ValueError, "requested limits"):
            verification.check_caller_profile(self.root, trial, experimental=True, memory=3072)
        with self.assertRaisesRegex(ValueError, "full caller profile"):
            verification.check_caller_profile(self.root, trial, experimental=True, memory=6144)
        trial["decision"] = "admitted"
        verification.check_caller_profile(self.root, trial, experimental=True, memory=6144)
        trial["budget"]["worker_ceiling"] = 1
        with self.assertRaisesRegex(ValueError, "single worker"):
            verification.check_caller_profile(self.root, trial, experimental=True, memory=6144)

    def engine(self, *, cgroup=None, status="complete"):
        directory = self.root / "performance/engine"
        sample = {"cgroup": cgroup or {"version": 2, "memory_current_bytes": 4096,
                                      "cpu": {"usage_usec": 125}}, "elapsed_seconds": 0.01}
        self.write(directory / "samples.jsonl", sample)
        phases = [{"phase": phase, "event": "end", "duration_seconds": 0.1} for phase in
                  ("preparation", "r-execution", "output-validation", "presentation-finalization")]
        (directory / "phases.jsonl").write_text("".join(json.dumps(row) + "\n" for row in phases),
                                                 encoding="utf-8")
        self.write(directory / "summary.json", {
            "interface": "performance-diagnostics-v1", "status": status,
            "samples": 1, "phase_events": len(phases), "errors": [], "truncated": [],
        })
        return directory

    def external(self, *, samples=None, status="completed", count=None):
        samples = [] if samples is None else samples
        self.write(self.root / "performance/summary.json", {
            "source": "docker-cli-stats", "status": status, "reason": "test",
            "sample_count": len(samples) if count is None else count, "container_id": "a" * 64,
        })
        (self.root / "performance/container-samples.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in samples), encoding="utf-8")

    def test_kernel_high_water_mark_is_optional_without_inventing_a_peak(self):
        self.engine()
        result = verification.check_engine_evidence(self.root)
        self.assertEqual(result["samples"], 1)
        self.assertTrue(result["memory_observed"])
        self.assertTrue(result["cpu_observed"])

    def test_cgroup_v1_cpu_counter_is_an_accepted_alternative(self):
        self.engine(cgroup={"version": 1, "memory_current_bytes": 4096, "cpu_usage_ns": 125000})
        self.assertEqual(verification.check_engine_evidence(self.root)["cgroup_versions"], [1])

    def test_successful_scientific_run_does_not_hide_incomplete_diagnostics(self):
        self.engine(status="incomplete")
        with self.assertRaisesRegex(ValueError, "did not complete"):
            verification.check_engine_evidence(self.root)

    def test_missing_cpu_cannot_pass_as_measured_zero(self):
        self.engine(cgroup={"version": 2, "memory_current_bytes": 4096, "cpu": None})
        with self.assertRaisesRegex(ValueError, "No actual cgroup CPU"):
            verification.check_engine_evidence(self.root)

    def test_missing_memory_cannot_pass_as_measured_zero(self):
        self.engine(cgroup={"version": 2, "memory_current_bytes": None, "cpu": {"usage_usec": 125}})
        with self.assertRaisesRegex(ValueError, "No actual cgroup memory"):
            verification.check_engine_evidence(self.root)

    def test_lost_phase_events_are_rejected(self):
        directory = self.engine()
        (directory / "phases.jsonl").write_text("", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "consistent evidence"):
            verification.check_engine_evidence(self.root)

    def test_nonfinite_phase_duration_cannot_pass_as_measured(self):
        directory = self.engine()
        path = directory / "phases.jsonl"
        phases = [json.loads(line) for line in path.read_text().splitlines()]
        for value in (float("nan"), float("inf")):
            with self.subTest(value=value):
                phases[0]["duration_seconds"] = value
                path.write_text("".join(json.dumps(row) + "\n" for row in phases), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "measured interval"):
                    verification.check_engine_evidence(self.root)

    def test_short_run_may_have_no_external_sample_but_must_say_unavailable(self):
        self.external(status="unavailable")
        self.assertEqual(verification.check_external_evidence(self.root)["sample_count"], 0)
        with self.assertRaisesRegex(ValueError, "no external samples"):
            verification.check_external_evidence(self.root, require_samples=True)
        self.external(status="completed")
        with self.assertRaisesRegex(ValueError, "not explicitly reported"):
            verification.check_external_evidence(self.root)

    def test_stale_summary_cannot_hide_lost_external_samples(self):
        self.external(samples=[{"cpu_percent": 10, "memory_cache_adjusted_bytes": 4096}], count=2)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            verification.check_external_evidence(self.root)

    def test_oom_retained_partial_observations_are_accepted(self):
        self.external(samples=[{"cpu_percent": 10, "memory_cache_adjusted_bytes": 4096}], status="partial")
        self.assertEqual(verification.check_external_evidence(self.root, require_samples=True)["status"],
                         "partial")

    def test_null_or_invalid_external_metrics_cannot_pass_as_observed(self):
        for cpu, memory in ((None, None), (float("nan"), 4), (-1, 4), (True, 4), (2, -1), (2, "4")):
            with self.subTest(cpu=cpu, memory=memory):
                self.external(samples=[{"cpu_percent": cpu, "memory_cache_adjusted_bytes": memory}])
                with self.assertRaisesRegex(ValueError, "observations"):
                    verification.check_external_evidence(self.root)

    def test_available_samples_require_a_final_status_consistent_with_observation(self):
        for status in ("unavailable", "unknown"):
            with self.subTest(status=status):
                self.external(samples=[{"cpu_percent": 0, "memory_cache_adjusted_bytes": 10}], status=status)
                with self.assertRaisesRegex(ValueError, "status"):
                    verification.check_external_evidence(self.root)


if __name__ == "__main__":
    unittest.main()
