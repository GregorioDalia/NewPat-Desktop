"""Desktop adapters preserve caller selection, validated plans and recorded outcomes."""
from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
from functools import partial
import errno
import json
import io
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from newpat.errors import DesktopMessageError, RuntimeExecutionError, RuntimeInterruptedError, ValidationError
from newpat.experiments.progress import ProgressSnapshot
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.transport import DockerTransport
from newpat.desktop.admission import DesktopAdmission
from newpat.desktop.jobs import GuiRunner, Job, JobManager
from newpat.desktop.plan import prepare_analysis
from newpat.desktop.service import GuiService
from newpat.paths import ProjectLayout
from newpat.preferences import Preferences, PreferencesStore


def write_completed_calls(output, steps):
    """Supply the terminal evidence for locally simulated GUI jobs."""
    records = []
    for step in steps:
        record = dict(step, status="succeeded", exit_code=0)
        if step["workflow"] == "dnp-call":
            tables = []
            for index, sample in enumerate(step["inputs"]["samples"], 1):
                relative = f"steps/{step['id']}/output/individual_outputs/full_output_sample_{index:04d}.txt"
                path = output / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"chr\tpos1\tpos2\tGT\ttotal_count\nchr1\t2\t3\t0/0\t7\n")
                tables.append({"sample": sample, "path": relative, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
            record["artifacts"] = {"dnp-tables": tables}
        records.append(record)
    state = {"schema_version": 1, "interface": "workflow-plan-execution-v2",
             "status": "succeeded", "exit_code": 0, "steps": records}
    (output / "workflow-state.json").write_text(json.dumps(state), encoding="utf-8")


class GuiFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        # Isolate the ticket directory while forwarding the real desktop wake-up event.
        self.enterContext(patch("newpat.desktop.jobs.DesktopAdmission",
                                new=partial(DesktopAdmission, home=self.root)))
        project = self.root / "project"
        project.mkdir()
        (project / "compose.yaml").write_text("services: {}\n")
        self.layout = ProjectLayout(project, self.root, self.root / "data", self.root / "runs", project / "compose.yaml")
        self.store = PreferencesStore(self.root / "settings" / "preferences.json")
        self.samples = [{"id": name, "path": str(self.file(name + " with spaces.bam", name)), "kind": "bam"}
                        for name in ("Plasma", "Mother", "Father", "Child")]
        self.reference = self.root / "ref.fa"
        self.reference.write_bytes(b">chr1\nACGT\n")
        self.file("ref.fa.fai", "chr1\t4\t6\t4\t5\n")
        self.dnp_panel = self.file("dnp.tsv", "chr1\t2\t3\tCG\tAT\n")
        self.snp_panel = self.file("snp.tsv", "chr\tpos\tref\talt\nchr1\t2\tC\tA\n")
        self.dnp_freq = self.file("dnp-pop.tsv", "chr\tpos1\tpos2\tRef_f.pop\tAlt_f.pop\nchr1\t2\t3\t0.6\t0.4\n")
        self.snp_freq = self.file("snp-pop.tsv", "chr\tpos\tRef_f.pop\tAlt_f.pop\nchr1\t2\t0.6\t0.4\n")
        self.tables = {marker: [{"id": name, "path": str(self.file(marker + "-" + name + ".tsv",
            ("chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\nchr1\t2\t3\tCG\tAT\t50\t50\t0\t100\n"
             if marker == "DNP" else "chr\tpos\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\nchr1\t2\tC\tA\t50\t50\t0\t100\n"))), "kind": marker.lower() + "-table"}
            for name in ("Plasma", "Mother", "Father", "Child")] for marker in ("DNP", "SNP")}

    def file(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def draft(self, caller="dnp", dnp=None, snp=None):
        dnp, snp = list(dnp or []), list(snp or [])
        branches = {"DNP": dnp, "SNP": snp}
        selected = set(dnp + snp)
        return {"name": "Esperimento à due campioni", "caller": caller,
                "samples": deepcopy(self.samples) if caller != "tables" else
                    (deepcopy(self.tables["DNP"]) if dnp else []) + (deepcopy(self.tables["SNP"]) if snp else []),
                "branches": branches, "reference": str(self.reference) if caller != "tables" else None,
                "resources": {"DNP": {"panel": str(self.dnp_panel), "popfreq": str(self.dnp_freq),
                                       "contamination_panel": str(self.dnp_panel)},
                              "SNP": {"panel": str(self.snp_panel), "popfreq": str(self.snp_freq),
                                       "contamination_panel": str(self.snp_panel)}},
                "families": {"cpi": [{"id": "Prenatal", "mother": "Plasma", "father": "Father"}] if "cpi" in selected else [],
                             "cpin": [{"id": "Postnatal", "mother": "Mother", "father": "Father", "child": "Child"}] if "cpin" in selected else []},
                "scientific_settings": {}, "execution": {}}

    def service(self, **kwargs):
        return GuiService(self.layout, preferences_store=self.store, **kwargs)


class GuiPlanTests(GuiFixture):
    def test_bai_choice_is_scoped_to_one_preview_and_checked_before_launch(self):
        for language in ("it", "en"):
            service = self.service()
            service.ui_save({"language": language, "reduce_motion": False})
            draft = self.draft("both")
            bai = self.root / "manual.bai"
            bai.write_bytes(b"BAI\1" + bytes(16))
            draft["samples"][0]["bam_index"] = {"mode": "external", "path": str(bai)}
            draft["samples"][1]["bam_index"] = {"mode": "export", "path": str(self.root)}
            preview = service.plan_preview(draft)
            first, second, third, fourth = preview["alignment_indexes"]
            self.assertEqual((first["sample_id"], first["bai"]), ("Plasma", str(bai)))
            self.assertEqual(second["folder"], str(self.root))
            self.assertEqual(third["requested"], "generate")
            self.assertNotIn("folder", fourth)
            token = preview["preview_id"]
            with self.assertRaisesRegex(ValidationError, "Confirm|Conferma"):
                service.analysis_start(token)
            with self.assertRaisesRegex(ValidationError, "Confirm|Conferma"):
                service.analysis_start(token, confirm_external_bai=1)
            bai.write_bytes(b"BAI\1" + bytes(15) + b"x")
            with self.assertRaisesRegex(ValidationError, "Plasma"):
                service.analysis_start(token, confirm_external_bai=True)
            self.assertFalse(service.jobs.list())
            repeated = service._reuse_draft(None, {"id": "test", "draft": draft}, {"metadata": {}})
            self.assertEqual(repeated["samples"][0]["bam_index"], draft["samples"][0]["bam_index"])
            self.assertNotIn("bam_index", repeated["samples"][1])
            self.assertIn("bam_index", draft["samples"][1])
            with self.assertRaisesRegex(ValidationError, "Confirm|Conferma"):
                service.analysis_start(service.plan_preview(repeated)["preview_id"])
            bai.unlink()
            with self.assertRaisesRegex(ValidationError, "Plasma"):
                service.plan_preview(draft)

    def test_two_callers_require_distinct_panels_and_accept_corrected_preview(self):
        for language, explanation in (("it", "due file diversi"), ("en", "two different files")):
            service = self.service()
            service.ui_save({"language": language, "reduce_motion": False})
            draft = self.draft("both")
            draft["samples"] = draft["samples"][:1]
            for panel in (self.dnp_panel, self.snp_panel):
                with self.subTest(language=language, assigned_twice=panel.name):
                    for marker in ("DNP", "SNP"):
                        draft["resources"][marker]["panel"] = str(panel)
                    with self.assertRaisesRegex(ValidationError, explanation) as failure:
                        service.plan_preview(draft)
                    self.assertIn("DNP", str(failure.exception))
                    self.assertIn("SNP", str(failure.exception))
                    self.assertEqual(service.jobs.list(), [])
                    # A hidden field left over from a previous selection cannot
                    # prevent a valid single-caller experiment.
                    active = "dnp" if panel == self.dnp_panel else "snp"
                    one = service.plan_preview(dict(draft, caller=active))
                    self.assertEqual([s["workflow"] for s in one["steps"]], [active + "-call"])
            draft["resources"]["DNP"]["panel"] = str(self.dnp_panel)
            both = service.plan_preview(draft)
            self.assertEqual([s["workflow"] for s in both["steps"]], ["dnp-call", "snp-call"])

    def test_empty_sam_mask_is_not_the_default_or_zero(self):
        for marker in ("dnp", "snp"):
            draft = self.draft(marker)
            settings = {"excluded_flags": None}
            draft["scientific_settings"] = {marker + "-call": settings}
            for language, text in (("en", "flag mask"), ("it", "maschera dei flag")):
                with self.assertRaisesRegex(ValidationError, text):
                    prepare_analysis(draft, self.layout, language=language)
            settings["excluded_flags"] = 0
            result = prepare_analysis(draft, self.layout)
            self.assertEqual(result.preview["steps"][0]["parameters"]["scientific_settings"]["excluded_flags"], 0)

    def test_preview_identifies_invalid_fields_in_the_selected_language(self):
        for language, sample, father, panel, fetal in (
                ("it", "Nome campione", "Padre", "file di ogni pannello CPI", "regionali"),
                ("en", "Sample name", "Father", "file for each CPI panel", "regional")):
            with self.subTest(language=language):
                service = self.service()
                service.ui_save({"language": language, "reduce_motion": False})
                draft = self.draft("tables", dnp=["cpi"])
                draft["samples"][0]["id"] = " "
                with self.assertRaisesRegex(ValidationError, sample):
                    service.plan_preview(draft)
                draft = self.draft("tables", dnp=["cpi"])
                draft["families"]["cpi"][0]["father"] = ""
                with self.assertRaisesRegex(ValidationError, father):
                    service.plan_preview(draft)
                draft = self.draft("tables", dnp=["cpi"])
                draft["families"]["cpi"][0]["father"] = "Missing"
                expected = "campione Missing non disponibile" if language == "it" else "sample Missing is unavailable"
                with self.assertRaisesRegex(ValidationError, expected):
                    service.plan_preview(draft)
                draft = self.draft("tables", dnp=["cpi"])
                draft["resources"]["DNP"]["cpi_cutoffs"] = [{"label": "Cutoff", "path": ""}]
                with self.assertRaisesRegex(ValidationError, panel):
                    service.plan_preview(draft)
                draft = self.draft("tables", dnp=["cpi"])
                draft["fetal_sex"] = {"id": "Plasma", "source": "sample-tables", "regional": False}
                with self.assertRaisesRegex(ValidationError, fetal):
                    service.plan_preview(draft)

    def test_duplicate_sample_id_is_identified_in_both_preview_languages(self):
        draft = self.draft("tables", dnp=["cpin"])
        draft["samples"][1]["id"] = "plasma"
        for language, phrase in (("en", "Duplicate sample ID"), ("it", "ID campione duplicato")):
            with self.subTest(language=language), self.assertRaisesRegex(
                    ValidationError, phrase + ".*plasma") as failure:
                prepare_analysis(draft, self.layout, language=language)
            self.assertEqual(failure.exception.code, "sample.duplicate_id")
            self.assertEqual(failure.exception.translations[language], str(failure.exception))

    def test_inactive_autosomal_caller_reports_regional_panel_error_in_preview_language(self):
        for language, expected in (("en", "maternal BAM"), ("it", "BAM materno")):
            with self.subTest(language=language):
                service = self.service()
                service.ui_save({"language": language, "reduce_motion": False})
                draft = self.draft("snp")
                draft["fetal_sex"] = {"id": "Plasma", "source": "bam", "panels": {
                    "autosomes": "DNP", "x": {"marker": "DNP", "path": str(self.dnp_panel)},
                    "y": {"marker": "SNP", "path": str(self.snp_panel)},
                }}
                with self.assertRaisesRegex(ValidationError, expected):
                    service.plan_preview(draft)

    def test_imported_count_and_frequency_errors_follow_preview_language(self):
        draft = self.draft("tables", dnp=["cpi"])
        table = Path(draft["samples"][0]["path"])
        original = table.read_bytes()
        for path, invalid, it, en in (
            (table, original.replace(b"\t100", b"\t101", 1), "total_count diverso", "total_count differs"),
            (table, original.replace(b"pos1", b"start"), "attese coordinate", "expected SNP"),
            (table, original + original.splitlines()[1] + b"\n", "coordinate duplicate", "duplicate coordinates"),
            (table, original + b"chr1\t2\n", "riga 3", "row 3"),
            (table, original + b"\xff\n", "codifica non valida", "invalid encoding"),
            (self.dnp_freq, self.dnp_freq.read_bytes().replace(b"0.6", b"-1"), "riga 2", "row 2"),
        ):
            previous = path.read_bytes()
            self.assertNotEqual(invalid.splitlines(), previous.splitlines())
            try:
                for ending in (b"\n", b"\r\n"):
                    content = ending.join(invalid.splitlines()) + ending
                    path.write_bytes(content)
                    for lang, expected in (("en", en), ("it", it)):
                        with self.subTest(lang=lang, expected=expected, ending=ending):
                            with self.assertRaises(ValidationError) as error:
                                prepare_analysis(draft, self.layout, Preferences(), language=lang)
                            self.assertIn(path.name, str(error.exception))
                            self.assertIn(expected, str(error.exception))
                            if "total_count" in expected:
                                self.assertEqual(error.exception.code, "input.total_count_mismatch")
                                self.assertIn(it, error.exception.translations["it"])
                                self.assertIn(en, error.exception.translations["en"])
                            self.assertEqual(path.read_bytes(), content)
            finally:
                path.write_bytes(previous)
        self.assertFalse(self.layout.runs_dir.exists())

    def test_shared_family_counts_require_tabs_for_contamination_participants_only(self):
        for marker in ("SNP", "DNP"):
            for module in ("cpi", "cpin"):
                draft = self.draft("tables", **{marker.lower(): ["contamination", module]})
                paths = {s["id"]: Path(s["path"]) for s in draft["samples"]}
                # Plasma is a prenatal participant but is not tested for contamination.
                plasma = paths["Plasma"]
                plasma.write_text(plasma.read_text().replace("\t", " "))
                prepared = prepare_analysis(draft, self.layout)
                self.assertEqual([s["workflow"] for s in prepared.preview["steps"]], ["contamination", module])
                participants = ("Father",) if module == "cpi" else ("Mother", "Father", "Child")
                for role in participants:
                    path = paths[role]
                    header, row = path.read_text().splitlines()
                    for index in (1, 2):
                        lines = [header, row]
                        lines[index - 1] = lines[index - 1].replace("\t", " ")
                        contents = "\n".join(lines) + "\n"
                        path.write_text(contents)
                        for language, words in (("en", ("Contamination", "tabs", f"row {index}")),
                                                ("it", ("Contaminazione", "tabulazioni", f"riga {index}"))):
                            with self.subTest(marker=marker, module=module, role=role, line=index, language=language):
                                with self.assertRaises(ValidationError) as error:
                                    prepare_analysis(draft, self.layout, language=language)
                                for text in (*words, path.name):
                                    self.assertIn(text, str(error.exception))
                                self.assertEqual(path.read_text(), contents)
                                self.assertFalse(self.layout.runs_dir.exists())
                        cpi_only = self.draft("tables", **{marker.lower(): [module]})
                        self.assertEqual(prepare_analysis(cpi_only, self.layout).preview["steps"][0]["workflow"], module)
                    path.write_text(f"{header}\n{row}\n")

    def test_contamination_requires_alleles_in_counts_even_with_a_complete_panel(self):
        for marker in ("SNP", "DNP"):
            draft = self.draft("tables", **{marker.lower(): ["contamination"]})
            table = Path(draft["samples"][1]["path"])
            rows = [line.split("\t") for line in table.read_text().splitlines()]
            for missing in (("ALT",), ("REF",), ("ALT", "REF")):
                keep = [i for i, column in enumerate(rows[0]) if column not in missing]
                contents = "".join("\t".join(row[i] for i in keep) + "\n" for row in rows)
                table.write_text(contents, encoding="utf-8")
                for lang, message in (("it", "colonne mancanti in"), ("en", "missing columns in")):
                    with self.subTest(marker=marker, lang=lang, missing=missing):
                        with self.assertRaises(ValidationError) as error:
                            prepare_analysis(draft, self.layout, Preferences(), language=lang)
                        self.assertIn(f"{message} {table.name}: {', '.join(missing)}", str(error.exception))
                        self.assertEqual(table.read_text(), contents)
                        self.assertFalse(self.layout.runs_dir.exists())

    def test_imported_contamination_allele_error_identifies_file_and_row_in_both_languages(self):
        draft = self.draft("tables", snp=["contamination"])
        table = Path(draft["samples"][1]["path"])
        table.write_bytes(table.read_bytes() + b"chr1\t3\tC\tA,G\t1\t0\t0\t1\n")
        for lang, location in (("en", "row 3"), ("it", "riga 3")):
            with self.subTest(lang=lang), self.assertRaisesRegex(
                    ValidationError, rf"{table.name}: {location}, .*ALT.*SNP"):
                prepare_analysis(draft, self.layout, Preferences(), language=lang)
        self.assertFalse(self.layout.runs_dir.exists())

    def test_review_from_father_explicitly_filters_all_cpi_tables_and_leaves_other_modules_intact(self):
        service = self.service()
        draft = self.draft("tables", dnp=["cpi", "cpin", "contamination"])
        for row in draft["samples"]:
            path = Path(row["path"])
            original = path.read_text()
            next_row = original.splitlines()[1].replace("2\t3", "3\t4")
            if row["id"] == "Plasma":
                original = original.replace("chr1\t", "1\t")
            path.write_text(original + next_row + "\n")
        preview = service.plan_preview(draft)
        source = {"preview_id": preview["preview_id"], "step": "dnp_cpi", "sample": "dnp_Father"}
        page = service.call("plan.loci", {**source, "limit": 1})
        original = {r["path"]: Path(r["path"]).read_bytes() for r in draft["samples"]}
        with patch("newpat_scientific.locus_review.hashlib", wraps=hashlib) as hashing:
            second = service.call("plan.loci", {**source, "offset": 1, "limit": 1})
            self.assertEqual(second["rows"][0]["locus"], ["chr1", 3, 4])
            self.assertEqual(second["source_sha256"], page["source_sha256"])
            stamp = Path(next(r["path"] for r in draft["samples"] if r["id"] == "Father")).stat()
            if stamp.st_ino and stamp.st_ctime_ns:
                hashing.sha256.assert_not_called()
        with self.assertRaisesRegex(ValidationError, "corrisponde"):
            service.plan_review_loci(**source, source_sha256="0" * 64, loci=[page["rows"][0]["locus"]])
        selected = service.call("plan.review_loci", {**source, "source_sha256": page["source_sha256"],
                                                      "loci": [page["rows"][0]["locus"]]})
        rows = selected["locus_reviews"]["dnp_cpi"]
        self.assertEqual(rows["dnp_Father"]["loci"], [["chr1", 2, 3]])
        self.assertEqual(rows["dnp_Plasma"]["loci"], [["1", 2, 3]])
        self.assertEqual([s["id"] for s in selected["steps"] if "locus_reviews" in s["parameters"]], ["dnp_cpi"])
        self.assertNotIn("locus_reviews", draft)
        self.assertEqual(original, {path: Path(path).read_bytes() for path in original})
        with self.assertRaises(ValidationError):
            service.plan_loci(preview["preview_id"], "dnp_cpi", "dnp_Child")
        ready = {**draft, **{k: selected[k] for k in ("locus_reviews", "locus_review_families")}}
        ready["families"]["cpi"][0]["id"] = "Another"
        with self.assertRaisesRegex(ValidationError, "famiglie"):
            service.plan_preview(ready)
        undone = service.call("plan.review_loci", {**source, "preview_id": selected["preview_id"],
                                                   "source_sha256": page["source_sha256"], "loci": []})
        self.assertFalse(undone["locus_reviews"])
        self.assertFalse(undone["locus_review_families"])

    def test_review_isolated_to_one_pair_or_trio_even_with_shared_relatives(self):
        service = self.service()
        draft = self.draft("tables", snp=["cpi", "cpin", "contamination"])
        for row in draft["samples"]:
            path = Path(row["path"])
            text = path.read_text()
            path.write_text(text + text.splitlines()[1].replace("chr1\t2", "chr1\t3") + "\n")
        paternal_counts = next(Path(r["path"]).read_text() for r in draft["samples"] if r["id"] == "Father")
        for other in ("FatherB", "FatherC"):
            draft["samples"].append({"id": other, "kind": "snp-table",
                                     "path": str(self.file(other + ".tsv", paternal_counts))})
            for families in draft["families"].values():
                families.append({**families[0], "id": families[0]["id"] + other[-1], "father": other})
        original = {r["path"]: Path(r["path"]).read_bytes() for r in draft["samples"]}

        def review(preview, family, sample, loci, reasons):
            target, = [t for t in preview["reviewable_tables"] if t["families"] == [family] and t["sample"] == sample]
            params = dict(preview_id=preview["preview_id"], step=target["step"], sample=sample)
            page = service.plan_loci(**params)
            result = service.plan_review_loci(**params, source_sha256=page["source_sha256"], loci=loci, reasons=reasons)
            return result, target["step"]

        for family, members in (("Prenatal", {"snp_Father", "snp_Plasma"}),
                                ("Postnatal", {"snp_Father", "snp_Mother", "snp_Child"})):
            with self.subTest(family=family):
                initial = service.plan_preview(draft)
                self.assertEqual(len(initial["steps"]), 3)
                selected, first = review(initial, family, "snp_Father", [["chr1", 3], ["chr1", 2]], [" low ", ""])
                self.assertEqual(len(selected["steps"]), 4)  # Two unreviewed families still run together.
                self.assertEqual(set(selected["locus_reviews"]), {first})
                self.assertEqual(set(selected["locus_reviews"][first]), members)
                for table in selected["locus_reviews"][first].values():
                    self.assertEqual(table["loci"], [["chr1", 2], ["chr1", 3]])
                    self.assertEqual(table["reasons"], ["", "low"])
                relative = "snp_Plasma" if family == "Prenatal" else "snp_Mother"
                updated, _ = review(selected, family, relative, [["chr1", 2]], ["edited"])
                both, second = review(updated, family + "B", relative, [["chr1", 3]], ["independent"])
                self.assertEqual(set(both["locus_reviews"]), {first, second})
                self.assertEqual(both["locus_reviews"][first]["snp_Father"]["reasons"], ["edited"])
                self.assertEqual(both["locus_reviews"][second]["snp_FatherB"]["reasons"], ["independent"])
                self.assertEqual(both["locus_reviews"][first][relative]["loci"], [["chr1", 2]])
                self.assertEqual(both["locus_reviews"][second][relative]["loci"], [["chr1", 3]])
                reset, _ = review(both, family, relative, [], [])
                self.assertEqual(reset["locus_reviews"], {second: both["locus_reviews"][second]})
                self.assertEqual(len(reset["steps"]), 4)
                self.assertEqual(original, {path: Path(path).read_bytes() for path in original})

    def test_cpi_review_pins_a_relative_table_even_when_the_selected_site_is_absent(self):
        service = self.service()
        draft = self.draft("tables", snp=["cpin"])
        child = next(Path(r["path"]) for r in draft["samples"] if r["id"] == "Child")
        child.write_text(child.read_text().replace("chr1\t2", "chr1\t3"))
        preview = service.plan_preview(draft)
        params = dict(preview_id=preview["preview_id"], step="snp_cpin", sample="snp_Father")
        page = service.plan_loci(**params)
        selected = service.plan_review_loci(**params, source_sha256=page["source_sha256"], loci=[["chr1", 2]])
        self.assertEqual(selected["locus_reviews"]["snp_cpin"]["snp_Child"], {
            "source_sha256": hashlib.sha256(child.read_bytes()).hexdigest(), "loci": []})
        child.write_text(child.read_text().replace("chr1\t3", "chr1\t2"))
        with self.assertRaisesRegex(ValidationError, "cambiata"):
            service.plan_preview({**draft, **{k: selected[k] for k in ("locus_reviews", "locus_review_families")}})

    def test_preview_identifies_the_caller_with_incompatible_acquisition_settings(self):
        for workflow in ("snp-call", "dnp-call"):
            draft = self.draft("both")
            draft["scientific_settings"] = {workflow: {"min_base_quality": 0}}
            with self.subTest(workflow=workflow), self.assertRaises(ValidationError) as error:
                prepare_analysis(draft, self.layout)
            self.assertEqual(error.exception.code, f"plan.{workflow}.overlapping_reads")

    def test_cli_experiment_offers_igv_for_recorded_bams_only(self):
        from newpat.experiments.workflows import Workflows

        bam = Path(self.samples[0]["path"])
        runner = DockerComposeRunner(self.layout, dry_run=True, transport=DockerTransport(dry_run=True))
        run = Workflows(self.layout, runner).analyze(
            caller="snp", analyses=[], samples=[("Plasma", bam)], reference=self.reference,
            snp_panel=self.snp_panel, dnp_tables=[("Other", Path(self.tables["DNP"][0]["path"]))],
            dnp_analyses=["contamination"], dnp_contamination_panel=self.dnp_panel, run_name="cli-igv")
        service = self.service()
        self.assertTrue(service.call("runs.get", {"run_id": run.name})["has_igv_inputs"])
        selection = service.call("run.igv", {"run_id": run.name})
        binding = selection["tracks"][0].pop("archive_input")
        self.assertEqual(binding["sha256"], hashlib.sha256(bam.read_bytes()).hexdigest())
        self.assertEqual(binding["identity"]["mtime_ns"], str(bam.stat().st_mtime_ns))
        self.assertEqual(selection, {
            "reference": {"fasta": str(self.reference), "index": "",
                          "fasta_sha256": hashlib.sha256(self.reference.read_bytes()).hexdigest(),
                          "index_sha256": hashlib.sha256(Path(str(self.reference) + ".fai").read_bytes()).hexdigest()},
            "tracks": [{"name": "Plasma", "path": str(bam)}], "locus": "all"})

    def test_independent_callers_and_asymmetric_downstream_branches(self):
        for caller, expected in (("dnp", ["dnp-call"]), ("snp", ["snp-call"] * 4),
                                 ("both", ["dnp-call"] + ["snp-call"] * 4)):
            with self.subTest(caller=caller):
                prepared = prepare_analysis(self.draft(caller), self.layout)
                self.assertEqual([s["workflow"] for s in prepared.preview["steps"]], expected)
        prepared = prepare_analysis(self.draft("both", ["contamination"], ["cpi", "cpin"]), self.layout)
        ids = {s["id"] for s in prepared.preview["steps"]}
        self.assertIn("dnp_contamination", ids)
        self.assertIn("snp_cpi", ids)
        self.assertIn("snp_cpin", ids)
        self.assertNotIn("snp_contamination", ids)
        self.assertNotIn("dnp_cpi", ids)
        self.assertFalse(self.layout.runs_dir.exists(), "preview must not create a run")

    def test_registered_reference_uses_one_complete_read_per_preview_and_rechecks_at_launch(self):
        from newpat.desktop import references
        from newpat.experiments.workflows import Workflows

        catalog = self.service().reference_catalog("it")
        entry = catalog.register("custom", self.reference)
        draft = dict(self.draft(), reference_id=entry["id"])
        # A stale label or digest in a reopened draft is never evidence.
        draft["reference_genome"] = {"fasta_sha256": "0" * 64}
        with (patch.object(references, "_file_sha256", wraps=references._file_sha256) as digest,
              patch.object(references, "verify_layout", side_effect=AssertionError("layout already checked")),
              patch("newpat.experiments.workflow_inputs.verify_layout", side_effect=AssertionError("double scan"))):
            for _ in range(2):
                prepared = prepare_analysis(draft, self.layout, reference_catalog=catalog)
                self.assertEqual(prepared.preview["reference_genome"]["fasta_sha256"], entry["fasta_sha256"])
                reads = [call for call in digest.call_args_list if call.args[0] == self.reference]
                self.assertEqual(len(reads), 1)
                self.assertFalse(reads[0].kwargs.get("preview"))
                digest.reset_mock()
            runner = DockerComposeRunner(self.layout, dry_run=True, transport=DockerTransport(dry_run=True))
            run = Workflows(self.layout, runner).analyze(caller="dnp", analyses=[], **deepcopy(prepared.inputs))
            plan = json.loads((run / "work/engine-plan.json").read_bytes())
            self.assertEqual(plan["steps"], prepared.preview["steps"])
            self.assertNotIn("reviewed_reference", prepared.draft)

    def test_launch_rejects_replaced_reference_or_indexes_even_with_unchanged_metadata(self):
        from newpat.errors import InputValidationError
        from newpat.experiments.workflows import Workflows
        from reference_fixtures import bgzf_block

        for registered in (False, True):
            for suffix in ("", ".fai", ".gzi"):
                with self.subTest(registered=registered, suffix=suffix):
                    ref = self.root / "test.fa.gz"
                    ref.write_bytes(bgzf_block(b">chr1\nACGT\n") + bgzf_block(b""))
                    Path(str(ref) + ".fai").write_bytes(b"chr1\t4\t6\t4\t5\n")
                    Path(str(ref) + ".gzi").write_bytes(bytes(8))
                    draft = dict(self.draft(), reference=str(ref))
                    catalog = self.service().reference_catalog("it")
                    if registered:
                        draft["reference_id"] = catalog.register("custom", ref)["id"]
                    prepared = prepare_analysis(draft, self.layout, reference_catalog=catalog)
                    target = Path(str(ref) + suffix)
                    raw = target.read_bytes()
                    target.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
                    runner = Mock()
                    with (patch("newpat.experiments.workflow_inputs.input_stat_snapshot", return_value={}),
                          self.assertRaises(InputValidationError) as raised):
                        Workflows(self.layout, runner).analyze(caller="dnp", analyses=[], **prepared.inputs)
                    self.assertEqual(raised.exception.filename, target.name)
                    self.assertEqual(raised.exception.code, "input_changed")
                    runner.record_run.assert_not_called()
                    runner.run.assert_not_called()

    def test_unregistered_layout_cannot_be_authorized_by_draft_or_another_path(self):
        from newpat.experiments.workflows import Workflows

        draft = self.draft()
        prepared = prepare_analysis(draft, self.layout)
        draft["reference_genome"] = prepared.preview["reference_genome"]
        other = self.root / "other.fa"
        other.write_bytes(self.reference.read_bytes())
        Path(str(other) + ".fai").write_bytes(Path(str(self.reference) + ".fai").read_bytes())
        with self.assertRaisesRegex(ValidationError, "other.fa"):
            Workflows(self.layout, Mock()).analyze(caller="dnp", analyses=[],
                                                   **{**prepared.inputs, "reference": other})
        Path(str(self.reference) + ".fai").write_bytes(b"chr1\t4\t5\t4\t5\n")
        with self.assertRaisesRegex(ValidationError, "indexes do not match"):
            prepare_analysis(draft, self.layout, language="en")

    def test_named_reference_is_bound_to_the_reviewed_fasta_and_reopened_in_igv(self):
        from newpat.desktop.results import ResultsStore
        from test_gui_igv import _bam

        entry = {"id": "reference-1", "build": "grch38", "label": "UCSC hg38",
                 "fasta": str(self.reference), "index": str(self.reference) + ".fai",
                 "naming": "chr", "fasta_sha256": hashlib.sha256(self.reference.read_bytes()).hexdigest(),
                 "index_sha256": hashlib.sha256(Path(str(self.reference) + ".fai").read_bytes()).hexdigest()}
        catalog = Mock()
        catalog.resolve.return_value = entry
        draft = self.draft("both")
        draft.update(reference_id=entry["id"], reference_genome={"build": "grch37"})
        for sample in draft["samples"]:
            sample["path"] = str(_bam(self.root, chromosome="chr1", length=4, name=sample["id"]))
        service = self.service()
        with patch.object(service, "reference_catalog", return_value=catalog):
            preview = service.plan_preview(draft)
        prepared = service._plans[preview["preview_id"]]
        catalog.resolve.assert_called_once_with(entry["id"])
        self.assertEqual(preview["reference_genome"], entry)
        self.assertEqual(prepared.draft["reference_genome"], entry)
        self.assertEqual(prepared.inputs["reference"], self.reference)
        results = ResultsStore(self.layout.runs_dir)
        with patch.object(results, "_context", return_value={"gui": {"draft": prepared.draft}}):
            reference, tracks = results.igv_sources("archived")
        self.assertEqual(reference, {"build": "grch38", "fasta": str(self.reference), "index": entry["index"],
                                     "index_sha256": entry["index_sha256"], "fasta_sha256": entry["fasta_sha256"]})
        self.assertEqual([t["name"] for t in tracks], [s["id"] for s in draft["samples"]])

        bad = deepcopy(draft)
        bad["samples"][0]["path"] = str(_bam(self.root, chromosome="chr1", length=5, name="wrong-build"))
        with self.assertRaisesRegex(ValidationError, "BAM and FASTA lengths differ"):
            prepare_analysis(bad, self.layout, language="en", reference_catalog=catalog)
        bad["samples"][0]["path"] = str(_bam(self.root, chromosome="1", length=4, name="other-naming"))
        with self.assertRaisesRegex(ValidationError, "BAM usa 1.*FASTA usa chr1"):
            prepare_analysis(bad, self.layout, language="it", reference_catalog=catalog)
        bad = deepcopy(draft)
        bad["resources"]["SNP"]["panel"] = str(self.file("wrong-panel.tsv", "chr\tpos\tref\talt\nchr2\t9\tC\tT\n"))
        with self.assertRaisesRegex(ValidationError, "Panel window chr2:8-10 is outside FASTA"):
            prepare_analysis(bad, self.layout, language="en", reference_catalog=catalog)

        draft["reference"] = str(self.file("different.fa", ">ref\nA\n"))
        with self.assertRaisesRegex(ValidationError, "differs"):
            prepare_analysis(draft, self.layout, language="en", reference_catalog=catalog)
        del draft["reference_id"]
        draft["reference"] = str(self.reference)
        manual = prepare_analysis(draft, self.layout)
        self.assertEqual(manual.preview["reference_genome"]["build"], "custom")
        self.assertNotIn("id", manual.draft["reference_genome"])
        self.assertEqual(manual.draft["reference_genome"]["fasta_sha256"], entry["fasta_sha256"])

    def test_tables_only_never_schedule_calling_or_require_a_reference(self):
        prepared = prepare_analysis(self.draft("tables", snp=["contamination"]), self.layout)
        self.assertEqual([s["workflow"] for s in prepared.preview["steps"]], ["contamination"])
        self.assertEqual(prepared.preview["analyses_by_marker"], {"SNP": ["contamination"]})
        self.assertEqual(prepared.inputs["samples"], [])
        self.assertIsNone(prepared.inputs["reference"])

    def test_tables_without_selected_analysis_are_rejected(self):
        with self.assertRaises(ValidationError):
            prepare_analysis(self.draft("tables"), self.layout)

    def test_pileup_only_snp_preserves_input_mode(self):
        draft = self.draft("snp")
        pileup = self.file("reads.pileup", "chr1\t1\tA\t2\t.,\tII\tr1,r2\nchr1\t2\tC\t2\t.,\tII\tr1,r2\nchr1\t3\tG\t2\t.,\tII\tr1,r2\n")
        draft.update(samples=[{"id": "Sample", "kind": "snp-pileup", "path": str(pileup)}], reference=None)
        prepared = prepare_analysis(draft, self.layout)
        self.assertEqual(prepared.preview["steps"][0]["parameters"]["mode"], "pileup")
        self.assertIsNone(prepared.preview["steps"][0]["inputs"]["reference"])

    def test_duplicate_roles_and_out_of_range_parameters_fail_before_any_run(self):
        draft = self.draft("both", ["cpin"], ["cpi"])
        draft["families"]["cpin"][0]["child"] = "Mother"
        with self.assertRaises(ValidationError):
            prepare_analysis(draft, self.layout)
        draft = self.draft()
        draft["scientific_settings"] = {"dnp-call": {"other_fraction_max": 1.5}}
        with self.assertRaises(ValidationError):
            prepare_analysis(draft, self.layout)
        self.assertFalse(self.layout.runs_dir.exists())

    def test_relative_inputs_unknown_fields_and_nonfinite_execution_are_rejected(self):
        draft = self.draft()
        draft["samples"][0]["path"] = "relative.bam"
        with self.assertRaisesRegex(ValidationError, "assoluto"):
            prepare_analysis(draft, self.layout)
        draft = self.draft()
        draft["command"] = "anything"
        with self.assertRaises(ValidationError):
            prepare_analysis(draft, self.layout)
        draft = self.draft()
        draft["execution"] = {"cpus": float("nan")}
        with self.assertRaises(ValidationError):
            prepare_analysis(draft, self.layout)

    def test_preview_freezes_settings_and_detects_input_changes(self):
        draft = self.draft()
        preferences = Preferences(scientific_settings={"dnp-call": {"max_depth": 2222}}, execution={"max_workers": 2})
        prepared = prepare_analysis(draft, self.layout, preferences)
        draft["samples"].clear()
        preferences.scientific_settings["dnp-call"]["max_depth"] = 5000
        self.assertEqual(prepared.preview["effective_settings"]["dnp-call"]["max_depth"], 2222)
        self.assertEqual(len(prepared.inputs["samples"]), 4)
        self.assertEqual(prepared.execution.max_workers, 2)
        Path(self.samples[0]["path"]).write_bytes(b"changed input")
        with self.assertRaisesRegex(ValidationError, "cambiato"):
            prepared.assert_inputs_unchanged()


class GuiServiceTests(GuiFixture):
    def test_scientific_errors_identify_the_field_in_plans_and_preferences(self):
        service = self.service()
        baseline = service.preferences_get()
        for module, key, bad, code in (
            ("cpin", "min_coverage", "20e", "cpin.min_coverage"),
            ("cpi", "min_fetal_percent", -1, "cpi.min_fetal_percent"),
            ("cpi", "log_cpi_upper", -10, "cpi_bounds"),
            ("dnp-call", "max_depth", -1, "dnp-call.max_depth"),
        ):
            settings = {module: {key: bad}}
            for method, params in (
                ("plan.preview", {"draft": {**self.draft("tables", ["cpi", "cpin"]), "scientific_settings": settings}}),
                ("preferences.save", {"preferences": {**baseline, "scientific_settings": settings}}),
            ):
                with self.subTest(method=method, key=key):
                    with self.assertRaises(ValidationError) as error:
                        service.call(method, params)
                    self.assertEqual(error.exception.code, "scientific." + code)
        self.assertEqual(service.preferences_get(), baseline)

    def test_resource_limits_identify_the_field_in_plans_and_preferences(self):
        service = self.service()
        baseline = service.preferences_get()
        for key in ("cpus", "memory_mb", "max_workers", "pids_limit", "dnp_pileup_workers",
                    "dnp_r_workers", "dnp_block_mib", "dnp_block_loci"):
            for method, params in (
                ("plan.preview", {"draft": {**self.draft(), "execution": {key: 0}}}),
                ("preferences.save", {"preferences": {**baseline, "execution": {key: 0}}}),
            ):
                with self.subTest(method=method, key=key):
                    with self.assertRaises(ValidationError) as error:
                        service.call(method, params)
                    self.assertEqual(error.exception.code, "execution." + key)
        self.assertEqual(service.preferences_get(), baseline)

    def test_install_update_reports_actionable_codes_before_handoff(self):
        service = self.service()
        with patch("newpat.update_handoff.begin_update") as handoff:
            for confirmed, code in ((False, "update_confirmation"), (True, "update_download_first")):
                with self.assertRaises(DesktopMessageError) as error:
                    service.call("updates.install", {"offer_id": "missing", "confirmed": confirmed})
                self.assertEqual(error.exception.code, code)
            offer = Mock()
            offer.asset.platform = "windows-x86_64"
            with patch.object(service, "_downloaded_update", return_value=(offer, self.root / "update.exe")), \
                    patch.object(service.jobs, "active", return_value={"active": True}):
                with self.assertRaises(DesktopMessageError) as error:
                    service.call("updates.install", {"offer_id": "verified", "confirmed": True})
                self.assertEqual(error.exception.code, "update_after_run")
            handoff.assert_not_called()

    def test_only_one_installer_can_wait_for_the_desktop_session(self):
        from concurrent.futures import ThreadPoolExecutor

        service = self.service()
        self.addCleanup(service.release_handoff)
        entered, release = threading.Event(), threading.Event()
        offer = Mock()
        offer.asset.platform = "linux-x86_64"

        def delayed_launch(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(10))
            return True

        def request(token):
            return service.call("updates.install", {"offer_id": token, "confirmed": True})

        def close_required(token):
            return service.call("updates.handoff_status", {"offer_id": token})["close_required"]

        with (patch.object(service, "_downloaded_update", return_value=(offer, self.root / "trial.deb")),
              patch("newpat.update_handoff.begin_update") as launch,
              ThreadPoolExecutor(max_workers=1) as pool):
            # Both a refusal and a launcher error must allow the next explicit attempt.
            launch.return_value = False
            self.assertFalse(request("first")["close_required"])
            launch.side_effect = ValidationError("Terminal unavailable")
            with self.assertRaisesRegex(ValidationError, "Terminal unavailable"):
                request("first")

            launch.reset_mock()
            launch.side_effect = delayed_launch
            first = pool.submit(request, "first")
            try:
                self.assertTrue(entered.wait(5))
                self.assertFalse(close_required("first"))
                with self.assertRaises(DesktopMessageError) as error:
                    request("first")
                self.assertEqual(error.exception.code, "handoff_pending")
            finally:
                release.set()
            self.assertTrue(first.result(timeout=5)["close_required"])
            self.assertTrue(close_required("first"))
            self.assertFalse(close_required("another"))
            # New offers cannot start another worker while this process is still alive.
            with self.assertRaises(DesktopMessageError) as error:
                request("another")
            self.assertEqual(error.exception.code, "handoff_pending")
            launch.assert_called_once()

    def test_update_check_keeps_the_latest_channel_and_reports_unsupported_platforms(self):
        from newpat.updates import UpdateAsset, UpdateCheck, UpdateError, UpdateOffer

        service = self.service()
        asset = UpdateAsset("darwin-arm64", "test.pkg", 20, "a" * 64, "https://example.test/pkg")
        latest = {}

        def check(version, channel, platform):
            if channel == "stable":
                self.store.save(Preferences(update_channel="testing"))
                latest.update(service.call("updates.check", {"channel": "testing"}))
            offer = UpdateOffer("0.9.11", "v0.9.11", channel, "a" * 40, 1, asset, "https://example.test/release")
            return UpdateCheck("available", "Available", offer)

        with (patch("newpat.updates.UpdateClient") as client,
              patch("newpat.updates.detect_platform", return_value=asset.platform) as detect,
              patch("newpat.update_handoff.update_cache_directory", return_value=self.root)):
            client.return_value.check.side_effect = check
            client.return_value.download.return_value = self.root / "test.pkg"
            with self.assertRaises(ValidationError) as error:
                service.call("updates.check", {"channel": "stable"})
            self.assertEqual(error.exception.code, "update_search_again")
            result = service.call("updates.download", {"offer_id": latest["offer_id"]})
            self.assertEqual(result["offer"]["channel"], "testing")
            detect.side_effect = UpdateError("Unsupported", status="unsupported_platform")
            self.assertEqual(service.call("updates.check")["status"], "unsupported_platform")
            with self.assertRaises(ValidationError):
                service.call("updates.download", {"offer_id": latest["offer_id"]})
            client.return_value.download.assert_called_once()

    def test_update_feed_is_rechecked_before_and_after_external_work(self):
        from newpat.update_handoff import verify_downloaded_package
        from newpat.updates import UpdateAsset, UpdateCheck, UpdateOffer

        service = self.service()
        package = self.file("update.zip", "test package")
        asset = UpdateAsset("windows-zip-x86_64", package.name, package.stat().st_size,
                            hashlib.sha256(package.read_bytes()).hexdigest(), "https://example.test/zip")
        # A testing feed can return stable releases. Bind approval to the feed, not the release label.
        offer = UpdateOffer("1.1.0", "v1.1.0", "stable", "a" * 40, 1, asset, "https://example.test/release")
        result = UpdateCheck("available", "Available", offer)
        other = PreferencesStore(self.store.path)

        def switch_feed(value):
            other.save(Preferences(update_channel="stable"))
            return value

        with (patch("newpat.updates.UpdateClient") as client,
              patch("newpat.updates.detect_platform", return_value=asset.platform),
              patch("newpat.update_handoff.update_cache_directory", return_value=self.root),
              patch("newpat.update_handoff.sys") as host,
              patch("newpat.update_handoff._start_windows_update") as launch):
            host.platform = "win32"
            updater = client.return_value
            updater.check.return_value = result
            updater.download.return_value = package
            for stage in ("request", "response", "before_download", "during_download", "during_hash"):
                with self.subTest(stage=stage):
                    other.save(Preferences(update_channel="testing"))
                    updater.reset_mock(side_effect=True)
                    if stage == "request":
                        switch_feed(None)
                    elif stage == "response":
                        updater.check.side_effect = lambda *args: switch_feed(result)
                    elif stage == "during_download":
                        updater.download.side_effect = lambda *args: switch_feed(package)
                    with self.assertRaises(DesktopMessageError) as failure:
                        token = service.updates_check("testing")["offer_id"]
                        if stage == "before_download":
                            switch_feed(None)
                        service.updates_download(token)
                        with patch("newpat.update_handoff.verify_downloaded_package",
                                   side_effect=lambda *args: switch_feed(verify_downloaded_package(*args))):
                            service.updates_install(token, confirmed=True)
                    self.assertEqual(failure.exception.code, "update_channel_changed")
                    self.assertEqual(updater.check.called, stage != "request")
                    self.assertEqual(updater.download.called, stage in ("during_download", "during_hash"))
                    self.assertFalse(service._update_offers)
                    self.assertFalse(service._downloads)
                    launch.assert_not_called()

            # A failed launcher does not invalidate a good package.
            updater.reset_mock(side_effect=True)
            other.save(Preferences(update_channel="testing"))
            token = service.updates_check("testing")["offer_id"]
            service.updates_download(token)
            launch.side_effect = ValidationError("Launcher unavailable")
            with self.assertRaisesRegex(ValidationError, "Launcher unavailable"):
                service.updates_install(token, confirmed=True)
            self.assertEqual(service._downloads[token], package)
            launch.assert_called_once()

    def test_verified_macos_update_can_be_revealed_without_starting_an_installer(self):
        from newpat.updates import UpdateAsset, UpdateCheck, UpdateOffer
        for platform in ("darwin-arm64", "darwin-x86_64"):
            with self.subTest(platform=platform):
                package = self.file(platform + ".pkg", "test package")
                asset = UpdateAsset(platform, package.name, package.stat().st_size,
                                    hashlib.sha256(package.read_bytes()).hexdigest(), "https://example.test/pkg")
                offer = UpdateOffer("0.9.11", "v0.9.11", "stable", "a" * 40, 1, asset, "https://example.test/release")
                service = self.service()
                with (patch("newpat.updates.UpdateClient") as client,
                      patch("newpat.updates.detect_platform", return_value=platform),
                      patch("newpat.update_handoff.update_cache_directory", return_value=self.root),
                      patch("newpat.update_handoff.begin_update") as handoff,
                      patch("newpat.desktop.service.subprocess.run") as native):
                    client.return_value.check.return_value = UpdateCheck("available", "Available", offer)
                    client.return_value.download.return_value = package
                    token = service.call("updates.check", {"channel": "stable"})["offer_id"]
                    with self.assertRaises(ValidationError):
                        service.call("updates.reveal", {"offer_id": token})
                    downloaded = service.call("updates.download", {"offer_id": token})
                    self.assertEqual(downloaded["path"], str(package))
                    native.assert_not_called()
                    self.assertEqual(service.call("updates.reveal", {"offer_id": token}), {"status": "revealed"})
                    native.assert_called_once_with(["/usr/bin/open", "-R", str(package)], check=True, timeout=15)
                    self.assertEqual(service.call("updates.install", {"offer_id": token, "confirmed": True}),
                                     {"status": "manual_install", "path": str(package), "close_required": False})
                    original = package.read_bytes()
                    for method in ("updates.reveal", "updates.install"):
                        for missing in (False, True):
                            if missing:
                                package.unlink()
                            else:
                                package.write_bytes(b"X" * len(original))
                            params = {"offer_id": token}
                            if method == "updates.install":
                                params["confirmed"] = True
                            with self.assertRaises(ValidationError) as failure:
                                service.call(method, params)
                            self.assertEqual(failure.exception.code, "update_package")
                            self.assertNotIn(token, service._downloads)
                            package.write_bytes(original)
                            service.call("updates.download", {"offer_id": token})
                    native.assert_called_once()
                    handoff.assert_not_called()

    def test_result_statistics_cache_survives_navigation_but_not_locale_change(self):
        service = self.service()
        first = service._results()
        self.assertIs(first, service._results())
        service.ui_save({"language": "en", "reduce_motion": False})
        translated = service._results()
        self.assertIsNot(first, translated)
        self.assertEqual(translated.language, "en")
        self.assertIs(translated, service._results())

    def test_bootstrap_contains_full_catalog_without_running_engine(self):
        with patch.object(DockerComposeRunner, "doctor", side_effect=AssertionError("unexpected runtime")):
            value = self.service().call("bootstrap")
        self.assertEqual(set(value["settings"]["workflows"]), {"dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex"})
        post = value["settings"]["workflows"]["cpin"]["parameters"]
        self.assertTrue(all(post["include_" + pair]["default"] for pair in ("hom_hom", "hom_het", "het_hom", "het_het")))
        self.assertNotIn("min_child_reads", post)
        self.assertIsNone(post["min_coverage"]["default"])
        self.assertIsNone(value["settings"]["workflows"]["cpi"]["parameters"]["min_fetal_percent"]["default"])
        self.assertEqual(value["jobs"], [])
        self.assertEqual(value["ui"], {"language": "it", "reduce_motion": False})

    def test_resource_profile_uses_effective_guest_capacity_and_keeps_saved_limits_separate(self):
        manager = Mock()
        manager.snapshot.return_value = {"host": {"cpus": 8, "memory_mib": 16384},
            "runtime": {"configured": {"cpus": 6, "memory_mib": 12288},
                        "effective": {"cpus": 4, "memory_mib": 8192}},
            "container": {"cpus": 1, "memory_mib": 4096}}
        self.store.save(Preferences(execution={"cpus": 1, "memory_mb": 4096}))
        service = self.service(resource_factory=lambda layout: manager)
        state = service.call("resources.get")
        budget = state["automatic_analysis_budget"]
        self.assertEqual((budget["cpu_limit"], budget["worker_ceiling"], budget["memory_capacity_mib"]), (4, 4, 8192))
        self.assertEqual(state["container"]["cpus"], 1)
        self.assertEqual(manager.snapshot.call_args.kwargs["container_options"].memory_mb, 4096)
        bootstrap = service.call("bootstrap")
        self.assertEqual(bootstrap["fetal_classification"], {
            "combinations": [{"autosomes": "DNP", "x": "DNP", "y": "SNP"},
                             {"autosomes": "SNP", "x": "SNP", "y": "SNP"}],
            "thresholds": ["a_threshold", "b_female_max", "b_male_min", "c_female_max", "c_male_min"],
        })
        self.assertEqual(bootstrap["execution_minima"]["memory_mb"], 128)
        self.assertIsNone(bootstrap["execution_defaults"]["dnp_r_workers"])
        self.assertEqual(bootstrap["execution_maxima"],
                         {"cpus": 92233.720368547, "memory_mb": 2**43 - 1, "workers": 2**31 - 1})

    def test_preferences_merge_preserves_concurrent_unrelated_edit(self):
        service = self.service()
        original = service.call("preferences.get")
        requested = deepcopy(original)
        requested["execution"] = {"max_workers": 3}
        self.store.save(Preferences(update_channel="testing"))
        saved = service.call("preferences.save", {"preferences": requested, "baseline": original})
        self.assertEqual(saved["update_channel"], "testing")
        self.assertEqual(saved["execution"]["max_workers"], 3)

    def test_profile_saves_check_the_entire_snapshot_but_merge_other_profiles(self):
        profile = {"scientific_settings": {"cpin": {"min_coverage": 10, "log_cpi_upper": 5}}, "execution": {}}
        self.store.save(Preferences(parameter_profiles={"Study.A": profile, "B": profile}))
        service = self.service()
        original = service.preferences_get()
        peer = deepcopy(original)
        peer["parameter_profiles"]["Study.A"]["scientific_settings"]["cpin"]["log_cpi_upper"] = 7
        self.service().preferences_save(peer, baseline=original, profile_name="Study.A")
        requested = deepcopy(original)
        requested["parameter_profiles"]["Study.A"]["scientific_settings"]["cpin"]["min_coverage"] = 15
        for changes, name in ((requested, "Study.A"), (requested, None), (original, "Study.A")):
            with self.subTest(name=name), self.assertRaises(DesktopMessageError) as conflict:
                service.preferences_save(changes, baseline=original, profile_name=name)
            self.assertEqual(conflict.exception.code, "preferences_conflict")
            self.assertEqual(self.store.load().to_dict(), peer)

        independent = deepcopy(original)
        independent["parameter_profiles"]["B"]["execution"]["max_workers"] = 3
        saved = service.preferences_save(independent, baseline=original, profile_name="B")
        self.assertEqual(saved["parameter_profiles"]["B"], independent["parameter_profiles"]["B"])
        self.assertEqual(saved["parameter_profiles"]["Study.A"], peer["parameter_profiles"]["Study.A"])
        deleted = deepcopy(saved)
        del deleted["parameter_profiles"]["Study.A"]
        self.service().preferences_save(deleted, baseline=saved, profile_name="Study.A")
        with self.assertRaises(DesktopMessageError) as conflict:
            service.call("preferences.save", {"preferences": saved, "baseline": saved, "profile_name": "Study.A"})
        self.assertEqual(conflict.exception.code, "preferences_conflict")
        self.assertEqual(self.store.load().to_dict(), deleted)

    def test_new_storage_roots_retire_plans_even_when_saved_from_another_window(self):
        for key in ("runs_dir", "data_dir"):
            with self.subTest(key=key):
                service = self.service()
                original = service.preferences_get()
                token = service.plan_preview(self.draft())["preview_id"]
                target = self.root / ("other-" + key)
                peer = self.service()
                peer.preferences_save({**original, key: str(target)}, baseline=original)
                with patch.object(service.jobs, "_dispatch") as dispatch:
                    with self.assertRaises(DesktopMessageError) as changed:
                        service.analysis_start(token)
                    self.assertEqual(changed.exception.code, "storage_changed")
                    self.assertEqual(service.jobs.list(), [])
                    dispatch.assert_not_called()
                    with self.assertRaises(DesktopMessageError) as expired:
                        service.analysis_start(token)
                    self.assertEqual(expired.exception.code, "preview_expired")
                    preview = service.plan_preview(self.draft())
                    self.assertEqual(preview["results_dir"], str(service.layout.runs_dir))
                    job = service.analysis_start(preview["preview_id"])
                    self.addCleanup(service.jobs.cancel, job["id"])
                    self.assertEqual(getattr(service.jobs._get(job["id"]).prepared.layout, key), target)
                    dispatch.assert_called_once()

    def test_unrelated_preferences_preserve_the_reviewed_plan(self):
        service = self.service()
        before = service.preferences_get()
        preview = service.plan_preview(self.draft())
        service.preferences_save({**before, "execution": {"max_workers": 2}}, baseline=before)
        with patch.object(service.jobs, "_dispatch"):
            job = service.analysis_start(preview["preview_id"])
            self.addCleanup(service.jobs.cancel, job["id"])
        self.assertEqual(service.jobs._get(job["id"]).prepared.execution.as_dict(), preview["execution"])

    def test_folder_change_during_input_verification_cannot_start_a_stale_plan(self):
        service = self.service()
        token = service.plan_preview(self.draft())["preview_id"]
        other = self.service()
        baseline = other.preferences_get()
        prepared = service._plans[token]
        check = type(prepared).assert_inputs_unchanged

        def change_during_check(plan):
            check(plan)
            other.preferences_save({**baseline, "runs_dir": str(self.root / "moved")}, baseline=baseline)

        with patch.object(type(prepared), "assert_inputs_unchanged", change_during_check), \
                patch.object(service.jobs, "_dispatch") as dispatch:
            with self.assertRaises(DesktopMessageError) as error:
                service.analysis_start(token)
        self.assertEqual(error.exception.code, "storage_changed")
        dispatch.assert_not_called()
        self.assertEqual(service.jobs.list(), [])

    def test_ui_language_and_motion_are_separate_from_scientific_defaults(self):
        service = self.service()
        original = service.call("preferences.get")
        service.call("ui.save", {"preferences": {"language": "en", "reduce_motion": True}})
        self.assertEqual(service.call("ui.get"), {"language": "en", "reduce_motion": True})
        self.assertEqual(service.call("preferences.get"), original)

    def test_unknown_method_is_not_evaluated_and_dialog_is_injected(self):
        callback = Mock(return_value={"paths": []})
        service = self.service(host={"dialog.open": callback})
        self.assertEqual(service.call("dialog.open", {"kind": "files", "multiple": True}), {"paths": []})
        callback.assert_called_once_with({"kind": "files", "multiple": True})
        with self.assertRaises(KeyError):
            service.call("__class__")

    def test_preview_token_is_one_use_and_changed_inputs_never_start(self):
        jobs = Mock()
        jobs.start.return_value = {"id": "job"}
        service = self.service(jobs=jobs)
        preview = service.call("plan.preview", {"draft": self.draft()})
        result = service.call("analysis.start", {"preview_id": preview["preview_id"]})
        self.assertEqual(result, {"id": "job"})
        with self.assertRaises(ValidationError):
            service.call("analysis.start", {"preview_id": preview["preview_id"]})
        manager = JobManager()
        prepared = prepare_analysis(self.draft(), self.layout)
        Path(self.samples[0]["path"]).write_text("new content")
        with self.assertRaisesRegex(ValidationError, "Plasma with spaces.bam"):
            manager.start(prepared)
        self.assertEqual(manager.list(), [])

    def test_changed_and_missing_files_identified_in_the_selected_language(self):
        service = self.service()
        for language, changed, missing in (("en", "has changed", "Input unavailable"),
                                            ("it", "è cambiato", "Input non disponibile")):
            with self.subTest(language=language):
                service.call("ui.save", {"preferences": {"language": language, "reduce_motion": False}})
                path = Path(self.samples[0]["path"])
                path.write_text("original")
                for change, expected in ((lambda: path.write_text("changed contents"), changed),
                                         (path.unlink, missing)):
                    preview = service.call("plan.preview", {"draft": self.draft()})
                    change()
                    with self.assertRaises(ValidationError) as error:
                        service.call("analysis.start", {"preview_id": preview["preview_id"]})
                    self.assertIn(expected, str(error.exception))
                    self.assertIn(path.name, str(error.exception))

    def test_preview_token_cannot_launch_twice_while_first_start_is_pending(self):
        entered, release = threading.Event(), threading.Event()
        jobs = Mock()

        def start(prepared, *, generation, guard, reservation):
            entered.set()
            self.assertTrue(release.wait(3))
            return {"id": "first"}

        jobs.start.side_effect = start
        service = self.service(jobs=jobs)
        preview = service.call("plan.preview", {"draft": self.draft()})
        params = {"preview_id": preview["preview_id"]}
        results = []
        worker = threading.Thread(target=lambda: results.append(service.call("analysis.start", params)))
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            with self.assertRaises(ValidationError):
                service.call("analysis.start", params)
        finally:
            release.set()
            worker.join(3)
        self.assertEqual(results, [{"id": "first"}])
        jobs.start.assert_called_once()

    def test_resource_apply_uses_server_held_preview_and_preserves_confirmation(self):
        change = Mock()
        change.as_dict.return_value = {"before": {}, "after": {"cpus": 2, "memory_mib": 1024}}
        manager = Mock()
        manager.preview.return_value = change
        manager.apply.return_value = {"status": "saved-restart-required"}
        service = self.service(resource_factory=lambda _: manager)
        preview = service.call("resources.preview", {"cpus": 2, "memory_mib": 1024})
        service.call("resources.apply", {"preview_id": preview["preview_id"], "confirmed": True})
        manager.apply.assert_called_once_with(change, confirmed=True, restart_confirmed=False)
        with self.assertRaises(ValidationError):
            service.call("resources.apply", {"preview_id": preview["preview_id"], "confirmed": True})


class GuiRuntimeFixture(GuiFixture):
    def setUp(self):
        super().setUp()
        # These adapter tests simulate runtime operations; selecting the host's
        # installed WSL/Lima environment is covered by the transport tests.
        transport = patch.object(DockerTransport, "from_environment",
                                 side_effect=lambda **kwargs: DockerTransport(**kwargs))
        transport.start()
        self.addCleanup(transport.stop)


class GuiJobTests(GuiRuntimeFixture):
    def test_file_lost_before_first_checksum_is_identified_in_activity_and_archive(self):
        source = Path(self.samples[0]["path"])

        class MissingInputRunner(GuiRunner):
            def _write_sample_mapping(self, parameters):
                super()._write_sample_mapping(parameters)
                source.unlink()

        manager = JobManager(runner_factory=MissingInputRunner)
        service = self.service(jobs=manager)
        preview = service.call("plan.preview", {"draft": self.draft()})
        with patch.object(MissingInputRunner, "_prepare_runtime") as prepare:
            job = service.call("analysis.start", {"preview_id": preview["preview_id"]})
            result = manager.wait(job["id"], 5)
        prepare.assert_not_called()
        self.assertEqual(result["status"], "failed")
        self.assertEqual((result["error_code"], result["error_filename"]), ("input_unavailable", source.name))
        reopened = service.call("runs.get", {"run_id": result["run_id"]})
        self.assertEqual(reopened["error"]["code"], "input_unavailable")
        self.assertEqual(reopened["error"]["filename"], source.name)

    def test_input_replaced_during_startup_requires_a_new_review(self):
        source = Path(self.samples[0]["path"])
        replacement = source.with_suffix(".replacement")
        replacement.write_bytes(b"X" * source.stat().st_size)
        shutil.copystat(source, replacement)
        original = source.stat()

        def runner_factory(prepared, job):
            # Initial submission checks succeeded, but the user's file changes
            # before the runner records its own evidence and builds the command.
            replacement.replace(source)
            changed = source.stat()
            self.assertEqual((changed.st_size, changed.st_mtime_ns),
                             (original.st_size, original.st_mtime_ns))
            runner = GuiRunner(prepared, job)
            runner.dry_run = True
            return runner

        manager = JobManager(runner_factory=runner_factory)
        service = self.service(jobs=manager)
        preview = service.call("plan.preview", {"draft": self.draft()})
        submitted = service.call("analysis.start", {"preview_id": preview["preview_id"]})
        finished = manager.wait(submitted["id"], 5)
        self.assertEqual(finished["status"], "failed", finished)
        self.assertIn(source.name, finished["error"])
        self.assertEqual(finished["error_code"], "input_changed")
        self.assertEqual(finished["error_filename"], source.name)
        record = json.loads((self.layout.runs_dir / finished["run_id"] / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["commands"], [])
        reopened = service.call("runs.get", {"run_id": finished["run_id"]})
        self.assertEqual(reopened["error"]["code"], "input_changed")
        self.assertEqual(reopened["error"]["filename"], source.name)
        self.assertEqual(reopened["error"]["message"], finished["error"])

    def test_preparation_reports_unknown_runtime_progress_and_measured_input_bytes(self):
        prepared = prepare_analysis(self.draft(), self.layout)
        job = Job(prepared)
        runner = GuiRunner(prepared, job)
        with patch.object(DockerComposeRunner, "_prepare_runtime", return_value="ready"):
            self.assertEqual(runner._prepare_runtime(), "ready")
        progress = job.snapshot()["progress"]
        self.assertEqual(progress["phase"], "preparing-runtime")
        self.assertIsNone(progress["completed"])
        self.assertIsNone(progress["total"])
        with patch.object(DockerComposeRunner, "_describe_bundled_engine", return_value="verified"):
            self.assertEqual(runner._describe_bundled_engine(), "verified")
        self.assertEqual(job.snapshot()["progress"]["phase"], "verifying-engine")
        runner._hash_progress(self.reference, 4, 16)
        progress = job.snapshot()["progress"]
        self.assertEqual((progress["phase"], progress["completed"], progress["total"], progress["unit"]),
                         ("checking-inputs", 4, 16, "bytes"))
        self.assertGreaterEqual(progress["elapsed_seconds"], 0)
        self.assertFalse(job.done.is_set())

    def test_activity_results_stay_bound_to_the_jobs_directory_after_archive_change(self):
        manager = JobManager()
        service = self.service(jobs=manager)
        job = Job(prepare_analysis(self.draft(), self.layout))
        manager._jobs[job.id] = job
        with self.assertRaises(ValidationError):
            service.call("jobs.result_id", {"job_id": job.id})

        def seed(path, name):
            path.mkdir(parents=True)
            (path / "run.json").write_text(json.dumps({"schema_version": 1, "status": "succeeded",
                                                       "run_id": job.run_uuid,
                                                       "workflow": "dnp-call"}), encoding="utf-8")
            (path / "gui.json").write_text(json.dumps({"schema_version": 1, "name": name}), encoding="utf-8")
        def switch_archive(destination):
            before = service.call("preferences.get")
            service.call("preferences.save", {"baseline": before, "preferences": {**before, "runs_dir": destination}})
        def open_card():
            result = service.call("jobs.result_id", {"job_id": job.id})
            return service.call("runs.get", result)

        job.run_dir = self.layout.runs_dir / "analysis-one"
        job.run_uuid = "a" * 32
        seed(job.run_dir, "Original")
        self.assertEqual(open_card()["id"], "analysis-one")
        job.status = "succeeded"
        job.finished_at = "2026-11-23T12:00:00Z"
        job.done.set()
        original_root = service.call("preferences.get")["runs_dir"]
        alternate = self.root / "alternate"
        copied = alternate / job.run_dir.name
        seed(copied, "Copy")
        switch_archive(str(alternate))
        original_record = job.run_dir / "run.json"
        data = json.loads(original_record.read_bytes())
        original_record.write_text(json.dumps({**data, "run_id": "b" * 32}), encoding="utf-8")
        with self.assertRaises(DesktopMessageError) as changed:
            open_card()
        self.assertEqual(changed.exception.code, "archive_changed")
        self.assertEqual([r["name"] for r in service.call("runs.list")["runs"]], ["Copy"])
        original_record.write_text(json.dumps(data), encoding="utf-8")
        selected = open_card()
        self.assertEqual(selected["name"], "Original")
        self.assertTrue(selected["id"].startswith("imported-"))
        self.assertEqual(open_card()["id"], selected["id"])
        self.assertEqual({r["name"] for r in service.call("runs.list")["runs"]}, {"Original", "Copy"})
        switch_archive(original_root)
        self.assertEqual([r["name"] for r in service.call("runs.list")["runs"]], ["Original"])
        switch_archive(str(alternate))
        removed = service.call("jobs.remove", {"job_id": job.id})
        self.assertEqual(removed["archive_id"], selected["id"])
        self.assertEqual([r["name"] for r in service.call("runs.list")["runs"]], ["Copy"])
        self.assertTrue(all((p / "run.json").is_file() for p in (job.run_dir, copied)))

    def test_dnp_dispatch_is_visible_in_activity_after_preparation(self):
        job = Job(prepare_analysis(self.draft(), self.layout))
        job.run_dir = self.root / "example"
        step = next(s["id"] for s in job.prepared.preview["steps"] if s["workflow"] == "dnp-call")
        metadata = job.run_dir / "output/workflow/steps" / step / "work/dnp-pileup.json"
        metadata.parent.mkdir(parents=True)
        for phase in ("dnp-target-selection", "dnp-pileup", "dnp-processing"):
            if phase == "dnp-target-selection":
                metadata.write_text(json.dumps({"schema_version": 1, "strategy": "planning"}))
            elif phase == "dnp-pileup":
                metadata.write_text(json.dumps({"schema_version": 1, "index_access": "sequential-scan",
                    "parallel": {"workers": 1, "planned_workers": 3, "reason": "target-index-unavailable"}}))
            else:
                metadata.unlink()
            job.progressed(ProgressSnapshot(status="running", elapsed_seconds=1, phase=phase,
                                          sample_ids=(), workflow="dnp-call", step_id=step))
            decisions = job.snapshot(include_logs=False)["dnp_acquisitions"]
            if phase == "dnp-target-selection":
                self.assertEqual(decisions, [])
            else:
                self.assertEqual(decisions, [{"step_id": step, "method": "sequential-scan",
                    "workers": 1, "planned_workers": 3, "reason": "target-index-unavailable"}])

    def test_activity_summary_and_on_demand_log_cursor(self):
        manager = JobManager()
        job = Job(prepare_analysis(self.draft(), self.layout))
        manager._jobs[job.id] = job
        service = self.service(jobs=manager)
        job.log("initial\nsecond")
        for phase in ("a", "b", "c", "d", "e", "f", "f"):
            job.progressed(ProgressSnapshot(status="running", elapsed_seconds=1,
                           phase=phase, sample_ids=("Plasma",), completed=2, total=10))
        summary, = service.call("jobs.list", {"include_logs": False})
        self.assertNotIn("logs", summary)
        self.assertEqual(summary["sample_count"], 4)
        self.assertEqual(summary["event_revision"], 6)
        self.assertEqual([e["progress"]["phase"] for e in summary["events"]], list("bcdef"))
        self.assertEqual(service.call("jobs.get", {"job_id": job.id})["logs"], ["initial", "second"])
        params = {"job_id": job.id, "after": 1}
        self.assertEqual(service.call("jobs.logs", params), {
            "lines": ["second"], "revision": 2, "limit": 250, "reset": False})
        self.assertEqual(manager.logs(job.id, 2)["lines"], [])
        for number in range(260):
            job.log(str(number))
        shifted = service.call("jobs.logs", params)
        self.assertTrue(shifted["reset"])
        self.assertEqual(shifted["lines"], [str(i) for i in range(10, 260)])
        self.assertEqual(shifted["revision"], 262)
        for bad in (-1, True, "1"):
            with self.assertRaises(ValidationError):
                manager.logs(job.id, bad)

    def test_active_status_covers_final_report_persistence(self):
        reporting = threading.Event()
        release = threading.Event()
        class FinalizingRunner(GuiRunner):
            def __init__(self, prepared, job):
                super().__init__(prepared, job)
                def outcome(value):
                    job.outcome(value)
                    reporting.set()
                    release.wait(5)
                self._run_finished_callback = outcome
            def _prepare_runtime(self):
                raise RuntimeExecutionError("runtime unavailable")
        manager = JobManager(runner_factory=FinalizingRunner)
        prepared = prepare_analysis(self.draft(), self.layout)
        try:
            job = manager.start(prepared)
            self.assertTrue(reporting.wait(5))
            self.assertTrue(manager.active()["active"])
            second = manager.start(prepared)
            self.assertNotEqual(job["id"], second["id"])
            self.assertEqual(second["status"], "queued")
            service = self.service(jobs=manager)
            with patch("newpat.installation.start_maintenance") as handoff:
                with self.assertRaisesRegex(ValidationError, "manutenzione"):
                    service.call("installation.maintain", {"operation": "repair", "target": "runtime", "confirmed": True})
                handoff.assert_not_called()
            with self.assertRaises(ValidationError):
                service.call("jobs.remove", {"job_id": job["id"]})
        finally:
            release.set()
        self.assertEqual(manager.wait(job["id"], 5)["status"], "failed")
        self.assertEqual(manager.wait(second["id"], 5)["status"], "failed")
        self.assertFalse(manager.active()["active"])

    def test_simultaneous_runs_cancel_and_remove_only_selected_experiment(self):
        release = threading.Event()
        both_running = threading.Barrier(3)
        class PausedRunner(GuiRunner):
            # Exercise the real client and archive with a controlled engine boundary.
            def _prepare_runtime(self): pass
            def _record_resource_snapshot(self): self.job.admission_ready()
            def _describe_bundled_engine(self): self._image_id = "sha256:" + "1" * 64

            def _run_command(self, command, *, working_dir=None):
                output = self.last_run_dir / "output" / "workflow"
                output.mkdir()
                (output / "calls.tsv").write_text(f"sample\tchr\tpos1\tpos2\n{self.job.id}\tchr1\t2\t3\n",
                                                  encoding="utf-8")
                both_running.wait(timeout=5)
                while not release.wait(.02):
                    self._cancel_point()
                self._cancel_point()
                plan = json.loads((self.last_run_dir / "work/engine-plan.json").read_text(encoding="utf-8"))
                write_completed_calls(output, plan["steps"])
        manager = JobManager(runner_factory=PausedRunner, reconcile=lambda *_a, **_k: {"containers": []})
        service = self.service(jobs=manager)
        def launch():
            preview = service.call("plan.preview", {"draft": self.draft()})
            return service.call("analysis.start", {"preview_id": preview["preview_id"]})["id"]
        first, second = launch(), launch()
        try:
            both_running.wait(timeout=5)
            self.assertEqual({row["id"] for row in manager.active()["jobs"]}, {first, second})
            service.call("jobs.cancel", {"job_id": first})
            cancelled = manager.wait(first, 5)
            self.assertEqual(cancelled["status"], "interrupted")
            original = self.layout.runs_dir / cancelled["run_id"] / "run.json"
            evidence = original.read_bytes()
            partial_output = original.parent / "output/workflow/calls.tsv"
            partial_bytes = partial_output.read_bytes()
            self.assertIn(first.encode(), partial_bytes)
            with self.assertRaises(ValidationError):
                service.call("jobs.remove", {"job_id": second})
            self.assertTrue(service.call("jobs.remove", {"job_id": first})["outputs_preserved"])
            self.assertEqual([row["id"] for row in manager.list()], [second])
            active = manager.active()["jobs"]
            self.assertEqual([row["id"] for row in active], [second])
            self.assertFalse(active[0]["cancel_requested"])
            self.assertNotEqual(active[0]["run_id"], cancelled["run_id"])
            self.assertEqual([row["id"] for row in service.call("runs.list")["runs"]], [active[0]["run_id"]])
            self.assertEqual(original.read_bytes(), evidence)
        finally:
            release.set()
        other = manager.wait(second, 5)
        self.assertEqual(other["status"], "succeeded", other)
        self.assertFalse(manager.active()["active"])
        # A fresh GUI session reads the persisted hide decision and the surviving result.
        reopened = self.service()
        survivor, = reopened.call("runs.list")["runs"]
        self.assertEqual((survivor["id"], survivor["status"]), (other["run_id"], "succeeded"))
        self.assertEqual(partial_output.read_bytes(), partial_bytes)
        self.assertEqual(original.read_bytes(), evidence)
        completed_output = self.layout.runs_dir / other["run_id"] / "output/workflow/calls.tsv"
        self.assertIn(second.encode(), completed_output.read_bytes())
        self.assertTrue(service.call("runs.remove", {"run_id": other["run_id"]})["outputs_preserved"])
        self.assertEqual(manager.list(), [])
        self.assertEqual(service.call("runs.list")["total"], 0)

    def test_real_admission_reuses_one_snapshot_for_preparation_and_preserves_job_limit(self):
        from newpat.experiments.options import ExecutionOptions
        prepared = replace(prepare_analysis(self.draft(), self.layout), execution=ExecutionOptions(cpus=1, memory_mb=256))
        manager = JobManager()
        job = Job(prepared, manager)
        runner = GuiRunner(prepared, job)
        self.assertIs(runner._admission.wakeup, job.admission_wakeup)
        runner._record = Mock(data={})
        snapshot = {"runtime": {"effective": {"cpus": 16, "memory_mib": 16384}}, "host": {"cpus": 8}}
        with runner._admission.registration(), patch("newpat.resources.ResourceManager.snapshot", return_value=snapshot) as probe:
            runner._record_resource_snapshot()
        probe.assert_called_once()
        self.assertEqual(manager._preparation_slots, 4)
        self.assertEqual(runner._record.data["resource_budget"]["worker_ceiling"], 1)
        self.assertEqual(runner.options.memory_mb, 256)

    def test_single_run_applies_only_explicit_limits_within_measured_capacity(self):
        from newpat.experiments.options import ExecutionOptions
        prepared = prepare_analysis(self.draft(), self.layout)
        # A missing capacity keeps the run exclusive. The other limit can still be bounded.
        cases = [
            ((2, 2048), (8, 16384), (2, 2048)),
            ((2, 2048), (0.75, 512), (0.75, 512)),
            ((2, 2048), (8, None), (2, None)),
            ((2, 2048), (None, 16384), (None, 2048)),
            ((2, 2048), (None, None), (None, None)),
            ((2, None), (8, 16384), (2, 16384)),
            ((None, 2048), (8, 16384), (8, 2048)),
            ((None, None), (8, 16384), (8, 16384)),
        ]
        for index, ((cpu, memory), (asked_cpu, asked_memory), (limit_cpu, limit_memory)) in enumerate(cases):
            with self.subTest(capacity=(cpu, memory), request=(asked_cpu, asked_memory)):
                requested = ExecutionOptions(cpus=asked_cpu, memory_mb=asked_memory, pids_limit=192, max_workers=3)
                plan = replace(prepared, execution=requested)
                runner = GuiRunner(plan, Job(plan))
                run_dir = self.layout.new_run_dir("analysis", f"single-{index}")
                runner._record = Mock(data={}, run_dir=run_dir)
                snapshot = {"runtime": {"effective": {"cpus": cpu, "memory_mib": memory}}}
                with runner._admission.registration(requested), patch(
                        "newpat.resources.ResourceManager.snapshot", return_value=snapshot):
                    runner._record_resource_snapshot()
                    runner._write_engine_compose("sha256:" + "0" * 64)
                data = runner._record.data
                self.assertEqual(data["concurrent_execution"]["requested_options"], requested.as_dict())
                self.assertEqual(data["concurrent_execution"]["participants_at_admission"], 1)
                self.assertEqual(data["execution_options"], replace(requested, cpus=limit_cpu,
                                                                      memory_mb=limit_memory).as_dict())
                self.assertEqual(snapshot["container"], {"cpus": limit_cpu, "memory_mib": limit_memory})
                service = json.loads((run_dir / "work/engine-compose.json").read_bytes())["services"]["scientific"]
                env = service["environment"]
                budget = json.loads(env["NEWPAT_FIXED_RESOURCE_BUDGET"])
                self.assertEqual(budget, data["resource_budget"])
                self.assertEqual(budget["cpu_limit"], None if cpu is None else limit_cpu or cpu)
                self.assertEqual(budget["memory_capacity_mib"], None if memory is None else limit_memory or memory)
                self.assertEqual(service["pids_limit"], 192)
                self.assertEqual(env["NEWPAT_MAX_WORKERS"], "3")
                if limit_cpu is None:
                    self.assertNotIn("cpus", service)
                    self.assertNotIn("NEWPAT_CPU_LIMIT", env)
                else:
                    self.assertEqual(service["cpus"], limit_cpu)
                    self.assertEqual(float(env["NEWPAT_CPU_LIMIT"]), limit_cpu)
                if limit_memory is None:
                    self.assertNotIn("mem_limit", service)
                    self.assertNotIn("memswap_limit", service)
                    self.assertNotIn("NEWPAT_MEMORY_LIMIT_MIB", env)
                else:
                    self.assertEqual(service["mem_limit"], limit_memory * 2**20)
                    self.assertEqual(service["memswap_limit"], service["mem_limit"])
                    self.assertEqual(int(env["NEWPAT_MEMORY_LIMIT_MIB"]), limit_memory)

    def test_jobs_preparing_together_share_only_the_remaining_guest_quota(self):
        from newpat.experiments.options import ExecutionOptions
        prepared = prepare_analysis(self.draft(), self.layout)
        def runner(options):
            job = Job(replace(prepared, execution=options))
            instance = GuiRunner(job.prepared, job)
            instance._record = Mock(data={})
            return instance
        first, second, third = (runner(options) for options in (
            ExecutionOptions(), ExecutionOptions(cpus=0.75, memory_mb=900), ExecutionOptions()))
        def snapshot(**_):
            return {"runtime": {"effective": {"cpus": 4, "memory_mib": 3905}}}
        with ExitStack() as context:
            context.enter_context(patch("newpat.resources.ResourceManager.snapshot", side_effect=snapshot))
            for instance in (first, second):
                context.enter_context(instance._admission.registration())
                # Both jobs are registered while inputs are being prepared.
            first._record_resource_snapshot()
            second._record_resource_snapshot()
            context.enter_context(third._admission.registration())
            third._record_resource_snapshot()
            self.assertEqual((first.options.cpus, first.options.memory_mb), (2, 1952))
            self.assertEqual((second.options.cpus, second.options.memory_mb), (0.75, 900))
            self.assertEqual((third.options.cpus, third.options.memory_mb), (1.25, 1053))
            for instance in (first, second, third):
                budget = instance._record.data["resource_budget"]
                self.assertEqual(budget["cpu_limit"], instance.options.cpus)
                self.assertEqual(budget["memory_capacity_mib"], instance.options.memory_mb)
                self.assertEqual(instance.options.compose_limits()["mem_limit"], instance.options.memory_mb * 2**20)

    def test_capable_engine_still_receives_a_single_fixed_budget(self):
        prepared = prepare_analysis(self.draft(), self.layout)
        runner = GuiRunner(prepared, Job(prepared))
        run_dir = self.layout.new_run_dir("analysis", "fixed-grant")
        runner._record = Mock(data={}, run_dir=run_dir)
        runner._bundled_workflow = "workflow-plan-all"
        snapshot = {"runtime": {"effective": {"cpus": 4, "memory_mib": 3905}}}
        with runner._admission.registration(), patch("newpat.resources.ResourceManager.snapshot", return_value=snapshot):
            runner._record_resource_snapshot()
            with patch.object(DockerComposeRunner, "_describe_bundled_engine",
                              return_value={"desktop_scheduling": "step-budget-v1"}):
                runner._describe_bundled_engine()
            runner._write_engine_compose("sha256:" + "0" * 64)
            service = json.loads((run_dir / "work/engine-compose.json").read_text())["services"]["scientific"]
            budget = json.loads(service["environment"]["NEWPAT_FIXED_RESOURCE_BUDGET"])
            self.assertEqual((budget["cpu_limit"], budget["memory_capacity_mib"]), (4, 3905))
            self.assertEqual(runner._record.data["concurrent_execution"]["policy"], "fixed-at-admission")
            self.assertNotIn("NEWPAT_DESKTOP_SCHEDULER", service["environment"])
            self.assertFalse((run_dir / "work/desktop-scheduling").exists())

    def test_default_run_keeps_full_capacity_and_later_run_waits_or_cancels(self):
        prepared = prepare_analysis(self.draft(), self.layout)
        def make():
            instance = GuiRunner(prepared, Job(prepared))
            instance._record = Mock(data={})
            return instance
        def snapshot(**_):
            return {"runtime": {"effective": {"cpus": 4, "memory_mib": 3905}}}
        first, second, third = make(), make(), make()
        with ExitStack() as context:
            context.enter_context(patch("newpat.resources.ResourceManager.snapshot", side_effect=snapshot))
            with first._admission.registration():
                first._record_resource_snapshot()
                self.assertIsNone(first.options.memory_mb)
                self.assertIsNone(first.options.cpus)
                self.assertEqual(first._record.data["resource_budget"]["memory_budget_mib"], 3124)
                context.enter_context(second._admission.registration())
                with third._admission.registration():
                    waiting = threading.Event()
                    original = third._preparation_progress
                    def notify(phase):
                        original(phase)
                        waiting.set()
                    third._preparation_progress = notify
                    outcome = []
                    def wait_for_capacity():
                        try:
                            third._record_resource_snapshot()
                        except KeyboardInterrupt:
                            outcome.append("cancelled")
                    worker = threading.Thread(target=wait_for_capacity)
                    worker.start()
                    try:
                        self.assertTrue(waiting.wait(3))
                        self.assertEqual(third.job.snapshot()["progress"]["phase"], "waiting-for-resources")
                    finally:
                        third.job.cancel_event.set()
                        worker.join(3)
                    self.assertEqual(outcome, ["cancelled"])
            # The second job was registered before the first completed. Its
            # budget must depend on current admissions at computation start.
            second._record_resource_snapshot()
            self.assertEqual(second._record.data["resource_budget"]["memory_budget_mib"], 3124)
            self.assertIsNone(second.options.memory_mb)

    def test_crashed_session_releases_only_after_runtime_confirms_its_project_is_idle(self):
        from newpat.experiments.options import ExecutionOptions
        runtime = {"backend": "native"}
        # Leave a real cross-process registration behind, without running its
        # Python cleanup. The OS must release both Windows and POSIX owner locks.
        source = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from newpat.experiments.options import ExecutionOptions
from newpat.desktop.admission import DesktopAdmission
ticket = DesktopAdmission({"backend": "native"}, "orphan", home=Path(sys.argv[2]))
with ticket.registration():
    assert ticket.try_admit(4, 3905, ExecutionOptions(), lambda job: True, daemon_id="alpha") is not None
    print("running", flush=True)
    sys.stdin.readline()
    os._exit(0)
"""
        waiting = DesktopAdmission(runtime, "waiting", home=self.root)
        idle = Mock(side_effect=[False, True, True])
        with subprocess.Popen([sys.executable, "-c", source, str(Path(__file__).resolve().parents[1] / "src"),
                               str(self.root)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
            try:
                self.assertEqual(child.stdout.readline().strip(), "running")
                with waiting.registration(), patch("newpat.desktop.admission.time", wraps=time) as clock:
                    clock.monotonic_ns.side_effect = time.monotonic_ns
                    self.assertIsNone(waiting.try_admit(4, 3905, ExecutionOptions(), idle))
                    idle.assert_not_called()
                    child.communicate("\n", timeout=10)
                    self.assertEqual(child.returncode, 0)
                    for instant in (1, 4, 7):
                        clock.monotonic.return_value = instant
                        self.assertIsNone(waiting.try_admit(4, 3905, ExecutionOptions(), idle))
                    allocation = waiting.try_admit(4, 3905, ExecutionOptions(), idle)
                    self.assertEqual((allocation.cpus, allocation.memory_mib), (4, 3905))
            finally:
                if child.poll() is None:
                    child.kill()
        self.assertEqual([call.args for call in idle.call_args_list], [("orphan",)] * 3)

    def test_uncertain_partial_cleanup_does_not_permanently_reduce_future_runs(self):
        from newpat.experiments.options import ExecutionOptions
        first, next_job = [DesktopAdmission({"backend": "native"}, name, home=self.root)
                           for name in ("first", "next")]
        with first.registration():
            first.try_admit(4, 4096, ExecutionOptions(cpus=1, memory_mb=1024), Mock(), daemon_id="alpha")
            first.unconfirmed_cleanup = True
        idle = Mock(return_value=True)
        with next_job.registration(), patch("newpat.desktop.admission.time", wraps=time) as clock:
            clock.monotonic_ns.side_effect = time.monotonic_ns
            for instant in (1, 4):
                clock.monotonic.return_value = instant
                self.assertIsNone(next_job.try_admit(4, 4096, ExecutionOptions(), idle))
            allocation = next_job.try_admit(4, 4096, ExecutionOptions(), idle)
            self.assertEqual((allocation.cpus, allocation.memory_mib), (4, 4096))

    def test_missing_capacity_serializes_calculations_and_errors_return_the_quota(self):
        from newpat.experiments.options import ExecutionOptions
        first, second = [DesktopAdmission({"backend": "native"}, name, home=self.root)
                         for name in ("first", "second")]
        options = ExecutionOptions()
        for memory in (None, 127):
            with self.subTest(memory=memory), second.registration():
                with self.assertRaisesRegex(ValueError, "calculation"), first.registration():
                    allocated = first.try_admit(4, memory, options, Mock())
                    self.assertEqual((allocated.cpus, allocated.memory_mib, allocated.participants), (None, None, 1))
                    self.assertIsNone(second.try_admit(4, 4096, options, Mock()))
                    raise ValueError("calculation")
                self.assertEqual(second.try_admit(4, 4096, options, Mock()).memory_mib, 4096)

    def test_runtime_startup_wait_can_be_cancelled_independently(self):
        from concurrent.futures import ThreadPoolExecutor
        prepared = prepare_analysis(self.draft(), self.layout)
        first, second = [GuiRunner(prepared, Job(prepared)) for _ in range(2)]
        for runner in (first, second):
            runner._transport = Mock(backend="lima")
        self.assertNotEqual(first._base_command()[-1], second._base_command()[-1])
        entered, release = threading.Event(), threading.Event()
        def ensure(runner):
            self.assertIs(runner, first)
            entered.set()
            self.assertTrue(release.wait(5))
        with ThreadPoolExecutor(2) as threads, patch.object(DockerComposeRunner, "_ensure_backend", ensure):
            starting = threads.submit(first._ensure_backend)
            try:
                self.assertTrue(entered.wait(2))
                waiting = threads.submit(second._ensure_backend)
                second.job.cancel_event.set()
                with self.assertRaises(KeyboardInterrupt):
                    waiting.result(timeout=2)
            finally:
                release.set()
            starting.result(timeout=2)

    def test_native_capture_log_contract_handles_success_and_runtime_failure(self):
        prepared = prepare_analysis(self.draft(), self.layout)
        job = Job(prepared)
        runner = GuiRunner(prepared, job)
        runner._log = io.StringIO()
        for code in (0, 1):
            with self.subTest(code=code), patch("newpat.experiments.runner.subprocess.run", return_value=
                    subprocess.CompletedProcess(["runtime"], code, "runtime output\n", "runtime detail\n")):
                if code:
                    with self.assertRaises(RuntimeExecutionError) as error:
                        runner._capture_process(["runtime"])
                    self.assertEqual(error.exception.code, "runtime_check_failed")
                else:
                    self.assertEqual(runner._capture_process(["runtime"]), "runtime output")
        self.assertIn("runtime output", runner._log.getvalue())
        self.assertIn("runtime detail", job.snapshot()["logs"])
        for failure, expected in ((FileNotFoundError(), "runtime_unavailable"),
                                  (subprocess.TimeoutExpired("runtime", 90), "runtime_timeout")):
            with self.subTest(expected=expected), patch("newpat.experiments.runner.subprocess.run", side_effect=failure):
                with self.assertRaises(RuntimeExecutionError) as error:
                    runner._capture_process(["runtime"])
                self.assertEqual(error.exception.code, expected)

    def test_environment_capture_log_contract_handles_success_and_runtime_failure(self):
        def doctor(runner, check_runtime):
            runner._capture_process(["runtime"])
        for code in (0, 1):
            with self.subTest(code=code), patch.object(DockerComposeRunner, "doctor", doctor), \
                    patch("newpat.experiments.runner.subprocess.run", return_value=
                          subprocess.CompletedProcess(["runtime"], code, "checked\n", "detail\n")):
                if code:
                    with self.assertRaises(RuntimeExecutionError):
                        self.service().environment_check()
                else:
                    result = self.service().environment_check()
                    self.assertEqual(result["status"], "passed")
                    self.assertIn("checked", result["logs"])

    def test_job_executes_existing_workflow_plan_and_archives_reviewed_config(self):
        def factory(prepared, job):
            runner = GuiRunner(prepared, job)
            runner.dry_run = True
            return runner
        manager = JobManager(runner_factory=factory)
        draft = self.draft("both", snp=["contamination"])
        draft["scientific_settings"] = {"snp-call": {"max_depth": 1500}}
        prepared = prepare_analysis(draft, self.layout)
        job = manager.start(prepared)
        result = manager.wait(job["id"], 10)
        self.assertEqual(result["status"], "planned", result)
        self.assertRegex(result["run_id"], r"^analysis-\d{8}-\d{6}-[a-f0-9]{8}$")
        directory = self.layout.runs_dir / result["run_id"]
        metadata = json.loads((directory / "run.json").read_text(encoding="utf-8"))
        gui = json.loads((directory / "gui.json").read_text(encoding="utf-8"))
        plan = json.loads((directory / "work/engine-plan.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["parameters"]["analyses_by_marker"], {"DNP": [], "SNP": ["contamination"]})
        self.assertEqual(gui["name"], draft["name"])
        self.assertEqual(gui["draft"]["scientific_settings"]["snp-call"]["max_depth"], 1500)
        self.assertFalse(any(s["id"] == "dnp_contamination" for s in plan["steps"]))
        self.assertEqual(manager.active(), {"active": False, "jobs": []})

    def test_cancel_during_final_input_verification_is_recorded(self):
        verifying = threading.Event()
        release = threading.Event()
        verify = DockerComposeRunner._verify_inputs

        def pause_after_check(runner, phase):
            verify(runner, phase)
            if phase == "after_execution":
                verifying.set()
                self.assertTrue(release.wait(5))

        def factory(prepared, job):
            runner = GuiRunner(prepared, job)
            runner.dry_run = True
            return runner

        manager = JobManager(runner_factory=factory, reconcile=lambda *_a, **_k: {"containers": []})
        with patch.object(DockerComposeRunner, "_verify_inputs", pause_after_check):
            job = manager.start(prepare_analysis(self.draft(), self.layout))
            try:
                self.assertTrue(verifying.wait(5))
                self.assertEqual(manager.cancel(job["id"])["status"], "cancel_requested")
            finally:
                release.set()
                result = manager.wait(job["id"], 5)
        self.assertEqual(result["status"], "interrupted", result)
        metadata = json.loads((self.layout.runs_dir / result["run_id"] / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["status"], "interrupted")

    def test_final_result_closes_cancellation_before_saving_and_keeps_job_active(self):
        from newpat.experiments.tracking import RunRecord
        save = RunRecord.save
        for expected in ("succeeded", "failed"):
            with self.subTest(expected=expected):
                saving = threading.Event()
                release = threading.Event()

                def pause_before_final_save(record):
                    if record.data["finished_at"] and not saving.is_set():
                        saving.set()
                        self.assertTrue(release.wait(5))
                    save(record)

                class LocalRunner(GuiRunner):
                    def _prepare_runtime(self):
                        if expected == "failed":
                            raise RuntimeExecutionError("runtime unavailable")

                    def _record_resource_snapshot(self):
                        pass

                    def _describe_bundled_engine(self):
                        self._image_id = "sha256:" + "1" * 64

                    def _run_command(self, command, *, working_dir=None):
                        output = self.last_run_dir / "output" / "workflow"
                        output.mkdir()
                        steps = self._record.data["parameters"]["plan"]["steps"]
                        write_completed_calls(output, steps)

                manager = JobManager(runner_factory=LocalRunner)
                with patch.object(RunRecord, "save", pause_before_final_save):
                    job = manager.start(prepare_analysis(self.draft(), self.layout))
                    try:
                        self.assertTrue(saving.wait(5))
                        self.assertEqual(manager.get(job["id"])["status"], "finalizing")
                        self.assertTrue(manager.active()["active"])
                        requested = manager.cancel(job["id"])
                        self.assertEqual(requested["status"], "finalizing")
                        self.assertFalse(requested["cancel_requested"])
                    finally:
                        release.set()
                        result = manager.wait(job["id"], 5)
                self.assertEqual(result["status"], expected, result)
                metadata = self.layout.runs_dir / result["run_id"] / "run.json"
                self.assertEqual(json.loads(metadata.read_text(encoding="utf-8"))["status"], expected)
                self.assertFalse(manager.active()["active"])

    def test_cancel_before_a_container_exists_records_interruption(self):
        entered = threading.Event()
        class SlowRunner(GuiRunner):
            def _prepare_runtime(self):
                entered.set()
                self.job.cancel_event.wait(5)
                self._cancel_point()
        manager = JobManager(runner_factory=SlowRunner, reconcile=lambda *a, **k: {"containers": []})
        job = manager.start(prepare_analysis(self.draft(), self.layout))
        self.assertTrue(entered.wait(5))
        manager.cancel(job["id"])
        result = manager.wait(job["id"], 5)
        self.assertEqual(result["status"], "interrupted", result)
        metadata = json.loads((self.layout.runs_dir / result["run_id"] / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["status"], "interrupted")
        self.assertEqual(result["error_code"], "interrupted")
        self.assertEqual(metadata["error"]["code"], result["error_code"])

    def test_final_write_failure_keeps_the_original_cause_in_activity(self):
        from newpat.experiments.tracking import RunRecord

        save = RunRecord.save

        def disk_full(record):
            if record.data.get("finished_at"):
                raise OSError(28, "No space left on device")
            save(record)

        class InterruptedRunner(GuiRunner):
            def _prepare_runtime(self):
                raise cause

        for cause, status, code in (
                (KeyboardInterrupt("Analisi annullata."), "interrupted", "interrupted"),
                (DesktopMessageError("runtime_unavailable", "Runtime unavailable"), "failed", "runtime_unavailable")):
            with self.subTest(status=status), patch.object(RunRecord, "save", disk_full):
                manager = JobManager(runner_factory=InterruptedRunner)
                job = manager.start(prepare_analysis(self.draft(), self.layout))
                result = manager.wait(job["id"], 5)
                self.assertEqual(result["status"], status)
                self.assertEqual(result["error"], str(cause))
                self.assertEqual(result["error_code"], code)
                self.assertIn("run.json", result["persistence_error"])
                self.assertIn("No space left", manager.list(include_logs=False)[0]["persistence_error"])
                self.assertFalse(manager.active()["active"])

    def test_cancel_only_stops_a_positively_owned_container(self):
        running = threading.Event()
        stopped = threading.Event()
        class BlockingRunner(GuiRunner):
            def _prepare_runtime(self): pass
            def _record_resource_snapshot(self): pass
            def _describe_bundled_engine(self): self._image_id = "sha256:" + "1" * 64
        def fake_run(runner, *_args, **_kwargs):
            running.set()
            self.assertTrue(stopped.wait(7), "cancel did not stop owned container")
            raise RuntimeExecutionError("container stopped")
        calls = []
        def reconcile(runner, directory, *, stop=False):
            calls.append(stop)
            if stop:
                stopped.set()
            return {"backend_matches": True, "containers": [{"owned": True, "state": "running",
                                    "cleanup": {"status": "removed"} if stop else {}}]}
        for caller in ("dnp", "snp"):
            with self.subTest(caller=caller), patch.object(DockerComposeRunner, "run", fake_run):
                running.clear()
                stopped.clear()
                calls.clear()
                manager = JobManager(runner_factory=BlockingRunner, reconcile=reconcile)
                service = self.service(jobs=manager)
                preview = service.call("plan.preview", {"draft": self.draft(caller)})
                job = service.call("analysis.start", {"preview_id": preview["preview_id"]})
                self.assertTrue(running.wait(5))
                service.call("jobs.cancel", {"job_id": job["id"]})
                result = manager.wait(job["id"], 8)
                self.assertEqual(result["status"], "interrupted", result)
                self.assertEqual(calls, [False, True])
                run = self.layout.runs_dir / result["run_id"]
                metadata = json.loads((run / "run.json").read_bytes())
                self.assertEqual(metadata["status"], "interrupted")
                plan = json.loads((run / "work/engine-plan.json").read_bytes())
                self.assertEqual({step["workflow"] for step in plan["steps"]}, {caller + "-call"})

    def test_cancel_retries_when_runtime_has_not_confirmed_stop(self):
        running = threading.Event()
        stopped = threading.Event()
        class BlockingRunner(GuiRunner):
            def _prepare_runtime(self): pass
            def _record_resource_snapshot(self): pass
            def _describe_bundled_engine(self): self._image_id = "sha256:" + "1" * 64
        def fake_run(runner, *_args, **_kwargs):
            running.set()
            self.assertTrue(stopped.wait(8), "unconfirmed cancellation was not retried")
            raise RuntimeExecutionError("container stopped")
        attempts = []
        def reconcile(runner, directory, *, stop=False):
            cleanup = {}
            if stop:
                attempts.append(stop)
                cleanup = {"status": "not_confirmed" if len(attempts) == 1 else "removed"}
                if len(attempts) == 2:
                    stopped.set()
            return {"backend_matches": True, "containers": [{"owned": True, "state": "running", "cleanup": cleanup}]}
        manager = JobManager(runner_factory=BlockingRunner, reconcile=reconcile)
        with patch.object(DockerComposeRunner, "run", fake_run):
            job = manager.start(prepare_analysis(self.draft(), self.layout))
            self.assertTrue(running.wait(5))
            manager.cancel(job["id"])
            result = manager.wait(job["id"], 9)
        self.assertEqual(result["status"], "interrupted", result)
        self.assertEqual(len(attempts), 2)
        self.assertTrue(any("riprovo" in line for line in result["logs"]))

    def test_runtime_failure_never_becomes_successful_gui_result(self):
        class FailingRunner(GuiRunner):
            def _prepare_runtime(self):
                raise RuntimeExecutionError("runtime unavailable")
        manager = JobManager(runner_factory=FailingRunner)
        job = manager.start(prepare_analysis(self.draft(), self.layout))
        result = manager.wait(job["id"], 5)
        self.assertEqual(result["status"], "failed")
        self.assertIn("runtime unavailable", result["error"])
        metadata = json.loads((self.layout.runs_dir / result["run_id"] / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["status"], "failed")

    def test_next_ordinary_job_in_same_gui_starts_vm_before_any_docker_command(self):
        image = "sha256:" + "1" * 64
        guest_running = True
        starts = []
        launched = []
        class LocalRunner(GuiRunner):
            def _capture_process(runner, command, **kwargs):
                nonlocal guest_running
                if command == ["fixture-lima", "ensure"]:
                    starts.append(guest_running)
                    guest_running = True
                    return ""
                self.assertTrue(guest_running)
                if command[:2] == ["docker", "info"]:
                    return "linux"
                if "config" in command:
                    return json.dumps({"services": {"scientific": {"image": image}}})
                if "inspect" in command:
                    return json.dumps({"id": image, "os": "linux", "architecture": "arm64"})
                self.assertEqual(command[:2], ["docker", "run"])
                return "test runtime"

            def _run_command(runner, command, *, working_dir=None):
                nonlocal guest_running
                launched.append(runner.last_run_dir)
                if len(launched) == 1:
                    guest_running = False
                    raise RuntimeInterruptedError("VM stopped")
                output = runner.last_run_dir / "output" / "workflow"
                output.mkdir()
                steps = runner._record.data["parameters"]["plan"]["steps"]
                write_completed_calls(output, steps)

        class LocalTransport(DockerTransport):
            backend = "lima"
            metadata = {"backend": "lima", "lima_instance": "newpat", "lima_home": str(self.root)}
            def ensure_command(self):
                return ["fixture-lima", "ensure"]

        manager = JobManager(runner_factory=LocalRunner)
        with (patch.object(DockerTransport, "from_environment", return_value=LocalTransport()),
              patch("newpat.experiments.runner.platform.machine", return_value="arm64"),
              patch.object(GuiRunner, "_record_resource_snapshot"),
              patch.object(GuiRunner, "_describe_bundled_engine")):
            prepared = prepare_analysis(self.draft(), self.layout)
            first = manager.wait(manager.start(prepared)["id"], 5)
            self.assertEqual(first["status"], "interrupted", first)
            previous = self.layout.runs_dir / first["run_id"] / "run.json"
            before = previous.read_bytes()
            second = manager.wait(manager.start(prepared)["id"], 5)
        self.assertEqual(second["status"], "succeeded", second)
        self.assertEqual(starts, [True, False])
        self.assertEqual(launched, [previous.parent, self.layout.runs_dir / second["run_id"]])
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(previous.read_bytes(), before)
        self.assertFalse(json.loads(before)["execution_options"]["performance_diagnostics"])


class GuiPrepareTests(GuiRuntimeFixture):
    def completed_caller(self, *, gui=False, status="succeeded", count=4):
        directory = self.layout.runs_dir / "previous"
        directory.mkdir(parents=True)
        mapping, artifacts = [], []
        # The native filename order deliberately differs from biological order.
        for index, sample in enumerate(list(reversed(self.samples))[:count], 1):
            identifier = sample["id"]
            relative = f"output/individual_outputs/full_output_sample_{index:04d}.txt"
            destination = directory / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            original = next(row for row in self.tables["DNP"] if row["id"] == identifier)
            destination.write_bytes(Path(original["path"]).read_bytes())
            mapping.append({"sample_id": identifier, "biological_id": identifier,
                            "original_path": sample["path"]})
            artifacts.append({"path": relative, "sample": identifier,
                              "native_name": f"sample_{index:04d}",
                              "sha256": hashlib.sha256(destination.read_bytes()).hexdigest()})
        metadata = {"schema_version": 1, "workflow": "dnp-call", "run_name": "Previous",
                    "status": status, "parameters": {"panel": str(self.dnp_panel),
                        "sample_mapping": mapping, "scientific_settings_effective": {
                            "contamination": {"include_zero": False}}}, "execution_options": {"max_workers": 2}}
        (directory / "run.json").write_text(json.dumps(metadata))
        work = directory / "work"
        work.mkdir()
        (work / "scientific-validation.json").write_text(json.dumps({"schema_version": 1,
            "workflow": "dnp-call", "status": "passed", "artifacts": {"dnp-tables": artifacts}}))
        if gui:
            draft = self.draft("dnp", ["cpi", "cpin"])
            draft["scientific_settings"] = {"cpin": {"mismatch_probability_snp": 0.003,
                "include_hom_het": True, "include_hom_hom": False, "include_het_het": False,
                "include_het_hom": False}}
            (directory / "gui.json").write_text(json.dumps({"schema_version": 1,
                "name": "Original GUI experiment", "draft": draft}))
        return directory

    def test_legacy_call_outputs_prepare_only_requested_analysis_with_exact_identities(self):
        directory = self.completed_caller()
        before = {str(path): path.read_bytes() for path in directory.rglob("*") if path.is_file()}
        draft = self.service().call("run.prepare", {"run_id": "previous", "module": "contamination"})
        self.assertEqual(draft["caller"], "tables")
        self.assertEqual(draft["branches"], {"DNP": ["contamination"], "SNP": []})
        self.assertEqual(draft["families"], {"cpi": [], "cpin": []})
        self.assertEqual(draft["samples"][0]["id"], "Child")
        self.assertTrue(draft["samples"][0]["path"].endswith("full_output_sample_0001.txt"))
        self.assertFalse(draft["scientific_settings"]["contamination"]["include_zero"])
        self.assertEqual(draft["execution"], {"max_workers": 2})
        prepared = prepare_analysis(draft, self.layout)
        self.assertEqual([step["workflow"] for step in prepared.preview["steps"]], ["contamination"])
        self.assertTrue(all(row["kind"] == "dnp-table" for row in draft["samples"]))
        self.assertEqual(before, {str(path): path.read_bytes() for path in directory.rglob("*") if path.is_file()})

    def test_gui_followup_keeps_compatible_family_resources_settings_and_no_prior_steps(self):
        self.completed_caller(gui=True)
        draft = self.service().run_prepare("previous", "cpin")
        self.assertEqual(draft["families"]["cpin"], [{"id": "Postnatal", "mother": "Mother", "father": "Father", "child": "Child"}])
        self.assertEqual(draft["families"]["cpi"], [])
        for settings in (draft["scientific_settings"]["cpin"],
                         self.service().run_reuse("previous")["scientific_settings"]["cpin"]):
            self.assertNotIn("min_child_reads", settings)
            self.assertIsNone(settings.get("min_coverage"))
            self.assertEqual(settings["mismatch_probability_snp"], 0.003)
            self.assertTrue(settings["include_hom_het"])
            self.assertFalse(any(settings[key] for key in ("include_hom_hom", "include_het_het", "include_het_hom")))
        self.assertEqual(draft["resources"]["DNP"]["popfreq"], str(self.dnp_freq))
        prepared = prepare_analysis(draft, self.layout)
        self.assertEqual([step["workflow"] for step in prepared.preview["steps"]], ["cpin"])

    def test_fetal_followup_offers_verified_caller_tables_without_assigning_a_mother(self):
        self.completed_caller(gui=True)
        draft = self.service().run_prepare("previous", "fetal-sex")
        self.assertEqual(draft["caller"], "tables")
        self.assertEqual(draft["fetal_sex"], {"id": "", "source": "sample-tables", "dnp": "", "y": ""})
        self.assertEqual({r["kind"] for r in draft["samples"]}, {"dnp-table"})
        self.assertEqual({r["id"] for r in draft["samples"]}, {"Child", "Mother", "Father", "Plasma"})
        self.assertTrue(all(Path(r["path"]).is_file() for r in draft["samples"]))

    def test_reopening_failed_calling_and_import_errors_have_english_actions(self):
        self.completed_caller(status="failed")
        service = self.service()
        service.ui_save({"language": "en", "reduce_motion": False})
        with self.assertRaisesRegex(ValidationError, "No complete count") as caught:
            service.run_prepare("previous", "cpi", from_calling_tables=True)
        self.assertIn("new experiment", str(caught.exception))
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, "no NewPat experiments"):
            service.call("runs.import", {"path": str(empty)})

    def test_incomplete_or_unidentified_counts_do_not_silently_restart_callers(self):
        directory = self.completed_caller(status="failed")
        with self.assertRaisesRegex(ValidationError, "conteggi completi"):
            self.service().run_prepare("previous", "cpi")
        data = json.loads((directory / "run.json").read_text(encoding="utf-8"))
        data["status"] = "succeeded"
        (directory / "run.json").write_text(json.dumps(data))
        (directory / "work/scientific-validation.json").unlink()
        with self.assertRaisesRegex(ValidationError, "conteggi completi"):
            self.service().run_prepare("previous", "cpi")
        with self.assertRaises(ValidationError):
            self.service().run_prepare("previous", "dnp-call")

    def test_tables_only_followup_reuses_original_counts_without_any_caller_output(self):
        def factory(prepared, job):
            runner = GuiRunner(prepared, job)
            runner.dry_run = True
            return runner
        manager = JobManager(runner_factory=factory)
        started = manager.start(prepare_analysis(self.draft("tables", snp=["cpi"]), self.layout))
        previous = manager.wait(started["id"], 5)
        self.assertEqual(previous["status"], "planned", previous)
        draft = self.service().run_prepare(previous["run_id"], "contamination")
        self.assertEqual(draft["samples"], self.tables["SNP"])
        self.assertEqual(draft["branches"], {"DNP": [], "SNP": ["contamination"]})
        self.assertEqual(draft["families"], {"cpi": [], "cpin": []})
        prepared = prepare_analysis(draft, self.layout)
        self.assertEqual([step["workflow"] for step in prepared.preview["steps"]], ["contamination"])

        table = Path(draft["samples"][0]["path"])
        original = table.read_text(encoding="utf-8")
        changed = original.replace("50\t50", "49\t51")
        self.assertNotEqual(changed, original)
        table.write_text(changed, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "tabella dei conteggi"):
            self.service().run_prepare(previous["run_id"], "contamination")

    def test_explicit_followup_pins_legacy_counts_from_draft_opening(self):
        directory = self.completed_caller(gui=True)
        inventory = directory / "work/scientific-validation.json"
        validation = json.loads(inventory.read_bytes())
        for entry in validation["artifacts"]["dnp-tables"]:
            del entry["sha256"]
        inventory.write_text(json.dumps(validation), encoding="utf-8")
        service = self.service()
        linked = service.run_prepare("previous", "cpi", from_calling_tables=True)
        self.assertIn("snapshot", linked["calling_source"])
        service.plan_preview(linked)
        table = Path(next(s["path"] for s in linked["samples"] if s["id"] == "Plasma"))
        original = table.read_bytes()
        table.write_bytes(original.replace(b"50\t50", b"51\t49"))
        self.assertNotEqual(original, table.read_bytes())
        with self.assertRaises(ValidationError):
            service.plan_preview(linked)
        # An independent import explicitly accepts the current files.
        independent = self.draft("tables", dnp=["cpi"])
        independent["samples"] = linked["samples"]
        self.assertEqual(service.plan_preview(independent)["steps"][0]["workflow"], "cpi")

    def test_followup_checks_archived_counts_in_one_inventory_and_accepts_older_unhashed_records(self):
        directory = self.completed_caller()
        service = self.service()
        store = service._results()
        with patch.object(store, "_file_descriptors", wraps=store._file_descriptors) as scan:
            draft = service.call("run.prepare", {"run_id": "previous", "module": "contamination"})
        self.assertEqual(len(draft["samples"]), 4)
        scan.assert_not_called()  # Read the declared inventory without scanning unrelated files.
        target = Path(draft["samples"][0]["path"])
        rows = target.read_text(encoding="utf-8")
        changed = rows.replace("50\t50", "51\t49")
        self.assertNotEqual(changed, rows)
        target.write_text(changed, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "tabella dei conteggi"):
            service.call("run.prepare", {"run_id": "previous", "module": "contamination"})

        target.unlink()
        with self.assertRaisesRegex(ValueError, "non è disponibile"):
            service.call("run.prepare", {"run_id": "previous", "module": "contamination"})
        target.write_text(changed, encoding="utf-8")

        recorded = directory / "work/scientific-validation.json"
        validation = json.loads(recorded.read_text(encoding="utf-8"))
        for entry in validation["artifacts"]["dnp-tables"]:
            del entry["sha256"]
        recorded.write_text(json.dumps(validation), encoding="utf-8")
        old = service.call("run.prepare", {"run_id": "previous", "module": "contamination"})
        # Without historical hashes a new draft pins today's bytes. The old
        # draft must remain bound to the bytes from its own opening.
        current_digest = old["calling_source"]["snapshot"]
        self.assertNotEqual(current_digest, draft["calling_source"]["snapshot"])
        self.assertEqual(old, {**draft, "calling_source": {**draft["calling_source"], "snapshot": current_digest}})
        with self.assertRaises(ValidationError):
            service.plan_preview(draft)
        preview = service.call("plan.preview", {"draft": old})
        self.assertEqual([step["workflow"] for step in preview["steps"]], ["contamination"])

        # Some legacy runs record only a subset of per-sample outputs.
        legacy_entry = validation["artifacts"]["dnp-tables"].pop()
        (directory / legacy_entry["path"]).unlink()
        recorded.write_text(json.dumps(validation), encoding="utf-8")
        partial_mapping = service.call("run.prepare", {"run_id": "previous", "module": "contamination"})
        self.assertEqual({row["id"] for row in partial_mapping["samples"]},
                         {row["id"] for row in old["samples"]} - {legacy_entry["sample"]})

    def test_reuse_starts_from_original_counts_without_reapplying_cpi_exclusions(self):
        def factory(prepared, job):
            runner = GuiRunner(prepared, job)
            runner.dry_run = True
            return runner

        manager = JobManager(runner_factory=factory)
        service = self.service(jobs=manager)
        for marker in ("snp", "dnp"):
            draft = self.draft("tables", **{marker: ["cpin"]})
            originals = {}
            for sample in draft["samples"]:
                path = Path(sample["path"])
                header, first = path.read_text().splitlines()
                second = (first.replace("chr1\t2\t3\t", "chr1\t1\t2\t", 1) if marker == "dnp"
                          else first.replace("chr1\t2\t", "chr1\t1\t", 1))
                path.write_text(f"{header}\n{second}\n{first}\n")
                originals[path] = path.read_bytes()
            initial = service.plan_preview(draft)
            target = dict(preview_id=initial["preview_id"], step=f"{marker}_cpin", sample=f"{marker}_Father")
            page = service.plan_loci(**target)
            selection = service.plan_review_loci(**target, source_sha256=page["source_sha256"],
                                                  loci=[page["rows"][0]["locus"]])
            job = service.analysis_start(selection["preview_id"])
            result = manager.wait(job["id"], 10)
            self.assertEqual(result["status"], "planned", result)
            folder = self.layout.runs_dir / result["run_id"]
            snapshot = folder / "gui.json"
            original = (folder / "run.json").read_bytes()
            self.assertTrue(json.loads(snapshot.read_bytes())["draft"]["locus_review_families"])
            self.assertTrue(json.loads(original)["parameters"]["plan"]["steps"][0]["parameters"]["locus_reviews"])
            for with_gui in (True, False):
                with self.subTest(marker=marker, with_gui=with_gui):
                    if not with_gui:
                        snapshot.unlink()
                    fresh = service.run_reuse(result["run_id"])
                    self.assertNotIn("locus_reviews", fresh)
                    self.assertNotIn("locus_review_families", fresh)
                    preview = service.plan_preview(fresh)
                    self.assertEqual(preview["steps"], initial["steps"])
                    rows = service.plan_loci(preview["preview_id"], target["step"], target["sample"])
                    self.assertEqual(rows["rows"], page["rows"])
                    self.assertEqual(len(rows["rows"]), 2)
                    self.assertEqual((folder / "run.json").read_bytes(), original)
                    self.assertEqual({path: path.read_bytes() for path in originals}, originals)

    def test_reuse_and_derived_plans_keep_requested_limits_even_without_gui_snapshot(self):
        def factory(prepared, job):
            runner = GuiRunner(prepared, job)
            runner.dry_run = True
            return runner

        source = self.draft("tables", snp=["cpi"])
        source["name"] = "X" * 150
        source["execution"] = {"cpus": None, "memory_mb": None, "max_workers": 3, "dnp_block_loci": 40}
        source["scientific_settings"] = {"cpi": {"min_fetal_reads": 6}}
        manager = JobManager(runner_factory=factory)
        prepared = prepare_analysis(source, self.layout)
        job = manager.start(prepared)
        original_run = manager.wait(job["id"], 5)
        self.assertEqual(original_run["status"], "planned", original_run)
        run_id = original_run["run_id"]
        directory = self.layout.runs_dir / run_id
        path = directory / "run.json"
        metadata = json.loads(path.read_text(encoding="utf-8"))
        requested = metadata["execution_options"]
        metadata["execution_options"] = {**requested, "cpus": 1, "memory_mb": 1024}
        metadata["concurrent_execution"] = {"requested_options": requested, "participants_at_admission": 4,
                                            "assigned_cpus": 1, "assigned_memory_mib": 1024}
        path.write_text(json.dumps(metadata), encoding="utf-8")
        service = self.service()
        service.ui_save({**service.ui_get(), "language": "en"})
        for with_gui in (True, False):
            with self.subTest(with_gui=with_gui):
                if not with_gui:
                    (directory / "gui.json").unlink()
                self.assertEqual(service.call("runs.get", {"run_id": run_id})["execution"], metadata["execution_options"])
                repeat = service.call("run.reuse", {"run_id": run_id})
                self.assertTrue(repeat["name"].endswith(" · new analysis"))
                self.assertLessEqual(len(repeat["name"]), 120)
                rerun = service.call("plan.preview", {"draft": repeat})
                self.assertEqual(rerun["execution"], requested)
                self.assertEqual(rerun["steps"], prepared.preview["steps"])
                followup = service.call("run.prepare", {"run_id": run_id, "module": "contamination"})
                self.assertTrue(followup["name"].endswith(" · contamination"))
                self.assertLessEqual(len(followup["name"]), 120)
                followup["resources"]["SNP"]["contamination_panel"] = str(self.snp_panel)
                next_preview = service.call("plan.preview", {"draft": followup})
                self.assertEqual(next_preview["execution"], requested)
                self.assertEqual([step["workflow"] for step in next_preview["steps"]], ["contamination"])
