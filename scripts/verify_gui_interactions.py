"""Exercise the shipped UI, HTTP service and bundled IGV with real indexed local data.

Linux CI uses a system Chromium/Chrome through Playwright. Native window smoke
checks remain separate. Native file dialogs and the external-browser handoff are observed with test doubles.
RPC and genomic decoding/rendering are production code. A non-executing job
checks progress rendering and an unavailable-runtime fixture checks startup errors.
Recorded family results exercise prenatal curves and the postnatal scalar and site audit.
"""
from __future__ import annotations

import argparse
import base64
import csv
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from threading import Event
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from newpat import __version__
from newpat.errors import RuntimeExecutionError, ValidationError
from newpat.experiments.progress import ProgressSnapshot
from newpat.desktop.app import DesktopApplication
from newpat.desktop.jobs import Job
from newpat.desktop.plan import prepare_analysis
from newpat.desktop.service import GuiService
from newpat.experiments.tracking import file_evidence
from newpat.paths import ProjectLayout
from newpat.preferences import PreferencesStore
from test_gui_igv import create_alignment_fixture
from test_gui_report_igv_capture import verify_report_igv_capture
from test_workflow_five_modules import plan_for
from newpat_scientific.plan import validate_plan


class FixturePicker:
    """Replace only the operating-system picker, preserving its real RPC route."""

    def __init__(self):
        self.paths: list[Path] = []
        self.curve_path: Path | None = None
        self.report_path: Path | None = None
        self.report_saves = 0

    def pick_files(self, _title, _filters, _multiple):
        return self.paths

    def pick_directory(self, _title):
        return self.paths[0] if self.paths else None

    def save_file(self, _title, _name, _filters):
        if _name.lower().endswith(".html"):
            return self.curve_path
        assert _name.lower().endswith(".pdf"), _name
        self.report_saves += 1
        return self.report_path


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest_files(paths):
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def prepare_cpi_fixtures(layout):
    """Write deterministic native-schema result rows, not a scientific calculation."""
    preserved = []
    for module, form in (("cpi", "curve"), ("cpin", "scalar")):
        run = layout.runs_dir / f"{module}-{form}-ui-fixture"
        native = "MotherM-FatherF_DNPs" if module == "cpi" else "MotherM-FatherF-ChildC_DNPs"
        write_json(run / "run.json", {"schema_version": 1, "workflow": module, "status": "succeeded",
            "run_name": f"{module.upper()} · fixture {form}", "started_at": "2026-11-15T10:00:00Z",
            "finished_at": "2026-11-15T10:01:00Z", "source": {"newpat_version": __version__},
            "parameters": {"marker_type": "DNP", "sample_mapping": []}})
        def write_table(relative, columns, rows):
            target = run / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream, delimiter="," if target.suffix == ".csv" else "\t")
                writer.writerow(columns)
                writer.writerows(rows)
            return {"path": relative, "sha256": hashlib.sha256(target.read_bytes()).hexdigest()}
        if module == "cpi":
            summary = write_table("output/Summary_FetalFraction_CPI.csv",
                ["Pair", "Median_fetal_fraction_percent", "CPI_medianFF", "N_sites_mother", "N_sites_father"],
                [[native, "6", "0.602", "10", "9"]])
            write_json(run / "output/scientific-settings.json", {"schema_version": 1, "workflow": "cpi",
                "parameters": {"log_cpi_lower": -4, "log_cpi_upper": 4}})
            curve = write_table(f"output/curves/{native}_panel_1.tsv",
                ["Iteration", "InfSites_mother", "InfSites_father", "CPI", "log_CPI", "Mismatch", "NotMismatch", "Cutoff"],
                [["2", "10", "9", "0.0007525631256789", "-3.123456789012345", "1", "8", "ALL"],
                 ["3", "9", "8", "1", "0", "0", "8", "ALL"],
                 ["4", "8", "7", "4", "0.602059991327962", "1", "6", "ALL"],
                 ["5", "3", "0", "NA", "NA", "0", "0", "ALL"]])
            artifacts = {"cpi-pairs": [{"pair": "M:F", "native_pair": native,
                "mother": {"sample": "M"}, "father": {"sample": "F"},
                "curves": [{**curve, "cutoff": None, "prenatal_support": {"median_fetal_reads": 4}}]}]}
        else:
            summary = write_table("output/Summary_Postnatal_CPI.txt", [
                "Trio", "Marker_type", "N_sites", "N_hom_hom", "N_hom_het", "N_het_hom", "N_het_het",
                "Matching_sites", "Mismatching_sites", "No_obligatory_allele_sites", "Maternal_incompatible_sites",
                "Log10_CPI", "CPI", "Mismatch_probability", "Min_coverage", "Include_hom_hom", "Include_hom_het",
                "Include_het_hom", "Include_het_het"],
                [[native, "DNP", 44, 44, 0, 0, 0, 44, 0, 0, 0, 1, 10, 0.00008923, 10,
                  "TRUE", "TRUE", "TRUE", "TRUE"]])
            write_json(run / "output/scientific-settings.json", {"schema_version": 1, "workflow": "cpin",
                "parameters": {"log_cpi_lower": -1, "log_cpi_upper": 1}})
            sites = write_table(f"output/{native}_sites.txt",
                ["chr", "pos1", "pos2", "Status", "Genotype_combination", "Paternity_Index"],
                [["1", 100, 101, "eligible", "hom_hom", 10],
                 ["1", 200, 201, "quality_filter", "NA", "NA"],
                 *[["1", pos, pos + 1, "eligible", "hom_hom", 1] for pos in range(300, 4501, 100)]])
            artifacts = {"cpin-trios": [{"trio": "family", "native_trio": native, "sites": sites}]}
        settings = "output/scientific-settings.json"
        write_json(run / "work/scientific-validation.json", {"schema_version": 1, "workflow": module,
            "status": "passed", "artifacts": {"summary": summary, **artifacts,
                "scientific-settings": {"path": settings, "sha256": hashlib.sha256((run / settings).read_bytes()).hexdigest()}}})
        preserved.extend(path for path in run.rglob("*") if path.is_file())
    return preserved


def prepare_fixture(directory):
    data = directory / "data"
    selection = create_alignment_fixture(data)
    layout = ProjectLayout(ROOT, directory, data, directory / "runs", ROOT / "compose.yaml")
    panel = data / "panel.tsv"
    panel.write_text("1\t151\t152\tGT\tAT\n", encoding="utf-8")
    draft = {"name": "Verifica interfaccia", "caller": "dnp",
             "samples": [{"id": "Synthetic", "kind": "bam", "path": selection["tracks"][0]["path"]}],
             "branches": {"DNP": [], "SNP": []}, "reference": selection["reference"]["fasta"],
             "resources": {"DNP": {"panel": str(panel)}, "SNP": {}},
             "families": {"cpi": [], "cpin": []}, "scientific_settings": {}, "execution": {}}
    prepared = prepare_analysis(draft, layout)
    service = GuiService(layout, preferences_store=PreferencesStore(directory / "settings/preferences.json"))
    service.ui_save({"language": "it", "reduce_motion": False})
    job = Job(prepared)
    job.status = "running"
    job.log("UI verification fixture: no scientific calculation is running.")
    service.jobs._jobs[job.id] = job
    run = layout.runs_dir / "archived-ui-fixture"
    write_json(run / "work/dnp-pileup.json", {"parallel": {"workers": 2, "planned_workers": 3,
               "observed_max_processes": 1, "reason": "acquisition-memory-budget"}})
    write_json(run / "run.json", {"schema_version": 1, "workflow": "dnp-call", "status": "interrupted",
               "inputs": [file_evidence(Path(selection["tracks"][0]["path"]))],
               "resource_budget": {"cpu_limit": 4, "worker_ceiling": 4, "memory_capacity_mib": 4096,
                                   "memory_budget_mib": 3276},
               "run_name": "Esperimento interrotto · verifica UI", "started_at": "2026-11-15T10:00:00Z",
               "finished_at": "2026-11-15T10:01:00Z", "source": {"newpat_version": __version__},
               "parameters": {"marker_type": "DNP", "sample_mapping": [{"sample_id": "Synthetic",
                   "original_path": selection["tracks"][0]["path"]}]}})
    write_json(run / "gui.json", {"schema_version": 1, "name": "Esperimento interrotto · verifica UI", "draft": draft})
    output = run / "output" / "individual_outputs" / "full_output_sample_0001.txt"
    output.parent.mkdir(parents=True)
    output.write_text("chr\tpos1\tpos2\tGT\ttotal_count\n1\t151\t152\t0/1\t20\n", encoding="utf-8")
    preserved = list(data.iterdir()) + [run / "run.json", run / "gui.json", output] + prepare_cpi_fixtures(layout)
    plan = validate_plan(plan_for("DNP", called=False))["plan"]
    grouped = layout.runs_dir / "grouped-ui-fixture"
    steps = [{"id": step["id"], "workflow": step["workflow"]} for step in plan["steps"]]
    write_json(grouped / "run.json", {"schema_version": 1, "workflow": "analysis", "status": "succeeded",
               "run_name": "Grouped DNP", "parameters": {"plan": plan, "expected_steps": steps,
               "sample_mapping": [{"sample_id": s["id"], "container_path": s["path"], "original_path": s["id"] + ".tsv"}
                                  for s in plan["samples"]]}})
    workflow = grouped / "output/workflow"
    for step, source in (("prenatal", "cpi-curve-ui-fixture"), ("postnatal", "cpin-scalar-ui-fixture")):
        shutil.copytree(layout.runs_dir / source / "output", workflow / "steps" / step / "output")
    write_json(workflow / "workflow-state.json", {"schema_version": 1, "status": "succeeded",
               "interface": "workflow-plan-execution-v2", "steps": [{**step, "status": "succeeded", "artifacts": {}} for step in steps]})
    preserved.extend(path for path in grouped.rglob("*") if path.is_file())
    return service, job, selection, run, preserved


READS = """() => {
 const instance=window.__qaIgv;
 const view=instance?.trackViews.find(v=>v.track.type==='alignment'||v.track.config?.format==='bam');
 const viewport=view?.viewports?.[0], features=viewport?.cachedFeatures;
 if(!features || typeof features.allAlignments!=='function')return null;
 const reads=features.allAlignments().map(read=>({name:read.readName,start:read.start+1,length:read.lengthOnRef}));
 const canvas=viewport.canvas,context=canvas?.getContext('2d');let colouredPixels=0;
 if(context){const image=context.getImageData(0,0,canvas.width,canvas.height);for(let i=0;i<image.data.length;i+=4){if(image.data[i+3]&&Math.min(image.data[i],image.data[i+1],image.data[i+2])<230)colouredPixels++}}
 return {reads,canvas:!!canvas,colouredPixels,coverageMaximum:features.coverageMap?.maximum||null};
}"""


