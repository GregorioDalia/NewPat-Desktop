"""Integrity, compatibility and consent checks for desktop marker presets."""
import csv
import hashlib
import json
import shutil
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest

from newpat.desktop import marker_panels, plan as desktop_plan, references
from newpat.desktop.jobs import GuiRunner, JobManager
from newpat.desktop.marker_panels import check_marker_selection, marker_catalog
from newpat.desktop.plan import prepare_analysis
from newpat.errors import ValidationError
from newpat_scientific.files import require_population_frequencies
from newpat_scientific.panels import read_regional_panel
from test_gui_igv import create_alignment_fixture
from test_gui_service import GuiFixture, GuiRuntimeFixture


def entry(marker, role, cutoff=None, build="grch37"):
    return next(row for row in marker_catalog() if
                (row["marker"], row["role"], row["cutoff"], row["build"]) == (marker, role, cutoff, build))


def test_exact_offline_catalog_and_regional_panels():
    catalog = marker_catalog()
    assert len({row["path"] for row in catalog}) == len(catalog) == 30
    assert {Path(row["path"]) for row in catalog} == set(marker_panels._ROOT.glob("*/*.txt"))
    for row in catalog:
        path = Path(row["path"])
        assert hashlib.sha256(path.read_bytes()).hexdigest() == row["sha256"]
        if row["role"] in {"x", "y"}:
            records = read_regional_panel(path, row["marker"], row["role"])
            assert row["cutoff"] is None
            assert len(records) == row["loci"] == (76 if row["role"] == "x" else 54)
            assert row["role"] != "y" or row["marker"] == "SNP"


@pytest.mark.parametrize("build", ("grch37", "grch38"))
@pytest.mark.parametrize("marker", ("DNP", "SNP"))
@pytest.mark.parametrize("cutoff,count,flagged", (("0.3", 798, 45), ("0.5", 759, 41), ("0.8", 602, 38)))
def test_loci_and_unmodified_population_frequencies(build, marker, cutoff, count, flagged):
    panel = entry(marker, "autosomes", cutoff, build)
    frequencies = entry(marker, "frequencies", cutoff, build)
    records = read_regional_panel(Path(panel["path"]), marker, "autosomes")
    path = Path(frequencies["path"])
    require_population_frequencies(path, marker)
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    assert len(records) == panel["loci"] == count == len(rows)
    if marker == "DNP":
        keys = {(r.chromosome, r.pos1, r.pos2) for r in records}
        supplied = {(r["chr"], int(r["pos1"]), int(r["pos2"])) for r in rows}
    else:
        keys = {(r.chromosome, r.position, r.reference, r.alternative) for r in records}
        supplied = {(r["chr"], int(r["pos"]), r["REF"], r["ALT"]) for r in rows}
    assert supplied == keys and len(keys) == count
    differences = [abs(Decimal(r["Ref_f.pop"]) + Decimal(r["Alt_f.pop"]) - 1) for r in rows]
    if marker == "DNP":
        assert sum(d != 0 for d in differences) == frequencies["frequency_differences"] == {
            "0.3": 58, "0.5": 54, "0.8": 46}[cutoff]
    assert sum(d > Decimal("0.000001") for d in differences) == frequencies.get("frequency_warnings", 0) == (
        flagged if marker == "DNP" else 0)


def test_wrong_marker_role_mixed_build_and_frequency_rejected():
    auto = Path(entry("DNP", "autosomes", "0.5")["path"])
    frequencies = entry("DNP", "frequencies", "0.3")
    wrong = Path(frequencies["path"])
    x = Path(entry("DNP", "x")["path"])
    y = Path(entry("SNP", "y", build="grch38")["path"])
    with pytest.raises(ValidationError, match="SNP"):
        check_marker_selection({"snp_panel": auto}, None, None, "it")
    with pytest.raises(ValidationError, match="DNP"):
        check_marker_selection({"dnp_panel": x}, None, None, "en")
    for inputs in ({"dnp_panel": auto}, {"dnp_cpin_panel": auto}, {"dnp_cpi_cutoffs": [("Test", auto)]}):
        with pytest.raises(ValidationError, match="cutoff"):
            check_marker_selection({**inputs, "dnp_popfreq": wrong}, None, frequencies["sha256"], "en")
    with pytest.raises(ValidationError, match="assembly"):
        check_marker_selection({"dnp_panel": auto}, {"build": "grch38"}, None, "it")
    regional = {"x": {"marker": "DNP", "path": x}, "y": {"marker": "SNP", "path": y}}
    with pytest.raises(ValidationError, match="assembly"):
        check_marker_selection({"fetal_panels": regional}, None, None, "en")


