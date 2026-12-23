"""Maternal count tables belong to one sample in preview and archive reuse."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from newpat.errors import ValidationError
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.transport import DockerTransport
from newpat.experiments.workflows import Workflows
from newpat.desktop.jobs import Job
from newpat.desktop.plan import prepare_analysis
from newpat.desktop.service import GuiService
from newpat.paths import ProjectLayout
from newpat.preferences import Preferences, PreferencesStore

ROOT = Path(__file__).resolve().parents[1]


def maternal_draft(combined=None):
    inputs = ROOT / "tests/fixtures/fetal_sex/inputs"
    roles = {key: str(inputs / f"Female_fetus_{suffix}.txt")
             for key, suffix in (("autosomes", "autosomes"), ("x", "X"), ("y", "Y"))}
    if combined is not None:
        autosomes = Path(roles["autosomes"]).read_text().splitlines()
        x = Path(roles["x"]).read_text().splitlines()
        assert x[0] == autosomes[0]
        combined.write_text("\n".join([*autosomes, *x[1:], ""]))
        roles = {"dnp": str(combined), "y": roles["y"]}
    return {"name": "Example", "caller": "tables", "samples": [],
            "fetal_sex": {"id": "Plasma", **roles}}


@pytest.mark.parametrize("language", ["it", "en"])
@pytest.mark.parametrize(("role", "marker", "original", "invalid"), [
    ("dnp", "DNP", "GA\tTT", "GA\tga"),
    ("autosomes", "DNP", "GA\tTT", "GA\tA"),
    ("y", "SNP", "A\tG", "A\tC,G"),
])
def test_preview_reports_invalid_maternal_alleles_in_ui_language(tmp_path, language, role, marker, original, invalid):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    draft = maternal_draft(tmp_path / "combined.txt" if role == "dnp" else None)
    original_table = Path(draft["fetal_sex"][role]).read_text()
    path = tmp_path / "maternal.tsv"
    path.write_text(original_table.replace(original, invalid, 1))
    draft["fetal_sex"][role] = str(path)
    with pytest.raises(ValidationError) as error:
        prepare_analysis(draft, layout, language=language)
    message = str(error.value)
    assert path.name in message and marker in message and "A/C/G/T" in message
    if language == "it":
        assert "riga 2" in message and "REF e ALT" in message
        assert ("una base" if marker == "SNP" else "due basi") in message
    else:
        assert "line 2" in message and "REF and ALT" in message
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize("combined", [False, True])
def test_preview_inherits_settings_and_reopens_original_role_files(tmp_path, combined):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    draft = maternal_draft(tmp_path / "combined.txt" if combined else None)
    prepared = prepare_analysis(draft, layout, Preferences(scientific_settings={"fetal-sex": {"a_threshold": 0.6}}))
    assert [step["workflow"] for step in prepared.preview["steps"]] == ["fetal-sex"]
    assert prepared.preview["steps"][0]["parameters"]["scientific_settings"]["a_threshold"] == 0.6
    assert Job(prepared).snapshot()["sample_count"] == 1
    assert Job(prepared).snapshot()["only_sample"] == "Plasma"
    assert {r["fetal_sex_role"]: r["original_path"] for r in prepared.preview["samples"]} == {
        key: value for key, value in draft["fetal_sex"].items() if key != "id"}
    runner = DockerComposeRunner(layout, dry_run=True, transport=DockerTransport(dry_run=True))
    run = Workflows(layout, runner, scientific_settings=prepared.scientific_settings).analyze(
        caller="tables", analyses=[], run_name="fetal-reuse", **prepared.inputs)
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "preferences.json"))
    reused = service.run_reuse(run.name)
    assert reused["fetal_sex"] == draft["fetal_sex"] and reused["samples"] == []
    assert prepare_analysis(reused, layout).preview["steps"] == prepared.preview["steps"]


@pytest.mark.parametrize(("change", "it", "en"), [
    ("wrong-region", "riga 2", "line 2 does not belong to autosomes"),
    ("duplicate", "righe 2 e 3", "lines 2 and 3"),
    ("total", "riga 2, total_count", "total_count is too small on line 2"),
    ("negative", "riga 2, N_ALT", "row 2, N_ALT"),
    ("positions", "pos2 deve essere maggiore", "pos2 must be greater"),
    ("header", "colonne mancanti", "missing columns"),
    ("empty", "nessun marcatore", "no autosomes markers"),
    ("no-x", "cromosoma X", "missing x markers"),
])
def test_preview_rejects_bad_maternal_tables_in_the_selected_language(tmp_path, change, it, en):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    draft = maternal_draft()
    tables = draft["fetal_sex"]
    header, row, *_ = Path(tables["autosomes"]).read_text().splitlines()
    rows = {
        "wrong-region": [header, row.replace("chr1", "chrX")],
        "duplicate": [header, row, row],
        "total": [header, row.replace("\t1000", "\t1")],
        "negative": [header, row.replace("\t20\t", "\t-1\t")],
        "positions": [header, row.replace("3010001", "3010000")],
        "header": [header.replace("N_REF", "bad_column"), row],
        "empty": [header],
        "no-x": [header, row],
    }[change]
    path = tmp_path / "maternal.tsv"
    path.write_text("\n".join(rows) + "\n")
    if change == "no-x":
        del tables["autosomes"], tables["x"]
        tables["dnp"] = str(path)
    else:
        tables["autosomes"] = str(path)
    original = path.read_bytes()
    for language, expected in (("it", it), ("en", en)):
        with pytest.raises(ValidationError) as error:
            prepare_analysis(draft, layout, language=language)
        assert path.name in str(error.value) and expected in str(error.value)
    assert path.read_bytes() == original and not layout.runs_dir.exists()


@pytest.mark.parametrize("combined", [False, True])
def test_single_command_archive_reuses_recorded_maternal_table_roles(tmp_path, combined):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    tables = maternal_draft(tmp_path / "combined.txt" if combined else None)["fetal_sex"]
    runner = DockerComposeRunner(layout, dry_run=True, transport=DockerTransport(dry_run=True))
    run = Workflows(layout, runner).fetal_sex(
        **{role: Path(path) for role, path in tables.items() if role != "id"}, run_name="standalone")
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "preferences.json"))
    draft = service.run_reuse(run.name)
    assert draft["fetal_sex"] == {**tables, "id": Path(tables["dnp" if combined else "autosomes"]).stem}
    assert prepare_analysis(draft, layout).preview["steps"][0]["workflow"] == "fetal-sex"


@pytest.mark.parametrize("combined", [False, True])
def test_combined_experiment_reuses_one_maternal_table_for_both_modules(tmp_path, combined):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    panel = tmp_path / "contamination.tsv"
    panel.write_text("chr\tpos1\tpos2\nchr1\t3010000\t3010001\n")
    draft = maternal_draft(tmp_path / "combined.txt" if combined else None)
    caller_path = draft["fetal_sex"]["dnp" if combined else "autosomes"]
    draft.update(samples=[{"id": "Plasma", "kind": "dnp-table", "path": caller_path}],
                 branches={"DNP": ["contamination"]}, resources={"DNP": {"contamination_panel": str(panel)}})
    prepared = prepare_analysis(draft, layout)
    assert len(prepared.preview["samples"]) == (2 if combined else 3)
    assert Job(prepared).snapshot()["sample_count"] == 1
    runner = DockerComposeRunner(layout, dry_run=True, transport=DockerTransport(dry_run=True))
    run = Workflows(layout, runner).analyze(caller="tables", analyses=[], **prepared.inputs)
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "preferences.json"))
    restored = service.run_reuse(run.name)
    assert restored["samples"] == draft["samples"] and restored["fetal_sex"] == draft["fetal_sex"]
    assert [step["workflow"] for step in prepare_analysis(restored, layout).preview["steps"]] == [
        "contamination", "fetal-sex"]


def test_role_files_required_and_checked_again_before_start(tmp_path):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    draft = maternal_draft()
    incomplete = deepcopy(draft)
    del incomplete["fetal_sex"]["x"]
    with pytest.raises(ValidationError, match="DNP autosomici"):
        prepare_analysis(incomplete, layout)
    changed = tmp_path / "Autosomes.txt"
    changed.write_bytes(Path(draft["fetal_sex"]["autosomes"]).read_bytes())
    draft["fetal_sex"]["autosomes"] = str(changed)
    prepared = prepare_analysis(draft, layout)
    changed.write_text("modified")
    with pytest.raises(ValidationError, match="cambiato"):
        prepared.assert_inputs_unchanged()


def test_combined_dnp_mode_requires_y_and_rejects_mixed_role_assignments(tmp_path):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    draft = maternal_draft(tmp_path / "combined.txt")
    draft["fetal_sex"]["y"] = ""
    with pytest.raises(ValidationError, match="Y SNP table"):
        prepare_analysis(draft, layout, language="en")
    draft["fetal_sex"]["x"] = ""
    with pytest.raises(ValidationError, match="either a combined DNP table"):
        prepare_analysis(draft, layout, language="en")


def test_bam_draft_reuses_selected_mother_in_preview_repeat_and_archive(tmp_path):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    reference = tmp_path / "ref.fa"
    reference.write_bytes(b">chr1\nACGT\n>chrX\nACGT\n>chrY\nACGT\n")
    reference.with_suffix(".fa.fai").write_bytes(b"chr1\t4\t6\t4\t5\nchrX\t4\t17\t4\t5\nchrY\t4\t28\t4\t5\n")
    dnp, snp = tmp_path / "dnp.tsv", tmp_path / "snp.tsv"
    dnp.write_text("chr1\t2\t3\tCG\tAT\nchrX\t2\t3\tCG\tAT\n")
    snp.write_text("chr\tpos\tref\talt\nchrY\t2\tC\tA\n")
    samples = []
    for sample_id in ("Father", "Plasma"):
        bam = tmp_path / f"{sample_id}.bam"
        bam.write_bytes(b"synthetic mount fixture")
        samples.append({"kind": "bam", "path": str(bam.resolve()), "id": sample_id})
    draft = {"name": "Maternal BAM", "caller": "both", "samples": samples, "reference": str(reference),
             "resources": {"DNP": {"panel": str(dnp.resolve())}, "SNP": {"panel": str(snp.resolve())}},
             "fetal_sex": {"source": "bam", "id": "Plasma"}}
    prepared = prepare_analysis(draft, layout)
    step = prepared.preview["steps"][-1]
    assert step["workflow"] == "fetal-sex"
    assert {ref["sample"] for ref in step["inputs"].values()} == {"Plasma"}
    assert prepared.inputs["fetal_sex"] == ("Plasma",)
    runner = DockerComposeRunner(layout, dry_run=True, transport=DockerTransport(dry_run=True))
    run = Workflows(layout, runner).analyze(caller="both", analyses=[], **prepared.inputs)
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "preferences.json"))
    repeated = service.run_reuse(run.name)
    assert repeated["fetal_sex"] == draft["fetal_sex"] and repeated["samples"] == samples
    assert prepare_analysis(repeated, layout).preview["steps"] == prepared.preview["steps"]
    single = service.run_prepare(run.name, "fetal-sex")
    assert single["samples"] == [samples[1]]
    dnp_step, snp_step, fetal_step = prepare_analysis(single, layout).preview["steps"]
    assert fetal_step["inputs"] == {
        "dnp": {"step": dnp_step["id"], "output": "dnp-tables", "sample": "Plasma"},
        "y": {"step": snp_step["id"], "output": "snp-tables", "sample": "Plasma"}}
    draft["fetal_sex"]["y"] = str(snp)
    with pytest.raises(ValidationError, match="maternal BAM or count tables"):
        prepare_analysis(draft, layout, language="en")


def registered_draft(tmp_path, combined):
    draft = maternal_draft(tmp_path / "full_output_Plasma.txt" if combined else None)
    fetal = draft["fetal_sex"]
    draft["samples"] = [{"id": fetal["id"], "kind": "snp-table" if role == "y" else "dnp-table",
                         "path": path} for role, path in fetal.items() if role != "id"]
    fetal["source"] = "sample-tables"
    return draft


@pytest.mark.parametrize("combined", [False, True])
def test_registered_tables_share_one_maternal_identity_and_survive_archive_reuse(tmp_path, combined):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    draft = registered_draft(tmp_path, combined)
    fetal = draft["fetal_sex"]
    panel = tmp_path / "panel.tsv"
    panel.write_text("chr\tpos1\tpos2\nchr1\t3010000\t3010001\n")
    draft.update(branches={"DNP": ["contamination"]}, resources={"DNP": {"contamination_panel": str(panel)}})
    if not combined:
        with pytest.raises(ValidationError, match="quale tabella DNP"):
            prepare_analysis(draft, layout)
        fetal["downstream_dnp"] = "x"
    prepared = prepare_analysis(draft, layout)
    consumer, sex = prepared.preview["steps"]
    shared_role = "dnp" if combined else "x"
    assert consumer["inputs"]["samples"] == [{"sample": sex["inputs"][shared_role]}]
    assert sex["parameters"]["project_regions"] is True
    assert Job(prepared).snapshot()["sample_count"] == 1
    assert {r["original_path"] for r in prepared.preview["samples"]} == {r["path"] for r in draft["samples"]}
    runner = DockerComposeRunner(layout, dry_run=True, transport=DockerTransport(dry_run=True))
    run = Workflows(layout, runner).analyze(caller="tables", analyses=[], **prepared.inputs)
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "prefs.json"))
    # No saved GUI draft: reconstruct all table assignments from the actual runner's record.
    restored = service.run_reuse(run.name)
    assert restored["fetal_sex"] == fetal
    assert sorted(restored["samples"], key=lambda r: r["path"]) == sorted(draft["samples"], key=lambda r: r["path"])
    assert prepare_analysis(restored, layout).preview["steps"] == prepared.preview["steps"]
    sex_only = service.run_prepare(run.name, "fetal-sex")
    assert [s["workflow"] for s in prepare_analysis(sex_only, layout).preview["steps"]] == ["fetal-sex"]
    downstream = service.run_prepare(run.name, "contamination")
    assert [r["path"] for r in downstream["samples"] if r["kind"] == "dnp-table"] == [fetal[shared_role]]


def test_fetal_only_roles_in_migrated_drafts_preserve_the_original_downstream_inputs(tmp_path):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    draft = registered_draft(tmp_path, combined=False)
    for row in draft["samples"][1:]:
        row["fetal_only"] = True
    panel = tmp_path / "panel.tsv"
    panel.write_text("chr\tpos1\tpos2\nchr1\t3010000\t3010001\n")
    draft.update(branches={"DNP": ["contamination"]}, resources={"DNP": {"contamination_panel": str(panel)}})
    prepared = prepare_analysis(draft, layout)
    contamination, sex = prepared.preview["steps"]
    assert contamination["inputs"]["samples"] == [{"sample": sex["inputs"]["autosomes"]}]
    runner = DockerComposeRunner(layout, dry_run=True, transport=DockerTransport(dry_run=True))
    run = Workflows(layout, runner).analyze(caller="tables", analyses=[], **prepared.inputs)
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "prefs.json"))
    assert service.run_prepare(run.name, "contamination")["samples"] == [draft["samples"][0]]
    assert [s["workflow"] for s in prepare_analysis(service.run_reuse(run.name), layout).preview["steps"]] == [
        "contamination", "fetal-sex"]


@pytest.mark.parametrize("error", ["unregistered", "different-mother", "wrong-kind", "duplicate"])
def test_registered_fetal_tables_must_be_unambiguously_assigned_to_one_mother(tmp_path, error):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    draft = registered_draft(tmp_path, combined=True)
    y = draft["samples"][-1]
    if error == "unregistered":
        draft["samples"].remove(y)
    elif error == "different-mother":
        y["id"] = "Other"
    elif error == "wrong-kind":
        y["kind"] = "dnp-table"
    else:
        draft["samples"].append(dict(y))
    with pytest.raises(ValidationError, match="registered once for the maternal sample"):
        prepare_analysis(draft, layout, language="en")


def test_registered_maternal_tables_remain_independent_of_a_bam_in_a_mixed_experiment(tmp_path):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    draft = registered_draft(tmp_path, combined=True)
    trio = ROOT / "examples/synthetic-trio"
    draft.update(caller="dnp", reference=str(trio / "reference/synthetic.fa"),
                 branches={"DNP": ["contamination"]}, resources={"DNP": {"panel": str(trio / "panels/dnp.tsv")}})
    draft["samples"].append({"kind": "bam", "id": "Child", "path": str(trio / "alignments/child.bam")})
    steps = {s["workflow"]: s for s in prepare_analysis(draft, layout).preview["steps"]}
    assert steps["dnp-call"]["inputs"]["samples"] == ["Child"]
    maternal = steps["fetal-sex"]["inputs"]
    assert steps["contamination"]["inputs"]["samples"] == [
        {"step": "dnp", "output": "dnp-tables", "sample": "Child"}, {"sample": maternal["dnp"]}]
    assert set(maternal) == {"dnp", "y"} and steps["fetal-sex"]["parameters"]["project_regions"]


@pytest.mark.parametrize("autosomes", ("DNP", "SNP"))
@pytest.mark.parametrize("x", ("DNP", "SNP"))
@pytest.mark.parametrize("y", ("DNP", "SNP"))
def test_three_regional_panels_dispatch_and_reopen(tmp_path, autosomes, x, y):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    reference = tmp_path / "ref.fa"
    reference.write_bytes(b">chr1\nACGT\n>chrX\nACGT\n>chrY\nACGT\n")
    reference.with_suffix(".fa.fai").write_bytes(b"chr1\t4\t6\t4\t5\nchrX\t4\t17\t4\t5\nchrY\t4\t28\t4\t5\n")
    bam = tmp_path / "maternal.bam"
    bam.touch()
    markers = dict(autosomes=autosomes, x=x, y=y)
    panels = {}
    for role, chrom in (("autosomes", "chr1"), ("x", "chrX"), ("y", "chrY")):
        path = tmp_path / f"{role}.tsv"
        fields = "2\t3\tCG\tAT" if markers[role] == "DNP" else "2\tC\tA"
        path.write_text(f"{chrom}\t{fields}\n")
        panels[role] = {"marker": markers[role], "path": str(path)}
    draft = {"name": "Regional", "caller": autosomes.lower(), "reference": str(reference),
             "samples": [{"kind": "bam", "path": str(bam), "id": "Mother"}],
             "resources": {autosomes: {"panel": panels["autosomes"]["path"]}},
             "fetal_sex": {"source": "bam", "id": "Mother",
                           "panels": {"autosomes": autosomes, "x": panels["x"], "y": panels["y"]}}}
    prepared = prepare_analysis(draft, layout)
    steps = {step["id"]: step for step in prepared.preview["steps"]}
    assert len(steps) == 4
    consumer = steps["fetal_sex"]
    assert consumer["parameters"]["region_markers"] == markers
    for role, ref in consumer["inputs"].items():
        assert ref["sample"] == "Mother"
        assert steps[ref["step"]]["workflow"] == markers[role].lower() + "-call"
    runner = DockerComposeRunner(layout, dry_run=True, transport=DockerTransport(dry_run=True))
    run = Workflows(layout, runner).analyze(caller=autosomes.lower(), analyses=[], **prepared.inputs)
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "preferences.json"))
    for repeated in (service.run_reuse(run.name), service.run_prepare(run.name, "fetal-sex")):
        assert repeated["fetal_sex"] == draft["fetal_sex"]
        assert prepare_analysis(repeated, layout).preview["steps"] == prepared.preview["steps"]

    # Archive all three caller outputs with their actual native basenames, often identical.
    # Rerunning from these tables must preserve their producer-to-region assignments.
    metadata_file = run / "run.json"
    metadata = json.loads(metadata_file.read_text())
    metadata["status"] = "succeeded"
    metadata_file.write_text(json.dumps(metadata))
    archive = run / "output/workflow"
    observed, original_paths = [], {}
    for role, chrom in (("y", "chrY"), ("x", "chrX"), ("autosomes", "chr1")):
        ref = consumer["inputs"][role]
        marker = markers[role]
        filename = "SNPcall_output.txt" if marker == "SNP" else "individual_outputs/full_output_sample_0001.txt"
        relative = f"steps/{ref['step']}/output/{filename}"
        path = archive / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        positions, alleles = ("pos", "2\tC\tA") if marker == "SNP" else ("pos1\tpos2", "2\t3\tCG\tAT")
        path.write_text(f"chr\t{positions}\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n"
                        f"{chrom}\t{alleles}\t98\t2\t0\t100\n")
        original_paths[role] = str(path)
        artifact = {"path": relative, "sample": "Mother", "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        record = {"id": ref["step"], "workflow": marker.lower() + "-call", "status": "succeeded",
                  "artifacts": {ref["output"]: [artifact]}}
        if marker == "SNP":
            record["sample_mapping"] = {"sample": "Mother", "mode": "bam",
                "path": metadata["parameters"]["sample_mapping"][0]["container_path"]}
        observed.append(record)
    observed.append({"id": consumer["id"], "workflow": "fetal-sex", "status": "succeeded"})
    (archive / "workflow-state.json").write_text(json.dumps({"schema_version": 1, "status": "succeeded",
        "interface": "workflow-plan-execution-v2", "steps": observed}))
    groups = service._results().overview(run.name)["modules"]
    entries = [entry for group in groups if group["module"].endswith("-call") for entry in group["entries"]]
    assert {e["region"] for e in entries} == {"autosomes", "x", "y"}
    assert len({e["label"] for e in entries}) == 3
    next_draft = service.run_prepare(run.name, "fetal-sex", from_calling_tables=True)
    assert next_draft["caller"] == "tables"
    assert next_draft["fetal_sex"] == {"id": "Mother", "source": "sample-tables", "regional": True, **original_paths}
    reviewed = prepare_analysis(next_draft, layout).preview
    assert [s["workflow"] for s in reviewed["steps"]] == ["fetal-sex"]
    assert {t["regions"][0]: t["marker"] for t in reviewed["reviewable_tables"]} == markers
    assert {r["fetal_sex_role"]: r["original_path"] for r in reviewed["samples"]} == original_paths

    # A regional list reused in the wrong slot is rejected before planning acquisition.
    x_panel = Path(panels["x"]["path"])
    x_panel.write_text(x_panel.read_text().replace("chrX", "chrY"))
    with pytest.raises(ValidationError, match="chrY"):
        prepare_analysis(draft, layout)


@pytest.mark.parametrize("sex_marker", ["DNP", "SNP"])
def test_regional_import_preserves_table_types_through_standalone_and_registered_runs(tmp_path, sex_marker):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    runner = DockerComposeRunner(layout, dry_run=True, transport=DockerTransport(dry_run=True))
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "prefs.json"))
    roles = {"autosomes": ("chr1", "SNP"), "x": ("chrX", sex_marker), "y": ("chrY", sex_marker)}
    sources = {}
    kinds = {}
    for role, (chromosome, marker) in roles.items():
        path = tmp_path / f"{role}.tsv"
        position, locus = ("pos1\tpos2", "2\t3\tAC\tGT") if marker == "DNP" else ("pos", "2\tA\tG")
        path.write_text(f"chr\t{position}\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n"
                        f"{chromosome}\t{locus}\t98\t2\t0\t100\n")
        sources[role] = path
        kinds[str(path)] = marker.lower() + "-table"
    workflow = Workflows(layout, runner)
    direct = workflow.fetal_sex(**sources)
    linked = service.run_prepare(direct.name, "fetal-sex")
    assert linked["calling_source"]["run_id"] == direct.name
    restored = service.run_reuse(direct.name)
    assert "calling_source" not in restored
    assert restored["fetal_sex"]["regional"]
    assert {row["path"]: row["kind"] for row in restored["samples"]} == kinds
    for row in restored["samples"]:
        if sex_marker == "DNP":
            row.pop("fetal_only")
        elif row["path"] == str(sources["autosomes"]):
            row["fetal_only"] = False
    restored["branches"] = {"SNP": ["contamination"]}
    panel = tmp_path / "autosomal-panel.tsv"
    panel.write_text("chr1\t2\tA\tG\n")
    restored["resources"] = {"SNP": {"contamination_panel": str(panel)}}
    prepared = prepare_analysis(restored, layout)
    assert service.plan_preview(restored)["steps"] == prepared.preview["steps"]
    by_workflow = {step["workflow"]: step for step in prepared.preview["steps"]}
    contamination, sex = by_workflow["contamination"], by_workflow["fetal-sex"]
    assert sex["parameters"]["region_markers"] == {role: row[1] for role, row in roles.items()}
    assert contamination["inputs"]["samples"] == [{"sample": sex["inputs"]["autosomes"]}]
    run = workflow.analyze(caller="tables", analyses=[], **prepared.inputs)
    assert prepare_analysis(service.run_reuse(run.name), layout).preview["steps"] == prepared.preview["steps"]
    downstream = service.run_prepare(run.name, "contamination")
    assert [row["path"] for row in downstream["samples"]] == [str(sources["autosomes"])]
    wrong_kind = "snp-table" if sex_marker == "DNP" else "dnp-table"
    next(row for row in restored["samples"] if row["path"] == str(sources["y"]))["kind"] = wrong_kind
    with pytest.raises(ValidationError, match="registered once for the maternal sample"):
        prepare_analysis(restored, layout, language="en")

    # Independent editing does not exempt an unverified archive from checks.
    record = direct / "run.json"
    metadata = json.loads(record.read_bytes())
    record.write_text(json.dumps({**metadata, "result_receipt": 1}), encoding="utf-8")
    with pytest.raises(ValidationError, match="Integrità"):
        service.run_reuse(direct.name)


@pytest.mark.parametrize(("combined", "role", "region"), [
    (False, "autosomes", "1–22"), (False, "x", "X"), (False, "y", "Y"), (True, "autosomes", "1–22, X"),
])
def test_review_warns_about_empty_regions_and_keeps_previous_preview(tmp_path, combined, role, region):
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "inputs", tmp_path / "runs", ROOT / "compose.yaml")
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "prefs.json"))
    draft = maternal_draft(tmp_path / "combined.txt" if combined else None)
    preview = service.plan_preview(draft)
    target = next(item for item in preview["reviewable_tables"] if role in item["regions"])
    ids = preview["preview_id"], target["step"], target["sample"]
    page = service.plan_loci(*ids)
    loci = [row["locus"] for row in page["rows"]]
    result = service.plan_review_loci(*ids, page["source_sha256"], loci)
    assert set(result) == {"fetal_region_excluded"}
    assert region in result["fetal_region_excluded"]
    assert service.plan_loci(*ids)["rows"] == page["rows"]
    assert "locus_reviews" not in draft
    valid = service.plan_review_loci(*ids, page["source_sha256"], loci[:1])
    assert valid["locus_reviews"][target["step"]][target["sample"]]["loci"] == loci[:1]
