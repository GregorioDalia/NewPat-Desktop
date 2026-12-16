"""An IGV navigation reply must not replace a region still being edited."""
import shutil

import pytest

from newpat.desktop.app import DesktopApplication
from newpat.desktop.service import GuiService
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