def test_changed_or_missing_bundle_is_not_silently_treated_as_custom(tmp_path, monkeypatch):
    folder = tmp_path / "panel_data"
    shutil.copytree(marker_panels._ROOT, folder)
    monkeypatch.setattr(marker_panels, "_ROOT", folder)
    path = Path(entry("SNP", "autosomes", "0.8")["path"])
    path.write_bytes(b"modified")
    with pytest.raises(ValidationError, match="changed"):
        check_marker_selection({"snp_panel": path}, None, None, "en")
    path.unlink()
    with pytest.raises(ValidationError, match="manca"):
        check_marker_selection({"snp_panel": path}, None, None, "it")


class BundledPanelTests(GuiFixture):
    def test_preview_uses_matching_assets_and_requires_confirmation_for_exact_dnp_frequencies(self):
        self.assertEqual(self.service().bootstrap()["marker_panels"], marker_catalog())
        draft = self.draft("tables", dnp=["cpi", "cpin", "contamination"], snp=["cpi"])
        for marker, cutoff in (("DNP", "0.3"), ("SNP", "0.8")):
            path = entry(marker, "autosomes", cutoff)["path"]
            draft["resources"][marker] = {
                "cpi_cutoffs": [{"label": "Cutoff_" + cutoff, "path": path}],
                "popfreq": entry(marker, "frequencies", cutoff)["path"],
            }
            if marker == "DNP":
                draft["resources"][marker].update(cpin_panel=path, contamination_panel=path)
        with self.assertRaisesRegex(ValidationError, "frequenze DNP"):
            prepare_analysis(draft, self.layout)
        draft["dnp_frequency_acknowledgement"] = entry("DNP", "frequencies", "0.5")["sha256"]
        with self.assertRaisesRegex(ValidationError, "frequency warning"):
            prepare_analysis(draft, self.layout, language="en")
        draft["dnp_frequency_acknowledgement"] = entry("DNP", "frequencies", "0.3")["sha256"]
        prepared = prepare_analysis(draft, self.layout)
        evidence = {path for path, _ in prepared.evidence}
        for marker in ("DNP", "SNP"):
            choices = draft["resources"][marker]
            self.assertIn(Path(choices["popfreq"]), evidence)
            self.assertIn(Path(choices["cpi_cutoffs"][0]["path"]), evidence)
        prepared.assert_inputs_unchanged()

    def test_direct_fasta_is_checked_against_selected_assembly(self):
        draft = self.draft("snp")
        draft["resources"]["SNP"]["panel"] = entry("SNP", "autosomes", "0.5")["path"]
        with self.assertRaisesRegex(ValidationError, "GRCh37"):
            prepare_analysis(draft, self.layout, language="en")

    def test_legacy_draft_with_inactive_resources_does_not_infer_an_assembly(self):
        draft = self.draft("snp")
        inactive = self.file("old_hg19.tsv", "chr1\t2\t3\tCG\tAT\n")
        draft["resources"]["DNP"]["panel"] = str(inactive)
        draft["resources"]["SNP"]["cpin_panel"] = str(self.file("old_hg38.tsv", "chr1\t2\n"))
        prepared = prepare_analysis(draft, self.layout)
        self.assertNotIn("custom_panel_assembly", prepared.draft)
        self.assertEqual(prepared.preview["reference_genome"]["build"], "custom")

    def test_explicit_assembly_and_named_fasta_are_compared_at_preview(self):
        alignment = create_alignment_fixture(self.root / "sample", chromosomes=("chr1",))
        draft = self.draft("snp")
        draft["samples"] = [{"id": "Mother", "kind": "bam", "path": alignment["tracks"][0]["path"]}]
        draft["reference"] = alignment["reference"]["fasta"]
        draft["custom_panel_assembly"] = "grch38"
        catalog = self.service().reference_catalog("en")
        with patch.dict(references._PRIMARY, grch38=(1000,) + references._PRIMARY["grch38"][1:]):
            direct = prepare_analysis(draft, self.layout)
            self.assertEqual(direct.preview["custom_panel_assembly"], "grch38")
            self.assertEqual(direct.draft["custom_panel_assembly"], "grch38")
            reference = catalog.register("grch38", Path(draft["reference"]))
            draft.update(reference_id=reference["id"], reference=reference["fasta"])
            named = prepare_analysis(draft, self.layout, reference_catalog=catalog)
            self.assertEqual(named.preview["reference_genome"]["build"], "grch38")
            draft["custom_panel_assembly"] = "grch37"
            with self.assertRaisesRegex(ValidationError, "GRCh37"):
                prepare_analysis(draft, self.layout, reference_catalog=catalog)

    def test_table_only_keeps_declaration_without_requiring_a_fasta(self):
        draft = self.draft("tables", snp=["contamination"])
        draft["custom_panel_assembly"] = "grch38"
        prepared = prepare_analysis(draft, self.layout)
        self.assertNotIn("reference_genome", prepared.preview)
        self.assertEqual(prepared.preview["custom_panel_assembly"], "grch38")
        draft["custom_panel_assembly"] = ["hg19"]
        with self.assertRaisesRegex(ValidationError, "assembly"):
            prepare_analysis(draft, self.layout, language="en")


