"""Keyboard focus and replies arriving between keystrokes in the real desktop page."""
from contextlib import contextmanager
import json
import shutil
import time
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from newpat.desktop.app import DesktopApplication
from newpat.desktop.jobs import GuiRunner, JobManager
from test_gui_service import GuiRuntimeFixture


MAPQ = '[data-parameter="dnp-call|min_mapping_quality|draft"]'
SAMPLE = '[data-sample="0"]'
PREFERENCES_READY = '!document.querySelector("[data-action=save-preferences]").disabled'


def wait(page, condition):
    # wait_for_function uses eval, which the desktop CSP deliberately blocks.
    deadline = time.monotonic() + 8
    while not page.evaluate(condition):
        assert time.monotonic() < deadline, condition
        page.wait_for_timeout(30)


@pytest.fixture(scope="module")
def browser():
    playwright = pytest.importorskip("playwright.sync_api")
    executable = next((path for name in ("chromium", "google-chrome", "chromium-browser")
                       if (path := shutil.which(name))), None)
    if not executable:
        pytest.skip("System Chromium is required for GUI input checks")
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=executable, args=["--no-sandbox"])
        try:
            yield browser
        finally:
            browser.close()


def dry_run(prepared, job):
    runner = GuiRunner(prepared, job)
    runner.dry_run = True
    return runner


@pytest.fixture(params=["it", "en"])
def editor(browser, request):
    files = GuiRuntimeFixture()
    files.setUp()
    request.addfinalizer(files.doCleanups)
    jobs = JobManager(runner_factory=dry_run)
    service = files.service(jobs=jobs)
    service.ui_save({"language": request.param, "reduce_motion": True})
    app = DesktopApplication(service=service, host=SimpleNamespace(pick_files=Mock()))
    page = browser.new_page(viewport={"width": 1366, "height": 768})
    page.set_default_timeout(10000)
    request.addfinalizer(page.close)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    with app.server:
        page.goto(app.server.url)
        wait(page, "document.documentElement.dataset.newpatReady==='true'")
        yield SimpleNamespace(page=page, app=app, files=files, service=service, jobs=jobs,
                              language=request.param)
    assert not errors


@contextmanager
def hold_reply(server, method):
    """Let the service finish, then withhold just its first matching response."""
    ready, release = Event(), Event()
    dispatch = server.dispatcher

    def delayed(name, params=None):
        try:
            return dispatch(name, params)
        finally:
            if name == method and not ready.is_set():
                ready.set()
                assert release.wait(20), method

    with patch.object(server, "dispatcher", delayed):
        try:
            yield ready
        finally:
            release.set()


def start_typing(page, field, prefix):
    field.select_text()
    page.keyboard.type(prefix)
    assert field.input_value() == prefix
    return field.element_handle()


def finish_typing(page, original, expected):
    assert original.evaluate("""el => [el === document.activeElement, el.value,
                                        el.selectionStart, el.selectionEnd]""") == [
        True, expected[:-1], len(expected) - 1, len(expected) - 1]
    page.keyboard.type(expected[-1])
    assert original.input_value() == expected


def open_draft(editor, name):
    page, files = editor.page, editor.files
    page.locator('nav [data-view="new"]').click()
    if page.locator('[data-action="new-experiment"]').count():
        page.locator('[data-action="new-experiment"]').click()
    page.locator("#experiment-name").fill(name)
    editor.app.host.pick_files.side_effect = [
        [files.reference], [files.dnp_panel], [files.root / "Plasma with spaces.bam"]]
    page.locator('[data-action="choose-path"][data-key="reference"]').click()
    wait(page, "!!NewPatApp.state.draft.reference")
    page.locator('[data-action="choose-path"][data-key="resource.DNP.panel"]').click()
    wait(page, "!!NewPatApp.state.draft.resources.DNP.panel")
    page.locator('[data-action="add-samples"]').click()
    page.locator(SAMPLE).wait_for()
    page.locator("#wizard-step-2").click()


def test_short_window_can_scroll_to_last_navigation_button(editor):
    page = editor.page
    page.set_viewport_size({"width": 853, "height": 480})
    page.locator('nav [data-view="new"]').click()
    page.locator(".sidebar").hover()
    page.mouse.wheel(0, 1000)
    wait(page, "document.querySelector('nav > button:last-of-type').getBoundingClientRect().bottom <= innerHeight")
    page.locator('nav [data-view="environment"]').click()
    wait(page, "NewPatApp.state.view === 'environment'")


