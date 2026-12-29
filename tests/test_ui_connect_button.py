"""The Connect Instagram button is always visible directly below the Instagram link input.
- Meta not configured: clicking shows the brief "temporarily unavailable" message (no dialog, no request).
- Meta configured: clicking opens the approved confirmation dialog; Continue starts the official OAuth redirect.
Real server, iPhone emulation (WebKit). Opt in with RUN_UI=1. The "configured" server uses placeholder
credentials: the redirect to instagram.com is intercepted and never followed, so no real Meta call is made."""
import os
import re
import socket
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import ROOT
from test_ui_mobile import free_port

pytestmark = pytest.mark.skipif(os.environ.get("RUN_UI") != "1", reason="set RUN_UI=1")
DIALOG = "You will be redirected to Instagram’s official login page. Your login credentials are never entered into or stored by SToT."
UNAVAILABLE = "Instagram connection is temporarily unavailable."


def start(tmp_path_factory, name, extra):
    data = tmp_path_factory.mktemp(name)
    port = free_port()
    env = os.environ | {"APP_ENV": "development", "DATA_DIR": str(data), "BASE_URL": f"http://localhost:{port}",
                        "SECRET_KEY": "ui-" + name, "MIN_FREE_RAM_MB": "0", "MAX_CPU_PERCENT": "101",
                        "MIN_FREE_DISK_MB": "0", "EMAIL_RESEND_COOLDOWN_S": "0"} | extra
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return proc, f"http://localhost:{port}", data


@pytest.fixture(scope="module")
def servers(tmp_path_factory):
    off = start(tmp_path_factory, "connoff", {})
    on = start(tmp_path_factory, "connon", {"INSTAGRAM_CONNECT_ENABLED": "true", "META_APP_ID": "000000000000000",
                                           "META_APP_SECRET": "placeholder-not-real"})
    yield off, on
    for proc, _, _ in (off, on):
        proc.terminate()
        proc.wait(10)


def sign_in(page, base, data, email):
    from playwright.sync_api import expect

    page.goto(base + "/")
    page.click("#startBtn")
    page.check("#acceptTerms")
    page.fill("#emailInput", email)
    page.click("#emailBtn")
    expect(page.locator("#authSent")).to_be_visible()
    eml = sorted((data / "dev_outbox").glob("*.eml"))[-1].read_text(encoding="utf-8")
    page.goto(f"{base}/verify#token={re.search(r'#token=([A-Za-z0-9_\\-]+)', eml).group(1)}")
    page.click("#vBtn")
    page.wait_for_url(re.compile(r".*/#home$"))


def below_link_input(page):
    inp = page.locator("#urlInput").bounding_box()
    btn = page.locator("#igConnectBtn").bounding_box()
    return btn["y"] >= inp["y"] + inp["height"] - 1 and btn["x"] >= 0 and btn["x"] + btn["width"] <= page.viewport_size["width"]