class BrowserProbe:
    """Read the page through DevTools without weakening its production CSP.

    Playwright's wait_for_function uses eval inside the main world. NewPat
    deliberately forbids unsafe-eval there. DevTools evaluates only these test
    expressions; ordinary scripts, requests and CSP remain unchanged.
    """

    def __init__(self, page):
        self.page = page
        self.session = page.context.new_cdp_session(page)

    def evaluate(self, expression):
        expression = expression.strip()
        if expression.startswith("() =>"):
            expression = "(" + expression + ")()"
        result = self.session.send("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": True,
            "allowUnsafeEvalBlockedByCSP": True,
        })
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            raise AssertionError(details.get("exception", {}).get("description") or details.get("text"))
        return result["result"].get("value")

    def wait(self, expression, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.evaluate(expression):
                return
            self.page.wait_for_timeout(100)
        raise AssertionError("Timed out waiting for UI condition: " + expression[:200])


def verify_language_controls(page, probe, service, check):
    def check_navigation(label, shortcut):
        check(page.get_by_role("navigation", name=label, exact=True).count() == 1
              and page.get_by_role("link", name=shortcut, exact=True).get_attribute("href") == "#main",
              f"Navigation landmark and skip link match the active language ({label})")

    italian = page.get_by_role("radio", name="Italiano", exact=True)
    english = page.get_by_role("radio", name="English", exact=True)
    check(italian.is_checked() and not english.is_checked(), "The active Italian flag has an accessible language name")
    check_navigation("Navigazione principale", "Vai al contenuto")
    flags = page.locator(".language-picker svg")
    check(flags.count() == 2 and all(flag.is_visible() for flag in flags.all()),
          "Both language flags render as graphics")
    italian.focus()
    with page.expect_response(lambda r: r.request.method == "POST" and
                              r.request.post_data_json.get("method") == "ui.save"):
        italian.press("ArrowRight")
    probe.wait("document.documentElement.lang==='en'")
    check(english.is_checked() and service.ui_get()["language"] == "en",
          "Keyboard language selection persists the English preference in the real service")
    check_navigation("Main navigation", "Skip to content")
    page.reload()
    probe.wait("document.documentElement.dataset.newpatReady==='true'")
    check(english.is_checked() and page.locator('html').get_attribute("lang") == "en",
          "Restarting the interface restores the saved English flag")
    check_navigation("Main navigation", "Skip to content")
    english.focus()
    with page.expect_response(lambda r: r.request.method == "POST" and
                              r.request.post_data_json.get("method") == "ui.save"):
        english.press("ArrowLeft")
    probe.wait("document.documentElement.lang==='it'")
    check_navigation("Navigazione principale", "Vai al contenuto")


def verify_environment_retry(page, service, check):
    """Keep the real RPC, error serialization and view. Simulate only the engine check."""
    button = page.locator('[data-action="check-environment"]')
    result = page.locator("[data-environment-result]")
    answers = [
        {"status": "passed", "runtime_checked": True, "logs": ["initial probe"]},
        RuntimeExecutionError("timeout <probe> & details", code="runtime_timeout"),
        {"status": "passed", "runtime_checked": True, "logs": ["recovered probe"]},
    ]
    with patch.object(service, "environment_check", side_effect=answers) as verify:
        button.click()
        result.locator("summary").click()
        check(result.locator("pre").inner_text() == "initial probe", "The first check shows the current log")
        button.click()
        alert = result.get_by_role("alert")
        check("superato il tempo previsto" in alert.inner_text() and "initial probe" not in result.text_content(),
              "A failed retry replaces the previous success with a persistent localized timeout")
        result.locator("summary").click()
        check(result.locator("pre").inner_text() == "timeout <probe> & details" and result.locator("probe").count() == 0,
              "Runtime diagnostics survive the RPC as literal text")
        button.click()
        result.get_by_text("Verifica dell’ambiente completata.", exact=True).wait_for()
        check(verify.call_count == 3 and not alert.count() and "recovered probe" in result.text_content(),
              "The next successful environment check clears the stale failure")


def open_activity_during_refresh(page, probe, service, check):
    """Observe the card rendered from bootstrap before the real job list arrives."""
    arrived, release = Event(), Event()
    original = service.jobs.list

    def delayed_list(**params):
        arrived.set()
        if not release.wait(timeout=15):
            raise RuntimeError("Timed out waiting to release the activity refresh")
        return original(**params)

    with patch.object(service.jobs, "list", side_effect=delayed_list):
        try:
            page.locator('[data-action="navigate"][data-view="activity"]').click()
            page.wait_for_selector('[data-job-card] .dna-rung')
            check(arrived.wait(timeout=5), "Opening Activity requests the current jobs")
            probe.evaluate("""() => {
                window.__qaJobs = NewPatApp.state.jobs;
                window.__qaDna = document.querySelector('.dna-loader');
                window.__qaAnimation = window.__qaDna.querySelector('.dna-rung').getAnimations()[0];
            }""")
        finally:
            release.set()
        probe.wait("NewPatApp.state.jobs!==window.__qaJobs")
    check(probe.evaluate("""!!window.__qaAnimation && window.__qaDna===document.querySelector('.dna-loader')
        && window.__qaAnimation===document.querySelector('.dna-rung').getAnimations()[0]"""),
          "The initial job response preserves the visible DNA node and animation")


def verify_wizard_errors(page, probe, service, alignment, check):
    """A missing file must stay visible below the sticky bar, including after a valid preview."""
    viewport = page.viewport_size
    hidden = alignment.with_suffix(".offline")
    page.locator('#wizard-step-3').click()
    validate = page.locator('[data-action="validate-plan"]')
    start = page.locator('[data-action="start-analysis"]')
    alert = page.locator('#experiment-wizard [role="alert"]')
    with patch.object(service.jobs, "_runner_factory", side_effect=AssertionError("Unexpected start")) as runner:
        for language, key in (("en", "ArrowRight"), ("it", "ArrowLeft")):
            page.locator('input[name="language"]:checked').press(key)
            probe.wait(f"document.documentElement.lang==='{language}'")
            for width, height in ((1024, 700), (1280, 720), (1366, 768), (1440, 1080)):
                page.set_viewport_size({"width": width, "height": height})
                for stage, button in (("preview", validate), ("start", start), ("recheck", validate)):
                    if stage != "preview":
                        validate.click()
                        page.locator(".plan-list li").first.wait_for()
                    alignment.rename(hidden)
                    try:
                        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
                        button.click()
                        probe.wait("!!NewPatApp.state.error && !NewPatApp.state.preview")
                        check(not page.locator(".plan-list").count() and alignment.name in alert.inner_text()
                              and alert.evaluate("""element => {
                            const rect = element.getBoundingClientRect();
                            const bar = document.querySelector('.wizard-toolbar').getBoundingClientRect();
                            const hit = document.elementFromPoint(rect.x + rect.width/2, rect.y + rect.height/2);
                            return rect.top >= bar.bottom && rect.bottom <= innerHeight && element.contains(hit);
                        }"""), f"Missing input at {stage} is visible ({language}, {width}x{height})")
                    finally:
                        hidden.rename(alignment)
        runner.assert_not_called()
    page.set_viewport_size(viewport)


def verify_single_start(page, probe, service, methods, check):
    """Hold the real preview long enough to inspect the pending UI and the duplicate-start guard."""
    release_preview = Event()
    original = service.plan_preview
    error = "Runtime di prova non disponibile. Verifica l’ambiente di esecuzione."

    def slow_preview(draft):
        if not release_preview.wait(timeout=15):
            raise RuntimeError("Verification timed out waiting to release the plan")
        return original(draft)

    def unavailable_runtime(_prepared, _job):
        raise ValidationError(error)

    page.locator('[data-action="step"][data-index="3"]').first.click()
    button = page.locator('[data-action="start-analysis"]')
    check(button.is_enabled(), "Review permits starting directly without a separate preview")
    start = len(methods)
    with patch.object(service, "plan_preview", side_effect=slow_preview), \
         patch.object(service.jobs, "_runner_factory", side_effect=unavailable_runtime):
        try:
            probe.evaluate("""() => {const b=document.querySelector('[data-action=start-analysis]'); b.click();
                document.querySelector('[data-action=start-analysis]').click()}""")
            page.wait_for_selector('.start-check[role="status"]')
            check(button.is_disabled(), "A visible preflight indicator prevents duplicate starts while checking the plan")
        finally:
            release_preview.set()
        probe.wait("NewPatApp.state.view==='activity' && NewPatApp.state.jobs.some(j=>j.status==='failed')")
        page.get_by_text(error, exact=True).first.wait_for()
    observed = [method for method, _ in methods[start:] if method in {"plan.preview", "analysis.start"}]
    check(observed == ["plan.preview", "analysis.start"],
          "One automatic preview leads to one start and displays the runner's actionable error")
    start_new_experiment(page)
    check(probe.evaluate("NewPatApp.state.draft.samples.length===0 && !NewPatApp.state.draft.reference"),
          "New experiment opens a clean input sheet after an attempted run")


def start_new_experiment(page):
    page.locator('nav [data-view="new"]').click()
    confirm = page.locator('[data-action="new-experiment"]')
    if confirm.is_visible():
        confirm.click()


def verify_archive_pages(page, probe, service, methods, check):
    for number in range(30):
        identifier = f"older-{number:02}"
        write_json(service.layout.runs_dir / identifier / "run.json", {
            "schema_version": 1, "workflow": "snp-call", "status": "succeeded",
            "run_name": f"Archive example {number:02}", "started_at": "2001-01-01T00:00:00Z",
            "parameters": {"marker_type": "SNP", "sample_mapping": [{
                "sample_id": f"sample-{number:02}", "original_path": f"{identifier}.bam"}]},
        })

    before = len(methods)
    page.locator('nav [data-view="home"]').click()
    probe.wait("NewPatApp.state.recentRuns.length===5")
    check([params for method, params in methods[before:] if method == "runs.list"] == [{"limit": 5, "offset": 0}],
          "Home retrieves five cards in a single bounded request")
    page.locator('nav [data-view="archive"]').click()
    page.wait_for_selector('#archive-results [data-action="archive-page"][data-page="1"]')
    rows = page.locator('#archive-results [data-action="open-run"]')
    check(rows.count() == 25, "The first archive page displays exactly 25 cards")
    viewport = page.viewport_size
    for width in (1280, 800, 375):
        page.set_viewport_size({"width": width, "height": viewport["height"]})
        aligned = page.locator("#archive-results").evaluate("""results => {
            const rect = element => element.getBoundingClientRect();
            const panel = results.closest(".panel");
            const gutter = parseFloat(getComputedStyle(panel.querySelector(".panel-body")).paddingLeft);
            const edge = rect(results);
            const count = rect(results.querySelector(".pager > span"));
            const buttons = rect(results.querySelector(".pager .actions"));
            const name = rect(results.querySelector("tbody td:first-child b"));
            return count.left >= edge.left + gutter - 1 && buttons.right <= edge.right - gutter + 1 &&
                   Math.abs(name.left - count.left) <= 1 && edge.right <= window.innerWidth;
        }""")
        check(aligned, f"Archive row names and pagination fit within the filter margins at {width} px")
    page.set_viewport_size(viewport)
    page.locator('[data-action="archive-page"][data-page="1"]').click()
    old_card = page.locator('[data-action="open-run"][data-id="older-00"]')
    old_card.wait_for()
    check(rows.count() < 25, "A later archive page includes the oldest experiment")
    search = page.locator("#archive-search")
    search.fill("sample-00")
    probe.wait("NewPatApp.state.archiveListing?.total===1 && NewPatApp.state.archivePage===0")
    check(old_card.is_visible() and search.evaluate("el => document.activeElement === el"),
          "Searching all pages by sample ID resets pagination and preserves keyboard focus")
    page.select_option("#archive-marker", "DNP")
    page.get_by_text("Nessun esperimento corrisponde ai filtri.", exact=True).wait_for()
    page.select_option("#archive-marker", "SNP")
    old_card.click()
    probe.wait("NewPatApp.state.run?.id==='older-00'")
    page.locator("#page-back").click()
    old_card.wait_for()
    check(search.input_value() == "sample-00" and page.locator("#archive-marker").input_value() == "SNP",
          "Returning from the result keeps the query, marker and matching old experiment")


def verify_narrow_report_axes(page, check):
    if not shutil.which("pdftotext"):
        return
    for language, decimal in (("en", "."), ("it", ",")):
        charts = [{"title": "CPI", "kind": "line", "x_label": "X", "y_label": "Y",
                   "points": [{"x": i, "y": sign * value} for i, value in enumerate((3.99998, 4, 4.00002))]}
                  for sign in (-1, 1)]
        model = dict(language=language, module="CPI", run_id="run", run_name="Example",
                     notes=[], metrics=[], charts=charts)
        encoded = page.evaluate("model => NewPatReports.render(model, 'detailed')", model)
        text = subprocess.check_output(["pdftotext", "-", "-"], input=base64.b64decode(encoded)).decode()
        check(all(value.replace(".", decimal) in text.split()
                  for value in ("-4.00002", "-3.99998", "3.99998", "4.00002")),
              f"Detailed PDF distinguishes both ends of a narrow range at each CPI limit in {language}")


def verify_long_report_identifiers(page, model, check):
    model["run_name"] = "E" * 600
    model["subject"] = "F" * 600
    for subject in model["subjects"]:
        subject["value"] = "M" * 600
    encoded = page.evaluate("model => window.NewPatReports.render(model, 'summary')", model)
    content = base64.b64decode(encoded, validate=True)
    check(content.startswith(b"%PDF-"), "Long sample and experiment identifiers produce a valid summary")
    if shutil.which("pdftotext"):
        bounds = ET.fromstring(subprocess.check_output(["pdftotext", "-bbox", "-", "-"], input=content))
        pages = bounds.findall(".//{*}page")
        check(len(pages) == 1 and abs(float(pages[0].get("width")) - 595.28) < 1
              and abs(float(pages[0].get("height")) - 841.89) < 1,
              "Summary with 600-character identifiers still fits one A4 page")
        words = pages[0].findall(".//{*}word")
        check(any("abbreviati" in (word.text or "") for word in words)
              and all(float(word.get("xMax")) <= 558 for word in words),
              "Summary explains abbreviations and all words stay within the right page margin")


def verify_chart_export(page, browser, picker, directory, check):
    """Reopen the saved chart in an offline context with no desktop session."""
    picker.curve_path = directory / "shared-chart.html"
    with page.expect_response(lambda response: response.request.method == "POST"
                              and response.request.post_data_json.get("method") == "curves.export") as exported:
        page.locator('.results-body [data-action="export-curve"]').click()
    check(exported.value.ok and picker.curve_path.is_file(), "Native HTML export saves the selected CPI chart")
    shared = browser.new_page(offline=True)
    requests, errors = [], []
    shared.on("request", lambda request: requests.append(request.url))
    shared.on("pageerror", lambda error: errors.append(str(error)))
    try:
        shared.goto(picker.curve_path.as_uri())
        series = shared.locator('[data-curve-series]').evaluate_all(
            "nodes => [...new Set(nodes.map(node => node.dataset.curveSeries))]")
        check(shared.locator('.interactive-curve').count() == 1 and shared.locator('.curve-median').count() == 1
              and set(series) == {"log_CPI", "Mismatch", "NotMismatch"},
              "Offline HTML opens with the three recorded series and the prenatal median")
        shared.locator('.curve-point').first.focus()
        shared.keyboard.press('ArrowRight')
        check(shared.locator('.curve-tooltip [data-curve-value="log_CPI"]').inner_text() == "0",
              "Offline HTML keyboard inspection preserves the original value")
        shared.locator('[data-action="curve-mode"][data-mode="separate"]').click()
        check(shared.locator('.curve-median').count() == 2 and requests == [picker.curve_path.as_uri()] and not errors,
              "Offline HTML switches views with both median guides and no external requests or errors")
    finally:
        shared.close()


def verify_result_reports(page, picker, directory, evidence, check):
    """Exercise both formats through the Results view, real RPC and a native-dialog fixture."""
    page.locator('[data-action="choose-report"]').click()
    case = page.locator('input[name="report-case"]:checked')
    case.first.wait_for()
    check(case.count() == 1 and "DNP" in case.locator("xpath=ancestor::fieldset[1]/legend").inner_text(),
          "The report picker identifies the selected result and marker")
    dialog = page.get_by_role("dialog", name="Esporta report PDF")
    chooser = directory / "report-selection.png"
    dialog.screenshot(path=str(chooser))
    evidence["screenshots"].append(chooser.name)
    save = dialog.locator('[data-action="save-report"]')
    with page.expect_response(lambda response: response.request.method == "POST"
                              and response.request.post_data_json.get("method") == "reports.prepare") as prepared:
        save.click()
    dialog.locator('[data-action="save-report"]:enabled').wait_for()
    check(picker.report_saves == 1 and dialog.is_visible(),
          "Cancelling the native PDF destination preserves the selected result and format")
    evidence["report_exports"] = []
    source = None
    for kind in ("summary", "detailed"):
        if kind == "detailed":
            page.locator('[data-action="choose-report"]').click()
        dialog.locator("#report-" + kind).check()
        path = directory / ("newpat-" + kind + ".pdf")
        picker.report_path = path
        save.click()
        dialog.wait_for(state="detached")
        content = path.read_bytes()
        check(content.startswith(b"%PDF-") and b"%%EOF" in content[-1024:],
              f"Native {kind} export saves a complete PDF")
        record = {"file": path.name, "size": len(content)}
        if shutil.which("pdfinfo") and shutil.which("pdftotext"):
            info = subprocess.check_output(["pdfinfo", str(path)], text=True)
            record["pages"] = int(re.search(r"(?m)^Pages:\s+(\d+)", info).group(1))
            text = subprocess.check_output(["pdftotext", str(path), "-"]).decode("utf-8")
            if kind == "summary":
                check("INCONCLUSIVO" in text and re.search(r"log₁₀\(CPI\)\s+1\b", text),
                      "Summary includes the recorded final log index alongside the inconclusive boundary result")
            else:
                check("DNP" in text and "CPI" in text and re.search(r"\b10\b", text),
                      "Detailed PDF includes the recorded postnatal CPI and marker as selectable text")
                normalized = " ".join(text.split())
                check("Contributo dei singoli siti al CPI" in normalized
                      and "1:100–101" in normalized and "Siti mostrati: 7 su 45 righe in tabella." in normalized,
                      "The postnatal chart labels its preview of contributing sites")
                layout = subprocess.check_output(["pdftotext", "-layout", str(path), "-"]).decode("utf-8")
                table_pages = [p for p in layout.split("\f") if re.search(r"(?m)^\s*1\s+\d+\s+\d+\s+", p)]
                coords = re.findall(r"(?m)^\s*1\s+(\d+)\s+(\d+)\s+", layout)
                check(len(table_pages) > 1 and all("Cromosoma" in p for p in table_pages)
                      and coords == [(str(pos), str(pos + 1)) for pos in range(100, 4501, 100)],
                      "Each postnatal DNP appears once, in order, with repeated column headers across PDF pages")
                reference = prepared.value.json()["result"]["results"][0]["case_id"][:12]
                check(all(reference in p for p in text.split("\f") if p.strip()),
                      "Each page of the detailed trio report retains its case reference")
                source = " ".join(text.partition("Origine dei dati")[2].split())
            check(record["pages"] == 1 if kind == "summary" else record["pages"] >= 1,
                  f"The {kind} PDF has the required page count")
        evidence["report_exports"].append(record)
    picker.report_path = None
    verify_narrow_report_axes(page, check)
    verify_long_report_identifiers(page, prepared.value.json()["result"]["results"][0], check)
    return source


def verify_grouped_reports(page, picker, directory, evidence, check):
    page.locator('nav [data-view="archive"]').click()
    page.locator('[data-action="open-run"][data-id="grouped-ui-fixture"]').click()
    dialog = page.get_by_role("dialog", name="Esporta report PDF")
    for kind in ("summary", "detailed", "combined"):
        page.locator('[data-action="choose-report"]').click()
        boxes = dialog.locator('input[name="report-case"]')
        boxes.first.wait_for()
        check(boxes.count() == 2 and all(box.is_checked() for box in boxes.all()),
              f"The {kind} batch selection includes both prenatal and postnatal modules")
        if kind == "summary":
            dialog.get_by_text("Deseleziona tutti", exact=True).click()
            dialog.locator('[data-action="save-report"]').click()
            dialog.get_by_text("Seleziona almeno un risultato.", exact=True).wait_for()
            dialog.get_by_text("Seleziona tutti", exact=True).click()
            path = directory / "report-selections.png"
            dialog.screenshot(path=str(path))
            evidence["screenshots"].append(path.name)
        dialog.locator("#report-" + kind).check()
        before = picker.report_saves
        target = directory / f"newpat-multiple-{kind}.pdf"
        picker.report_path = target
        with page.expect_response(lambda response: response.request.method == "POST"
                                  and response.request.post_data_json.get("method") == "reports.prepare") as prepared:
            dialog.locator('[data-action="save-report"]').click()
        dialog.wait_for(state="detached")
        check(target.read_bytes().startswith(b"%PDF-") and picker.report_saves == before + 1,
              f"Two selected modules produce one {kind} file and one native save dialog")
        record = {"file": target.name, "size": target.stat().st_size, "results": 2}
        if shutil.which("pdftotext"):
            pages = subprocess.check_output(["pdftotext", str(target), "-"]).decode().rstrip("\f\n").split("\f")
            models = prepared.value.json()["result"]["results"]
            modules = [model["module"] for model in models]
            check(len(set(modules)) == 2 and all(module in "\n".join(pages) for module in modules),
                  f"Both selected modules remain individually identifiable in the {kind} PDF")
            references = [model["case_id"][:12] for model in models]
            check(all(sum(ref in p for ref in references) == 1 for p in pages)
                  and all(ref in p for module, ref in zip(modules, references, strict=True)
                          for p in pages if module in p),
                  f"Each {kind} PDF page identifies its own result, including continuation pages")
            text = " ".join(" ".join(pages).split())
            warning = models[0]["explanation"]
            sections = 2 if kind == "combined" else 1
            check("SHA-256" in warning and all(model["explanation"] == warning for model in models)
                  and text.count(warning) == len(models) * sections,
                  f"Each selected {kind} result displays the verification warning once per section")
            if kind != "summary":
                other = {note for model in models for note in model["notes"] if note != warning}
                check(other and all(note in text for note in other),
                      f"Distinct warnings remain in the {kind} PDF")
                # The last word of a two-line setting used to land on the next page.
                settings = [row for model in models for row in model["metrics"]
                            if row["label"].startswith("Includi · Madre")]
                normalized = [" ".join(p.split()) for p in pages]
                check(len(settings) == 4 and all(
                    any(row["label"] in p and row["value"] in p for p in normalized)
                    for row in settings
                ), f"Every postnatal inclusion label stays on a page with its value in the {kind} PDF")
            if kind == "summary":
                check(len(pages) == 2 and all(modules[i] in pages[i] for i in range(2)),
                      "Each selected result gets its own single summary page in selection order")
            elif kind == "combined":
                for module in modules:
                    sections = [p for p in pages if module in p]
                    check(len(sections) >= 2 and "Sintesi" in sections[0],
                          f"The {module} summary is followed by its own detailed section")
            record["pages"] = len(pages)
        evidence["report_exports"].append(record)
    picker.report_path = None


def fetal_option_help(page):
    checkbox = page.locator("[data-fetal-option]")
    description = checkbox.get_attribute("aria-describedby")
    assert description, "Fetal sex must expose its input requirements before selection"
    help_text = page.locator(f'[id="{description}"]')
    assert help_text.is_visible()
    return help_text.inner_text().lower()


def verify_review_recovery(page, probe, check, table):
    """Recover a missing input through the review picker and retire a broken cached plan."""
    hidden = table.with_suffix(".offline")
    review = page.locator('[data-action="review-tables"]')
    target = page.get_by_role("button", name=re.compile("Maternal-Y-SNP"))
    alert = page.locator('#experiment-wizard [role="alert"]')
    for action in ("validate-plan", "review-table"):
        if action == "review-table":
            review.click()
            target.wait_for()
        table.rename(hidden)
        try:
            if action == "review-table":
                target.click()
            else:
                page.locator('[data-action="validate-plan"]').click()
            alert.wait_for()
            check(table.name in alert.inner_text() and not page.locator(".plan-list").count()
                  and not probe.evaluate("NewPatApp.state.preview"),
                  f"Missing Y input during {action} retires the old plan")
        finally:
            hidden.rename(table)
        review.click()
        target.wait_for()
        page.locator('[role="dialog"] [data-action="close-modal"]').first.click()
        check(not alert.count() and page.locator(".plan-list li").count() == 1
              and probe.evaluate("!!NewPatApp.state.preview && !NewPatApp.state.error"),
              f"Review after {action} publishes one valid plan without the obsolete error")


def verify_edits_during_replies(page, probe, app, check):
    """Use a validated single-maternal-BAM draft and real, delayed RPC replies."""
    sample = page.locator('[data-sample="0"]')
    parameter = page.locator('[data-parameter="dnp-call|min_mapping_quality|draft"]')
    dispatch = app.server.dispatcher

    for language, expected in (("en", "Study9"), ("it", "Mother")):
        for method in ("ui.save", "plan.preview"):
            arrived, release, started = Event(), Event(), Event()

            def delayed(name, params=None):
                if name == "analysis.start":
                    started.set()
                    raise AssertionError("A changed draft must not launch")
                reply = dispatch(name, params)
                if name == method:
                    arrived.set()
                    if not release.wait(15):
                        raise RuntimeError(f"Timed out releasing {name}")
                return reply

            with patch.object(app.server, "dispatcher", side_effect=delayed):
                try:
                    if method == "ui.save":
                        page.locator("#wizard-step-0").click()
                        previous = sample.input_value()
                        page.locator(f'.language-picker label[lang="{language}"]').click()
                        sample.fill("StudyX" if language == "en" else expected)
                        sample.evaluate("el => el.setSelectionRange(5, 6, 'backward')")
                    else:
                        page.locator("#wizard-step-3").click()
                        page.locator('[data-action="start-analysis"]').click()
                        page.locator("#wizard-step-2").click()
                        parameter.select_text()
                        page.keyboard.type("1")
                    check(arrived.wait(5), f"Received {method} during editing ({language})")
                finally:
                    release.set()
                if method == "ui.save":
                    probe.wait(f"document.documentElement.lang==='{language}'")
                    check(sample.evaluate("""el => el === document.activeElement && el.selectionStart === 5 &&
                          el.selectionEnd === 6 && el.selectionDirection === 'backward'""")
                          and probe.evaluate("NewPatApp.state.draft.samples[0].id") == previous,
                          f"Language refresh preserves the selection without committing a partial ID ({language})")
                    if language == "en":
                        page.keyboard.type("9")
                    page.keyboard.press("Tab")
                    check(sample.input_value() == expected
                          and probe.evaluate("NewPatApp.state.draft.fetal_sex.id") == expected,
                          f"Tab commits exactly the final maternal ID after the refresh ({language})")
                else:
                    probe.wait("!document.getElementById('operation-indicator').textContent")
                    page.keyboard.type("2")
                    check(not started.is_set() and parameter.input_value() == "12"
                          and parameter.evaluate("el => el === document.activeElement"),
                          f"A superseded start preserves both typed digits and cancels submission ({language})")
        page.locator("#wizard-step-3").click()
        page.locator('[data-action="validate-plan"]').click()
        page.locator(".plan-list li").first.wait_for()
        preview = probe.evaluate("NewPatApp.state.preview")
        check(preview["samples"][0]["biological_id"] == expected
              and preview["steps"][0]["parameters"]["scientific_settings"]["min_mapping_quality"] == 12,
              f"The verified plan receives the complete identifier and quality ({language})")


def verify_fetal_sex_form(page, probe, picker, check, directory):
    start_new_experiment(page)
    for language, label, options, marker_question in (
        ("en", "Input files", ["BAM, CRAM or pileup files", "Calling tables", "Mixed inputs"],
         "Which markers do you want to analyse?"),
        ("it", "File di input", ["File BAM, CRAM o pileup", "Tabelle di calling", "Input misti"],
         "Quali marcatori vuoi analizzare?"),
    ):
        page.locator(".language-picker label[lang=" + language + "]").click()
        probe.wait(f"document.documentElement.lang==='{language}'")
        source = page.get_by_role("combobox", name=label, exact=True)
        check(source.locator("option").all_text_contents() == options
              and page.get_by_role("group", name=marker_question, exact=True).is_visible(),
              f"The {language} input menu lists file types and asks about markers separately")
    inputs = ROOT / "tests/fixtures/fetal_sex/inputs"
    split_files = {role: inputs / f"Female_fetus_{suffix}.txt"
                   for role, suffix in (("autosomes", "autosomes"), ("x", "X"), ("y", "Y"))}
    combined = directory / "Maternal-DNP.txt"
    autosomal_lines = split_files["autosomes"].read_text().splitlines()
    x_lines = split_files["x"].read_text().splitlines()
    assert autosomal_lines[0] == x_lines[0]
    combined.write_text("\n".join([*autosomal_lines, *x_lines[1:], ""]))

    def register_table(kind, path, sample_id):
        index = page.locator("[data-sample]").count()
        page.locator("#sample-kind").select_option(kind)
        picker.paths = [path]
        page.locator('[data-action="add-samples"]').click()
        page.locator(f'[data-sample="{index}"]').fill(sample_id)

    regional = {role: directory / f"Maternal-{chrom}-SNP.tsv"
                for role, chrom in (("autosomes", "autosomal"), ("x", "X"), ("y", "Y"))}
    for role, chrom in (("autosomes", "chr1"), ("x", "chrX"), ("y", "chrY")):
        regional[role].write_text(split_files["y"].read_text().replace("chrY", chrom))
    for mode, paths in (("regional", regional), ("combined", {"dnp": combined, "y": split_files["y"]}),
                        ("separate", split_files)):
        start_new_experiment(page)
        page.locator("#source").select_option("tables")
        for role, path in paths.items():
            snp = mode == "regional" or role == "y"
            register_table("snp-table" if snp else "dnp-table", path, "Maternal")
        picker.paths = []
        page.locator("#experiment-name").fill("Maternal cfDNA")
        page.locator('[role="tab"][data-index="1"]').click()
        if mode == "combined":
            description = fetal_option_help(page)
            check(all(word in description for word in ("tabell", "dnp", "autosomi", "cromosoma x", "snp", "cromosoma y")),
                  "Before selection, the table-based analysis explains which maternal tables it uses")
        page.locator("[data-fetal-option]").check()
        page.locator("#fetal-sample-id").select_option("Maternal")
        page.locator("#fetal-table-layout").select_option(mode)
        for role, path in paths.items():
            select = page.locator(f'select[data-fetal-role="{role}"]')
            eligible = select.locator("option").evaluate_all("options => options.map(o => o.value).filter(Boolean)")
            allowed = {str(file) for key, file in paths.items() if mode == "regional" or (key == "y") == (role == "y")}
            check(str(path) in eligible and set(eligible) <= allowed,
                  f"The {role} selector offers only registered tables of the matching marker type")
            select.select_option(str(path))
        check(page.locator('[data-action="choose-path"][data-key^="fetal."]').count() == 0,
              "Maternal role assignment reuses the files already registered under Inputs")
        page.locator('[role="tab"][data-index="2"]').click()
        thresholds = ("a_threshold", "b_female_max", "b_male_min", "c_female_max", "c_male_min")
        check(all(page.locator(f'[data-parameter="fetal-sex|{key}|draft"]').is_enabled() for key in thresholds),
              f"The five decision thresholds can be edited in {mode} mode")
        minima = {"min_autosomal_sites": "30", "min_x_sites": "10", "min_y_sites": "10"}
        check(all(page.locator(f'[data-parameter="fetal-sex|{key}|draft"]').input_value() == default
                  for key, default in minima.items()), f"The three editable site minima default to 30/10/10 in {mode} mode")
        fractions = {"min_dnp_fraction_percent": ("0.5", "0.75"), "min_snp_fraction_percent": ("2", "2.25")}
        for key, (default, custom) in fractions.items():
            field = page.locator(f'[data-parameter="fetal-sex|{key}|draft"]')
            check(field.is_enabled() and field.input_value() == default, f"{key} defaults to {default}% in {mode} mode")
            field.fill("")
            field.press_sequentially(custom.replace(".", ",") if mode == "combined" else custom)
            field.press("Tab")
        if mode == "combined":
            optional = page.locator('[data-parameter="fetal-sex|min_fetal_percent|draft"]')
            optional.fill("")
            optional.press_sequentially("20e")
            optional.press("Tab")
            page.locator('[role="tab"][data-index="3"]').click()
            page.locator('[data-action="validate-plan"]').click()
            probe.wait("!!NewPatApp.state.error")
            check(not probe.evaluate("NewPatApp.state.preview"),
                  "An incomplete exponent cannot pass verification as an omitted parameter")
            page.locator('[role="tab"][data-index="2"]').click()
            check(optional.input_value() == "20e", "The incomplete exponent remains editable after review")
            optional.fill("")
        edited = "b_female_max"
        page.locator(f'[data-parameter="fetal-sex|{edited}|draft"]').fill("0.05")
        page.locator('[role="tab"][data-index="3"]').click()
        page.locator('[data-action="validate-plan"]').click()
        page.locator(".plan-list li").wait_for()
        preview = probe.evaluate("NewPatApp.state.preview")
        check([step["workflow"] for step in preview["steps"]] == ["fetal-sex"]
              and preview["steps"][0]["parameters"]["scientific_settings"][edited] == 0.05
              and all(preview["steps"][0]["parameters"]["scientific_settings"][key] == float(value)
                      for key, (_, value) in fractions.items())
              and {row["biological_id"] for row in preview["samples"]} == {"Maternal"}
              and {row["fetal_sex_role"]: row["original_path"] for row in preview["samples"]}
                  == {role: str(path) for role, path in paths.items()}
              and len(preview["samples"]) == len(paths),
              f"Registered {mode} tables reach one fetal-sex step with both percentages and the edited ratio threshold")
        if mode == "combined":
            for language in ("en", "it"):
                page.locator(f'.language-picker label[lang="{language}"]').click()
                probe.wait(f"document.documentElement.lang==='{language}'")
                page.locator('[data-action="review-tables"]').click()
                page.locator('[data-action="review-table"]').filter(has_text=combined.name).click()
                labels = page.locator('[role="dialog"] td label')
                coordinate = labels.first.inner_text().strip()
                page.locator("#locus-query").fill(coordinate)
                page.locator('[data-action="review-search"]').click()
                probe.wait("document.querySelectorAll('[data-locus-index]').length===1")
                check("–" in coordinate and labels.first.inner_text().strip() == coordinate,
                      f"A copied DNP range finds the displayed row in {language}")
                page.keyboard.press("Escape")
        if mode == "regional":
            check(preview["steps"][0]["parameters"]["region_markers"] == {"autosomes": "SNP", "x": "SNP", "y": "SNP"},
                  "The regional import preserves all three SNP assignments in the validated plan")
            verify_review_recovery(page, probe, check, regional["y"])
            page.locator('[data-action="review-tables"]').click()
            page.get_by_role("button", name=re.compile("Maternal-Y-SNP")).click()
            rows = page.locator("[data-locus-index]")
            rows.first.wait_for()
            for box in rows.all():
                box.check()
            page.locator('[data-action="apply-loci"]').click()
            page.locator("#locus-review-error").get_by_text(re.compile("nessun locus disponibile per Y")).wait_for()
            check(not probe.evaluate("NewPatApp.state.draft.locus_reviews"),
                  "An empty Y panel cannot replace a zero-coverage measurement or commit an invalid draft")
            rows.last.uncheck()
            page.locator('[data-locus-reason="0"]').fill("Prova")
            removed = rows.count() - 1
            page.locator('[data-action="apply-loci"]').click()
            probe.wait("Boolean(NewPatApp.state.draft.locus_reviews)")
            checked = probe.evaluate("NewPatApp.state.preview.steps[0].parameters.locus_reviews")
            check(sum(len(choice["loci"]) for choice in checked.values()) == removed
                  and next(iter(checked.values()))["reasons"][0] == "Prova"
                  and page.locator('[role="dialog"]').count() == 0,
                  "The desktop confirms the SNP exclusions and their reason for fetal sex")
            page.locator('[data-action="clear-locus-reviews"]').click()
            check(not probe.evaluate("NewPatApp.state.draft.locus_reviews"),
                  "Clearing exclusions restores the ordinary draft")
            page.locator('[role="tab"][data-index="1"]').click()
            page.locator("#fetal-table-layout").select_option("combined")
            check(probe.evaluate("NewPatApp.state.draft.fetal_sex.y") == str(regional["y"]),
                  "Changing to the historical combination retains a compatible SNP Y assignment")

    page.locator('[role="tab"][data-index="0"]').click()
    father_files = {"autosomes": inputs / "Male_fetus_autosomes.txt", "y": inputs / "Male_fetus_Y.txt"}
    for role, path in father_files.items():
        register_table("snp-table" if role == "y" else "dnp-table", path, "Father")
    page.locator('[role="tab"][data-index="1"]').click()
    for role, path in father_files.items():
        options = page.locator(f'[data-fetal-role="{role}"] option').evaluate_all("opts => opts.map(o => o.value)")
        check(str(path) not in options, f"The maternal {role} selector excludes the father's registered file")
    identity_rows = probe.evaluate("NewPatApp.state.draft.samples")
    page.locator("#fetal-sample-id").select_option("Father")
    check(page.locator('[data-fetal-role="y"]').input_value() != str(split_files["y"]),
          "Changing the selected individual clears or replaces the previous maternal Y assignment")
    page.locator("#fetal-sample-id").select_option("Maternal")
    for role, path in split_files.items():
        page.locator(f'[data-fetal-role="{role}"]').select_option(str(path))
    check(probe.evaluate("NewPatApp.state.draft.samples") == identity_rows,
          "Changing the maternal selection or assigning a role preserves every registered sample identity")

    page.locator('[data-branch="DNP|cpi"]').check()
    page.locator('[data-branch="SNP|cpi"]').check()
    page.locator('[data-action="add-family"][data-module="cpi"]').click()
    page.locator("#cpi-0-mother").select_option("Maternal")
    page.locator("#cpi-0-father").select_option("Father")
    for marker in ("DNP", "SNP"):
        picker.paths = [ROOT / f"tests/fixtures/prenatal_cpi/inputs/{marker}/population_frequencies.txt"]
        page.locator(f'[data-action="choose-path"][data-key="resource.{marker}.popfreq"]').click()
        probe.wait(f"Boolean(NewPatApp.state.draft.resources.{marker}.popfreq)")
    page.locator('[role="tab"][data-index="3"]').click()
    check(probe.evaluate("NewPatApp.state.step===1 && Boolean(NewPatApp.state.error)")
          and page.locator("#fetal-downstream-dnp").input_value() == "",
          "Two registered DNP tables require an explicit choice before reviewing additional DNP analyses")
    page.locator("#fetal-downstream-dnp").select_option("x")
    page.locator('[role="tab"][data-index="3"]').click()
    page.locator('[data-action="validate-plan"]').click()
    page.locator(".plan-list li").first.wait_for()
    preview = probe.evaluate("NewPatApp.state.preview")
    sources = {row["sample_id"]: row["original_path"] for row in preview["samples"]}
    cpi_steps = [step for step in preview["steps"] if step["workflow"] == "cpi"]
    sex_step, = [step for step in preview["steps"] if step["workflow"] == "fetal-sex"]
    by_pair = {(sources[pair["mother"]["sample"]], sources[pair["father"]["sample"]])
               for step in cpi_steps for pair in step["inputs"]["pairs"]}
    expected_pairs = {(str(split_files["x"]), str(father_files["autosomes"])),
                      (str(split_files["y"]), str(father_files["y"]))}
    maternal_paths = {role: str(path) for role, path in split_files.items()}
    check(len(preview["samples"]) == 5 and len(cpi_steps) == 2 and by_pair == expected_pairs
          and {role: sources[sample] for role, sample in sex_step["inputs"].items()} == maternal_paths,
          "Both CPI branches preserve family roles and share the chosen maternal files with fetal sex")
    family_blocks = page.locator(".review-block:has(> h3):has(> dl.review-list)")
    expected_files = [(step["parameters"]["marker_type"], pair["id"],
                       [sources[pair[role]["sample"]] for role in ("mother", "father")])
                      for step in cpi_steps for pair in step["inputs"]["pairs"]]
    check(family_blocks.count() == len(expected_files) and all(
        block.locator("h3").inner_text().endswith(f" · {marker} · {family}")
        and block.locator("dd .path").all_text_contents() == paths
        for block, (marker, family, paths) in zip(family_blocks.all(), expected_files, strict=True)),
        "The verified review identifies each marker and only the two files used by that pair")

    legacy_dir = directory / "runs" / "maternal-tables-legacy"
    write_json(legacy_dir / "run.json", {"schema_version": 1, "workflow": "analysis",
               "run_name": "Archived maternal tables", "status": "succeeded",
               "started_at": "2026-11-25T10:00:00Z"})
    write_json(legacy_dir / "gui.json", {"schema_version": 1, "draft": {
        "name": "Archived maternal tables", "caller": "tables", "samples": [],
        "fetal_sex": {"id": "Maternal", **maternal_paths},
    }})
    page.locator('nav [data-view="archive"]').click()
    reuse = page.locator('[data-action="reuse-run"][data-id="maternal-tables-legacy"]')
    reuse.click()
    page.locator('[role="dialog"] [data-action="close-modal"]').first.click()
    check(probe.evaluate("NewPatApp.state.preview.preview_id") == preview["preview_id"]
          and probe.evaluate("NewPatApp.state.draft.samples") == identity_rows,
          "Cancelling Run again preserves the five-table draft and its verified plan")
    reuse.click()
    page.locator('[data-action="confirm-archive-draft"]').click()
    check(page.locator("#source").input_value() == "tables"
          and page.locator("[data-sample]").count() == 3,
          "Run again restores the archived three-table experiment in the ordinary table register")
    page.locator('[role="tab"][data-index="1"]').click()
    check(page.locator("[data-fetal-option]").is_checked()
          and page.locator("#fetal-table-layout").input_value() == "separate"
          and all(page.locator(f'[data-fetal-role="{role}"]').input_value() == path
                  for role, path in maternal_paths.items()),
          "Archived maternal identity and role assignments survive reuse without new file selection")
    page.locator('[role="tab"][data-index="3"]').click()
    page.locator('[data-action="validate-plan"]').click()
    page.locator(".plan-list li").wait_for()
    check([step["workflow"] for step in probe.evaluate("NewPatApp.state.preview.steps")] == ["fetal-sex"],
          "Reusing the old maternal-only configuration still estimates fetal sex alone")
    picker.paths = []


def verify_resumed_parameter_edit(page, probe, app, check, *, delay_resources):
    """Deliver one background reply between two keystrokes, without a timing guess."""
    arrived, release = Event(), Event()
    owner, method = (app.service, "resources_get") if delay_resources else (app, "references_list")
    original = getattr(owner, method)

    def delayed_reply(*args):
        reply = original(*args)
        if delay_resources:
            reply["automatic_analysis_budget"] = {"cpu_limit": 3.125, "memory_capacity_mib": 4100, "worker_ceiling": 3}
        arrived.set()
        if not release.wait(timeout=15):
            raise RuntimeError(f"Timed out waiting to release {method}")
        return reply

    field = page.locator('[data-parameter="dnp-call|min_mapping_quality|draft"]')
    initial = "12e" if delay_resources else "8"
    field.fill(initial)
    page.locator('nav [data-view="home"]').click()
    resume = page.locator('[data-action="resume-draft"]')
    resume.wait_for()
    # Home may replace its cards between locating the button and dispatching
    # the click. Only the element that received the click tracks both reads.
    probe.evaluate("""() => {
        window.__qaResume = null;
        document.addEventListener('click', event => {
            window.__qaResume = event.target.closest('[data-action="resume-draft"]');
        }, {capture: true, once: true});
    }""")
    with patch.object(owner, method, side_effect=delayed_reply):
        try:
            resume.click()
            check(arrived.wait(timeout=5) and probe.evaluate("window.__qaResume?.disabled === true")
                  and field.input_value() == initial,
                  f"Resuming a draft preserves {initial!r} while {method} is pending")
            field.select_text()
            page.keyboard.type("1")
        finally:
            release.set()
        probe.wait("window.__qaResume?.disabled === false")
    page.keyboard.type("2")
    check(field.input_value() == "12" and field.evaluate("el => el === document.activeElement")
          and probe.evaluate("NewPatApp.state.draft.scientific_settings['dnp-call'].min_mapping_quality") == 12,
          f"A delayed {method} response preserves keyboard focus and both digits of the edited parameter")
    if delay_resources:
        check([page.locator("#draft-" + key).input_value() for key in ("cpus", "memory_mb", "max_workers")]
              == ["3.125", "4100", "3"], "Automatic limits still refresh while the parameter is edited")


def verify_fetal_sex_from_bam(page, probe, app, picker, check, directory, report_dir, evidence):
    folder = directory / "maternal-bam"
    alignment = create_alignment_fixture(folder, chromosomes=("1", "X", "Y"))
    dnp, snp = folder / "dnp.tsv", folder / "snp.tsv"
    dnp.write_text("1\t151\t152\tGT\tAT\n")
    x_panel = folder / "x.tsv"
    x_panel.write_text("X\t151\t152\tGT\tAT\n")
    snp.write_text("chr\tpos\tref\talt\nY\t151\tG\tA\n")
    start_new_experiment(page)
    page.locator("#experiment-name").fill("Maternal BAM")
    page.locator('nav [data-view="new"]').click()
    page.locator('[data-action="new-experiment"]').wait_for()
    page.keyboard.press("Escape")
    check(page.locator("#experiment-name").input_value() == "Maternal BAM",
          "Cancelling a second New experiment click preserves the edited draft")
    picker.paths = [Path(alignment["tracks"][0]["path"])]
    page.locator('[data-action="add-samples"]').click()
    page.locator('[data-sample="0"]').fill("Mother")
    picker.paths = [Path(alignment["reference"]["fasta"])]
    page.locator('[data-action="choose-path"][data-key="reference"]').click()
    probe.wait("Boolean(NewPatApp.state.draft.reference)")
    saved_inputs = probe.evaluate("NewPatApp.state.draft")
    page.locator("#source").press("ArrowDown")
    page.locator('[data-action="confirm-source"]').wait_for()
    page.keyboard.press("Escape")
    check(page.locator("#source").input_value() == "bam" and probe.evaluate("NewPatApp.state.draft") == saved_inputs,
          "Dismissing a keyboard source change keeps the sample name, BAM and reference")
    picker.paths = []
    page.locator("#sample-kind").select_option("snp-pileup")
    with page.expect_response(lambda response: response.request.method == "POST"
                              and response.request.post_data_json.get("method") == "dialog.open"):
        page.locator('[data-action="add-samples"]').click()
    page.locator("#sample-kind").select_option("bam")
    check(probe.evaluate("NewPatApp.state.draft") == saved_inputs,
          "Cancelling a pileup picker leaves the DNP caller and draft unchanged")
    picker.paths = [dnp]
    page.locator('[data-action="choose-path"][data-key="resource.DNP.panel"]').click()
    probe.wait("Boolean(NewPatApp.state.draft.resources.DNP.panel)")
    page.locator('[role="tab"][data-index="1"]').click()
    for language in ("en", "it"):
        page.locator(f'.language-picker label[lang="{language}"]').click()
        probe.wait(f"document.documentElement.lang==='{language}'")
        description = fetal_option_help(page)
        check(all(word in description for word in ("bam", "dnp", "snp", "automat"))
              and not page.locator("[data-fetal-option]").is_checked(),
              f"Before selection, the {language} BAM explanation identifies both automatic marker analyses")
    analyses = report_dir / "wizard-analyses.png"
    page.screenshot(path=str(analyses), full_page=True)
    evidence["screenshots"].append(analyses.name)
    page.locator("[data-fetal-option]").check()
    check(page.locator("#fetal-maternal-bam").input_value() == "Mother"
          and probe.evaluate("NewPatApp.state.draft.caller") == "dnp"
          and page.locator('[data-action="choose-path"][data-key^="fetal."]').count() == 0,
          "Choosing fetal sex uses the only maternal BAM without asking for count tables")
    page.get_by_role("button", name="Continua", exact=True).click()
    check(page.locator('[role="tab"][data-index="1"]').get_attribute("aria-selected") == "true"
          and "SNP" in page.locator('main [role="alert"]').inner_text(),
          "Continue keeps the analysis step open and explains the missing SNP panel")
    for region, panel in (("x", x_panel), ("y", snp)):
        picker.paths = [panel]
        page.locator(f'[data-action="choose-path"][data-key="fetal-panel.{region}.path"]').click()
        probe.wait(f"Boolean(NewPatApp.state.draft.fetal_sex.panels.{region}.path)")
    page.get_by_role("button", name="Continua", exact=True).click()
    parameters = report_dir / "wizard-parameters.png"
    page.screenshot(path=str(parameters))
    evidence["screenshots"].append(parameters.name)
    for delay_resources in (True, False):
        verify_resumed_parameter_edit(page, probe, app, check, delay_resources=delay_resources)
    for caller in ("dnp-call", "snp-call"):
        mask = page.locator(f'[data-parameter="{caller}|excluded_flags|draft"]')
        flags = page.locator(f'[data-flag^="{caller}|"][data-flag$="|draft"]:checked')
        boxes = page.locator(f'[data-flag^="{caller}|"][data-flag$="|draft"]')
        for raw in ("20e", "", "4,5", "-1", "65536"):
            mask.fill(raw)
            check(mask.input_value() == raw and boxes.evaluate_all("xs => xs.length && xs.every(x => x.disabled && !x.checked)"),
                  f"{caller} disables SAM flag editing without replacing an invalid mask {raw!r}")
        page.locator('[role="tab"][data-index="1"]').click()
        page.locator('[role="tab"][data-index="2"]').click()
        check(mask.input_value() == "65536" and boxes.first.is_disabled(),
              f"{caller} keeps invalid SAM flags locked after reopening Parameters")
        mask.fill("0")
        check(flags.count() == 0, f"{caller} clears checked SAM flags immediately for mask 0")
        mask.fill("260")
        check(flags.evaluate_all("xs => xs.map(x => x.dataset.flag.split('|')[1])") == ["4", "256"],
              f"{caller} updates SAM flags without leaving the parameter editor")
        flag = page.locator(f'[data-flag="{caller}|8|draft"]')
        flag.locator("xpath=ancestor::details[1]/summary").click()
        flag.click()
        check(mask.input_value() == "268", f"{caller} preserves existing bits when editing a corrected SAM mask")
        mask.fill("1796")
    viewport = page.viewport_size
    for width in (1280, 800):
        page.set_viewport_size({"width": width, "height": 720})
        panel = page.locator(".form-layout .panel")
        page.evaluate("window.scrollTo(0, 0)")
        check(panel.locator('details[open] [data-parameter]').first.is_visible()
              and panel.evaluate("p => p.querySelector('.panel-body').getBoundingClientRect().bottom > innerHeight"),
              f"The expanded parameter form extends beyond the {width} px viewport")
        for offset in (0, 550):
            page.evaluate("y => window.scrollTo(0, y)", offset)
            check(panel.evaluate("""panel => {
                const buttons = [...panel.querySelectorAll('button[data-action="step"]:not([role="tab"])')];
                return buttons.length === 2 && buttons.every(button => {
                    const rect = button.getBoundingClientRect();
                    const hit = document.elementFromPoint(rect.x + rect.width/2, rect.y + rect.height/2);
                    return rect.width > 0 && rect.left >= 0 && rect.right <= innerWidth &&
                        rect.top >= 0 && rect.bottom <= innerHeight && button.contains(hit);
                });
            }"""), f"Back and Continue remain reachable at {width} px, scroll offset {offset}")
    page.set_viewport_size(viewport)
    page.get_by_role("button", name="Continua", exact=True).click()
    page.locator('[data-action="validate-plan"]').click()
    page.locator(".plan-list li").first.wait_for()
    preview = probe.evaluate("NewPatApp.state.preview")
    steps = {step["id"]: step for step in preview["steps"]}
    inputs = steps["fetal_sex"]["inputs"]
    check(steps[inputs["autosomes"]["step"]]["parameters"]["scientific_settings"]["min_mapping_quality"] == 12,
          "The validated DNP plan uses the entire value typed across the background refresh")
    check(set(inputs) == {"autosomes", "x", "y"}
          and {ref["sample"] for ref in inputs.values()} == {"Mother"}
          and [steps[inputs[role]["step"]]["workflow"] for role in ("autosomes", "x", "y")] ==
              ["dnp-call", "dnp-call", "snp-call"],
          "The regional panels select three caller outputs for the same maternal BAM")
    picker.paths = []


def run_verification(report_path, executable):
    from playwright.sync_api import expect, sync_playwright

    report_path.parent.mkdir(parents=True, exist_ok=True)
    evidence = {"schema_version": 1, "status": "failed", "newpat_version": __version__,
                "scope": "Actual browser rendering, production DesktopApplication/GuiService/HTTP and bundled IGV; synthetic indexed alignment, prenatal curves, postnatal scalar and per-site results.",
                "checks": [], "screenshots": [], "errors": [], "external_requests": []}
    page = None
    token = ""
    def check(condition, description):
        if not condition:
            raise AssertionError(description)
        evidence["checks"].append(description)

    try:
        with tempfile.TemporaryDirectory(prefix="newpat-gui-interactions-") as temporary:
            directory = Path(temporary)
            service, job, selection, archived, preserved = prepare_fixture(directory)
            before = digest_files(preserved)
            picker = FixturePicker()
            app = DesktopApplication(service=service, host=picker)
            token = app.server.token
            with app.server, sync_playwright() as playwright, ExitStack() as cleanup:
                browser = playwright.chromium.launch(executable_path=executable, headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage"])
                evidence["browser_version"] = browser.version
                page = browser.new_page(viewport={"width": 1440, "height": 1080}, device_scale_factor=1)
                page.set_default_timeout(30000)
                probe = BrowserProbe(page)
                def capture_failure():
                    if evidence["status"] != "passed":
                        try:
                            failure = report_path.parent / "failure.png"
                            page.screenshot(path=str(failure), full_page=True, timeout=5000)
                            evidence["screenshots"].append(failure.name)
                        except Exception:
                            pass
                cleanup.callback(capture_failure)
                page.on("request", lambda request: evidence["external_requests"].append(request.url)
                        if request.url.startswith(("http://", "https://")) and not request.url.startswith(f"http://{app.server.host}/") else None)
                page.on("pageerror", lambda error: evidence["errors"].append(str(error)))
                simulated_conflicts = set()
                def console_message(message):
                    url = message.location.get("url", "")
                    if url in simulated_conflicts and "status of 409" in message.text:
                        return
                    if message.type == "error" and "favicon.ico" not in url:
                        evidence["errors"].append(message.text)
                page.on("console", console_message)
                methods = []
                def record_rpc(request):
                    if request.method == "POST" and request.url == app.server.base_url + "api":
                        body = request.post_data_json
                        methods.append((body["method"], body["params"]))
                page.on("request", record_rpc)
                page.goto(app.server.url)
                probe.wait("document.documentElement.dataset.newpatReady==='true'")
                check(page.locator("#version").inner_text().startswith(__version__), "Displayed application version matches source")
                check(page.locator('.brand img[alt="NewPat"]').evaluate("el => el.complete && el.naturalWidth === 406"),
                      "Desktop displays the packaged Intreccio vector wordmark")
                check(page.locator('main [data-view="new"]').count() == 1,
                      "Home has one create-experiment action above the recent experiments")
                home = report_path.parent / "home.png"
                page.screenshot(path=str(home), full_page=True)
                evidence["screenshots"].append(home.name)
                verify_language_controls(page, probe, service, check)
                page.locator('[data-action="navigate"][data-view="environment"]').click()
                verify_environment_retry(page, service, check)
                save_examples = page.get_by_role("button", name="Salva dati di esempio")
                picker.paths = [directory]
                save_examples.click()
                examples_dialog = page.get_by_role("dialog", name="Dati di esempio salvati")
                expected_folder = directory / "synthetic-trio"
                check(examples_dialog.locator(".path").inner_text() == str(expected_folder)
                      and (expected_folder / "SHA256SUMS").is_file(),
                      "Example-data button saves the bundled trio locally and shows its destination")
                examples_dialog.locator('[data-action="close-modal"]').click()
                picker.paths = []
                open_activity_during_refresh(page, probe, service, check)
                check(page.locator('.dna-rung').count() == 10, "Recognizable DNA helix contains ten rungs")
                check(page.locator('.job-progress .helix').evaluate("el => el.offsetWidth === 40 && el.offsetHeight === 44"),
                      "The running experiment has a compact 40 by 44 pixel helix")
                check(page.locator('.job-header .badge.in-progress svg[aria-hidden="true"]').count() == 1,
                      "Running status includes a distinct icon and readable status label")
                progress = probe.evaluate("() => {const node=document.querySelector('.progress-track span');return {inline:node.style.width,width:node.getBoundingClientRect().width}}")
                check(not progress["inline"] and progress["width"] > 0, "Unknown progress band is visible without zero-width override")
                probe.wait("window.__qaAnimation && window.__qaAnimation.currentTime>1800")
                check(probe.evaluate("window.__qaDna===document.querySelector('.dna-loader')&&window.__qaAnimation===document.querySelector('.dna-rung').getAnimations()[0]"), "Polling preserves the live DNA node and running animation")
                check(page.locator("[data-job-sample]").inner_text() == "Synthetic" and
                      bool(page.locator("[data-job-elapsed]").inner_text()),
                      "Activity shows the sample and elapsed time with the technical log closed")
                log_button = page.locator('[data-action="job-log"]')
                check(log_button.get_attribute("aria-expanded") == "false" and
                      not any(method == "jobs.logs" for method, _ in methods),
                      "Normal progress polling leaves technical logs on demand")
                log_button.click()
                page.locator('[id^="job-log-"]').get_by_text("UI verification fixture", exact=False).wait_for()
                check(log_button.get_attribute("aria-expanded") == "true" and
                      any(method == "jobs.logs" for method, _ in methods),
                      "Opening technical details fetches the real job log")
                log_button.click()
                job.progressed(ProgressSnapshot("running", 2.0, "pileup", ("Synthetic",),
                                                completed=1, total=4, workflow="dnp-call"))
                probe.wait("document.querySelector('.progress-track').getAttribute('aria-valuenow')==='25'")
                check(probe.evaluate("window.__qaDna===document.querySelector('.dna-loader')"), "Measured phase progress updates without remounting DNA")
                check(bool(page.locator('[data-job-phase]').inner_text()) and
                      page.locator('.job-events li').count() == 1,
                      "A phase update appears in the current status and the chronological activity list")
                polls = [params for method, params in methods if method == "jobs.list"]
                check(polls and all(params.get("include_logs") is False for params in polls),
                      "The browser requests summaries when polling jobs")
                activity = report_path.parent / "activity.png"
                page.screenshot(path=str(activity), full_page=True)
                evidence["screenshots"].append(activity.name)
                page.emulate_media(reduced_motion="reduce")
                check(probe.evaluate("getComputedStyle(document.querySelector('.dna-rung')).animationName") == "none", "Operating-system reduced-motion preference disables DNA animation")
                page.emulate_media(reduced_motion="no-preference")
                with job.lock:
                    job.status = "interrupted"
                    job.finished_at = datetime.now(timezone.utc).isoformat()
                    job.done.set()
                page.wait_for_selector('[data-job-status="interrupted"]')
                check(page.locator('[data-job-card] .dna-rung').count() == 0 and
                      page.locator('[data-action="cancel-job"]').count() == 0,
                      "Interrupted jobs leave the active experiment controls")
                page.locator('[data-action="remove-job"]').click()
                page.locator('[data-action="confirm-remove-job"]').click()
                page.wait_for_selector('[data-job-card]', state="detached")
                check(not service.jobs.list(), "Dismissing a finished session card also clears its job record")

                # Observe the real returned instance; delegate unchanged to the bundled renderer.
                # IGV 3.8.9 does not export a browser-inventory function.
                probe.evaluate("""() => {const create=window.igv.createBrowser;window.igv.createBrowser=async function(...args){const instance=await create.apply(this,args);window.__qaIgv=instance;return instance}}""")
                page.locator('[data-action="navigate"][data-view="igv"]').click()
                info = page.locator('[data-action="igv-about"]')
                check(info.is_visible() and info.get_attribute("aria-label") and
                      page.locator('h1 + [data-action="igv-about"]').count() == 1,
                      "IGV heading has an accessible information button beside its title")
                local_url = page.url
                with patch("newpat.desktop.app.webbrowser.open_new_tab", return_value=True) as open_guide:
                    with page.expect_response(lambda r: r.url == app.server.base_url + "api" and
                                               r.request.post_data_json.get("method") == "igv.about"):
                        info.focus()
                        info.press("Enter")
                    open_guide.assert_called_once_with("https://igv.org/doc/webapp/")
                check(page.url == local_url and len(page.context.pages) == 1,
                      "IGV information hands the official guide to the system browser and retains the local viewer")
                # Preparing a reference is explicit. Merely inspecting a named build never starts a transfer.
                assemblies = page.locator("#igv-reference-assembly")
                for build, alias in (("grch37", "hg19"), ("grch38", "hg38")):
                    assemblies.select_option(build)
                    download = page.get_by_role("button", name=f"Scarica da UCSC {alias}")
                    download.wait_for()
                    check(download.is_visible() and not any(method == "references.download" for method, _ in methods),
                          f"{alias} offers local registration and an explicit download on a fresh installation")
                assemblies.select_option("custom")
                picker.paths = [Path(selection["reference"]["fasta"])]
                page.locator('[data-action="reference-register"][data-scope="igv"]').click()
                probe.wait("!!NewPatApp.state.igv.reference.fasta")
                check(page.locator("#igv-registered-fasta").input_value() != "" and
                      probe.evaluate("NewPatApp.state.igv.reference.fasta") == selection["reference"]["fasta"],
                      "The registered local genome opens in IGV with the exact selected path")
                start_new_experiment(page)
                page.locator("#new-reference-assembly").select_option("custom")
                probe.wait("!!NewPatApp.state.draft.reference_id")
                check(probe.evaluate("NewPatApp.state.draft.reference") == selection["reference"]["fasta"],
                      "A local FASTA registered in IGV can be selected in a new experiment")
                name = page.locator("#experiment-name")
                name.fill("Unfinished <study>")
                check(page.locator("#draft-name-summary").inner_text() == name.input_value()
                      and name.evaluate("field => field === document.activeElement"),
                      "Editing the experiment name updates the sidebar without replacing the input")
                page.locator('nav [data-view="igv"]').click()
                page.locator("#igv-reference-assembly").select_option("file")
                open_viewer = page.locator('[data-action="igv-load"]')
                expect(open_viewer).to_be_disabled()
                picker.paths = [Path(selection["reference"]["fasta"])]
                page.locator('[data-action="choose-path"][data-key="igv-reference.fasta"]').click()
                expect(open_viewer).to_be_enabled()
                check(probe.evaluate("NewPatApp.state.igv.reference.fasta") == selection["reference"]["fasta"],
                      "A confirmed FASTA can open without an alignment track")
                page.locator('[data-action="igv-add-track"]').click()
                expect(open_viewer).to_be_disabled()
                picker.paths = [Path(selection["tracks"][0]["path"])]
                picker_opened, release_picker = Event(), Event()
                def delayed_track_choice(*_args):
                    picker_opened.set()
                    if not release_picker.wait(timeout=15):
                        raise TimeoutError("The test did not release the alignment picker")
                    return picker.paths
                with patch.object(picker, "pick_files", side_effect=delayed_track_choice):
                    try:
                        page.locator('[data-action="choose-path"][data-key="igv-track.0.path"]').click()
                        check(picker_opened.wait(timeout=10) and open_viewer.is_disabled(),
                              "A pending alignment choice keeps Open disabled until the BAM is confirmed")
                    finally:
                        release_picker.set()
                expect(page.locator(".igv-track .file-field input").first).to_have_value(selection["tracks"][0]["path"])
                expect(open_viewer).to_be_enabled()
                resources_url = app.server.base_url + "resources/*"
                def reject_resource(route):
                    simulated_conflicts.add(route.request.url)
                    route.fulfill(status=409, body="Reference identity changed")
                page.route(resources_url, reject_resource)
                try:
                    open_viewer.click()
                    error = page.locator("#igv-container").get_by_text("HTTP 409", exact=False)
                    error.wait_for(state="visible")
                    check(bool(simulated_conflicts) and app.server.token not in error.inner_text() and
                          page.locator("#igv-container").get_by_text("Select Tracks", exact=True).count() == 0,
                          "An interrupted local FAI load leaves a visible error without a stale renderer or private URL")
                finally:
                    page.unroute(resources_url)
                page.locator('[data-action="igv-load"]').click()
                probe.wait("window.NewPatApp.state.igv.loaded")
                discovered = probe.evaluate("({reference:NewPatApp.state.igv.reference,tracks:NewPatApp.state.igv.tracks})")
                check(discovered["reference"]["index"] == selection["reference"]["index"] and
                      discovered["tracks"][0]["path"] == selection["tracks"][0]["path"] and
                      discovered["tracks"][0]["index"] == "",
                      "The viewer keeps the selected FASTA index and opens the complete BAM independently of its sidecar")
                check(page.locator('#igv-chromosome').input_value() == "all", "Initial custom navigation shows whole-genome overview")
                check(probe.evaluate("() => {const root=document.querySelector('#igv-container').firstElementChild?.shadowRoot;const location=root?.querySelector('.igv-navbar-genomic-location'),zoom=root?.querySelector('[class^=igv-zoom-widget]');return !!location&&!!zoom&&[location,zoom].every(n=>getComputedStyle(n).display==='none')}"), "Duplicate native locus controls are hidden")
                check(page.get_by_text("Select Tracks", exact=True).is_visible(), "IGV track display tools remain available")
                page.locator('#igv-chromosome').select_option('1')
                probe.wait("NewPatIGV.getNavigation().chromosome==='1'")
                page.locator('#igv-locus').fill(selection["locus"])
                page.locator('[data-action="igv-search"]').click()
                probe.wait("NewPatIGV.getNavigation().start===80&&NewPatIGV.getNavigation().end===260")
                probe.wait("(" + READS + ")()?.reads.length===20")
                observed = probe.evaluate(READS)
                expected = json.loads((directory / "data/fixture.json").read_text())["expected_reads"]
                check(sorted(observed["reads"], key=lambda read: read["name"]) == expected, "Bundled IGV decodes all twenty expected alignments with exact names, positions and lengths")
                check(observed["canvas"] and observed["colouredPixels"] > 100, "Alignment viewport paints nonempty graphical content")
                evidence["alignment_evidence"] = observed
                covered = probe.evaluate("NewPatIGV.getNavigation()")
                page.locator('[data-action="igv-zoom-in"]').click()
                probe.wait("NewPatIGV.getNavigation().end-NewPatIGV.getNavigation().start<180")
                check(page.locator('#igv-locus').input_value() == probe.evaluate("NewPatIGV.getNavigation().locus"), "Zoom synchronizes the visible location field")
                page.locator('[data-action="igv-back"]').click()
                probe.wait("NewPatIGV.getNavigation().start===80&&NewPatIGV.getNavigation().end===260")
                check(page.locator('#igv-locus').input_value() == covered["locus"], "Previous-region control restores the covered interval")
                before_invalid = probe.evaluate("NewPatIGV.getNavigation().locus")
                page.locator('#igv-locus').fill('23')
                page.locator('[data-action="igv-search"]').click()
                probe.wait("document.querySelector('#toast').textContent.includes('regione non è disponibile')")
                check(probe.evaluate("NewPatIGV.getNavigation().locus") == before_invalid, "Invalid chromosome 23 gives a clear error without moving the viewer")
                page.locator('[data-action="igv-all"]').click()
                probe.wait("NewPatIGV.getNavigation().wholeGenome")
                check(page.locator('#igv-locus').input_value() == 'all', "Whole-genome button restores and synchronizes overview")
                page.locator('[data-action="igv-back"]').click()
                probe.wait("NewPatIGV.getNavigation().start===80")
                probe.wait("!document.querySelector('#toast').classList.contains('visible')&&Number(getComputedStyle(document.querySelector('#toast')).opacity)===0")
                igv = report_path.parent / "igv-alignments.png"
                page.screenshot(path=str(igv), full_page=True)
                evidence["screenshots"].append(igv.name)

                page.locator('[data-action="navigate"][data-view="archive"]').click()
                page.locator('[data-action="open-run"][data-id="cpi-curve-ui-fixture"]').click()
                expected = "0,602"
                preview = page.locator('.outcome-preview[data-outcome="prenatal_cpi"]')
                check(preview.locator("[data-outcome-value]").inner_text() == expected,
                      "cpi overview shows the recorded summary with its original precision")
                page.locator('[role="tab"][data-action="result-module"][data-module="cpi|DNP"]').click()
                page.wait_for_selector('.interactive-curve .curve-point')
                panel = page.locator('.outcome-panel[data-outcome="prenatal_cpi"]')
                check(panel.locator('[data-outcome-value]').inner_text() == expected,
                      "cpi selected family shows the same index as the overview")
                check("Tra i limiti" in panel.locator('[data-band="between"]').inner_text(),
                      "Prenatal index uses the recorded guides for this family")
                page.get_by_role("radio", name="Italiano", exact=True).press("ArrowRight")
                value_selector = '.outcome-panel [data-outcome-value]'
                probe.wait(f"document.querySelector('{value_selector}')?.textContent==='{expected.replace(',', '.')}'")
                expected_label = "log₁₀(CPI) at the median fetal read threshold"
                check(panel.locator(".outcome-label").inner_text() == expected_label,
                      "cpi English summary reloads the same family, metric and numeric result")
                page.get_by_role("radio", name="English", exact=True).press("ArrowLeft")
                probe.wait(f"document.querySelector('{value_selector}')?.textContent==='{expected}'")
                curve_id = probe.evaluate("NewPatApp.state.curves[0].file.id")
                curve_selector = f'.results-body [data-action="curve-mode"][data-id="{curve_id}"]'
                check(page.locator('.interactive-curve').count() == 1
                      and page.locator(curve_selector + '[data-mode="combined"][aria-pressed="true"]').is_visible(),
                      "Prenatal CPI initially displays the combined series")
                page.locator(curve_selector + '[data-mode="separate"]').click()
                check(page.locator('.interactive-curve').count() == 2,
                      "Prenatal CPI renders separate CPI and site-count panels from recorded rows")
                chart = page.locator('.interactive-curve').first
                tooltip = chart.locator('.curve-tooltip')
                chart.locator('.curve-hit-dot').first.hover()
                probe.wait("!document.querySelector('.curve-tooltip').hidden")
                check(tooltip.locator('[data-curve-value="log_CPI"]').inner_text() == "-3.123456789012345",
                      "Prenatal CPI mouse hover exposes original precision in an HTML tooltip")
                chart.locator('.curve-point').first.focus()
                page.keyboard.press('ArrowRight')
                check(probe.evaluate("document.activeElement.dataset.curvePoint") == "1",
                      "Prenatal CPI arrow navigation focuses the next recorded point")
                check(chart.locator('.curve-point[tabindex="0"]').count() == 1
                      and chart.locator('.curve-point.selected[tabindex="0"]:focus').count() == 1,
                      "The highlighted CPI point is the only keyboard tab stop in its plot")
                check(tooltip.locator('[data-curve-value="log_CPI"]').inner_text() == "0",
                      "Prenatal CPI keyboard detail preserves the next original value")
                page.keyboard.press('Escape')
                check(tooltip.is_hidden(), "Prenatal CPI Escape dismisses the chart detail")
                chart.locator('.curve-point').first.focus()
                check(page.locator('.results-body [data-action="export-file"]').count() > 0,
                      "Prenatal CPI original file exports remain available")
                page.locator(curve_selector + '[data-mode="combined"]').click()
                check(page.locator('.interactive-curve').count() == 1,
                      "Prenatal CPI combined view overlays the three recorded series")
                combined_chart = page.locator('.interactive-curve').first
                check(combined_chart.locator('.curve-median').evaluate("""line =>
                    getComputedStyle(line).stroke === 'rgb(193, 36, 40)' &&
                    line.getAttribute('x1') === line.getAttribute('x2') &&
                    line.getAttribute('x1') === document.querySelector('[data-curve-point="2"] .curve-dot').getAttribute('cx')
                """), "The red prenatal guide marks the recorded median read count, independent of fetal percentage")
                check(combined_chart.locator('.curve-right-label').text_content().strip() == "Conteggi dei siti",
                      "Prenatal CPI combined view explicitly labels its site-count axis")
                series_keys = probe.evaluate("[...new Set([...document.querySelectorAll('.interactive-curve [data-curve-series]')].map(node=>node.dataset.curveSeries))].sort()")
                expected_keys = sorted(["log_CPI", "NotMismatch", "Mismatch"])
                check(series_keys == expected_keys, "Prenatal CPI combined view uses exactly the black, green and orange source series")
                at_rest = combined_chart.locator('.curve-point:not(.selected):not(:focus) .curve-dot')
                solid_markers = at_rest.evaluate_all(
                    """dots => dots.length > 0 && dots.every(dot => {
                        const {fill, stroke} = getComputedStyle(dot);
                        return fill !== 'none' && (stroke === 'none' || stroke === fill);
                    })""")
                check(solid_markers, "Prenatal CPI unselected markers keep their series color to the edge")
                combined_chart.locator('.curve-hit-dot').first.hover()
                probe.wait("!document.querySelector('.curve-tooltip').hidden")
                combined_tooltip = combined_chart.locator('.curve-tooltip')
                check(combined_tooltip.locator('[data-curve-value="log_CPI"]').inner_text() == "-3.123456789012345",
                      "Prenatal CPI combined hover preserves the negative original log CPI")
                combined_chart.locator('.curve-point').first.focus()
                page.keyboard.press('ArrowRight')
                check(combined_tooltip.locator('[data-curve-value="log_CPI"]').inner_text() == "0",
                      "Prenatal CPI combined keyboard navigation retains exact values")
                # The pointer is still over the first point. Scroll the chart away and
                # back without moving the mouse, allowing the browser to deliver its
                # boundary events before checking the selected row and its detail.
                scrolled = page.evaluate("""async () => {
                    const paint = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                    const start = scrollY;
                    window.scrollBy({top: start >= 52 ? -52 : 52, behavior: 'instant'});
                    await paint();
                    const moved = scrollY !== start;
                    window.scrollTo({top: start, behavior: 'instant'});
                    await paint();
                    return moved && scrollY === start;
                }""")
                check(scrolled and combined_tooltip.is_visible()
                      and combined_chart.locator('.selected:focus[data-curve-point="1"][tabindex="0"]').count() == 1
                      and combined_tooltip.locator('[data-curve-value="log_CPI"]').inner_text() == "0",
                      "Scrolling under a stationary pointer preserves the focused CPI point and its original value")
                combined_image = report_path.parent / "cpi-combined-curve.png"
                page.screenshot(path=str(combined_image), full_page=True)
                evidence["screenshots"].append(combined_image.name)
                page.locator(curve_selector + '[data-mode="separate"]').click()
                check(page.locator('.interactive-curve').count() == 2,
                      "Prenatal CPI separate views remain available after combined inspection")
                page.locator('.interactive-curve').first.locator('.curve-point').first.focus()
                chart_image = report_path.parent / "cpi-interactive-curve.png"
                page.screenshot(path=str(chart_image), full_page=True)
                evidence["screenshots"].append(chart_image.name)
                verify_chart_export(page, browser, picker, directory, check)

                page.locator('[data-action="navigate"][data-view="archive"]').click()
                page.locator('[data-action="open-run"][data-id="cpin-scalar-ui-fixture"]').click()
                preview = page.locator('.outcome-preview[data-outcome="postnatal_cpi"]')
                check(preview.locator("[data-outcome-value]").inner_text() == "10", "Trio overview shows its recorded scalar CPI")
                source = verify_result_reports(page, picker, report_path.parent, evidence, check)
                page.get_by_role("tab", name="CPI postnatale", exact=True).click()
                site_rows = page.locator(".result-table tbody tr")
                site_rows.nth(1).get_by_role("cell", name="Filtro di qualità non superato", exact=True).wait_for()
                if source is not None:
                    entry = page.locator("#result-entry option:checked").text_content()
                    check("Esperimenti e risultati" in source and "CPI postnatale" in source and entry in source
                          and "Summary_Postnatal_CPI.txt" not in source and "Riferimento risultato" not in source,
                          "Data sources identifies the actual archive tab and family option in operator language")
                panel = page.locator('.outcome-panel[data-outcome="postnatal_cpi"]')
                check(panel.locator('[data-outcome-value]').inner_text() == "10",
                      "Selected trio shows its raw CPI even when the log index is on a guide")
                check(panel.locator('[data-band="at_upper"]').is_visible(),
                      "Postnatal log index equals the recorded upper guide for this experiment")
                check(site_rows.count() == 45 and site_rows.first.get_by_role("cell", name="Ammissibile", exact=True).is_visible()
                      and page.locator('.interactive-curve, [data-action="export-curve"]').count() == 0,
                      "New postnatal output displays sites without a threshold curve or chart export")
                check(probe.evaluate("NewPatApp.state.table.rows.map(r=>r.Status)") == ["eligible", "quality_filter"] + ["eligible"] * 43,
                      "Displayed site audit preserves the included site and exclusion reason")
                scalar_image = report_path.parent / "postnatal-trio-scalar.png"
                page.screenshot(path=str(scalar_image), full_page=True)
                evidence["screenshots"].append(scalar_image.name)

                page.locator('[data-action="navigate"][data-view="archive"]').click()
                page.locator('[data-action="open-run"][data-id="archived-ui-fixture"]').click()
                page.wait_for_selector('[data-action="reuse-run"]')
                page.locator('[data-tab="parameters"]').click()
                page.locator('[data-action="phase-resources"]').click()
                details = page.locator('[role="dialog"] .phase-resources')
                cells = details.locator("tbody tr").first
                cells.wait_for()
                check(cells.locator("td").nth(1).inner_text() == "2"
                      and cells.locator("td").nth(2).inner_text().startswith("1")
                      and "memoria" in cells.inner_text() and "4 CPU" in page.locator('[role="dialog"]').inner_text(),
                      "Archived resource details distinguish grants, reasons and observed samtools activity")
                page.locator('[role="dialog"] [data-action="close-modal"]').click()
                page.locator('[data-tab="results"]').click()
                page.locator('[role="tab"][data-module="dnp-call|DNP"]').click()
                check(page.locator('.outcome-panel [data-outcome-value]').inner_text() == "Analisi incompleta",
                      "An interrupted call with a partial site table does not appear complete")
                check(page.locator('.result-table .locus-genotype').inner_text() == "0/1",
                      "The recorded heterozygous genotype remains visible at the individual locus")
                page.locator('.page-heading [data-action="run-igv"]').click()
                probe.wait("NewPatApp.state.view==='igv'&&NewPatApp.state.igv.loaded")
                archived_track, = probe.evaluate("NewPatApp.state.igv.loadedSources.tracks")
                check(archived_track["name"] == "Synthetic" and
                      archived_track["archive_input"]["sha256"] == hashlib.sha256(
                          Path(selection["tracks"][0]["path"]).read_bytes()).hexdigest(),
                      "IGV retains the recorded sample and alignment digest when opened from the archive")
                page.locator('#page-back').click()
                probe.wait("NewPatApp.state.view==='archive'&&NewPatApp.state.module==='dnp-call|DNP'")
                check(page.locator('#result-marker').input_value() == "dnp-call|DNP",
                      "Page Back from IGV restores the original experiment and marker module")
                page.locator('#page-back').click()
                probe.wait("NewPatApp.state.run?.id==='archived-ui-fixture'&&!NewPatApp.state.module")
                check(page.locator('.module-card h3').all_text_contents() == ["Conteggi e genotipi DNP"],
                      "Back from a module shows only the recorded caller in the result cards")
                page.locator('details:has([data-action="prepare-module"]) summary').first.click()
                page.locator('[data-action="prepare-module"][data-module="snp-call"]').click()
                page.locator('[data-action="confirm-archive-draft"]').wait_for()
                page.keyboard.press("Escape")
                check(probe.evaluate("NewPatApp.state.draft.name") == "Unfinished <study>"
                      and probe.evaluate("NewPatApp.state.draft.reference") == selection["reference"]["fasta"],
                      "Cancelling Prepare analysis keeps the edited name and registered reference")
                page.locator('[data-action="reuse-run"]').first.click()
                page.locator('[data-action="confirm-archive-draft"]').click()
                probe.wait("NewPatApp.state.view==='new'")
                reused = probe.evaluate("NewPatApp.state.draft")
                check(reused["samples"][0]["path"] == selection["tracks"][0]["path"] and reused["reference"] == selection["reference"]["fasta"], "Run again opens original recorded input selections")
                verify_wizard_errors(page, probe, service, Path(selection["tracks"][0]["path"]), check)
                verify_single_start(page, probe, service, methods, check)
                page.locator('[data-action="navigate"][data-view="archive"]').click()
                page.locator('[data-action="remove-run"][data-id="archived-ui-fixture"]').click()
                check('file di input resteranno' in page.locator('[role="dialog"]').inner_text(), "Removal confirmation explains source and result preservation")
                page.locator('[data-action="confirm-remove-run"]').click()
                page.locator('[data-action="open-run"][data-id="archived-ui-fixture"]').wait_for(state="detached")
                check(archived.is_dir() and digest_files(preserved) == before, "Remove from list preserves every source, index, result and metadata byte")
                verify_grouped_reports(page, picker, report_path.parent, evidence, check)
                verify_report_igv_capture(page, app, check)
                verify_fetal_sex_form(page, probe, picker, check, directory)
                verify_fetal_sex_from_bam(page, probe, app, picker, check, directory, report_path.parent, evidence)
                verify_edits_during_replies(page, probe, app, check)
                verify_archive_pages(page, probe, service, methods, check)
                check(not evidence["external_requests"], "All browser resources and genomic byte ranges stay on the local service")
                check(not evidence["errors"], "No JavaScript exceptions or unexpected browser console errors")
                evidence["status"] = "passed"
                browser.close()
    except Exception as error:
        evidence["failure"] = str(error).replace(token, "[session]") if token else str(error)
        if page is not None:
            try:
                failure = report_path.parent / "failure.png"
                page.screenshot(path=str(failure), full_page=True, timeout=5000)
                evidence["screenshots"].append(failure.name)
            except Exception:
                pass
        raise
    finally:
        if token:
            evidence["errors"] = [error.replace(token, "[session]") for error in evidence["errors"]]
        write_json(report_path, evidence)
        print(json.dumps({"status": evidence["status"], "checks": len(evidence["checks"]), "report": str(report_path)}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=ROOT / "build/gui-interactions/report.json")
    parser.add_argument("--browser", default=None, help="System Chrome/Chromium executable")
    args = parser.parse_args()
    executable = args.browser or next((path for name in ("google-chrome", "chromium", "chromium-browser") if (path := shutil.which(name))), None)
    if not executable:
        parser.error("A system Chrome/Chromium executable is required")
    run_verification(args.report.resolve(), executable)


if __name__ == "__main__":
    main()