@pytest.mark.parametrize("marker,build", [("DNP", "grch37"), ("SNP", "grch38")])
def test_copied_and_reformatted_custom_lists_still_identify_the_assembly(tmp_path, marker, build):
    source = Path(entry(marker, "autosomes", "0.5", build)["path"])
    copy = tmp_path / "my-list.tsv"
    shutil.copyfile(source, copy)
    fields = {marker.lower() + "_panel": copy}
    other = "grch38" if build == "grch37" else "grch37"
    with pytest.raises(ValidationError, match="assembly"):
        check_marker_selection(fields, {"build": other}, None, "en")
    rows = source.read_text().splitlines()
    if rows[0].startswith("chr\t"):
        rows = rows[1:]
    copy.write_text("\n".join(row.removeprefix("chr") for row in reversed(rows)))
    assert check_marker_selection(fields, None, None, "en") == build
    with pytest.raises(ValidationError, match="Assembly"):
        check_marker_selection(fields, None, None, "it", custom_assembly=other)
    # A partial match is not a declaration, even if all those sites are in the preset.
    copy.write_text("\n".join(rows[:30]))
    assert check_marker_selection(fields, None, None, "en") is None


@pytest.mark.parametrize("name,build", [
    ("panel.hg19.tsv", "grch37"), ("sites_GRCh37.txt", "grch37"),
    ("hg38-custom.tsv", "grch38"), ("panel-GrCh38.p14.tsv", "grch38"),
    ("hg19_to_hg38.tsv", None), ("testhg381.tsv", None), ("snp_38.tsv", None),
])
def test_distinct_assembly_labels_only_in_filename(tmp_path, name, build):
    folder = tmp_path / "project-hg38"
    folder.mkdir()
    path = folder / name
    path.write_text("chr1\t2\tC\tA\n")
    fields = {"snp_panel": path}
    assert check_marker_selection(fields, None, None, "en") == build
    if build:
        other = "grch38" if build == "grch37" else "grch37"
        with pytest.raises(ValidationError, match="assembly"):
            check_marker_selection(fields, {"build": other}, None, "en")


def test_regional_and_custom_cpi_lists_cannot_mix_assemblies(tmp_path):
    y = tmp_path / "custom-y.tsv"
    shutil.copyfile(entry("SNP", "y", build="grch38")["path"], y)
    cpi = tmp_path / "markers.hg19.txt"
    cpi.write_text("chr1\t2\t3\tCG\tAT\n")
    inputs = {"fetal_panels": {"y": {"marker": "SNP", "path": y}},
              "dnp_cpi_cutoffs": [("Test", cpi)]}
    with pytest.raises(ValidationError, match="Assembly conflict"):
        check_marker_selection(inputs, None, None, "en")


