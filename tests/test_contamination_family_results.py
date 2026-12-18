"""Family-specific contamination views use archived sample identities on the matching marker branch."""
import json

import pytest

from newpat.desktop.analysis_report import build_report, report_cases
from newpat.desktop.results import ResultsStore
from newpat_scientific.plan import validate_plan
from test_gui_results import make_run, table, write_json
from test_workflow_five_modules import plan_for


def family_run(root, *, modules=("cpi", "cpin"), marker="SNP", multiple=True):
    run = make_run(root, "analysis")
    original = plan_for(marker, called=False)
    contamination, prenatal, postnatal = original["steps"]
    for sample_id in ("mother2", "child2", "unrelated"):
        original["samples"].append({"id": sample_id, "kind": marker.lower() + "-table", "path": f"/input/{sample_id}.tsv"})
        contamination["inputs"]["samples"].append({"sample": sample_id})
    if multiple:
        prenatal["inputs"]["pairs"].append({"id": "second", "mother": {"sample": "mother2"}, "father": {"sample": "father"}})
        postnatal["inputs"]["trios"].append({"id": "second", "mother": {"sample": "mother"},
                                             "father": {"sample": "father"}, "child": {"sample": "child2"}})
    original["steps"] = [s for s in original["steps"] if s["workflow"] in ("contamination", *modules)]
    original["presentation"] = {"samples": {s["id"]: s["id"] + ".tsv" for s in original["samples"]}, "pairs": {}}
    plan = validate_plan(original)["plan"]
    binding = [{"sample_id": s["id"], "original_path": f"/original/{s['id']}.tsv", "container_path": s["path"]}
               for s in plan["samples"]]
    metadata = json.loads((run / "run.json").read_text())
    steps = [{"id": s["id"], "workflow": s["workflow"]} for s in plan["steps"]]
    metadata["parameters"] = {"plan": plan, "expected_steps": steps, "sample_mapping": binding}
    write_json(run / "run.json", metadata)

    prefix = "steps/contamination/output/"
    branch = run / "output/workflow"
    rows, artifacts = [], []
    for i, sample in enumerate(plan["samples"], 1):
        alias = f"native_{i}"
        rows.append([alias, "3", f"0.0{i}", "0"])
        path = prefix + f"contamination_{alias}.txt"
        table(branch / path, ["chr", "pos", "contamination"], [["chr1", "3", f"0.0{i}"]])
        artifacts.append({"path": path, "sample": sample["id"], "native_name": alias})
    table(branch / prefix / "contamination_summary.txt",
          ["individuo", "informative_sites", "mean_contamination", "sd_contamination"], reversed(rows))
    states = [{**s, "status": "succeeded", "artifacts": {}} for s in steps]
    states[0]["artifacts"] = {"contamination-tables": artifacts}
    write_json(branch / "workflow-state.json", {"schema_version": 1, "interface": "workflow-plan-execution-v2",
                                                "status": "succeeded", "steps": states})
    return run


@pytest.mark.parametrize("marker", ["DNP", "SNP"])
@pytest.mark.parametrize("modules", [("cpi",), ("cpin",), ("cpi", "cpin"), ()])
def test_family_scope_uses_each_selected_role_and_preserves_standalone(tmp_path, marker, modules):
    family_run(tmp_path, modules=modules, marker=marker)
    store = ResultsStore(tmp_path, language="en")
    group, = store.overview("example", module="contamination")["modules"]
    entries = group["entries"]
    if not modules:
        assert {e["sample_id"] for e in entries} == {"mother", "father", "child", "mother2", "child2", "unrelated"}
        assert all("family_context" not in e for e in entries)
        return
    expected = []
    if "cpi" in modules:
        expected.extend([("cpi", "prenatal_family", "father", "father"), ("cpi", "second", "father", "father")])
    if "cpin" in modules:
        for family, child in (("trio_family", "child"), ("second", "child2")):
            expected.extend([("cpin", family, "mother", "mother"), ("cpin", family, "father", "father"),
                             ("cpin", family, "child", child)])
    found = [(e["family_context"]["module"], e["family_context"]["id"], e["family_context"]["role"], e["sample_id"])
             for e in entries]
    assert found == expected
    cases = report_cases(store, "example")
    assert len({c["id"] for c in cases}) == len(expected)
    for case, entry in zip(cases, entries, strict=True):
        assert case["family_context"] == entry["family_context"] and entry["family_context_label"] in case["label"]
        assert entry["family_context_label"] in entry["label"]
        for detailed in (False, True):
            report = build_report(store, "example", case["id"], detailed=detailed)
            assert report["subject"] == entry["sample_label"]
            assert report["subjects"] == [{"label": "Family context", "value": entry["family_context_label"]}]
            assert report["facts"][0]["value"] == str(int(entry["row"]["mean_contamination"][-1])) + " %"
            assert not report["selection"]


def test_family_archive_does_not_guess_from_matching_native_name(tmp_path):
    run = family_run(tmp_path, modules=("cpi",), multiple=False)
    wf = run / "output/workflow"
    state_path = wf / "workflow-state.json"
    state = json.loads(state_path.read_text())
    kept = [a for a in state["steps"][0]["artifacts"]["contamination-tables"] if a["sample"] != "father"]
    state["steps"][0]["artifacts"]["contamination-tables"] = kept
    write_json(state_path, state)
    summary = wf / "steps/contamination/output/contamination_summary.txt"
    table(summary, ["individuo", "mean_contamination", "informative_sites"], [["father", "0.95", "3"]])
    store = ResultsStore(tmp_path, language="en")
    group, = store.overview("example", module="contamination")["modules"]
    assert group["entries"] == [] and report_cases(store, "example") == []
    assert any("ambiguous" in message for message in group["warnings"])
    assert any(f["name"] == summary.name for f in group["files"])