def test_button_visible_and_unavailable_message_when_meta_not_configured(servers, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    (_, base, data), _ = servers
    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15"]).new_page()
        requests = []
        page.on("request", lambda r: requests.append(r.url))
        page.goto(base + "/")
        expect(page.locator("#igConnectBtn")).to_be_visible()                  # signed out
        assert below_link_input(page)
        expect(page.locator("#igUnavailable")).to_be_hidden()                  # no permanent warning
        page.click("#igConnectBtn")
        expect(page.locator("#igUnavailable")).to_have_text(UNAVAILABLE)
        expect(page.locator("#igSheet")).to_be_hidden()
        expect(page.locator("#authSheet")).to_be_hidden()
        assert not any("/api/instagram/connect" in u or "instagram.com" in u for u in requests)
        page.screenshot(path=str(ROOT / "screenshots" / "final" / "08-connect-unavailable.png"), full_page=False)
        expect(page.locator("#igUnavailable")).to_be_hidden(timeout=8000)      # disappears by itself

        # still visible after sign-in and in the upload tab switch back; single-link workflow untouched
        sign_in(page, base, data, "btn.off@example.com")
        expect(page.locator("#igConnectBtn")).to_be_visible()
        page.click("#tab-upload")
        page.click("#tab-link")
        expect(page.locator("#igConnectBtn")).to_be_visible()
        assert below_link_input(page)
        page.click("#igConnectBtn")
        expect(page.locator("#igUnavailable")).to_have_text(UNAVAILABLE)
        page.fill("#urlInput", "https://www.instagram.com/reel/C1a2B3c4D5e/")
        expect(page.locator("#linkHint")).to_contain_text("Reel detected")
        expect(page.locator("#startBtn")).to_be_enabled()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        browser.close()


def test_dialog_and_oauth_redirect_when_meta_configured(servers, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    _, (_, base, data) = servers
    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15"]).new_page()
        captured = []

        def block(route):
            captured.append(route.request.url)
            route.abort()

        page.route(re.compile(r"https://www\.instagram\.com/.*"), block)
        page.goto(base + "/")
        expect(page.locator("#igConnectBtn")).to_be_visible()
        assert below_link_input(page)
        page.click("#igConnectBtn")                                            # signed out: sign in first
        expect(page.locator("#authSheet")).to_be_visible()
        expect(page.locator("#igUnavailable")).to_be_hidden()
        page.click("#authSheet [data-close]")
        sign_in(page, base, data, "btn.on@example.com")
        expect(page.locator("#igConnectBtn")).to_be_visible()
        page.click("#igConnectBtn")
        expect(page.locator("#igSheet")).to_be_visible()
        assert page.locator("#igSheet p").inner_text() == DIALOG
        buttons = [b.inner_text() for b in page.locator("#igSheet button").all() if b.is_visible() and b.inner_text().strip()]
        assert buttons == ["Continue", "Cancel"]
        page.screenshot(path=str(ROOT / "screenshots" / "final" / "09-connect-dialog-configured.png"), full_page=False)
        page.click("#igCancel")
        expect(page.locator("#igSheet")).to_be_hidden()
        assert captured == []                                                 # Cancel starts nothing
        page.click("#igConnectBtn")
        with page.expect_request(re.compile(r"https://www\.instagram\.com/oauth/authorize.*")):
            page.click("#igContinue")
        for _ in range(50):
            if captured:
                break
            page.wait_for_timeout(100)
        assert captured, "no redirect to Instagram was started"
        url = urlsplit(captured[0])
        q = parse_qs(url.query)
        assert url.path == "/oauth/authorize" and q["client_id"] == ["000000000000000"] and q["scope"] == ["instagram_business_basic"]
        assert q["redirect_uri"][0].endswith("/auth/instagram/callback") and q["response_type"] == ["code"] and q["state"][0]
        assert "client_secret" not in captured[0] and "placeholder-not-real" not in captured[0]
        browser.close()


def test_email_hint_and_own_profile_messages(servers, tmp_path):
    """The email button is inert when the server cannot send mail: the page must say why. Profile URLs: own connected account
    is accepted, anything else gets a short reason. Server answers are intercepted; the page logic is the real one."""
    import json as _json

    from playwright.sync_api import expect, sync_playwright

    (_, base, data), _ = servers
    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15"], service_workers="block").new_page()   # so page.route sees every request

        def me_without_email(route):
            r = route.fetch()
            body = r.json()
            body["email_available"] = False
            route.fulfill(status=200, content_type="application/json", body=_json.dumps(body))

        page.route("**/api/me", me_without_email)
        page.goto(base + "/")
        page.click("#startBtn")
        expect(page.locator("#authSheet")).to_be_visible()
        expect(page.locator("#emailHint")).to_be_visible()
        expect(page.locator("#emailHint")).to_have_text("Email sign-in is not available yet. Please use Google.")
        page.check("#acceptTerms")
        expect(page.locator("#emailBtn")).to_be_disabled()
        page.unroute("**/api/me")
        page.reload()
        page.click("#startBtn")
        expect(page.locator("#emailHint")).to_be_hidden()                       # mail available: no note

        # profile URLs for a signed-in user (connect status is faked, the sign-in is real)
        sign_in(page, base, data, "profile.user@example.com")
        status = {"available": True, "connected": True, "expired": False, "username": "creator_one", "accounts": [], "selected_account": None}
        page.route("**/api/instagram/status", lambda route: route.fulfill(content_type="application/json", body=_json.dumps(status)))
        page.reload(); page.wait_for_timeout(800)
        page.fill("#urlInput", "https://www.instagram.com/Creator_One/")
        expect(page.locator("#linkHint")).to_contain_text("Profile detected (@creator_one)")
        expect(page.locator("#maxVideos")).to_be_enabled()
        page.fill("#urlInput", "https://www.instagram.com/someone_else/")
        expect(page.locator("#linkHint")).to_contain_text("Profile detected (@someone_else)")
        expect(page.locator("#maxVideos")).to_be_enabled()                      # another public profile: Business Discovery
        status.update(connected=False, username=None)
        page.unroute("**/api/instagram/status")
        page.route("**/api/instagram/status", lambda route: route.fulfill(content_type="application/json", body=_json.dumps(status)))
        page.reload(); page.wait_for_timeout(800)
        page.fill("#urlInput", "https://www.instagram.com/creator_one/")
        expect(page.locator("#linkHint")).to_have_text("Connect Instagram to transcribe your own profile.")
        browser.close()