@pytest.mark.parametrize("marker", ("DNP", "SNP"))
def test_duplicate_markers_do_not_hide_a_complete_preset(tmp_path, marker):
    source = Path(entry(marker, "autosomes", "0.5")["path"])
    rows = source.read_text().splitlines()
    path = tmp_path / "markers.tsv"
    fields = {marker.lower() + "_panel": path}
    # More rows than any preset, but exactly the same distinct sites.
    duplicates = [rows[-1], rows[-1].removeprefix("chr")] * 25
    path.write_text("\n".join(rows + duplicates))
    assert check_marker_selection(fields, None, None, "en") == "grch37"
    with pytest.raises(ValidationError, match="Assembly conflict"):
        check_marker_selection(fields, None, None, "en", custom_assembly="grch38")
    if marker == "DNP":
        path.write_text("\n".join(row.replace("\t", " ", 1) for row in rows + duplicates))
    else:
        legacy = [row.replace("\t", ":", 1) for row in rows[1:] + duplicates]
        path.write_text("\n".join(["pos\tref\talt", *legacy]))
    assert check_marker_selection(fields, None, None, "en") == "grch37"
    path.write_text("\n".join(rows[:30] + duplicates))
    assert check_marker_selection(fields, None, None, "en") is None


@pytest.mark.parametrize("marker", ("DNP", "SNP"))
def test_custom_population_frequency_evidence_is_unambiguous_and_active(tmp_path, marker):
    source = Path(entry(marker, "frequencies", "0.5", "grch38")["path"])
    header, *rows = source.read_text().splitlines()
    path = tmp_path / "hg19_to_hg38.tsv"
    fields = {marker.lower() + "_popfreq": path}
    path.write_text("\n".join([header, *reversed(rows)]))
    assert check_marker_selection(fields, None, None, "en") == "grch38"
    # No active CPI, hence no frequency table in the plan.
    assert check_marker_selection(fields, None, None, "en", caller=marker.lower()) is None
    path.write_text("\n".join([header, *rows[:30]]))
    assert check_marker_selection(fields, None, None, "en") is None
    labeled = path.rename(tmp_path / "frequencies.hg19.tsv")
    fields[marker.lower() + "_popfreq"] = labeled
    with pytest.raises(ValidationError, match="Assembly incompatibili"):
        check_marker_selection(fields, None, None, "it", custom_assembly="grch38")
    shutil.copyfile(source, labeled)
    with pytest.raises(ValidationError, match="Assembly conflict"):
        check_marker_selection(fields, None, None, "en")


def test_historical_assembly_uses_saved_evidence_only_and_ignores_inactive_panels(tmp_path):
    source = Path(entry("SNP", "autosomes", "0.5")["path"])
    archived = "C:\\old\\" + "\\".join(source.parts[-5:])
    draft = {"caller": "snp", "resources": {"SNP": {"panel": archived, "cpin_panel": "older_hg38.txt"},
                                              "DNP": {"panel": "unused_hg38.txt"}}}
    assert marker_panels.historical_calling_build(draft, "en") == "grch37"
    other = tmp_path / "new_file.tsv"
    shutil.copyfile(source, other)
    draft["resources"]["SNP"]["panel"] = str(other)
    assert marker_panels.historical_calling_build(draft, "en") is None
    draft["detected_panel_assembly"] = "grch38"
    assert marker_panels.historical_calling_build(draft, "en") == "grch38"
    draft["fetal_sex"] = {"source": "bam", "panels": {"x": {"path": "sites_GRCh37.tsv"}}}
    with pytest.raises(ValidationError, match="conflicting assemblies"):
        marker_panels.historical_calling_build(draft, "en")


def test_previous_table_lists_are_advisory_and_only_active_saved_names_count():
    source = Path(entry("SNP", "autosomes", "0.5")["path"])
    archived = "C:\\old\\" + "\\".join(source.parts[-5:])
    draft = {"caller": "tables", "branches": {"SNP": ["cpi"]}, "resources": {"SNP": {
        "cpi_cutoffs": [{"path": archived}], "cpin_panel": "inactive_hg38.tsv", "panel": "unused_hg38.tsv"}}}
    assert marker_panels.historical_table_panel_build(draft) == "grch37"
    assert marker_panels.historical_calling_build(draft, "en") is None
    draft["resources"]["SNP"]["popfreq"] = "conflicting_hg38.tsv"
    assert marker_panels.historical_table_panel_build(draft) is None
    draft["branches"]["SNP"] = []
    draft["calling_source"] = {"previous_panel_assembly": "grch37"}
    assert marker_panels.historical_table_panel_build(draft) == "grch37"