def test_picker_and_plan_replies_restore_the_trigger_for_keyboard_users(editor):
    page, files = editor.page, editor.files
    page.locator('nav [data-view="new"]').click()
    page.locator("#experiment-name").fill("Keyboard")
    editor.app.host.pick_files.side_effect = [
        [files.reference], [files.dnp_panel], [files.root / "Plasma with spaces.bam"]]
    reference = '[data-action="choose-path"][data-key="reference"]'
    panel = '[data-action="choose-path"][data-key="resource.DNP.panel"]'
    add = '[data-action="add-samples"]'
    verify = '[data-action="validate-plan"]'
    for selector, ready in ((reference, "NewPatApp.state.draft.reference"),
                            (panel, "NewPatApp.state.draft.resources.DNP.panel"),
                            (add, "NewPatApp.state.draft.samples.length")):
        page.locator(selector).press("Enter")
        wait(page, ready)
        assert page.locator(selector).evaluate("button => button === document.activeElement")
    page.keyboard.press("Tab")
    assert page.locator(SAMPLE).evaluate("input => input === document.activeElement")
    page.locator("#wizard-step-3").press("Enter")
    for _ in range(2):
        page.locator(verify).press("Enter")
        wait(page, "!!NewPatApp.state.preview")
        assert page.locator(verify).evaluate("button => button === document.activeElement")


def test_shift_tab_keeps_parameters_below_the_sticky_toolbar(editor):
    page = editor.page
    page.set_viewport_size({"width": 1024, "height": 650})
    open_draft(editor, "Keyboard")
    page.locator('#wizard-step-2').press("Enter")
    for key, target in (("Tab", '[data-parameter="dnp-call|excluded_flags|draft"]'),
                        ("Shift+Tab", "#wizard-step-2")):
        for _ in range(50):
            page.keyboard.press(key)
            info = page.evaluate("""target => {
                const el = document.activeElement, rect = el.getBoundingClientRect();
                const bar = document.querySelector('.wizard-toolbar');
                return {id: el.id || el.dataset.parameter || el.dataset.action, reached: el.matches(target),
                        hidden: !bar.contains(el) && rect.top < bar.getBoundingClientRect().bottom - 1};
            }""", target)
            assert not info["hidden"], info
            if info["reached"]:
                break
        else:
            pytest.fail(f"{key} did not traverse the parameter controls")


@pytest.mark.parametrize("fresh", [False, True], ids=["same", "next"])
@pytest.mark.parametrize("field,expected", [(MAPQ, "34"), (SAMPLE, "New9")], ids=["mapq", "id"])
def test_profile_reply_preserves_active_draft(editor, fresh, field, expected):
    page = editor.page
    open_draft(editor, "A")
    page.locator(MAPQ).fill("19")
    page.locator('[data-action="new-profile"]').click()
    page.locator("#profile-name").fill("Saved")
    with hold_reply(editor.app.server, "preferences.save") as ready:
        page.locator('[data-action="save-profile"]').click()
        assert ready.wait(8)
        page.keyboard.press("Escape")
        if fresh:
            open_draft(editor, "B")
        if field == SAMPLE:
            page.locator("#wizard-step-0").click()
        original = start_typing(page, page.locator(field), expected[:-1])
    wait(page, "'Saved' in NewPatApp.state.baseline.parameter_profiles")
    finish_typing(page, original, expected)
    assert editor.service.preferences_get()["parameter_profiles"]["Saved"][
        "scientific_settings"]["dnp-call"]["min_mapping_quality"] == 19
    if field == MAPQ:
        assert page.locator('#parameter-profile option[value="Saved"]').count() == 1
    if fresh:
        assert not page.evaluate("NewPatApp.state.profileChoice")
    page.locator("#wizard-step-3").click()
    page.locator('[data-action="validate-plan"]').click()
    wait(page, "!!NewPatApp.state.preview")
    preview = page.evaluate("NewPatApp.state.preview")
    sample = preview["samples"][0]["biological_id"]
    mapq = preview["steps"][0]["parameters"]["scientific_settings"]["min_mapping_quality"]
    assert (mapq if field == MAPQ else sample) == (34 if field == MAPQ else "New9")
    assert page.locator(".review-block .review-list dd").nth(1).inner_text() == sample
    page.locator('[data-action="start-analysis"]').click()
    wait(page, "NewPatApp.state.view === 'activity'")
    job, = editor.jobs.list()
    record = editor.jobs.wait(job["id"], 12)
    assert record["status"] == "planned"
    path = editor.files.layout.runs_dir / record["run_id"] / "gui.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["draft"]["samples"][0]["id"] == sample
    assert saved["scientific_settings"]["dnp-call"]["min_mapping_quality"] == mapq


