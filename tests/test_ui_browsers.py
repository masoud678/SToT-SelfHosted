"""Cross-browser smoke and interaction tests: Chromium (Android Pixel emulation and desktop), Firefox (desktop) and WebKit (iPhone and
desktop Safari engines). Emulated engines on one PC: they prove engine compatibility, NOT behaviour on physical Android/iOS devices.
Opt in with RUN_UI=1."""
import json
import os

import pytest
from playwright.sync_api import expect, sync_playwright

from test_ui_connect_button import sign_in, start

pytestmark = pytest.mark.skipif(os.environ.get("RUN_UI") != "1", reason="set RUN_UI=1")

CASES = [("chromium", "Pixel 7"), ("chromium", None), ("firefox", None), ("webkit", "iPhone 15"), ("webkit", None)]
IDS = ["chromium-android", "chromium-desktop", "firefox-desktop", "webkit-iphone", "webkit-desktop"]
HIST = [{"id": "t1", "job_id": "j1", "idx": 1, "source_label": "instagram.com/reel/AAA111/", "language": "en", "duration_s": 34.0, "status": "completed",
         "error_code": None, "created_at": "2026-12-19T10:00:00Z", "preview": "hi", "media_formats": ["mp3"], "platform": "instagram", "can_video": True,
         "published_at": "2026-12-05T09:00:00+0000"},
        {"id": "t2", "job_id": "j2", "idx": 1, "source_label": "instagram.com/reel/BBB222/", "language": None, "duration_s": 20.0, "status": "skipped",
         "error_code": "no_speech", "created_at": "2026-12-19T10:00:00Z", "preview": "", "media_formats": [], "platform": "instagram", "can_video": True,
         "published_at": None}]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    proc, base, data = start(tmp_path_factory, "browsers", {})
    yield base, data
    proc.terminate()
    proc.wait(10)


def make_page(p, engine, device, width=None, sw="block"):
    browser = getattr(p, engine).launch()
    kw = dict(p.devices[device]) if device else {"viewport": {"width": width or 1280, "height": 800}}
    if width and device:
        kw["viewport"] = {"width": width, "height": 800}
    ctx = browser.new_context(**kw, service_workers=sw)       # "block" where page.route() must see every request
    return browser, ctx, ctx.new_page()


@pytest.mark.parametrize("engine,device", CASES, ids=IDS)
def test_home_loads_without_errors_and_registers_a_versioned_worker(server, engine, device):
    base, _ = server
    with sync_playwright() as p:
        browser, ctx, page = make_page(p, engine, device, sw="allow")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "favicon" not in m.text else None)
        page.goto(base + "/")
        page.wait_for_timeout(1500)
        assert not errors, errors
        assert page.locator("#maxVideosField").count() == 1 and page.locator("#igConnectBtn").is_visible()
        build = json.loads(page.evaluate("fetch('/api/config').then(r => r.json()).then(j => JSON.stringify(j.build))"))
        if engine != "firefox":                                           # Firefox private/headless contexts may not expose the registration
            page.wait_for_timeout(1500)
            names = page.evaluate("caches.keys()")
            assert any(n == f"it-static-{build}" for n in names), names     # cache name carries the build id
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        browser.close()


@pytest.mark.parametrize("engine,device", CASES, ids=IDS)
def test_upload_zone_opens_the_file_picker(server, engine, device, tmp_path):
    base, _ = server
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"\x00" * 2048)
    with sync_playwright() as p:
        browser, ctx, page = make_page(p, engine, device)
        page.goto(base + "/")
        page.wait_for_timeout(800)
        page.click('.tab[data-mode="upload"]')
        box = page.locator(".drop").bounding_box()
        with page.expect_file_chooser(timeout=6000) as fc:
            if device:
                page.touchscreen.tap(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            else:
                page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        fc.value.set_files(str(clip))
        expect(page.locator("#fileName")).to_contain_text("clip.mp4")
        browser.close()


@pytest.mark.parametrize("engine,device", CASES, ids=IDS)
def test_selector_history_menu_and_connected_row(server, engine, device):
    base, data = server
    status = {"available": True, "connected": True, "expired": False, "username": "stot_demo", "accounts": [], "selected_account": None}
    yts = {"enabled": True, "payments_enabled": False, "sizes": [10, 20, 50, 100], "owner_unlimited": False, "entitled": False, "notice": None}
    with sync_playwright() as p:
        browser, ctx, page = make_page(p, engine, device)
        page.route("**/api/instagram/status", lambda r: r.fulfill(content_type="application/json", body=json.dumps(status)))
        page.route("**/api/youtube/status", lambda r: r.fulfill(content_type="application/json", body=json.dumps(yts)))
        page.route("**/api/history*", lambda r: r.fulfill(content_type="application/json", body=json.dumps({"items": HIST})))
        sign_in(page, base, data, f"{engine}-{device or 'desk'}@example.com".replace(" ", ""))
        page.goto(base + "/")
        page.wait_for_timeout(900)
        expect(page.locator("#igUser")).to_have_text("Connected: @stot_demo")
        expect(page.locator("#igConnectBtn")).to_be_hidden()
        page.fill("#urlInput", "https://www.instagram.com/ted/")
        inp = page.locator("#maxVideos")
        expect(inp).to_have_value("5")
        page.click("#mvPlus")
        expect(inp).to_have_value("6")
        expect(page.locator("#mvGem")).to_be_visible()
        inp.fill("3"); inp.press("Tab")
        expect(inp).to_have_value("3")
        expect(page.locator("#mvGem")).to_be_hidden()
        page.goto(base + "/#history")
        page.wait_for_selector("#historyList .item")
        rows = page.locator("#historyList .item")
        assert rows.nth(1).locator('[aria-label="Download Video"]').count() == 1            # no speech: the video arrow stays
        click = (lambda loc: loc.tap()) if device else (lambda loc: loc.click())
        click(rows.nth(0).locator(".dl > button"))
        assert [t.strip() for t in rows.nth(0).locator(".dl-item").all_inner_texts()] == ["Download TXT", "Download MP3", "Download Video"]
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        browser.close()


@pytest.mark.parametrize("width", [320, 360, 390])
def test_narrow_android_layouts_do_not_overflow(server, width):
    base, data = server
    with sync_playwright() as p:
        browser, ctx, page = make_page(p, "chromium", "Pixel 7", width=width)
        page.route("**/api/history*", lambda r: r.fulfill(content_type="application/json", body=json.dumps({"items": HIST})))
        sign_in(page, base, data, f"android{width}@example.com")
        for hash_ in ("", "#history", "#settings", "#about", "#subscription"):
            page.goto(base + "/" + hash_)
            page.wait_for_timeout(500)
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), (width, hash_)
        browser.close()
