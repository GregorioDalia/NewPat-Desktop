"""Fixture coverage for the field probes. No installed WSL or Lima required."""

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import runtime_trials as trials


class WslTrialTests(unittest.TestCase):
    def test_namespace_uses_both_the_installed_rootfs_and_runtime_destination(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp).resolve()
            runtime = project / ".runtime"
            (runtime / "installer").mkdir(parents=True)
            rootfs = "2" * 64
            suffix = hashlib.sha256(str(runtime).lower().encode()).hexdigest()[:12]
            name = f"NewPat-Desktop-{rootfs[:32]}-{suffix}"
            manifest = dict(source_commit="c" * 40, runtime_image="source", assets={"rootfs": {"sha256": rootfs}})
            state = dict(phase="ready", wsl_distro=name, installation_channel="desktop", rootfs_sha256=rootfs,
                         source_commit=manifest["source_commit"], runtime_image="source", resolved_runtime_image="local")
            backend = dict(state, backend="wsl", source_runtime_image="source", runtime_image="local",
                           runtime_dir=str(runtime))
            (runtime / "installer/state.json").write_text(json.dumps(state), encoding="utf-8-sig")
            (runtime / "backend.json").write_text(json.dumps(backend), encoding="utf-8-sig")
            self.assertEqual(trials.wsl_target(project, manifest), name)
            for change in ({"runtime_dir": str(project)}, {"wsl_distro": "other"}, {"source_commit": "b" * 40},
                           {"runtime_image": "changed"}, {"installation_channel": "preview"}):
                (runtime / "backend.json").write_text(json.dumps(dict(backend, **change)))
                with self.subTest(change=change), self.assertRaises(ValueError):
                    trials.wsl_target(project, manifest)

    def measure(self, case, initial, seconds, result=0, final="NewPat"):
        replies = [names.encode("utf-16-le") for names in ("NewPat\r\nPrivate", initial, final)]
        error = subprocess.TimeoutExpired("ensure", 240) if result is None else None
        with patch.object(trials.subprocess, "check_output", side_effect=replies) as query, \
                patch.object(trials.subprocess, "run", side_effect=error, return_value=Mock(returncode=result)) as ensure, \
                patch.object(trials.time, "monotonic", side_effect=(0, seconds)):
            row = trials.measure_wsl(case, "NewPat", "wsl.exe")
        for call in query.call_args_list:
            self.assertEqual(call.args[0][:2], ["wsl.exe", "--list"])
        self.assertEqual(ensure.call_args.args[0], ["wsl.exe", "--distribution", "NewPat", "--user", "root",
                                                    "--exec", "/usr/local/bin/newpat-engine", "ensure"])
        self.assertEqual(ensure.call_args.kwargs["timeout"], 240)
        self.assertNotIn("Private", json.dumps(row))
        return row

    def test_distinguishes_ready_late_and_unavailable(self):
        for elapsed, code, label in ((30, 0, "ready-within-settings-budget"), (30.01, 0, "ready-after-settings-budget"),
                                     (240, None, "analysis-timeout"), (2, 1, "ensure-failed")):
            with self.subTest(seconds=elapsed):
                self.assertEqual(self.measure("wsl-cold", "", elapsed, code)["observation"], label)
        self.assertTrue(self.measure("wsl-retry", "newpat", 1)["running_before"])
        self.assertEqual(self.measure("wsl-retry", "", 4, final="")["observation"], "ensure-failed")
        self.assertTrue(self.measure("wsl-shared", "Private", 5, final="NewPat\nPrivate")
                        ["other_distributions_still_running"])
        self.assertFalse(self.measure("wsl-shared", "Private", 5)["other_distributions_still_running"])

    def test_invalid_starting_state_never_starts_an_engine(self):
        for case, before in (("wsl-cold", "newpat"), ("wsl-cold", "Private"), ("wsl-shared", "")):
            with patch.object(trials.subprocess, "check_output", side_effect=[b"NewPat\nPrivate", before.encode()]), \
                    patch.object(trials.subprocess, "run") as run, self.assertRaises(ValueError):
                try:
                    trials.measure_wsl(case, "NewPat", "wsl.exe")
                finally:
                    run.assert_not_called()


class LimaTrialTests(unittest.TestCase):
    def sample(self, leases, ids, guest="Running"):
        runtime = Mock()
        runtime._instance_info.return_value = {"status": guest}
        runtime.docker_command.side_effect = lambda argv: ["docker", *argv]
        with patch.object(trials, "lease_available", side_effect=leases), \
                patch.object(trials.subprocess, "check_output", return_value=ids) as docker:
            row = trials.measure_lima(runtime)
        runtime._assert_owned.assert_called_once()
        runtime.stop.assert_not_called()
        runtime.remove_runtime.assert_not_called()
        self.assertEqual(docker.call_count, 2 if guest == "Running" else 0)
        for call in docker.call_args_list:
            self.assertEqual(call.args[0][:2], ["docker", "ps"])
        return row

    def test_records_the_same_container_after_lease_release_without_stopping_it(self):
        active = self.sample([False, False], "a" * 64)
        self.assertEqual(active["newpat_containers"], 1)
        self.assertNotIn("a" * 64, json.dumps(active))
        self.assertEqual(trials.classify_lima("lima-active", active, None), "active-control")
        for free, ids, expected in ((True, "a" * 64, "residual-with-free-lease"), (False, "a" * 64, "lease-still-held"),
                                    (True, "", "no-residual-container"), (True, "b" * 64, "inconclusive")):
            after = self.sample([free, free], ids)
            self.assertEqual(trials.classify_lima("lima-after-exit", after, active), expected)
        reopened = self.sample([False, False], "")
        self.assertEqual(trials.classify_lima("lima-reopened", reopened, {"observation": "no-residual-container"}),
                         "reopened-observed")

    def test_stopped_unstable_or_ambiguous_environments_never_prove_recovery(self):
        stopped = self.sample([True, True], "", "Stopped")
        with self.assertRaises(ValueError):
            trials.classify_lima("lima-active", stopped, None)
        for observation in ("lease-still-held", "residual-with-free-lease", "inconclusive"):
            with self.subTest(observation=observation), self.assertRaises(ValueError):
                trials.classify_lima("lima-reopened", stopped, {"observation": observation})
        with self.assertRaises(ValueError):
            self.sample([False, True], "a" * 64)
        with self.assertRaises(ValueError):
            self.sample([True, True], "truncated")


if __name__ == "__main__":
    unittest.main()
