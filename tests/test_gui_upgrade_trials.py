"""Drive the source GUI up to the installation boundary with offline release data."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from unittest.mock import Mock
from urllib.request import Request

import pytest

from newpat.desktop.app import DesktopApplication
from newpat.desktop.service import GuiService
from newpat.errors import DesktopMessageError
from newpat.paths import ProjectLayout
from newpat.preferences import Preferences, PreferencesStore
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
def upgrade_session(page, tmp_path, monkeypatch, channel, version, count, platform, language):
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
    service.ui_save({"language": language, "reduce_motion": True})
    app = DesktopApplication(service=service, host=object())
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
