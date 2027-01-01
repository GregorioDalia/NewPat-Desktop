"""IGV loading and navigation must respect the current view and user edits."""
import json
import shutil
from pathlib import Path

import pytest

from newpat.desktop.app import DesktopApplication
from newpat.desktop.service import GuiService
from newpat.experiments.tracking import file_evidence
from newpat.paths import ProjectLayout
from newpat.preferences import PreferencesStore
from test_gui_igv import create_alignment_fixture


@pytest.fixture
def viewer(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chromium = next((exe for name in ("chromium", "google-chrome", "chromium-browser")
                     if (exe := shutil.which(name))), None)
    if not chromium:
        pytest.skip("System Chromium is required for IGV")
    selection = create_alignment_fixture(tmp_path / "input")
    layout = ProjectLayout.discover(runs_dir=tmp_path / "runs", data_dir=tmp_path / "data")
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "settings"))
    app = DesktopApplication(host=object(), service=service)
    with app.server, playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chromium, args=["--no-sandbox"])
        page = browser.new_page(permissions=["clipboard-read", "clipboard-write"])
        page.goto(app.server.url)
        playwright.expect(page.locator("html")).to_have_attribute("data-newpat-ready", "true")
        page.evaluate("""async selection => {
            await NewPatApp.navigate('igv');
            Object.assign(NewPatApp.state.igv, selection, {locus: 'all'});
            await NewPatApp.action('igv-load', {});
            const adapter = NewPatIGV;
            window.requests = [];
            window.NewPatIGV = {...adapter, search(value) {
                requests.push(value);
                return window.searchDone = adapter.search(value);
            }};
        }""", selection)
        yield page
        browser.close()


@pytest.mark.parametrize("delayed", [False, True], ids=["normal", "late"])
@pytest.mark.parametrize("paste", [False, True], ids=["typing", "paste"])
def test_chromosome_reply_preserves_locus_edit(viewer, delayed, paste):
    page = viewer
    field = page.locator("#igv-locus")
    go = page.locator('[data-action="igv-search"]')
    held = []
    if delayed:
        # Keep a real track request pending until the edit is in progress.
        page.route("**/resources/**", held.append, times=1)
    page.locator("#igv-chromosome").select_option("1")
    if not delayed:
        page.evaluate("window.searchDone")

    field.select_text()
    if paste:
        page.evaluate("navigator.clipboard.writeText('1:10-800')")
        page.keyboard.press("ControlOrMeta+v")
        assert field.input_value() == "1:10-800"
        # A reply between Tab and the button activation must also preserve the draft.
        page.keyboard.press("Tab")
    else:
        page.keyboard.type("1:10-80")
    if delayed:
        assert len(held) == 1
        held[0].continue_()
        page.evaluate("window.searchDone")

    assert page.evaluate("NewPatIGV.getNavigation().locus") == "1:1-1000"
    if paste:
        assert go.evaluate("el => el === document.activeElement")
    else:
        assert field.evaluate("el => el === document.activeElement")
        assert field.evaluate("el => [el.selectionStart, el.selectionEnd]") == [7, 7]
        page.keyboard.press("0")
    assert field.input_value() == "1:10-800"
    if paste:
        go.click()
    else:
        page.keyboard.press("Enter")
    assert page.evaluate("window.requests") == ["1", "1:10-800"]
    page.evaluate("window.searchDone")
    nav = page.evaluate("NewPatIGV.getNavigation()")
    assert (nav["chromosome"], nav["start"], nav["end"]) == ("1", 10, 800)
    assert field.input_value() == page.evaluate("NewPatApp.state.igv.locus") == "1:10-800"


def test_search_reply_preserves_next_edit_until_escape(viewer):
    field = viewer.locator("#igv-locus")
    held = []
    viewer.route("**/resources/**", held.append, times=1)
    field.fill("1:140-290")
    field.press("Enter")
    field.fill("1:80-260")
    assert len(held) == 1
    held[0].continue_()
    viewer.evaluate("window.searchDone")
    assert field.input_value() == "1:80-260"
    field.press("Escape")
    assert field.input_value() == viewer.evaluate("NewPatIGV.getNavigation().locus") == "1:140-290"
    assert viewer.evaluate("window.requests") == ["1:140-290"]


def hold_request(page, method):
    """Keep the first matching request pending without altering its payload."""
    held, calls = [], []

    def intercept(route):
        name = route.request.post_data_json["method"]
        calls.append(name)
        if name == method and not held:
            held.append(route)
        else:
            route.continue_()

    page.route("**/api", intercept)
    return held, calls


