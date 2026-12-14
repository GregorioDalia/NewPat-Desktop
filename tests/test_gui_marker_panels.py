"""Integrity, compatibility and consent checks for desktop marker presets."""
import csv
import hashlib
import shutil
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest

from newpat.desktop import marker_panels, references
from newpat.desktop.marker_panels import check_marker_selection, marker_catalog
from newpat.desktop.plan import prepare_analysis
from newpat.errors import ValidationError
from newpat_scientific.files import require_population_frequencies
from newpat_scientific.panels import read_regional_panel
from test_gui_igv import create_alignment_fixture
from test_gui_service import GuiFixture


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
