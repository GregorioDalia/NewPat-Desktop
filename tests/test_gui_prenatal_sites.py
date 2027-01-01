"""A prenatal HOM detail table and its HET original refer to the same selection."""
import pytest

from newpat.desktop.app import DesktopApplication
from newpat.desktop.service import GuiService
from newpat.paths import ProjectLayout
from newpat.preferences import PreferencesStore
from test_gui_preference_edits import browser
from test_gui_results import artifact, make_run, table, validation


def prenatal_archive(root):
    run = make_run(root, "cpi")
    pair = "MotherM-FatherF_DNPs"
    panels = ("Full", "First", "Missing", "Ambiguous")
    table(run / "output/Summary_FetalFraction_CPI.csv",
          ["Pair", "Cutoff", "Median_fetal_fraction_percent", "CPI_medianFF"],
          [[pair, panel, "8", "0.301"] for panel in panels])
    sites = []
    for index, panel in enumerate(panels, 1):
        kinds = ["HOM"]
        if panel != "Missing":
            kinds.append("HET")
        if panel == "Ambiguous":
            kinds.append("other_HET")
        for kind in kinds:
            path = f"output/{pair}_panel_{index}_{kind}_child_sites.txt"
            rows = [] if kind == "HOM" and panel == "Full" else [["chr1", 10 * index]]
            table(run / path, ["chr", "pos1"], rows)
            sites.append(artifact(run, path, cutoff=panel))
    validation(run, "cpi", {"cpi-pairs": [{"pair": "M:F", "native_pair": pair, "sites": sites}]})


@pytest.mark.parametrize(("language", "empty", "filtered", "originals"), [
    ("it", "Nessun sito HOM", "Nessun sito corrisponde ai filtri.", "Grafici e file originali"),
    ("en", "No HOM sites", "No sites match these filters.", "Original plots and files"),
])
def test_prenatal_site_details(browser, tmp_path, language, empty, filtered, originals):
    layout = ProjectLayout.discover(runs_dir=tmp_path / "runs", data_dir=tmp_path / "data")
    prenatal_archive(layout.runs_dir)
    service = GuiService(layout, preferences_store=PreferencesStore(tmp_path / "settings"))
    service.ui_save({"language": language, "reduce_motion": True})
    app = DesktopApplication(host=object(), service=service)
    with app.server, browser.new_page() as page:
        page.set_default_timeout(6000)
        page.goto(app.server.url)
        page.locator('html[data-newpat-ready="true"]').wait_for()
        page.locator('nav [data-view="archive"]').click()
        page.locator('[data-action="open-run"]').first.click()
        page.locator('.module-tabs [data-module="cpi|DNP"]').click()
        page.locator('main .section-title h3', has_text="HOM").wait_for()
        page.get_by_text(empty).wait_for()
        assert not page.locator("#site-search").count()
        assert not page.get_by_text(filtered).count()
        assert originals in page.locator("main .help", has_text="HET").inner_text()

        for index, position in enumerate(("10", "20")):
            if index:
                page.locator("#result-entry").select_option(str(index))
                page.locator("#site-search").wait_for()
            page.get_by_role("button", name="HET").click()
            page.locator('[role="dialog"] td', has_text=position).wait_for()
            page.keyboard.press("Escape")

        search = page.locator("#site-search")
        search.fill("chr9")
        page.get_by_text(filtered).wait_for()
        assert not page.get_by_text(empty).count()
        search.clear()
        page.locator("main .result-table tbody td", has_text="chr1").wait_for()

        # Never guess which original to open when the binding is incomplete.
        for index, position in ((2, "30"), (3, "40")):
            page.locator("#result-entry").select_option(str(index))
            page.locator("main .result-table tbody td", has_text=position).wait_for()
            assert not page.get_by_role("button", name="HET").count()
