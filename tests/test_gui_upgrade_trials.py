"""Drive the source GUI up to the installation boundary with offline release data."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.request import Request

import pytest

from newpat.desktop.app import DesktopApplication
from newpat.desktop.service import GuiService
from newpat.errors import DesktopMessageError
from newpat.paths import ProjectLayout
from newpat.preferences import Preferences, PreferencesStore
from newpat.update_handoff import begin_update
from newpat.updates import API, WEB
from test_updates import Response


ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux Chromium source GUI")
MESSAGES = {
    "available": {"it": "È disponibile un aggiornamento.", "en": "An update is available."},
    "download_failed": {"it": "non riusciti", "en": "could not be downloaded"},
    "verified": {"it": "scaricato e verificato", "en": "downloaded and verified"},
    "incomplete": {"it": "incompleto", "en": "could not be completed"},
}


class TrialHistory:
    """Keep the staged metadata and files. Add old pages and two recoverable faults."""

    def __init__(self, transport, count):
        self.transport = transport
        self.overlap = False
        self.package_url = None
        self.downloads = 0
        pages = f"{API}/releases?per_page=100&page="
        with transport(Request(pages + "1"), timeout=5) as response:
            target, = json.load(response)
        releases = [
            dict(target, id=n, tag_name=f"v0.9.{n}",
                 html_url=f"{WEB}/releases/tag/v0.9.{n}", assets=[])
            for n in range(1, count)
        ]
        releases.append(dict(target, id=count))
        # A full final page requires one extra, empty response.
        self.pages = {
            pages + str(offset // 100 + 1): json.dumps(releases[offset:offset + 100]).encode()
            for offset in range(0, count + 1, 100)
        }
        for offset in range(100, count + 1, 100):
            self.pages[f"{API}/releases?per_page=1&page={offset}"] = json.dumps([releases[offset - 1]]).encode()
        self.fourth_page = pages + "4"
        # A new item at the head shifts the last item on page three onto page four.
        self.shifted_page = json.dumps(releases[299:399]).encode()

    def __call__(self, request, *, timeout):
        url = request.full_url
        if self.overlap and url == self.fourth_page:
            return Response(self.shifted_page, url)
        if url in self.pages:
            return Response(self.pages[url], url)
        response = self.transport(request, timeout=timeout)
        if url == self.package_url:
            self.downloads += 1
            if self.downloads == 1:
                with response:
                    return Response(b"!" * len(response.read()), url, response.headers)
        return response


def staged_catalogue(tmp_path, channel, version, count, monkeypatch):
    with monkeypatch.context() as imports:
        imports.syspath_prepend(str(ROOT / ".github/scripts"))
        from test_upgrade_trial import staged_trial
        from upgrade_trial import TrialTransport

    directory = staged_trial(tmp_path, channel, version)
    digest = hashlib.sha256((directory / "trial.json").read_bytes()).hexdigest()
    transport = TrialTransport(directory, digest, current_version="1.0.0", source_commit="a" * 40)
    return TrialHistory(transport, count)


@pytest.fixture(scope="module")
def chromium():
    executable = next((path for name in ("google-chrome", "chromium", "chromium-browser")
                       if (path := shutil.which(name))), None)
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.importorskip("playwright.sync_api")
        if not executable:
            pytest.skip("Install Chromium or Chrome for GUI upgrade trials")
    from playwright.sync_api import sync_playwright

    assert executable, "Linux CI requires Chromium or Chrome"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=executable, headless=True,
                                             args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def page(chromium):
    page = chromium.new_page(viewport={"width": 1280, "height": 800})
    page.set_default_timeout(10000)
    try:
        yield page
    finally:
        page.close()


@pytest.fixture
def upgrade_session(page, tmp_path, monkeypatch, channel, version, count, platform, language, request):
    network = staged_catalogue(tmp_path, channel, version, count, monkeypatch)
    cache = tmp_path / "cache"
    install = Mock(side_effect=AssertionError("Unexpected installation"))
    detected = "windows-x86_64" if platform.startswith("windows-") else platform
    monkeypatch.setattr("newpat.desktop.service.__version__", "1.0.0")
    live = Mock(side_effect=AssertionError("Live updater"))
    monkeypatch.setattr("newpat.updates.build_opener", live)
    monkeypatch.setattr("newpat.updates.detect_platform", lambda: detected)
    monkeypatch.setattr("newpat.update_handoff.windows_installation_platform",
                        lambda root: platform)
    monkeypatch.setattr("newpat.update_handoff.update_cache_directory", lambda root: cache)
    monkeypatch.setattr("newpat.update_handoff.begin_update", install)

    preferences = PreferencesStore(tmp_path / "settings/preferences.json")
    preferences.save(Preferences(update_channel=channel))
    layout = ProjectLayout(ROOT, tmp_path, tmp_path / "data", tmp_path / "runs",
                           ROOT / "compose.yaml")
    service = GuiService(layout, preferences_store=preferences, update_opener=network)
    request.addfinalizer(service.release_handoff)
    service.ui_save({"language": language, "reduce_motion": True})
    host = SimpleNamespace(pick_files=Mock(return_value=[tmp_path / "sample.bam"]))
    app = DesktopApplication(service=service, host=host)
    errors = []

    def local_only(route):
        if route.request.url.startswith(app.server.origin + "/"):
            return route.continue_()
        errors.append(route.request.url)
        route.abort()

    page.route("**/*", local_only)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    with app.server:
        page.goto(app.server.url)
        page.locator("html[data-newpat-ready=true]").wait_for(state="attached")
        page.locator('[data-action="navigate"][data-view="environment"]').click()
        assert page.locator("html").get_attribute("lang") == language
        yield service, network, cache
        page.goto("about:blank")

    install.assert_not_called()
    live.assert_not_called()
    assert not errors


@pytest.mark.parametrize("channel,version,count", [
    ("stable", "1.1.0", 300),
    ("testing", "2.0.0", 1001),
])
@pytest.mark.parametrize("platform,package", [
    ("windows-zip-x86_64", "windows_zip"),
    ("windows-bootstrap-x86_64", "windows_payload"),
    ("linux-x86_64", "linux"),
    ("darwin-arm64", "macos_arm64"),
    ("darwin-x86_64", "macos_x86_64"),
])
@pytest.mark.parametrize("language", ["it", "en"])
def test_gui_upgrade_recovery(page, upgrade_session, channel, version, platform, package, language):
    service, network, cache = upgrade_session
    panel = page.locator("section.panel").filter(has=page.locator('[data-action="check-updates"]'))
    check = panel.locator('[data-action="check-updates"]')
    download = panel.locator('[data-action="download-update"]')
    install_action = panel.locator('[data-action="install-update"]')
    reveal = panel.locator('[data-action="reveal-update"]')

    def expect_status(status):
        panel.locator('[role="status"]', has_text=MESSAGES[status][language]).wait_for()

    check.click()
    expect_status("available")
    assert f"NewPat {version}" in panel.inner_text()
    update = page.evaluate("() => window.NewPatApp.state.update")
    offer = update["offer"]
    assert offer["channel"] == channel and offer["version"] == version
    assert offer["source_commit"] == "b" * 40
    assert offer["asset"]["platform"] == platform
    cached = cache / version / offer["asset"]["name"]

    # A same-size damaged transfer must fail verification and remain retryable.
    network.package_url = offer["asset"]["url"]
    download.click()
    expect_status("download_failed")
    assert not install_action.count() and not reveal.count()
    assert not cached.exists() and not list(cached.parent.glob("*.part"))
    download.click()
    expect_status("verified")
    assert cached.read_bytes() == package.encode()
    if platform.startswith("darwin-"):
        assert reveal.is_visible() and not install_action.count()
    else:
        assert not reveal.count()
        install_action.click()
        confirm = page.locator('[data-action="confirm-install-update"]')
        confirm.wait_for()
        page.locator('[role="dialog"] [data-action="close-modal"]').last.click()
        confirm.wait_for(state="detached")

    # A moving catalogue invalidates the previous offer, even after verification.
    network.overlap = True
    check.click()
    expect_status("incomplete")
    assert not install_action.count() and not reveal.count() and not download.count()
    with pytest.raises(DesktopMessageError) as error:
        service.updates_download(update["offer_id"])
    assert error.value.code == "update_search_again"

    network.overlap = False
    check.click()
    expect_status("available")
    download.click()
    expect_status("verified")
    assert cached.read_bytes() == package.encode()
    assert network.downloads == 2  # Reuse the verified copy on the final attempt.


@pytest.mark.parametrize("channel,version,count", [("testing", "1.1.0", 300)])
@pytest.mark.parametrize("platform,source", [
    ("windows-zip-x86_64", False), ("windows-bootstrap-x86_64", False),
    ("linux-x86_64", False), ("linux-x86_64", True),
    ("darwin-arm64", False), ("darwin-x86_64", False),
])
@pytest.mark.parametrize("language", ["it", "en"])
def test_gui_revokes_verified_download_and_obsolete_feed(
    page, upgrade_session, monkeypatch, platform, source, language,
):
    """Keep the real package checks, but never start a helper, installer or Finder."""
    service, _, _ = upgrade_session
    mac = platform.startswith("darwin")
    blocked = Mock(side_effect=AssertionError("Unexpected OS handoff"))
    monkeypatch.setattr("newpat.update_handoff.begin_update", begin_update)
    monkeypatch.setattr("newpat.update_handoff._start_windows_update", blocked)
    monkeypatch.setattr("newpat.desktop.service.subprocess", SimpleNamespace(run=blocked))
    if platform.startswith("windows"):
        monkeypatch.setattr("newpat.update_handoff.sys", SimpleNamespace(platform="win32"))
    elif not mac:
        monkeypatch.setattr("newpat.linux_update.os", SimpleNamespace(**{**vars(os), "geteuid": lambda: 1000}))
        monkeypatch.setattr("newpat.linux_update.require_supported_host", lambda: None)
        if not source:
            monkeypatch.setattr("newpat.linux_update.APP", ROOT)
        monkeypatch.setattr("newpat.linux_update.subprocess", SimpleNamespace(Popen=blocked))

    def button(action):
        return page.locator(f'[data-action="{action}"]')

    check, download = button("check-updates"), button("download-update")
    install = button("reveal-update" if mac else "install-update")
    confirm = button("confirm-install-update")

    def request_handoff():
        install.click()
        if not mac:
            confirm.click()
            confirm.wait_for(state="detached")

    check.click()
    download.click()
    install.wait_for()
    token = page.evaluate("window.NewPatApp.state.update.offer_id")
    package = service._downloads[token]
    original = package.read_bytes()
    faults = ["missing", "corrupt"]
    if platform == "linux-x86_64":
        faults.append("hardlink")
    for fault in faults:
        if fault == "missing":
            package.unlink()
        elif fault == "corrupt":
            package.write_bytes(b"!" * len(original))
        else:
            package.with_name("second-path.deb").hardlink_to(package)
        request_handoff()
        download.wait_for()
        assert not install.count() and token not in service._downloads
        expected = "Scaricalo e verificalo di nuovo" if language == "it" else "Download and verify it again"
        page.locator("#toast").filter(has_text=expected).wait_for()
        download.click()
        install.wait_for()
        assert package.read_bytes() == original
        assert package.stat().st_nlink == 1

    # A CLI session switches channel after verification, before the next confirmation.
    store = PreferencesStore(service.preferences_store.path)
    store.save(Preferences(update_channel="stable"))
    request_handoff()
    page.wait_for_function("() => window.NewPatApp.state.update.status === 'channel_changed' "
                           "&& window.NewPatApp.state.preferences.update_channel === 'stable'")
    expected = "Il canale di aggiornamento è cambiato" if language == "it" else "The update channel has changed"
    page.locator('[role="status"]').filter(has_text=expected).wait_for()
    assert not install.count() and not download.count() and token not in service._update_offers
    check.click()
    page.wait_for_function("() => window.NewPatApp.state.update.status === 'no_eligible_release'")
    assert not download.count()

    # Merging an unrelated edit must also discard an offer from a previous feed.
    settings = page.locator('[data-action="navigate"][data-view="settings"]').first
    environment = page.locator('[data-action="navigate"][data-view="environment"]').first
    settings.click()
    page.locator("#update-channel").select_option("testing")
    button("save-preferences").first.click()
    page.wait_for_function("() => window.NewPatApp.state.baseline.update_channel === 'testing'")
    environment.click()
    check.click()
    download.wait_for()
    token = page.evaluate("window.NewPatApp.state.update.offer_id")
    settings.click()
    store.save(Preferences(update_channel="stable"))
    page.locator('[data-preference="check_updates_on_startup"]').check()
    button("save-preferences").first.click()
    page.wait_for_function("() => window.NewPatApp.state.baseline.update_channel === 'stable' "
                           "&& document.querySelector('#update-channel').value === 'stable'")
    environment.click()
    check.wait_for()
    assert not install.count() and not download.count() and token not in service._update_offers
    blocked.assert_not_called()


@pytest.mark.parametrize("channel,version,count", [("testing", "1.1.0", 300)])
@pytest.mark.parametrize("platform", ["windows-zip-x86_64"])
@pytest.mark.parametrize("language", ["en"])
@pytest.mark.parametrize("save", ["settings", "profile"])
def test_gui_discards_verified_offer_when_sessions_choose_same_channel(page, upgrade_session, save):
    service, _, _ = upgrade_session
    other = PreferencesStore(service.preferences_store.path)

    def navigate(view):
        page.locator(f'[data-action="navigate"][data-view="{view}"]').first.click()

    def button(action):
        return page.locator(f'[data-action="{action}"]').first

    navigate("settings")
    page.locator("#update-channel").select_option("stable")
    button("save-preferences").click()
    page.wait_for_function("() => window.NewPatApp.state.baseline.update_channel === 'stable'")

    # Our edit is still pending when the other session saves the same channel.
    page.locator("#update-channel").select_option("testing")
    other.save(Preferences(update_channel="testing"))
    navigate("environment")
    button("check-updates").click()
    button("download-update").click()
    button("install-update").wait_for()
    token = page.evaluate("window.NewPatApp.state.update.offer_id")
    assert token in service._downloads

    if save == "settings":
        navigate("settings")
        button("save-preferences").click()
        page.wait_for_function("() => window.NewPatApp.state.baseline.update_channel === 'testing'")
    else:
        navigate("new")
        page.locator("#experiment-name").fill("Demo")
        button("add-samples").click()
        page.locator('[data-sample="0"]').wait_for()
        page.locator("#wizard-step-2").click()
        button("new-profile").click()
        page.locator("#profile-name").fill("Example")
        button("save-profile").click()
        page.wait_for_function("() => window.NewPatApp.state.profileChoice === 'Example'")

    navigate("environment")
    button("check-updates").wait_for()
    assert token not in service._downloads and token not in service._update_offers
    assert not button("install-update").count() and not button("download-update").count()
    assert page.evaluate("window.NewPatApp.state.preferences.update_channel") == "testing"
    button("check-updates").click()
    button("download-update").click()
    button("install-update").wait_for()
    assert page.evaluate("window.NewPatApp.state.update.offer_id") != token


@pytest.mark.parametrize("channel,version,count", [("stable", "1.1.0", 300)])
@pytest.mark.parametrize("platform", ["linux-x86_64", "windows-zip-x86_64", "windows-bootstrap-x86_64"])
@pytest.mark.parametrize("language", ["it", "en"])
def test_gui_install_confirmation_is_consumed_once(
        page, upgrade_session, monkeypatch, platform, language):
    """The launcher is simulated. Never give the desktop a real installer or close request."""
    release = threading.Event()

    def delayed_launch(*args, **kwargs):
        assert release.wait(15)
        return True

    launcher = Mock(side_effect=DesktopMessageError("update_after_run", "Busy"))
    monkeypatch.setattr("newpat.update_handoff.begin_update", launcher)
    close = Mock(return_value={"closing": True})
    monkeypatch.setattr(DesktopApplication, "_request_close", close)

    def is_call(request, method):
        return request.method == "POST" and request.post_data_json.get("method") == method

    def button(name):
        return page.locator(f'[data-action="{name}"]')

    button("check-updates").click()
    button("download-update").click()
    install, confirm = button("install-update"), button("confirm-install-update")
    for cancel in ("button", "escape"):
        install.click()
        if cancel == "button":
            page.get_by_role("button", name="Cancel" if language == "en" else "Annulla", exact=True).click()
        else:
            page.keyboard.press("Escape")
        confirm.wait_for(state="detached")
        launcher.assert_not_called()
        close.assert_not_called()

    # An error before launch must preserve the verified package for a deliberate retry.
    install.click()
    confirm.click()
    page.locator("#toast").filter(has_text="analysis" if language == "en" else "analisi").wait_for()
    launcher.assert_called_once()
    close.assert_not_called()
    launcher.reset_mock()
    launcher.side_effect = delayed_launch
    install.click()
    try:
        with page.expect_request(lambda request: is_call(request, "updates.install")):
            confirm.click()
        assert not page.locator('[role="dialog"]').count()
        page.keyboard.press("Escape")
        page.evaluate("() => NewPatApp.action('install-update', {})")
        assert not page.locator('[role="dialog"]').count()
        assert not install.count() and not confirm.count() and not button("check-updates").count()
        progress = "Preparing the update" if language == "en" else "Preparazione dell’aggiornamento"
        assert page.locator('[role="status"]').filter(has_text=progress).is_visible()
        if platform == "linux-x86_64":
            # A second client cannot bypass the UI by repeating the confirmed RPC.
            error = page.evaluate("""() => newpatRpc('updates.install', {
                offer_id: NewPatApp.state.update.offer_id, confirmed: true
            }).catch(error => error.code)""")
            assert error == "handoff_pending"
        close.assert_not_called()
        # Wait for the acknowledged close RPC. A pending browser promise is
        # truthy even before its Python callback has observed the request.
        with page.expect_response(lambda response: is_call(response.request, "app.close")):
            release.set()
    finally:
        release.set()
    page.wait_for_function("() => NewPatApp.state.update.status === 'handoff_started'")
    launcher.assert_called_once()
    close.assert_called_once_with({})
    assert not install.count()


def wait_for_verification(page, entered):
    # Event.wait would block the Playwright thread that must forward the
    # intercepted installation request to the local service.
    deadline = time.monotonic() + 5
    while not entered.is_set():
        if time.monotonic() >= deadline:
            pytest.fail("The local service did not start verifying the update within five seconds")
        page.wait_for_timeout(20)


@pytest.mark.parametrize("channel,version,count", [("stable", "1.1.0", 300)])
@pytest.mark.parametrize("platform", ["linux-x86_64"])
@pytest.mark.parametrize("language", ["it", "en"])
def test_gui_update_blocks_demo_until_launch_refused(page, upgrade_session, monkeypatch, language):
    service, _, _ = upgrade_session
    release, verifying = threading.Event(), threading.Event()

    def hold(*args, **kwargs):
        verifying.set()
        assert release.wait(20)
        return False

    def button(name):
        return page.locator(f'[data-action="{name}"]').first

    monkeypatch.setattr("newpat.update_handoff.begin_update", hold)
    button("check-updates").click()
    button("download-update").click()
    button("install-update").click()
    button("confirm-install-update").click()
    try:
        wait_for_verification(page, verifying)
        button("open-demo").click()
        text = "An update is in progress" if language == "en" else "Aggiornamento in corso"
        page.locator("#experiment-wizard").filter(has_text=text).wait_for()
        assert not button("start-analysis").count()
        page.evaluate("() => NewPatApp.action('start-analysis', {})")
        assert service.jobs.list() == []
    finally:
        release.set()
    button("start-analysis").wait_for()
    assert button("start-analysis").is_enabled()
    assert service.jobs.list() == []


@pytest.mark.parametrize("channel,version,count", [("stable", "1.1.0", 300)])
@pytest.mark.parametrize("platform", ["windows-zip-x86_64", "windows-bootstrap-x86_64"])
@pytest.mark.parametrize("language", ["en"])
@pytest.mark.parametrize("changed", [False, True])
def test_gui_lost_install_reply_recovers_windows_close(page, upgrade_session, monkeypatch, changed):
    from newpat.desktop import app as desktop

    service, _, _ = upgrade_session
    monkeypatch.setattr(desktop, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr("newpat.update_handoff.sys", SimpleNamespace(platform="win32"))
    launch = Mock(return_value=True)
    monkeypatch.setattr("newpat.update_handoff.begin_update", begin_update)
    monkeypatch.setattr("newpat.update_handoff._start_windows_update", launch)
    close = Mock(return_value=True)
    monkeypatch.setattr(DesktopApplication, "_request_close", close)

    def lose_reply(route):
        if route.request.method == "POST" and route.request.post_data_json["method"] == "updates.install":
            reply = route.fetch().json()
            if changed:
                assert reply["error"]["code"] == "update_package"
            else:
                assert reply["result"]["status"] == "handoff_started"
            route.abort("connectionreset")
        else:
            route.fallback()

    page.route("**/api", lose_reply)
    for action in ("check-updates", "download-update", "install-update"):
        page.locator(f'[data-action="{action}"]').first.click()
    if changed:
        package, = service._downloads.values()
        package.write_bytes(b"!" * package.stat().st_size)
        with page.expect_response(lambda r: r.request.method == "POST" and
                                  r.request.post_data_json["method"] == "updates.handoff_status") as poll:
            page.locator('[data-action="confirm-install-update"]').click()
        assert poll.value.json()["result"] == {
            "status": "not_started", "close_required": False, "error_code": "update_package",
        }
        page.locator('[data-action="download-update"]').wait_for()
        assert not page.locator('[data-action="install-update"]').count() and not service._downloads
        launch.assert_not_called()
        close.assert_not_called()
        return
    with page.expect_response(lambda r: r.request.method == "POST" and
                               r.request.post_data_json["method"] == "app.close"):
        page.locator('[data-action="confirm-install-update"]').click()
    assert page.evaluate("NewPatApp.state.update.status") == "handoff_started"
    launch.assert_called_once()
    close.assert_called_once_with({})


@pytest.mark.parametrize("channel,version,count", [("stable", "1.0.10", 300)])
@pytest.mark.parametrize("platform", ["linux-x86_64"])
@pytest.mark.parametrize("language", ["en", "it"])
@pytest.mark.parametrize("reason,it,en", [
    ("missing", "Manca un componente", "A required installation component is missing"),
    ("source", "versione installata dal pacchetto Ubuntu", "installed from the Ubuntu package"),
    ("launch_failed", "Impossibile aprire il terminale", "terminal could not be opened"),
    ("unconfirmed", "Il terminale non ha confermato", "terminal did not confirm"),
])
def test_linux_manual_help_survives_navigation_but_not_revocation(
    page, upgrade_session, monkeypatch, language, reason, it, en, tmp_path,
):
    from newpat import linux_update
    from newpat.resources import analysis_session

    service, _, cache = upgrade_session
    terminal = Mock(return_value=Mock(poll=Mock(return_value=1)))
    if reason == "launch_failed":
        terminal.side_effect = OSError("Terminal unavailable")
    lock = tmp_path / "activity.lock"
    lock.touch()
    monkeypatch.setattr("newpat.update_handoff.begin_update", begin_update)
    monkeypatch.setattr(linux_update, "require_supported_host", lambda: None)
    if reason != "source":
        monkeypatch.setattr(linux_update, "APP", ROOT)
    monkeypatch.setattr(linux_update, "LOCK", lock)
    monkeypatch.setattr(linux_update, "MARKER", tmp_path / "marker")
    monkeypatch.setattr(linux_update, "_cache_directory", lambda: cache)
    monkeypatch.setattr(linux_update, "_process_identity", lambda pid: "123")
    monkeypatch.setattr(linux_update, "os", SimpleNamespace(
        **{**vars(os), "geteuid": lambda: 1000, "access": lambda *args: reason != "missing"}
    ))
    monkeypatch.setattr(linux_update, "subprocess", SimpleNamespace(Popen=terminal, DEVNULL=-3))

    def click(action):
        page.locator(f'[data-action="{action}"]').first.click()

    click("check-updates")
    click("download-update")
    click("install-update")
    click("confirm-install-update")
    command = page.locator("[data-manual-command]")
    command.wait_for()
    package, = service._downloads.values()
    assert command.text_content() == linux_update.manual_install_command(package)
    wording = "Installazione guidata non disponibile" if language == "it" else "Guided installation is unavailable"
    assert wording in page.locator("#update-panel").inner_text()
    assert (it if language == "it" else en) in page.locator("#update-panel").inner_text()
    with analysis_session():
        pass
    if reason in ("launch_failed", "unconfirmed"):
        directory, = cache.glob("handoff-*")
        assert (directory / "cancel").is_file()
    else:
        assert not list(cache.glob("handoff-*"))
    for view in ("home", "environment"):
        page.locator(f'nav [data-view="{view}"]').click()
    assert command.text_content() == linux_update.manual_install_command(package)
    package.unlink()
    click("install-update")
    click("confirm-install-update")
    page.locator('[data-action="download-update"]').wait_for()
    assert not command.count() and not service._downloads
    assert terminal.call_count == int(reason in ("launch_failed", "unconfirmed"))


@pytest.mark.parametrize("channel,version,count", [("stable", "1.0.10", 300)])
@pytest.mark.parametrize("platform", ["linux-x86_64"])
@pytest.mark.parametrize("language", ["en"])
@pytest.mark.parametrize("outcome,retry", [
    ("started", False), ("started", True), ("refused", False), ("refused", True),
    ("manual", True), ("corrupt", False), ("preferences", False),
])
def test_gui_install_timeout_before_verification_finishes(
    page, upgrade_session, monkeypatch, outcome, retry,
):
    from newpat.resources import ResourceLockBusy, analysis_session
    from newpat.update_handoff import ManualInstallRequired, UpdatePackageError

    service, _, _ = upgrade_session
    entered, release = threading.Event(), threading.Event()

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(20)
        if outcome == "manual":
            raise ManualInstallRequired("No terminal", "test command", reason="missing")
        if outcome == "corrupt":
            raise UpdatePackageError("Changed")
        return outcome == "started"

    launch = Mock(side_effect=delayed)
    close = Mock(return_value=True)
    monkeypatch.setattr("newpat.update_handoff.begin_update", launch)
    monkeypatch.setattr(DesktopApplication, "_request_close", close)

    def button(name):
        return page.locator(f'[data-action="{name}"]').first

    for action in ("check-updates", "download-update", "install-update"):
        button(action).click()

    # Abort only the browser's wait once the real service has accepted the
    # request. This reproduces the RPC timeout without sleeping for 180 seconds.
    page.evaluate("""() => {
        const original = window.fetch.bind(window);
        window.fetch = (url, options) => {
            if (options?.body && JSON.parse(options.body).method === 'updates.install') {
                window.fetch = original;
                const controller = new AbortController();
                window.dropInstallReply = () => controller.abort();
                return original(url, {...options, signal:controller.signal});
            }
            return original(url, options);
        };
    }""")
    if retry:
        def drop_first_status(route):
            if route.request.post_data_json["method"] == "updates.handoff_status":
                page.unroute("**/api", drop_first_status)
                route.abort("connectionreset")
            else:
                route.fallback()

        page.route("**/api", drop_first_status)
    try:
        button("confirm-install-update").click()
        wait_for_verification(page, entered)
        with page.expect_response(lambda r: r.request.method == "POST" and
                                  r.request.post_data_json["method"] == "updates.handoff_status") as poll:
            page.evaluate("() => window.dropInstallReply()")
            if retry:
                page.wait_for_function("() => NewPatApp.state.update.status === 'install_unknown'")
                assert not button("install-update").count()
        assert poll.value.json()["result"] == {"status": "preparing_install", "close_required": False}
        page.wait_for_function("() => NewPatApp.state.update.status === 'preparing_install'")
        assert not button("install-update").count() and not button("check-updates").count()
        if retry:
            page.evaluate("() => NewPatApp.action('install-update', {})")
            assert not button("confirm-install-update").count()
            error = page.evaluate("""() => newpatRpc('updates.install', {
                offer_id: NewPatApp.state.update.offer_id, confirmed: true
            }).catch(error => error.code)""")
            assert error == "handoff_pending"
        if outcome == "preferences":
            page.locator('nav [data-view="settings"]').click()
            page.locator("#update-channel").select_option("testing")
            page.locator('nav [data-view="environment"]').click()
            assert page.evaluate("NewPatApp.state.update") is None
            assert not button("check-updates").count()
            assert "Preparing the update" in page.locator("#update-panel").inner_text()
        with pytest.raises(ResourceLockBusy), analysis_session():
            pytest.fail("Analysis entered during verification")
        close.assert_not_called()
        if outcome == "started":
            with page.expect_response(lambda r: r.request.method == "POST" and
                                      r.request.post_data_json["method"] == "app.close"):
                release.set()
    finally:
        release.set()

    if outcome == "started":
        close.assert_called_once_with({})
        assert page.evaluate("NewPatApp.state.update.status") == "handoff_started"
        with pytest.raises(ResourceLockBusy), analysis_session():
            pytest.fail("Analysis entered before the desktop closed")
    else:
        if outcome == "preferences":
            button("check-updates").wait_for()
            assert page.evaluate("NewPatApp.state.update") is None
        elif outcome == "corrupt":
            button("download-update").wait_for()
            assert not service._downloads and not button("install-update").count()
        else:
            button("install-update").wait_for()
            assert page.evaluate("NewPatApp.state.update.status") == "verified"
            if outcome == "manual":
                assert page.locator("[data-manual-command]").text_content() == "test command"
        with analysis_session():
            pass
        button("open-demo").click()
        button("start-analysis").wait_for()
        assert button("start-analysis").is_enabled() and not service.jobs.list()
        close.assert_not_called()
    launch.assert_called_once()
