import io
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from dataclasses import replace
from unittest.mock import Mock, patch

from newpat.cli import DEFAULT_ERR_CONST, main
from newpat.errors import ValidationError
from newpat.paths import ProjectLayout
from newpat.scientific_options import effective_config
from newpat.preferences import (
    Preferences, PreferencesStore, _path, _validate_windows_storage_path, preferences_path,
)


def _save_preferences_process(path, entered, finished):
    store = PreferencesStore(Path(path))
    baseline = store.load()
    entered.set()
    store.save(replace(baseline, update_channel="testing"), baseline=baseline)
    finished.set()


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "app"
        self.project.mkdir()
        self.layout = ProjectLayout(self.project, self.root, self.root / "data",
                                    self.root / "runs", self.project / "compose.yaml")
        self.store = PreferencesStore(self.root / "settings" / "preferences.json")

    def write_document(self, document):
        self.store.path.parent.mkdir(parents=True, exist_ok=True)
        self.store.path.write_text(json.dumps(document), encoding="utf-8")

    def installed_layout(self):
        record = self.project / ".runtime" / "install-layout.json"
        record.parent.mkdir(exist_ok=True)
        data = {
            "schema_version": 1, "installation_channel": "desktop",
            "app_dir": str(self.project), "runtime_dir": str(self.root / "managed-runtime"),
            "cache_dir": str(self.root / "managed-cache"),
            "data_dir": str(self.layout.data_dir), "runs_dir": str(self.layout.runs_dir),
        }
        record.write_text(json.dumps(data), encoding="utf-8")
        return record, data

    def test_first_launch_reads_defaults_without_creating_directories(self):
        self.assertEqual(self.store.load(), Preferences())
        self.assertEqual(self.store.load().update_channel, "stable")
        self.assertEqual(self.store.load().effective_layout(self.layout), self.layout)
        self.assertFalse(self.store.path.parent.exists())
        self.assertFalse(self.layout.data_dir.exists())
        self.assertFalse(self.layout.runs_dir.exists())

    def test_missing_update_preference_defaults_to_stable_and_explicit_testing_is_preserved(self):
        self.write_document({"schema_version": 1, "workflows": {}})
        initial = self.store.load()
        self.assertEqual(initial.update_channel, "stable")
        self.assertFalse(initial.check_updates_on_startup)
        changed = replace(initial, update_channel="testing", check_updates_on_startup=True)
        self.store.save(changed)
        self.assertEqual(PreferencesStore(self.store.path).load(), changed)
        self.store.reset()
        self.assertFalse(self.store.load().check_updates_on_startup)
        self.assertEqual(self.store.load().update_channel, "stable")

    def test_named_profiles_round_trip_and_merge_independent_changes(self):
        self.write_document({"schema_version": 1, "scientific_settings": {"snp-call": {"max_depth": 200}}})
        baseline = self.store.load()
        self.assertFalse(baseline.default_profile)
        profile = {"scientific_settings": {"dnp-call": {"max_depth": 8000}, "snp-call": {"max_depth": 0}},
                   "execution": {"max_workers": 3}}
        self.store.save(replace(baseline, update_channel="testing"), baseline=baseline)
        self.store.save(replace(baseline, default_profile="Prova",
                                parameter_profiles={"Prova": profile}), baseline=baseline)
        saved = PreferencesStore(self.store.path).load()
        self.assertEqual(saved.update_channel, "testing")
        self.assertEqual(saved.scientific_settings["snp-call"]["max_depth"], 200)
        loaded = saved.parameter_profiles[saved.default_profile]
        self.assertEqual(loaded["scientific_settings"]["dnp-call"]["max_depth"], 8000)
        self.assertEqual(loaded["scientific_settings"]["snp-call"]["max_depth"], 0)
        self.assertEqual(loaded["execution"]["max_workers"], 3)
        self.assertNotIn("performance_diagnostics", loaded["execution"])

    def test_profiles_keep_editable_fetal_filters_distinct_from_planned_fallback(self):
        modules = ("cpi", "fetal-sex")
        cases = {"absent": {}, "empty": {"min_fetal_reads": None, "min_fetal_percent": None},
                 "explicit": {"min_fetal_reads": 2}, "percent": {"min_fetal_percent": 2.5}}
        profiles = {name: {"scientific_settings": {module: settings for module in modules}, "execution": {}}
                    for name, settings in cases.items()}
        self.store.save(Preferences(parameter_profiles=profiles))
        loaded = self.store.load()
        for name, original in cases.items():
            settings = loaded.parameter_profiles[name]["scientific_settings"]
            for module in modules:
                with self.subTest(name=name, module=module):
                    editable = settings[module]
                    self.assertEqual(editable["min_fetal_reads"], original.get("min_fetal_reads"))
                    self.assertEqual(editable["min_fetal_percent"], original.get("min_fetal_percent"))
                    self.assertEqual(effective_config(settings)[module]["min_fetal_reads"],
                                     None if name == "percent" else 2)
                    changed = {module: {**editable, "min_fetal_percent": 2.5}}
                    self.assertEqual(effective_config(changed)[module]["min_fetal_reads"],
                                     original.get("min_fetal_reads"))

    def test_saved_cpi_profiles_keep_endpoint_choices_independent_and_fill_legacy_defaults(self):
        overrides = {"cpi": {"log_cpi_exclude_at_lower": True}, "cpin": {"log_cpi_include_at_upper": True}}
        profiles = {"custom": {"scientific_settings": overrides, "execution": {}},
                    "legacy": {"scientific_settings": {"cpi": {"log_cpi_lower": -3}}, "execution": {}}}
        self.store.save(Preferences(scientific_settings=overrides, parameter_profiles=profiles))
        loaded = PreferencesStore(self.store.path).load()
        self.assertEqual(loaded.scientific_settings, overrides)
        for module in ("cpi", "cpin"):
            custom = loaded.parameter_profiles["custom"]["scientific_settings"][module]
            legacy = loaded.parameter_profiles["legacy"]["scientific_settings"][module]
            self.assertIs(custom["log_cpi_exclude_at_lower"], module == "cpi")
            self.assertIs(custom["log_cpi_include_at_upper"], module == "cpin")
            self.assertIs(legacy["log_cpi_exclude_at_lower"], False)
            self.assertIs(legacy["log_cpi_include_at_upper"], False)

    def test_invalid_profile_cannot_replace_a_valid_snapshot(self):
        profile = {"scientific_settings": {}, "execution": {}}
        saved = self.store.save(Preferences(parameter_profiles={"A": profile}, default_profile="A"))
        for fields in ({"parameter_profiles": {" A ": profile}}, {"default_profile": "B"},
                       {"parameter_profiles": {"A": {**profile, "samples": []}}},
                       {"parameter_profiles": {"A": {**profile, "execution": {"cpus": -1}}}},
                       {"parameter_profiles": {"A": {**profile, "execution": {"performance_diagnostics": True}}}},
                       {"parameter_profiles": {"A": {**profile, "scientific_settings": {
                           "fetal-sex": {"a_threshold": None}}}}},
                       {"parameter_profiles": {"A": {**profile, "scientific_settings": {
                           "cpin": {"log_cpi_lower": 7, "log_cpi_upper": 5}}}}}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                self.store.save(Preferences.from_dict({**saved.to_dict(), **fields}), baseline=saved)
        self.assertEqual(self.store.load(), saved)

    def test_retired_postnatal_parameters_are_rejected_in_saved_profiles(self):
        settings = {"cpin": {"min_child_reads": 7}}
        for document in ({"scientific_settings": settings}, {"parameter_profiles": {
            "Trio": {"scientific_settings": settings, "execution": {}}}}):
            with self.subTest(document=document), self.assertRaises(ValidationError):
                Preferences.from_dict({"schema_version": 1, **document})

    def test_invalid_legacy_postnatal_profiles_are_rejected(self):
        for parameters in ({"min_child_reads": True}, {"site_selection": "unknown"},
                           {"site_selection": "both", "include_het_het": False},
                           {"err_const_snp": .01, "mismatch_probability_snp": .02}):
            with self.subTest(parameters=parameters), self.assertRaises(ValidationError):
                Preferences.from_dict({"schema_version": 1, "scientific_settings": {"cpin": parameters}})

    def test_invalid_update_preferences_are_not_silently_enabled(self):
        for fields in ({"update_channel": "nightly"}, {"update_channel": None},
                       {"check_updates_on_startup": 1}, {"check_updates_on_startup": "false"}):
            with self.subTest(fields=fields):
                self.write_document({"schema_version": 1, **fields})
                with self.assertRaises(ValidationError):
                    self.store.load()

    def test_preferences_survive_a_new_store_and_working_directory(self):
        panel = self.root / "pannello con spazi é.txt"
        with chdir(self.root):
            prefs = (Preferences().with_directories(data_dir="research-data", runs_dir="results")
                     .with_workflow("1", {"mode": "2", "reference": "genome.fa",
                                          "panel": panel, "parallel": "2"})
                     .with_workflow("4", {"mother_prefix": "", "father_prefix": "Father_",
                                          "popfreq": "popfreq.txt", "cutoff_mode": "2",
                                          "cutoffs": [("A", panel)], "err_const": 0.001}))
            self.store.save(prefs)
        with chdir(self.project):
            loaded = PreferencesStore(self.store.path).load()
            self.assertEqual(loaded, prefs)
            self.assertEqual(loaded.data_dir, self.root / "research-data")
            self.assertEqual(loaded.workflow_defaults("1")["reference"], self.root / "genome.fa")
            self.assertEqual(loaded.workflow_defaults("4")["cutoffs"], [("A", panel)])
            self.assertEqual(loaded.workflow_defaults("4")["mother_prefix"], "")
        # Missing reference files are retained and can be corrected in the form.
        self.assertFalse(panel.exists())
        self.assertFalse(loaded.runs_dir.exists())

    def test_effective_directories_use_saved_values_but_explicit_flags_win(self):
        prefs = Preferences(data_dir=self.root / "saved-data", runs_dir=self.root / "saved-runs")
        selected = prefs.effective_layout(self.layout, {"runs_dir": self.root / "flag-runs"})
        self.assertEqual(selected.data_dir, self.root / "saved-data")
        self.assertEqual(selected.runs_dir, self.root / "flag-runs")
        self.assertEqual(selected.project_dir, self.layout.project_dir)
        self.assertEqual(self.layout.runs_dir, self.root / "runs")
        self.assertFalse(selected.runs_dir.exists())
        reset = prefs.with_directories(runs_dir=None)
        self.assertEqual(reset.effective_layout(self.layout).runs_dir, self.layout.runs_dir)
        self.assertEqual(reset.data_dir, prefs.data_dir)

    def test_configured_overlapping_roots_are_rejected_without_creating_them(self):
        for target in (self.project / "results", self.layout.data_dir / "results", self.root):
            with self.subTest(target=target), self.assertRaises(ValidationError):
                Preferences(runs_dir=target).effective_layout(self.layout)
        self.assertFalse((self.project / "results").exists())

    def test_windows_unc_and_device_destinations_are_rejected_before_resolution(self):
        for value in (r"\\server\share\results", "//server/share/results",
                      r"\\?\C:\results", r"\\.\C:\results"):
            with self.subTest(value=value), patch("newpat.preferences.sys.platform", "win32"), \
                    patch("newpat.preferences.Path.resolve") as resolve, \
                    patch("newpat.experiments.transport._drive_type") as drive, \
                    patch("newpat.experiments.transport.subprocess.run") as process:
                with self.assertRaisesRegex(ValidationError, "UNC|dispositivo"):
                    _path(value, "runs_dir")
                resolve.assert_not_called()
                drive.assert_not_called()
                process.assert_not_called()

    def test_windows_network_and_removable_drives_are_rejected_before_resolution(self):
        for drive_type in (0, 1, 2, 4, 5, 6):
            with self.subTest(drive_type=drive_type), \
                    patch("newpat.preferences.sys.platform", "win32"), \
                    patch("newpat.preferences.Path.resolve") as resolve, \
                    patch("newpat.experiments.transport._drive_type", return_value=drive_type), \
                    patch("newpat.experiments.transport.subprocess.run") as process:
                with self.assertRaisesRegex(ValidationError, "disco locale fisso"):
                    _path(r"E:\research\results", "data_dir")
                resolve.assert_not_called()
                process.assert_not_called()

    def test_windows_local_fixed_drive_check_does_not_start_wsl(self):
        with patch("newpat.preferences.sys.platform", "win32"), \
                patch("newpat.experiments.transport._drive_type", return_value=3) as drive, \
                patch("newpat.experiments.transport.subprocess.run") as process:
            _validate_windows_storage_path(Path(r"D:\research\results"))
        drive.assert_called_once_with("D:\\")
        process.assert_not_called()

    def test_windows_destination_is_checked_again_after_link_resolution(self):
        with patch("newpat.preferences.sys.platform", "win32"), \
                patch("newpat.preferences.Path.resolve", return_value=Path(r"\\server\share\results")), \
                patch("newpat.experiments.transport._drive_type", return_value=3), \
                patch("newpat.experiments.transport.subprocess.run") as process:
            with self.assertRaisesRegex(ValidationError, "UNC"):
                _path(r"D:\linked-results", "runs_dir")
        process.assert_not_called()

    def test_linux_storage_does_not_use_windows_drive_restrictions(self):
        target = self.root / "mounted-results"
        with patch("newpat.preferences.sys.platform", "linux"), \
                patch("newpat.experiments.transport._drive_type") as drive:
            prefs = Preferences(runs_dir=target)
            self.assertEqual(prefs.effective_layout(self.layout).runs_dir, target)
        drive.assert_not_called()
        self.assertFalse(target.exists())

    def test_managed_runtime_and_cache_cannot_hold_research_directories(self):
        record, installation = self.installed_layout()
        original = record.read_bytes()
        for role in ("runtime_dir", "cache_dir"):
            managed = Path(installation[role])
            for target in (managed, managed / "results"):
                for field in ("data_dir", "runs_dir"):
                    with self.subTest(role=role, target=target, field=field):
                        with self.assertRaisesRegex(ValidationError, "riservata"):
                            Preferences(**{field: target}).effective_layout(self.layout)
                        self.assertFalse(target.exists())
        self.assertEqual(record.read_bytes(), original)
        # The same custom selection is rechecked after installer relocation.
        selected = self.root / "custom" / "results"
        prefs = Preferences(runs_dir=selected)
        prefs.effective_layout(self.layout)
        installation["cache_dir"] = str(self.root / "custom")
        record.write_text(json.dumps(installation), encoding="utf-8")
        with self.assertRaisesRegex(ValidationError, "riservata"):
            prefs.effective_layout(self.layout)

    def test_invalid_installation_metadata_does_not_disable_reserved_path_check(self):
        record, installation = self.installed_layout()
        for content in ("{invalid", json.dumps({**installation, "installation_channel": "preview-0.5"}),
                        json.dumps({**installation, "app_dir": str(self.root / "other-app")}),
                        json.dumps({**installation, "runtime_dir": "/"}),
                        json.dumps({**installation, "runtime_dir": installation["cache_dir"]})):
            with self.subTest(content=content):
                record.write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(ValidationError, "setup NewPat"):
                    Preferences().effective_layout(self.layout)

    def test_validation_rejects_unknown_fields_and_unsafe_values_without_saving(self):
        invalid = [
            {"schema_version": True}, {"schema_version": 2},
            {"schema_version": 1, "runtime_image": "other"},
            {"schema_version": 1, "runs_dir": "relative/results"},
            {"schema_version": 1, "data_dir": 42},
            {"schema_version": 1, "workflows": {"9": {}}},
            {"schema_version": 1, "workflows": {"1": {"bam": "sample.bam"}}},
            {"schema_version": 1, "workflows": {"4": {"pairs": "A:A"}}},
            {"schema_version": 1, "workflows": {"1": {"parallel": True}}},
            {"schema_version": 1, "workflows": {"2": {"mode": "3"}}},
            {"schema_version": 1, "workflows": {"4": {"mother_prefix": "../sample"}}},
            {"schema_version": 1, "workflows": {"4": {"err_const": True}}},
            {"schema_version": 1, "workflows": {"4": {"err_const": -1.0}}},
            {"schema_version": 1, "workflows": {"4": {"err_const": float("nan")}}},
            {"schema_version": 1, "workflows": {"4": {"err_const": float("inf")}}},
            {"schema_version": 1, "workflows": {"4": {"cutoffs": []}}},
        ]
        for document in invalid:
            with self.subTest(document=document):
                self.write_document(document)
                original = self.store.path.read_bytes()
                with self.assertRaises(ValidationError):
                    self.store.load()
                with self.assertRaises(ValidationError):
                    self.store.save(Preferences())
                self.assertEqual(self.store.path.read_bytes(), original)

    def test_duplicate_json_keys_and_truncated_documents_require_explicit_reset(self):
        self.store.path.parent.mkdir()
        for content in ('{"schema_version":1,"schema_version":1}', '{"schema_version":'):
            self.store.path.write_text(content, encoding="utf-8")
            with self.assertRaises(ValidationError):
                self.store.load()
            with self.assertRaises(ValidationError):
                self.store.save(Preferences())
            self.assertEqual(self.store.path.read_text(encoding="utf-8"), content)
            self.store.reset()
            self.store.save(Preferences())
            self.assertEqual(self.store.load(), Preferences())

    def test_settings_link_cannot_replace_an_unrelated_file(self):
        target = self.root / "unrelated.json"
        target.write_text(json.dumps(Preferences().to_dict()), encoding="utf-8")
        self.store.path.parent.mkdir()
        try:
            self.store.path.symlink_to(target)
        except OSError:
            self.skipTest("Symbolic links are not available to this test user.")
        original = target.read_bytes()
        with patch.dict(os.environ, {"NEWPAT_SETTINGS_FILE": str(self.store.path)}):
            store = PreferencesStore()
            with self.assertRaisesRegex(ValidationError, "collegamento"):
                store.load()
            with self.assertRaises(ValidationError):
                store.save(Preferences(runs_dir=self.root / "new-runs"))
            store.reset()
        self.assertEqual(target.read_bytes(), original)
        self.assertFalse(self.store.path.exists())

    def test_atomic_save_failure_keeps_last_saved_defaults(self):
        before = Preferences(runs_dir=self.root / "first")
        self.store.save(before)
        original = self.store.path.read_bytes()
        with patch("newpat.preferences.os.replace", side_effect=OSError("disk unavailable")):
            with self.assertRaisesRegex(ValidationError, "disk unavailable"):
                self.store.save(Preferences(runs_dir=self.root / "second"))
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertEqual(self.store.load(), before)
        self.assertEqual(set(self.store.path.parent.iterdir()),
                         {self.store.path, self.store.path.with_name("preferences.json.lock")})

    def test_concurrent_edits_merge_nested_fields_and_preserve_removal(self):
        original = Preferences(workflows={"1": {"parallel": "1", "mode": "1"}})
        self.store.save(original)
        first = self.store.load()
        second = PreferencesStore(self.store.path).load()
        self.store.save(first.with_workflow("1", {"mode": "1"}), baseline=first)
        merged = self.store.save(second.with_workflow("1", {"parallel": "1", "mode": "2"}),
                                 baseline=second)
        self.assertEqual(merged.workflows, {"1": {"mode": "2"}})
        self.assertEqual(self.store.load(), merged)

    def test_conflicting_concurrent_field_change_preserves_first_save(self):
        first = self.store.load()
        second = self.store.load()
        self.store.save(replace(first, execution={"cpus": 2}), baseline=first)
        original = self.store.path.read_bytes()
        with self.assertRaisesRegex(ValidationError, "execution.cpus.*altra sessione") as conflict:
            self.store.save(replace(second, execution={"cpus": 4}), baseline=second)
        self.assertEqual(conflict.exception.code, "preferences_conflict")
        self.assertEqual(self.store.path.read_bytes(), original)
        # The same explicit choice is compatible with an already saved value.
        self.store.save(replace(second, execution={"cpus": 2}), baseline=second)
        self.assertEqual(self.store.load().execution, {"cpus": 2})

    def test_concurrent_save_after_reset_does_not_restore_untouched_old_values(self):
        before = Preferences(execution={"execution_mode": "serial"})
        self.store.save(before)
        baseline = self.store.load()
        self.store.reset()
        merged = self.store.save(replace(baseline, update_channel="testing"), baseline=baseline)
        self.assertEqual(merged, Preferences(update_channel="testing"))

    def test_settings_lock_serializes_an_independent_process_and_releases(self):
        context = multiprocessing.get_context("spawn")
        entered, finished = context.Event(), context.Event()
        process = context.Process(target=_save_preferences_process,
                                  args=(str(self.store.path), entered, finished))
        try:
            with self.store._lock():
                process.start()
                self.assertTrue(entered.wait(15), "Child did not reach the save")
                self.assertFalse(finished.wait(0.2), "Child wrote through another process's lock")
                self.assertFalse(self.store.path.exists())
            self.assertTrue(finished.wait(15), "Save did not resume after lock release")
            process.join(15)
            self.assertEqual(process.exitcode, 0)
            self.assertEqual(self.store.load().update_channel, "testing")
            self.store.reset()
        finally:
            if process.is_alive():
                process.terminate()
                process.join(15)

    def test_reset_removes_settings_only_and_keeps_research_files(self):
        self.layout.runs_dir.mkdir()
        result = self.layout.runs_dir / "analysis.txt"
        result.write_text("scientific result", encoding="utf-8")
        self.store.save(Preferences(runs_dir=self.layout.runs_dir))
        self.store.reset()
        self.assertFalse(self.store.path.exists())
        self.assertEqual(result.read_text(encoding="utf-8"), "scientific result")
        self.store.reset()  # Already reset is idempotent.

    def test_editing_copies_does_not_change_saved_workflow_defaults(self):
        prefs = Preferences().with_workflow("4", {"cutoffs": [("A", self.root / "panel.txt")]})
        defaults = prefs.workflow_defaults("4")
        defaults["cutoffs"].append(("B", self.root / "other.txt"))
        self.assertEqual(len(prefs.workflow_defaults("4")["cutoffs"]), 1)
        self.assertEqual(prefs.with_workflow("4", {}).workflow_defaults("4"), {})

    def test_native_cutoff_map_resolves_relative_files_before_persistence(self):
        with chdir(self.root):
            prefs = Preferences().with_workflow("4", {"cutoff_mode": "3", "cutoff_map": "A=panel.txt"})
            self.store.save(prefs)
        self.assertEqual(self.store.load().workflow_defaults("4")["cutoff_map"],
                         f"A={self.root / 'panel.txt'}")
        with self.assertRaisesRegex(ValidationError, "duplicata"):
            Preferences().with_workflow("4", {"cutoff_map": "A=a.txt,A=b.txt"})

    def test_platform_user_config_paths_are_isolated_and_do_not_create_files(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root),
                                     "XDG_CONFIG_HOME": str(self.root / "xdg")}, clear=True):
            with patch("newpat.preferences.sys.platform", "win32"):
                self.assertEqual(preferences_path(), self.root / "NewPat-Desktop" / "preferences.json")
            with patch("newpat.preferences.sys.platform", "linux"):
                self.assertEqual(preferences_path(), self.root / "xdg" / "newpat-desktop" / "preferences.json")
        self.assertFalse((self.root / "NewPat-Desktop").exists())
        self.assertFalse((self.root / "xdg").exists())
        with patch.dict(os.environ, {"NEWPAT_SETTINGS_FILE": str(self.store.path)}, clear=True):
            self.assertEqual(preferences_path(), self.store.path)

    def test_guided_cli_passes_explicit_directory_overrides_to_preferences_layer(self):
        with patch("newpat.cli.ProjectLayout.discover", return_value=self.layout), \
                patch("newpat.cli.DockerComposeRunner"), patch("newpat.cli.Workflows"), \
                patch("newpat.cli.PreferencesStore", return_value=self.store), \
                patch("newpat.cli.run_wizard", return_value=0) as wizard:
            result = main(["--runs-dir", str(self.root / "explicit"), "wizard"])
        self.assertEqual(result, 0)
        self.assertIs(wizard.call_args.kwargs["preferences_store"], self.store)
        self.assertEqual(wizard.call_args.kwargs["directory_overrides"],
                         {"runs_dir": self.root / "explicit"})
        self.assertFalse(self.store.path.parent.exists())

    def test_direct_cli_is_not_affected_by_saved_scientific_preferences(self):
        self.write_document({"schema_version": 1, "workflows": {"4": {"err_const": 0.5}}})
        workflows = Mock()
        with patch.dict(os.environ, {"NEWPAT_SETTINGS_FILE": str(self.store.path)}), \
                patch("newpat.cli.ProjectLayout.discover", return_value=self.layout), \
                patch("newpat.cli.DockerComposeRunner"), \
                patch("newpat.cli.Workflows", return_value=workflows), \
                patch("newpat.cli.PreferencesStore") as store, redirect_stdout(io.StringIO()):
            result = main(["cpi", "--input-dir", "samples", "--pairs", "A:A", "--popfreq", "pop.txt"])
        self.assertEqual(result, 0)
        store.assert_not_called()
        self.assertIsNone(workflows.cpi.call_args.kwargs["err_const"])
        self.assertEqual(workflows.cpi.call_args.kwargs["mother_prefix"], "Mother")


if __name__ == "__main__":
    unittest.main()
