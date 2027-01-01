"""The guided settings persist only deliberate choices and never execute a workflow."""

from contextlib import chdir
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from newpat.errors import ValidationError
from newpat.cli import DEFAULT_ERR_CONST
from newpat.paths import ProjectLayout
from newpat.preferences import Preferences, PreferencesStore
from newpat.wizard import run_wizard
from newpat.terminal import Terminal
from newpat.wizard_forms import Cancelled
from newpat.wizard_settings import GuidedSettings, _native_cutoffs


class WizardSettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        project = self.root / "app"
        project.mkdir()
        self.layout = ProjectLayout(project, self.root, self.root / "data",
                                    self.root / "runs", project / "compose.yaml")
        self.store = PreferencesStore(self.root / "preferences.json")
        self.workflows = Mock()
        self.run = self.layout.runs_dir / "known"
        (self.run / "output").mkdir(parents=True)
        for method in ("dnp_call", "snp_call", "contamination", "cpi"):
            getattr(self.workflows, method).return_value = self.run
        self.bam = self.file("one.bam", "")
        self.bamlist = self.file("bams.txt", "one.bam\n")
        self.ref = self.file("ref.fa", ">chr1\nAC\n")
        self.file("ref.fa.fai", "chr1\t2\t6\t2\t3\n")
        self.panel = self.file("DNP.tsv", "chr1\t2\t3\tAC\tGT\n")
        self.snp = self.file("SNP.tsv", "pos\tref\talt\nchr1:2\tA\tG\n")
        self.pileup = self.file("pileup.txt", "chr1\t2\tA\t1\t.\tI\tread1\n")
        self.popfreq = self.file("freq.tsv", "chr\tpos1\tpos2\tRef_f.pop\tAlt_f.pop\nchr1\t1\t2\t0.5\t0.5\n")

    def file(self, name, contents):
        path = self.root / name
        path.write_text(contents, encoding="utf-8")
        return path

    def invoke(self, answers, **kwargs):
        messages = []
        reader = Mock(side_effect=[str(answer) for answer in answers])
        status = run_wizard(self.workflows, self.layout, err_const=DEFAULT_ERR_CONST,
                            preferences_store=self.store, read=reader,
                            write=messages.append, **kwargs)
        return status, "\n".join(messages)

    def assert_no_analyses(self):
        for method in ("dnp_call", "snp_call", "contamination", "cpi"):
            getattr(self.workflows, method).assert_not_called()
        self.workflows.runner.doctor.assert_not_called()

    def test_two_windows_preserve_disjoint_changes_and_adopt_merged_preferences(self):
        first = GuidedSettings(self.layout, PreferencesStore(self.store.path))
        second = GuidedSettings(self.layout, PreferencesStore(self.store.path))
        first._save(replace(first.preferences, execution={"execution_mode": "serial"}))
        second._save(replace(second.preferences, update_channel="testing"))
        self.assertEqual(self.store.load().execution, {"execution_mode": "serial"})
        self.assertEqual(self.store.load().update_channel, "testing")
        self.assertEqual(second.preferences, self.store.load())
        self.assertEqual(second.execution_options().execution_mode, "serial")

    def test_merged_directory_configuration_is_validated_before_write(self):
        first = GuidedSettings(self.layout, PreferencesStore(self.store.path))
        second = GuidedSettings(self.layout, PreferencesStore(self.store.path))
        first._save(first.preferences.with_directories(data_dir=self.root / "shared"))
        original = self.store.path.read_bytes()
        with self.assertRaisesRegex(ValidationError, "sovrapporsi"):
            second._save(second.preferences.with_directories(runs_dir=self.root / "shared" / "runs"))
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertEqual(second.preferences, Preferences())
        self.assertFalse((self.root / "shared" / "runs").exists())

    def test_execution_form_does_not_overwrite_another_windows_unchanged_fields(self):
        first = GuidedSettings(self.layout, PreferencesStore(self.store.path))
        second = GuidedSettings(self.layout, PreferencesStore(self.store.path))
        first._save(replace(first.preferences, execution={"execution_mode": "serial"}))
        ui = Terminal(read=Mock(side_effect=["2", "2", "9"]), write=lambda text: None)
        second._execution(ui)
        self.assertEqual(self.store.load().execution, {"execution_mode": "serial", "cpus": 2.0})

    def test_conflicting_window_save_keeps_its_effective_preferences(self):
        first = GuidedSettings(self.layout, PreferencesStore(self.store.path))
        second = GuidedSettings(self.layout, PreferencesStore(self.store.path))
        first._save(first.preferences.with_directories(runs_dir=self.root / "first"))
        with self.assertRaisesRegex(ValidationError, "runs_dir.*altra sessione"):
            second._save(second.preferences.with_directories(runs_dir=self.root / "second"))
        self.assertEqual(second.layout, self.layout)
        self.assertEqual(second.preferences, Preferences())
        self.assertFalse((self.root / "second").exists())

    def test_view_configuration_is_read_only_and_help_has_distinct_purpose(self):
        status, output = self.invoke(["5", "6", "0", "7", "2", "3", "4", "5", "0", "0"])
        self.assertEqual(status, 0)
        self.assertFalse(self.store.path.exists())
        self.assert_no_analyses()
        for text in ("Configura", "Guida e informazioni", "Verifica ambiente",
                     "Contamination: tabelle", "Parametri scientifici e costanti", "full_output_*.txt",
                     "programma di installazione"):
            self.assertIn(text, output)

    def test_directories_are_saved_relative_to_selection_and_survive_restart(self):
        with chdir(self.root):
            status, output = self.invoke(["5", "1", "1", '"my data"', "2", "my runs", "9", "0", "0"])
        self.assertEqual(status, 0)
        self.assertEqual(self.store.load().data_dir, self.root / "my data")
        self.assertEqual(self.store.load().runs_dir, self.root / "my runs")
        self.assertTrue((self.root / "my runs").is_dir())
        self.assertTrue(self.run.is_dir())
        self.invoke(["0"])
        self.assertEqual(self.workflows.layout.runs_dir, self.root / "my runs")
        self.assert_no_analyses()
        self.assertIn("prossimi avvii", output)

    def test_cancelled_edits_and_empty_confirmation_never_save(self):
        self.invoke(["5", "1", "2", self.root / "discarded", "", "2", "1", "2", "0", "0", "0"])
        self.assertFalse(self.store.path.exists())
        self.assertFalse((self.root / "discarded").exists())
        self.assert_no_analyses()

    def test_cancel_returns_to_main_from_settings_menus_and_fields_without_saving(self):
        # Both keyboard interruption and the text command escape every nesting level.
        scenarios = {
            "configuration": [],
            "directory_menu": ["1"],
            "directory_field": ["1", "2"],
            "changed_directory": ["1", "2", str(self.root / "discarded")],
            "dnp_menu": ["2"],
            "dnp_mode": ["2", "1"],
            "dnp_reference": ["2", "2"],
            "snp_menu": ["3"],
            "contamination_menu": ["4"],
            "cpi_menu": ["5"],
            "cpi_prefix": ["5", "1"],
            "cpi_cutoff_label": ["5", "4", "2", "5"],
            "cpi_cutoff_path": ["5", "4", "2", "5", "Panel1"],
            "cpi_cutoff_map": ["5", "4", "3", "5"],
            "updates": ["8"],
            "update_channel": ["8", "1"],
            "update_startup": ["8", "2"],
            "changed_update_channel": ["8", "1", "1"],
            "reset_confirmation": ["7"],
        }
        self.store.save(Preferences(runs_dir=self.layout.runs_dir))
        original = self.store.path.read_bytes()
        for name, answers in scenarios.items():
            for cancellation in (":annulla", " :AnNuLlA ", KeyboardInterrupt()):
                with self.subTest(screen=name, cancellation=repr(cancellation)):
                    settings = GuidedSettings(self.layout, self.store)
                    reader = Mock(side_effect=[*answers, cancellation])
                    ui = Terminal(read=reader, write=lambda text: None)
                    expected = KeyboardInterrupt if isinstance(cancellation, KeyboardInterrupt) else Cancelled
                    with self.assertRaises(expected):
                        settings.configure(ui, err_const=DEFAULT_ERR_CONST)
                    self.assertEqual(reader.call_count, len(answers) + 1)
                    self.assertEqual(self.store.path.read_bytes(), original)
                    self.assertEqual(settings.layout.runs_dir, self.layout.runs_dir)
                    self.assertFalse((self.root / "discarded").exists())
        self.assert_no_analyses()

    def test_back_stays_in_configuration_without_saving_pending_edits(self):
        for answers in (["1", "2", ":indietro", "0", "0"],
                        ["2", "3", ":indietro", "0", "0"],
                        ["8", "1", ":indietro", "0", "0"],
                        ["8", "2", ":indietro", "0", "0"]):
            with self.subTest(answers=answers):
                settings = GuidedSettings(self.layout, self.store)
                reader = Mock(side_effect=answers)
                ui = Terminal(read=reader, write=lambda text: None)
                result = settings.configure(ui, err_const=DEFAULT_ERR_CONST)
                self.assertEqual(result, self.layout)
                self.assertEqual(reader.call_count, len(answers))
                self.assertFalse(self.store.path.exists())

    def test_dnp_defaults_are_reused_but_sample_and_run_are_selected_each_time(self):
        self.invoke(["5", "2", "1", "2", "2", self.ref, "3", self.panel, "9", "0", "0"])
        saved = self.store.load().workflow_defaults("1")
        self.assertEqual(saved, {"mode": "2", "reference": self.ref, "panel": self.panel})
        self.assert_no_analyses()
        self.invoke(["1", "", self.bamlist, "", "", "new-run", "1", "0", "0"])
        self.workflows.dnp_call.assert_called_once_with(
            bams=None, bamlist=self.bamlist, reference=self.ref, panel=self.panel,
            parallel=False, run_name="new-run")
        self.assertEqual(self.store.load().workflow_defaults("1"), saved)

    def test_defaults_for_snp_contamination_and_cpi_are_separate(self):
        self.invoke(["5", "3", "1", "2", "2", self.snp, "9",
                     "4", "1", "2", "2", self.panel, "9",
                     "5", "1", "Plasma_", "2", ":vuoto", "3", self.popfreq,
                     "4", "1", "5", self.panel, "6", "0.001", "9", "0", "0"])
        prefs = self.store.load()
        self.assertEqual(prefs.workflow_defaults("2"), {"mode": "2", "panel": self.snp})
        self.assertEqual(prefs.workflow_defaults("3"), {"mode": "2", "panel": self.panel})
        self.assertEqual(prefs.workflow_defaults("4"), {
            "mother_prefix": "Plasma_", "father_prefix": "", "popfreq": self.popfreq,
            "cutoff_mode": "1", "panel": self.panel, "err_const": 0.001})
        self.assert_no_analyses()
        self.invoke(["4", self.root, "M:F", "", "", "", "", "", "", "", "1", "0", "0"])
        self.workflows.cpi.assert_called_once_with(
            input_dir=self.root, pairs="M:F", mother_prefix="Plasma_", father_prefix="",
            popfreq=self.popfreq, panel=self.panel, cutoffs=None, cutoff_map=None,
            err_const=0.001, run_name=None)

    def test_cutoff_defaults_are_absolute_and_can_be_cleared(self):
        with chdir(self.root):
            self.invoke(["5", "5", "4", "3", "5", "group=DNP.tsv", "9", "0", "0"])
        self.assertEqual(self.store.load().workflow_defaults("4")["cutoff_map"], f"group={self.panel}")
        self.invoke(["5", "5", "5", ":vuoto", "9", "0", "0"])
        self.assertNotIn("cutoff_map", self.store.load().workflow_defaults("4"))
        self.invoke(["5", "5", "4", "2", "5", "group", self.panel, "", "9", "0", "0"])
        self.assertEqual(self.store.load().workflow_defaults("4")["cutoffs"], [("group", self.panel)])
        self.invoke(["5", "5", "5", "4", "9", "0", "0"])
        self.assertNotIn("cutoffs", self.store.load().workflow_defaults("4"))
        self.assert_no_analyses()

    def test_native_cutoff_defaults_accept_snp_and_dnp_and_survive_restart(self):
        snp_panel = self.file("SNP-cutoff.tsv", "chr\tpos\nchr1\t100\n")
        for label, panel in (("SNP", snp_panel), ("DNP", self.panel)):
            with self.subTest(label=label), chdir(self.root):
                status, output = self.invoke([
                    "5", "5", "4", "3", "5", f"{label}={panel.name}", "9", "0", "0"])
                self.assertEqual(status, 0, output)
                saved = PreferencesStore(self.store.path).load().workflow_defaults("4")
                self.assertEqual(saved["cutoff_map"], f"{label}={panel}")
                self.assertEqual(_native_cutoffs(saved["cutoff_map"]), saved["cutoff_map"])
        self.assert_no_analyses()

    def test_native_cutoff_defaults_still_reject_invalid_panels_and_labels(self):
        invalid = self.file("invalid.tsv", "chr\tpos\nchr1\tnot-a-position\n")
        for value in (f"bad={invalid}", f"missing={self.root / 'absent.tsv'}",
                      f"same={self.panel},same={self.panel}"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                _native_cutoffs(value)

    def test_missing_saved_file_is_reprompted_without_losing_other_defaults(self):
        self.store.save(Preferences(workflows={"2": {"mode": "2", "panel": self.root / "missing.tsv"}}))
        status, output = self.invoke(["2", "", self.pileup, "", self.snp, "", "1", "0", "0"])
        self.assertEqual(status, 0)
        self.assertIn("non trovato", output)
        self.assertEqual(self.workflows.snp_call.call_args.kwargs["panel"], self.snp)
        self.assertEqual(self.store.load().workflow_defaults("2")["panel"], self.root / "missing.tsv")

    def test_missing_cutoff_default_can_be_replaced_before_execution(self):
        missing = self.root / "missing-cutoff.tsv"
        self.store.save(Preferences(workflows={"4": {
            "cutoff_mode": "2", "cutoffs": [("old", missing)], "popfreq": self.popfreq}}))
        status, output = self.invoke([
            "4", self.root, "M:F", "", "", "", "", "1", "2", "new", self.panel,
            "", "", "", "1", "0", "0"])
        self.assertEqual(status, 0)
        self.assertIn("Sostituire l'elenco", output)
        self.assertEqual(self.workflows.cpi.call_args.kwargs["cutoffs"], [("new", self.panel)])
        self.assertEqual(self.store.load().workflow_defaults("4")["cutoffs"], [("old", missing)])

    def test_explicit_session_directory_wins_while_saved_future_value_is_retained(self):
        override = self.root / "explicit"
        self.invoke(["5", "1", "2", self.root / "next-time", "9", "0", "0"],
                    directory_overrides={"runs_dir": override})
        self.assertEqual(self.workflows.layout.runs_dir, override)
        self.assertEqual(self.store.load().runs_dir, self.root / "next-time")
        self.invoke(["0"])
        self.assertEqual(self.workflows.layout.runs_dir, self.root / "next-time")

    def test_malformed_settings_require_explicit_reset_and_preserve_analysis_files(self):
        self.store.path.write_text("{broken", encoding="utf-8")
        status, output = self.invoke(["1", "5", "2", "7", "0", "0", "0"])
        self.assertEqual(status, 0)
        self.assertEqual(self.store.path.read_text(), "{broken")
        self.assertIn("Impostazioni da correggere", output)
        self.assertIn("preferenze condivise fra interfaccia desktop e terminale guidato", output)
        self.assertIn("profili salvati", output)
        self.assert_no_analyses()
        self.invoke(["5", "7", "1", "0", "0"])
        self.assertFalse(self.store.path.exists())
        self.assertTrue(self.run.is_dir())
        self.assertTrue(self.bam.exists())

    def test_saved_overlapping_directories_can_be_corrected_from_configuration(self):
        self.store.save(Preferences(runs_dir=self.layout.data_dir / "nested"))
        status, output = self.invoke(["1", "5", "1", "2", self.root / "repaired", "9", "0", "0"])
        self.assertEqual(status, 0)
        self.assertIn("senza sovrapporsi", output)
        self.assertEqual(self.store.load().runs_dir, self.root / "repaired")
        self.assert_no_analyses()

    def test_empty_review_never_launches_analysis(self):
        self.invoke(["2", "2", self.pileup, self.snp, "", "", "0"])
        self.assert_no_analyses()

    def test_failed_save_keeps_effective_defaults_and_original_file(self):
        self.store.save(Preferences(runs_dir=self.layout.runs_dir))
        original = self.store.path.read_bytes()
        self.store.save = Mock(side_effect=OSError("Accesso negato"))
        status, output = self.invoke(["5", "1", "2", self.root / "new", "9", "0", "0", "0"])
        self.assertEqual(status, 0)
        self.assertIn("Accesso negato", output)
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertEqual(self.workflows.layout.runs_dir, self.layout.runs_dir)


if __name__ == "__main__":
    unittest.main()