class TablePresetTests(GuiRuntimeFixture):
    def save_plan(self, draft):
        def factory(prepared, job):
            runner = GuiRunner(prepared, job)
            runner.dry_run = True
            return runner

        jobs = JobManager(runner_factory=factory)
        service = self.service(jobs=jobs)
        preview = service.plan_preview(draft)
        outcome = jobs.wait(service.analysis_start(preview["preview_id"])["id"], 10)
        self.assertEqual(outcome["status"], "planned", outcome)
        return self.layout.runs_dir / outcome["run_id"]

    def test_followup_preserves_removed_panels_and_custom_frequencies(self):
        draft = self.draft("tables", snp=["cpi", "cpin"])
        draft["resources"]["SNP"] = {"popfreq": str(self.snp_freq), "cpi_cutoffs": [], "cpin_panel": None}
        root = self.save_plan(draft)
        service = self.service()
        for module, key in (("cpi", "cpi_cutoffs"), ("cpin", "cpin_panel")):
            selected = service.run_prepare(root.name, module)["resources"]["SNP"]
            self.assertEqual(selected, {"popfreq": str(self.snp_freq), key: draft["resources"]["SNP"][key]})
        self.assertEqual(service.run_prepare(root.name, "contamination")["resources"]["SNP"], {})
        # A plan alone cannot distinguish a removed cutoff from one never set.
        metadata = json.loads((root / "run.json").read_bytes())
        recovered = service._draft_from_run_parameters(metadata)["resources"]["SNP"]
        self.assertEqual(recovered, {"popfreq": str(self.snp_freq)})

    def test_inferred_table_assembly_is_retained_and_can_change_without_relabelling_the_counts(self):
        for marker in ("SNP", "DNP"):
            initial = self.draft("tables", **{marker.lower(): ["contamination"]})
            previous = entry(marker, "autosomes", "0.5")["path"]
            # Only the contents identify the build. Subsequent reads of the
            # original list cannot be relied on to recover this information.
            external = self.root / f"{marker}-custom.tsv"
            shutil.copyfile(previous, external)
            initial["resources"][marker] = {"contamination_panel": str(external)}
            initial["detected_panel_assembly"] = "grch38"
            root = self.save_plan(initial)
            service = self.service()
            for module in ("cpi", "cpin"):
                with self.subTest(marker=marker, module=module):
                    draft = service.run_prepare(root.name, module)
                    self.assertIsNone(draft["calling_source"]["assembly"])
                    self.assertEqual(draft["calling_source"]["previous_panel_assembly"], "grch37")
                    self.assertNotIn("custom_panel_assembly", draft)
                    self.assertEqual(draft["resources"][marker], {})
                    draft["families"] = self.draft("tables", **{marker.lower(): [module]})["families"]
                    frequencies = entry(marker, "frequencies", "0.8", "grch38")
                    panel = entry(marker, "autosomes", "0.8", "grch38")["path"]
                    selected = draft["resources"][marker]
                    selected["popfreq"] = frequencies["path"]
                    if marker == "DNP":
                        draft["dnp_frequency_acknowledgement"] = frequencies["sha256"]
                    if module == "cpi":
                        selected["cpi_cutoffs"] = [{"label": "Cutoff_0.8", "path": panel}]
                    else:
                        selected["cpin_panel"] = panel
                    saved = self.save_plan(draft)
                    metadata = json.loads((saved / "run.json").read_bytes())
                    mounts = {row["container_path"]: row["host_path"] for row in metadata["input_mounts"]}
                    plan = json.loads((saved / "work/engine-plan.json").read_bytes())
                    step, = plan["steps"]
                    if module == "cpi":
                        self.assertEqual(step["parameters"]["cutoff_mode"], "named")
                        selection, = step["inputs"]["cutoffs"]
                        self.assertEqual(selection["label"], "Cutoff_0.8")
                        self.assertEqual(mounts[selection["path"]], panel)
                    else:
                        self.assertEqual(mounts[step["inputs"]["markers"]], panel)
                    self.assertEqual(mounts[step["inputs"]["popfreq"]], frequencies["path"])
                    following = service.run_prepare(saved.name, "contamination")
                    self.assertEqual(following["calling_source"]["previous_panel_assembly"], "grch38")
                    self.assertNotIn("custom_panel_assembly", following)
            (root / "gui.json").unlink()
            recovered = self.service().run_prepare(root.name, "cpi")
            self.assertEqual(recovered["calling_source"]["previous_panel_assembly"], "grch37")
            self.assertNotIn("custom_panel_assembly", recovered)

    def test_declared_table_assembly_still_constrains_the_followup(self):
        initial = self.draft("tables", snp=["contamination"])
        initial["custom_panel_assembly"] = "grch37"
        root = self.save_plan(initial)
        service = self.service()
        draft = service.run_prepare(root.name, "cpin")
        self.assertEqual(draft["custom_panel_assembly"], "grch37")
        self.assertNotIn("previous_panel_assembly", draft["calling_source"])
        draft["families"] = self.draft("tables", snp=["cpin"])["families"]
        draft["resources"]["SNP"]["cpin_panel"] = entry("SNP", "autosomes", "0.5", "grch38")["path"]
        with self.assertRaisesRegex(ValidationError, "[Aa]ssembly"):
            service.plan_preview(draft)