def test_reload_locks_sources_through_prepare_and_mount(viewer):
    from playwright.sync_api import expect

    held, calls = hold_request(viewer, "igv.prepare")
    resources = []
    viewer.route("**/resources/**", resources.append, times=1)
    summary = viewer.locator("details.igv-sources > summary")
    load = viewer.locator('[data-action="igv-load"]')
    remove = viewer.locator('[data-action="igv-remove-track"]')
    summary.click()
    load.click()
    expect(load).to_be_disabled()
    expect(remove).to_be_disabled()
    expect(viewer.locator("#track-name-0")).to_be_disabled()
    expect(viewer.locator("#igv-reference-assembly")).to_be_disabled()
    # Even a repeated command cannot start another RPC after the button is replaced.
    viewer.evaluate("NewPatApp.action('igv-load', {})")
    assert calls.count("igv.prepare") == 1
    with viewer.expect_request("**/resources/**"):
        held[0].continue_()
    # Re-render in another language while IGV owns a partially mounted shadow root.
    viewer.locator('.language-picker label[lang="en"]').click()
    expect(viewer.locator("html")).to_have_attribute("lang", "en")
    expect(remove).to_be_disabled()
    resources[0].continue_()
    expect(viewer.get_by_text("Select Tracks", exact=True)).to_be_visible()
    # IGV can show its toolbar before NewPat finishes mounting and closes the sources panel.
    expect(load).to_be_enabled()
    summary.click()
    expect(remove).to_be_visible()
    remove.click()
    expect(viewer.locator(".igv-track")).to_have_count(0)
    assert calls.count("igv.prepare") == 1


def test_failed_reload_can_be_retried(viewer):
    from playwright.sync_api import expect

    held, calls = hold_request(viewer, "igv.prepare")
    viewer.locator("details.igv-sources > summary").click()
    load = viewer.locator('[data-action="igv-load"]')
    load.click()
    expect(load).to_be_disabled()
    held[0].abort()
    expect(viewer.locator('#igv-container [role="alert"]')).to_be_visible()
    expect(load).to_be_enabled()
    load.click()
    expect(viewer.get_by_text("Select Tracks", exact=True)).to_be_visible()
    assert calls.count("igv.prepare") == 2


@pytest.mark.parametrize("stage", ["run.igv", "references.list", "igv.prepare"])
def test_leaving_archive_viewer_during_load_keeps_home(viewer, tmp_path, stage):
    from playwright.sync_api import expect

    sources = viewer.evaluate("NewPatApp.state.igv.loadedSources")
    bam = sources["tracks"][0]["path"]
    run = tmp_path / "runs" / "example"
    run.mkdir(parents=True)
    (run / "run.json").write_text(json.dumps({
        "schema_version": 1, "workflow": "dnp-call", "status": "interrupted",
        "inputs": [file_evidence(Path(bam))],
        "parameters": {"marker_type": "DNP", "sample_mapping": [
            {"sample_id": "Synthetic", "original_path": bam},
        ]},
    }), encoding="utf-8")
    (run / "gui.json").write_text(json.dumps({"schema_version": 1, "draft": {
        "reference": sources["reference"]["fasta"],
        "samples": [{"id": "Synthetic", "kind": "bam", "path": bam}],
    }}), encoding="utf-8")
    viewer.locator('nav [data-view="archive"]').click()
    viewer.locator('[data-action="open-run"][data-id="example"]').click()
    held, calls = hold_request(viewer, stage)
    with viewer.expect_request(lambda r: r.method == "POST" and r.post_data_json["method"] == stage):
        viewer.locator('.page-heading [data-action="run-igv"]').click()
    if stage != "run.igv":
        expect(viewer.locator('[data-action="igv-load"]')).to_be_disabled()
    viewer.locator('nav [data-view="home"]').click()
    expect(viewer.locator("#igv-container")).to_have_count(0)
    if stage == "references.list":
        held[0].continue_()
    else:
        held[0].abort()
    expect(viewer.locator("#operation-indicator")).to_have_text("")
    assert viewer.evaluate("NewPatApp.state.view") == "home"
    assert viewer.locator("#toast").text_content() == ""
    assert calls.count("igv.prepare") == int(stage == "igv.prepare")
    viewer.locator('nav [data-view="igv"]').click()
    expect(viewer.locator('[data-action="igv-load"]')).to_be_enabled()
