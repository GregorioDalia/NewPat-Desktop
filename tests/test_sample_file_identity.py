"""File identity on interactive edits and independent plan builds."""
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from newpat.errors import ValidationError
from newpat.desktop.plan import prepare_analysis
from newpat.experiments.analysis_plan import build_analysis_plan
from newpat.paths import ProjectLayout
from newpat.validation.files import FileIdentities
from newpat.workflow_forms import DnpCpiForm
from test_wizard_guidance import RecordingUI


def hardlink(target, source):
    try:
        target.hardlink_to(source)
    except OSError as exc:
        pytest.skip(f"hard links unavailable in test directory: {exc}")


def test_filesystem_without_usable_ids_keeps_samefile_comparison(tmp_path):
    a, b, alias = (tmp_path / name for name in ("a", "b", "alias"))
    a.touch()
    b.touch()
    hardlink(alias, a)
    ids = FileIdentities()
    with patch.object(Path, "stat", return_value=SimpleNamespace(st_dev=0, st_ino=0)), patch.object(
        Path, "samefile", os.path.samefile,
    ):
        assert ids.key(a) != ids.key(b)
        assert ids.key(a) == ids.key(alias)


def layout(root):
    return ProjectLayout(root, root, root / "data", root / "runs", root / "compose.yaml")


def test_two_plan_builds_recheck_current_bam_identities(tmp_path):
    first, second = tmp_path / "first.bam", tmp_path / "second.bam"
    first.touch()
    second.touch()
    ref = tmp_path / "reference.fa"
    ref.write_text(">chr1\nACCT\n", newline="\n")
    (tmp_path / "reference.fa.fai").write_text("chr1\t4\t6\t4\t5\n")
    panel = tmp_path / "dnp.tsv"
    panel.write_text("chr1\t2\t3\tAC\tCA\n")
    args = dict(layout=layout(tmp_path), caller="dnp", analyses=[], samples=[("First", first), ("Second", second)],
                reference=ref, dnp_panel=panel)
    plan, _, _, mapping, _ = build_analysis_plan(**args)
    assert [s["id"] for s in plan["samples"]] == ["First", "Second"]
    assert [Path(s["original_path"]) for s in mapping] == [first, second]
    second.unlink()
    hardlink(second, first)
    with pytest.raises(ValidationError, match="First e Second usano lo stesso file"):
        build_analysis_plan(**args)
    with pytest.raises(ValidationError, match="First and Second use the same file"):
        prepare_analysis({"name": "Family", "caller": "dnp", "reference": str(ref),
                          "samples": [{"kind": "bam", "id": name, "path": str(path)}
                                      for name, path in args["samples"]]}, layout(tmp_path), language="en")


def test_pair_editor_rechecks_files_before_accepting_the_list(tmp_path):
    mum1, dad1, mum2, dad2, fixed = (tmp_path / name for name in ("m1", "d1", "m2", "d2", "fixed"))
    for path in (mum1, dad1, mum2, dad2, fixed):
        path.touch()
    ui = RecordingUI(["One", mum1, dad1, "Two", mum2, dad2, "", "2", "2", "", "", fixed, "1"])
    prompt = ui.prompt

    def replace_before_finishing(label, **options):
        answer = prompt(label, **options)
        if label == "ID coppia" and not answer and not options.get("default"):
            dad2.unlink()
            hardlink(dad2, mum1)
        return answer

    ui.prompt = replace_before_finishing
    form = DnpCpiForm(ui, layout(tmp_path), 0.001, include_contamination=False)
    assert form._pairs() == [("One", mum1, dad1), ("Two", mum2, fixed)]
    assert any("stesso BAM" in text for kind, text in ui.events if kind == "error")


def test_pair_editor_rechecks_an_apparent_conflict_after_replacement(tmp_path):
    mum, dad, other, alias = (tmp_path / name for name in ("mum", "dad", "other", "alias"))
    for path in (mum, dad, other):
        path.touch()
    hardlink(alias, mum)
    ui = RecordingUI(["One", mum, dad, "Two", other, alias, ""])
    prompt = ui.prompt

    def replace_old_mother(label, **options):
        answer = prompt(label, **options)
        if answer == "Two":
            mum.unlink()
            mum.touch()
        return answer

    ui.prompt = replace_old_mother
    form = DnpCpiForm(ui, layout(tmp_path), 0.001, include_contamination=False)
    assert form._pairs() == [("One", mum, dad), ("Two", other, alias)]
    assert not [text for kind, text in ui.events if kind == "error"]