class MarkerIntegrityTests(GuiFixture):
    def test_external_frequency_copy_must_match_the_selected_assembly_for_each_cpi(self):
        for marker in ("DNP", "SNP"):
            panel = entry(marker, "autosomes", "0.5")["path"]
            copy = self.root / "custom.tsv"
            for module in ("cpi", "cpin"):
                with self.subTest(marker=marker, module=module):
                    draft = self.draft("tables", **{marker.lower(): [module]})
                    choices = {"popfreq": str(copy)}
                    if module == "cpi":
                        choices["cpi_cutoffs"] = [{"label": "P37", "path": panel}]
                    else:
                        choices["cpin_panel"] = panel
                    draft["resources"][marker] = choices
                    shutil.copyfile(entry(marker, "frequencies", "0.5", "grch38")["path"], copy)
                    with self.assertRaisesRegex(ValidationError, "[Aa]ssembly"):
                        prepare_analysis(draft, self.layout, language="en")
                    shutil.copyfile(entry(marker, "frequencies", "0.5")["path"], copy)
                    prepare_analysis(draft, self.layout).assert_inputs_unchanged()

    def test_panel_replaced_while_preparing_preview(self):
        draft = self.draft("tables", snp=["contamination"])
        build = desktop_plan.build_analysis_plan

        def replace_and_build(**kwargs):
            self.snp_panel.write_bytes(self.snp_panel.read_bytes().replace(b"C\tA", b"C\tT"))
            return build(**kwargs)

        with patch.object(desktop_plan, "build_analysis_plan", side_effect=replace_and_build):
            with self.assertRaisesRegex(ValidationError, "snp.tsv has changed"):
                prepare_analysis(draft, self.layout, language="en")

    def test_frequency_changed_after_preview_even_when_file_stats_match(self):
        draft = self.draft("tables", dnp=["cpi"])
        prepared = prepare_analysis(draft, self.layout, language="en")
        self.dnp_freq.write_bytes(self.dnp_freq.read_bytes().replace(b"0.6\t0.4", b"0.7\t0.3"))
        with patch.object(desktop_plan, "input_stat_snapshot", side_effect=[s for _, s in prepared.evidence]):
            with self.assertRaisesRegex(ValidationError, "dnp-pop.tsv has changed"):
                prepared.assert_inputs_unchanged()

    def test_saved_calling_assembly_is_recomputed_without_changing_user_declarations(self):
        reads = self.file("reads.pileup", "chr1\t2\tC\t2\t.,\tII\tr1,r2\n")
        draft = self.draft("snp", snp=["contamination"])
        draft.update(samples=[{"id": "Plasma", "kind": "snp-pileup", "path": str(reads)}],
                     reference=None, detected_panel_assembly="grch38")
        draft["resources"]["SNP"]["panel"] = str(self.file("sites_GRCh37.tsv", self.snp_panel.read_text()))
        for pause in (False, True):
            with self.subTest(pause=pause):
                prepared = prepare_analysis({**draft, "review_after_calling": pause}, self.layout)
                self.assertEqual(prepared.draft["detected_panel_assembly"], "grch37")
                self.assertNotIn("custom_panel_assembly", prepared.draft)
                self.assertNotIn("custom_panel_assembly", prepared.preview)