@pytest.mark.parametrize("method,expected", [("ui.save", "48"), ("resources.get", "49")])
def test_defaults_reply_preserves_active_edit(editor, method, expected):
    page = editor.page
    # Finish the initial automatic-limit read before holding the next one.
    page.evaluate("NewPatApp.navigate('settings')")
    if method == "ui.save":
        page.locator('[data-action="edit-defaults"]').click()
        field = page.locator(MAPQ.replace("|draft", "|defaults"))
        if editor.language == "en":
            # A translated label may no longer match the original search filter.
            page.locator("#catalog-search").fill("Minimum mapping quality")
        language = "en" if editor.language == "it" else "it"
        done = f"document.documentElement.lang === '{language}'"
        keys = ("scientific_settings", "dnp-call", "min_mapping_quality")
    else:
        page.locator("#defaults-resource-mode").select_option("manual")
        page.locator("#defaults-pids_limit").fill("512")
        field = page.locator("#defaults-dnp_block_loci")
        done = PREFERENCES_READY
        keys = ("execution", "dnp_block_loci")
    with hold_reply(editor.app.server, method) as ready:
        if method == "ui.save":
            page.locator('input[name="language"]:checked').press(
                "ArrowRight" if language == "en" else "ArrowLeft")
        else:
            page.locator('[data-action="save-preferences"]').click()
        assert ready.wait(8)
        original = start_typing(page, field, expected[:-1])
    wait(page, done)
    finish_typing(page, original, expected)
    page.locator('[data-action="save-preferences"]').click()
    wait(page, PREFERENCES_READY)
    stored = editor.service.preferences_get()
    page.locator('nav [data-view="new"]').click()
    draft = page.evaluate("NewPatApp.state.draft")
    for key in keys:
        stored, draft = stored[key], draft[key]
    assert stored == draft == int(expected)


def test_resource_reply_preserves_backward_selection(editor):
    page = editor.page
    page.evaluate("NewPatApp.navigate('settings')")
    page.locator("#defaults-resource-mode").select_option("manual")
    page.locator("#defaults-pids_limit").fill("512")
    with hold_reply(editor.app.server, "resources.get") as ready:
        page.locator('[data-action="save-preferences"]').click()
        assert ready.wait(8)
        original = start_typing(page, page.locator("#defaults-dnp_block_loci"), "46")
        # Reproduce Chromium 138 losing selection while retaining focus on move.
        original.evaluate("""el => {
            el.setSelectionRange(1, 2, 'backward');
            const move = Element.prototype.moveBefore;
            if (move) Element.prototype.moveBefore = function(node, ref) {
                move.call(this, node, ref);
                if (node === el) el.setSelectionRange(0, 0);
            };
        }""")
    wait(page, PREFERENCES_READY)
    assert original.evaluate("""el => [el === document.activeElement, el.selectionStart,
                                        el.selectionEnd, el.selectionDirection]""") == [
        True, 1, 2, "backward"]
    page.keyboard.type("9")
    assert original.input_value() == "49"
    page.locator('[data-action="save-preferences"]').click()
    wait(page, PREFERENCES_READY)
    assert editor.service.preferences_get()["execution"]["dnp_block_loci"] == 49


@pytest.mark.parametrize("valid", [True, False], ids=["saved", "rejected"])
def test_profile_reply_leaves_later_dialog_open(editor, valid):
    page = editor.page
    open_draft(editor, "A")
    page.locator(MAPQ).fill("19" if valid else "invalid")
    page.locator('[data-action="new-profile"]').click()
    name = page.locator("#profile-name")
    name.fill("First")
    with hold_reply(editor.app.server, "preferences.save") as ready:
        page.locator('[data-action="save-profile"]').click()
        assert ready.wait(8)
        page.keyboard.press("Escape")
        page.locator('[data-action="new-profile"]').click()
        name.fill("Next")
        name.evaluate("el => el.setSelectionRange(1, 3, 'backward')")
    page.locator("#toast.visible").wait_for()
    assert name.count() == 1 and not page.evaluate("NewPatApp.state.error")
    assert name.evaluate("""el => [el === document.activeElement, el.selectionStart,
                                    el.selectionEnd, el.selectionDirection]""") == [
        True, 1, 3, "backward"]
    page.keyboard.type("A")
    assert name.input_value() == "NAt"
    assert page.evaluate("'First' in NewPatApp.state.baseline.parameter_profiles") is valid


def test_overlapping_profile_saves_keep_both_choices(editor):
    page = editor.page
    open_draft(editor, "A")
    writes = []
    page.on("request", lambda req: writes.append(req) if req.method == "POST"
            and req.post_data_json["method"] == "preferences.save" else None)
    with hold_reply(editor.app.server, "preferences.save") as ready:
        for index, name in enumerate(("First", "Second")):
            page.locator(MAPQ).fill(str(19 + index))
            page.locator('[data-action="new-profile"]').click()
            page.locator("#profile-name").fill(name)
            # Retain both promises so either order of completion is observable.
            page.evaluate(f"window.save{index} = NewPatApp.action('save-profile', {{}}); true")
            if index == 0:
                assert ready.wait(8)
                page.keyboard.press("Escape")
        # If both writes were dispatched, return the newer response first.
        page.evaluate("new Promise(resolve => requestAnimationFrame(resolve))")
        if len(writes) == 2:
            page.evaluate("window.save1")
    page.evaluate("Promise.all([window.save0, window.save1])")
    stored = editor.service.preferences_get()["parameter_profiles"]
    assert page.evaluate("NewPatApp.state.baseline.parameter_profiles") == stored
    assert {name: profile["scientific_settings"]["dnp-call"]["min_mapping_quality"]
            for name, profile in stored.items()} == {"First": 19, "Second": 20}
    assert page.locator("#parameter-profile").input_value() == "Second"
