"""Live-acceptance regressions (owner testing on a physical iPhone): upload picker, History layout + download menu,
video saving without a new window, app icons. Real server, WebKit with iPhone emulation. Opt in with RUN_UI=1.
Server answers for History and the video link are intercepted so every record type can be shown; the page logic is the real one."""
import json
import os

import pytest
from playwright.sync_api import expect, sync_playwright

from test_ui_connect_button import sign_in, start

pytestmark = pytest.mark.skipif(os.environ.get("RUN_UI") != "1", reason="set RUN_UI=1")


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    proc, base, data = start(tmp_path_factory, "finalfix", {})
    yield base, data
    proc.terminate()
    proc.wait(10)


def rec(i, label, **kw):
    base = {"id": f"t{i}", "job_id": f"j{i}", "idx": 1, "source_label": label, "language": "en", "duration_s": 34.0 + i,
            "status": "completed", "error_code": None, "created_at": "2026-12-19T10:00:00Z", "preview": "hello",
            "media_formats": [], "platform": "instagram", "can_video": False, "published_at": None}
    return base | kw


LONG = "instagram.com/reel/ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdefghijklmnopqrstuvwxyz-VeryLongShortcodeWithoutAnyBreaks/"
RECORDS = [
    rec(1, "instagram.com/reel/AAA111/", media_formats=["mp3"], can_video=True, published_at="2026-12-05T09:00:00+0000"),
    rec(2, LONG, can_video=True),
    rec(3, "Me at the zoo - jNQXAC9IVRw", platform="youtube"),
    rec(4, "clip.mp4", platform="upload", media_formats=["mp3"]),
    rec(5, "instagram.com/reel/BBB222/", status="failed", error_code="private_account"),
]


def page_for(p, base, width=390, height=844, mobile=True):
    if mobile:
        ctx = p.webkit.launch().new_context(**p.devices["iPhone 15"], service_workers="block")
    else:
        ctx = p.webkit.launch().new_context(viewport={"width": width, "height": height}, service_workers="block")
    pg = ctx.new_page()
    pg.route("**/api/history*", lambda r: r.fulfill(content_type="application/json", body=json.dumps({"items": RECORDS})))
    return ctx, pg


def test_upload_picker_opens_on_tap_and_selection_works(server, tmp_path):
    base, data = server
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"\x00" * 4096)
    with sync_playwright() as p:
        ctx, page = page_for(p, base)
        page.goto(base + "/")
        page.wait_for_timeout(800)
        page.click('.tab[data-mode="upload"]')
        box = page.locator(".drop").bounding_box()
        for fx, fy in ((0.5, 0.5), (0.1, 0.2), (0.9, 0.8), (0.5, 0.9)):      # a finger anywhere in the zone, like a real tap
            with page.expect_file_chooser(timeout=5000) as fc:
                page.touchscreen.tap(box["x"] + box["width"] * fx, box["y"] + box["height"] * fy)
            assert fc.value.is_multiple() is False
        with page.expect_file_chooser() as fc:
            page.touchscreen.tap(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        fc.value.set_files(str(clip))
        expect(page.locator("#fileName")).to_contain_text("clip.mp4")
        # the picker offers video, including the iPhone photo library
        assert "video/*" in page.locator("#fileInput").get_attribute("accept")
        ctx.browser.close()


@pytest.mark.parametrize("width", [320, 360, 390])
def test_history_rows_do_not_overflow_and_keep_text_readable(server, width):
    base, data = server
    with sync_playwright() as p:
        browser = p.webkit.launch()
        ctx = browser.new_context(viewport={"width": width, "height": 800}, device_scale_factor=2, has_touch=True, is_mobile=True,
                                  service_workers="block")
        page = ctx.new_page()
        page.route("**/api/history*", lambda r: r.fulfill(content_type="application/json", body=json.dumps({"items": RECORDS})))
        sign_in(page, base, data, f"hist{width}@example.com")
        page.goto(base + "/#history")
        page.wait_for_selector("#historyList .item")
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), "horizontal scroll"
        rows = page.locator("#historyList .item")
        for i in range(rows.count()):
            row = rows.nth(i)
            rb = row.bounding_box()
            title, meta, acts = row.locator(".item-title").bounding_box(), row.locator(".item-meta").bounding_box(), row.locator(".item-actions").bounding_box()
            assert title["x"] + title["width"] <= rb["x"] + rb["width"] + 1 and acts["x"] + acts["width"] <= rb["x"] + rb["width"] + 1
            # nothing overlaps: the action strip sits fully below or beside the text block, never on top of it
            overlap_y = min(title["y"] + title["height"], acts["y"] + acts["height"]) - max(title["y"], acts["y"])
            overlap_x = min(title["x"] + title["width"], acts["x"] + acts["width"]) - max(title["x"], acts["x"])
            assert not (overlap_x > 1 and overlap_y > 1), f"row {i} actions overlap the title"
            ov = min(meta["y"] + meta["height"], acts["y"] + acts["height"]) - max(meta["y"], acts["y"])
            ovx = min(meta["x"] + meta["width"], acts["x"] + acts["width"]) - max(meta["x"], acts["x"])
            assert not (ovx > 1 and ov > 1), f"row {i} actions overlap the status text"
        if width == 360:
            page.screenshot(path=os.path.join(os.path.dirname(__file__), "..", "screenshots", "final", "history-360.png"), full_page=False)
        browser.close()


def test_download_menu_offers_only_formats_of_each_record(server):
    base, data = server
    with sync_playwright() as p:
        ctx, page = page_for(p, base)
        sign_in(page, base, data, "menu@example.com")
        page.goto(base + "/#history")
        page.wait_for_selector("#historyList .item")
        items = page.locator("#historyList .item")

        def options(i):
            row = items.nth(i)
            btn = row.locator(".dl > button")
            if btn.count() == 0:                                     # single format: the arrow downloads directly
                direct = row.locator(".item-actions a.icon-btn")
                return [direct.get_attribute("aria-label")] if direct.count() else []
            btn.tap()
            labels = [t.strip() for t in row.locator(".dl-item").all_inner_texts()]
            for it in row.locator(".dl-item").all():
                assert it.locator("svg").count() == 1                # a download icon beside every option
            page.keyboard.press("Escape")
            return labels

        assert options(0) == ["Download TXT", "Download MP3", "Download Video"]
        assert options(1) == ["Download TXT", "Download Video"]
        assert options(2) == ["Download TXT"]                        # YouTube: TXT only
        assert options(3) == ["Download TXT", "Download MP3"]        # upload: never a video
        assert options(4) == []                                      # failed record: no download control
        for i in (0, 1, 2, 3):                                       # Preview and Copy stay on every completed record
            assert items.nth(i).locator('[aria-label="Preview transcript"]').count() == 1
            assert items.nth(i).locator('[aria-label="Copy text"]').count() == 1
        # one compact download control per row, no text-labelled download buttons
        assert items.nth(0).locator(".item-actions > *").count() == 4        # preview, copy, download, delete
        ctx.browser.close()


def test_video_saves_through_the_share_sheet_without_a_new_window(server):
    base, data = server
    with sync_playwright() as p:
        ctx, page = page_for(p, base)
        popups = []
        ctx.on("page", lambda pg: popups.append(pg))
        page.add_init_script("""
          navigator.canShare = function (d) { return !!(d && d.files && d.files.length); };
          navigator.share = function (d) { window.__shared = d.files[0].name + ":" + d.files[0].size + ":" + d.files[0].type; return Promise.resolve(); };""")
        page.route("**/video-link", lambda r: r.fulfill(content_type="application/json", body=json.dumps(
            {"url": "https://scontent.cdninstagram.com/v.mp4", "download_url": "https://scontent.cdninstagram.com/v.mp4?dl=1", "filename": "creator-AAA111.mp4"})))
        page.route("https://scontent.cdninstagram.com/v.mp4", lambda r: r.fulfill(status=200, content_type="video/mp4", body=b"\x00" * 2048,
                                                                          headers={"access-control-allow-origin": "*"}))
        sign_in(page, base, data, "share@example.com")
        page.goto(base + "/#history")
        page.wait_for_selector("#historyList .item")
        row = page.locator("#historyList .item").nth(0)
        row.locator(".dl > button").tap()
        row.locator(".dl-item", has_text="Download Video").tap()
        for _ in range(100):
            if page.evaluate("window.__shared || ''"):
                break
            page.wait_for_timeout(100)
        assert page.evaluate("window.__shared") == "creator-AAA111.mp4:2048:video/mp4"
        assert len(popups) == 0
        ctx.browser.close()


def test_video_falls_back_to_a_same_tab_attachment_download(server):
    base, data = server
    with sync_playwright() as p:
        ctx, page = page_for(p, base, mobile=False)       # desktop: no share sheet
        popups = []
        ctx.on("page", lambda pg: popups.append(pg))
        page.route("**/video-link", lambda r: r.fulfill(content_type="application/json", body=json.dumps(
            {"url": "https://scontent.cdninstagram.com/v.mp4", "download_url": "https://scontent.cdninstagram.com/v.mp4?dl=1", "filename": "creator-AAA111.mp4"})))
        page.route("https://scontent.cdninstagram.com/v.mp4?dl=1", lambda r: r.fulfill(status=200, content_type="video/mp4", body=b"\x00" * 512,
                                                                              headers={"content-disposition": "attachment; filename=x.mp4"}))
        sign_in(page, base, data, "dl@example.com")
        page.goto(base + "/#history")
        page.wait_for_selector("#historyList .item")
        row = page.locator("#historyList .item").nth(0)
        requested = []
        page.on("request", lambda r: requested.append(r.url))
        row.locator(".dl > button").click()
        row.locator(".dl-item", has_text="Download Video").click()
        for _ in range(50):
            if any(u.endswith("v.mp4?dl=1") for u in requested):
                break
            page.wait_for_timeout(100)
        # the attachment URL is requested in THIS tab (the CDN's Content-Disposition makes the browser save it); the app stays put
        assert any(u.endswith("v.mp4?dl=1") for u in requested)
        assert page.url.startswith(base) and "#history" in page.url
        expect(row.locator(".item-note")).to_have_text("Download started.")
        assert len(popups) == 0
        ctx.browser.close()


def test_video_error_is_shown_in_the_row(server):
    base, data = server
    with sync_playwright() as p:
        ctx, page = page_for(p, base, mobile=False)
        page.route("**/video-link", lambda r: r.fulfill(status=404, content_type="application/json", body=json.dumps(
            {"error": "video_unavailable", "message": "Direct video download is unavailable for this post."})))
        sign_in(page, base, data, "err@example.com")
        page.goto(base + "/#history")
        page.wait_for_selector("#historyList .item")
        row = page.locator("#historyList .item").nth(0)
        row.locator(".dl > button").click()
        row.locator(".dl-item", has_text="Download Video").click()
        expect(row.locator(".item-note")).to_have_text("Direct video download is unavailable for this post.")
        ctx.browser.close()


def test_app_icons_manifest_and_service_worker(server):
    import urllib.request

    from PIL import Image
    import io

    base, _ = server
    m = json.load(urllib.request.urlopen(base + "/manifest.webmanifest"))
    assert m["theme_color"] == "#00071a" and m["background_color"] == "#00071a"
    purposes = {(i["sizes"], i["purpose"]) for i in m["icons"]}
    assert ("192x192", "any") in purposes and ("512x512", "any") in purposes and ("512x512", "maskable") in purposes
    for icon in m["icons"]:
        r = urllib.request.urlopen(base + icon["src"])
        im = Image.open(io.BytesIO(r.read()))
        assert f"{im.width}x{im.height}" == icon["sizes"], icon
    for path, size in (("/apple-touch-icon.png", 180), ("/static/icons/v3/apple-touch-icon-167.png", 167), ("/favicon.ico", None)):
        data = urllib.request.urlopen(base + path).read()
        im = Image.open(io.BytesIO(data))
        if size:
            assert im.size == (size, size)
    html = urllib.request.urlopen(base + "/").read().decode()
    assert "/static/icons/v3/apple-touch-icon.png" in html and "SPEECH TO TEXT" not in html.upper().replace("SPEECH TO TEXT FOR", "")
    sw = urllib.request.urlopen(base + "/sw.js").read().decode()
    build = json.load(urllib.request.urlopen(base + "/api/config"))["build"]
    assert f"it-static-{build}" in sw and "it-static-v3" not in sw          # the cache name changes with every release
    # the icon is the approved glowing O: navy field, bright cyan/blue ring in the middle, nothing at the very edges
    im = Image.open(io.BytesIO(urllib.request.urlopen(base + "/static/icons/v3/icon-512.png").read())).convert("RGB")
    assert sum(im.getpixel((8, 8))) < 80 and sum(im.getpixel((503, 503))) < 80
    assert im.getpixel((256, 150))[2] > 200                      # the ring's upper arc is bright blue/cyan
    # maskable art stays inside the 80% safe circle: the corners and a ring of margin are plain navy
    mk = Image.open(io.BytesIO(urllib.request.urlopen(base + "/static/icons/v3/icon-maskable-512.png").read())).convert("RGB")
    cx = cy = 256
    for y in range(0, 512, 4):
        for x in range(0, 512, 4):
            if ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5 > 0.40 * 512:
                assert sum(mk.getpixel((x, y))) < 120, (x, y)


def test_other_profile_url_shows_five_links_when_media_is_not_shared(server):
    base, data = server
    links = {"links_only": True, "message": "Instagram does not provide direct media access for these posts. Open a post, then paste its link in SToT to transcribe it.",
             "account": {"username": "ted", "name": "TED Talks", "followers_count": 8587345, "media_count": 2803},
             "items": [{"permalink": f"https://www.instagram.com/reel/R{i}/", "timestamp": f"2026-12-1{i}T10:00:00+0000", "media_type": "VIDEO",
                        "product_type": "REELS", "view_count": 1000 * i, "like_count": 10 * i, "comments_count": i, "media_available": False} for i in range(5, 0, -1)],
             "ilie": [{"schema_version": "x", "platform": "instagram"}]}
    status = {"available": True, "connected": True, "expired": False, "username": "stot_demo", "accounts": [], "selected_account": None}
    posted = []
    with sync_playwright() as p:
        ctx, page = page_for(p, base)
        ctx.grant_permissions([], origin=base)
        page.route("**/api/instagram/status", lambda r: r.fulfill(content_type="application/json", body=json.dumps(status)))

        def jobs(route):
            if route.request.method == "POST":
                posted.append(route.request.post_data or "")
                return route.fulfill(content_type="application/json", body=json.dumps(links))
            route.continue_()

        page.route("**/api/jobs", jobs)
        sign_in(page, base, data, "disc@example.com")
        page.goto(base + "/")
        page.wait_for_timeout(800)
        page.fill("#urlInput", "https://www.instagram.com/ted/")
        expect(page.locator("#linkHint")).to_contain_text("Profile detected (@ted)")
        assert page.locator("#profileYes").count() == 0 and page.locator("#profileConfirm").count() == 0     # no Yes/No step
        page.click("#startBtn")
        expect(page.locator("#linksPanel")).to_be_visible()
        expect(page.locator("#linksTitle")).to_have_text("@ted · TED Talks")
        expect(page.locator("#linksMeta")).to_contain_text("8.6M followers")
        rows = page.locator("#linksList .link-row")
        assert rows.count() == 5
        first = rows.nth(0)
        expect(first.locator(".item-sub")).to_contain_text("Posted")
        expect(first.locator(".item-meta")).to_contain_text("Video not available from Instagram")       # a clear status, no link actions
        assert page.locator("#linksList a, #linksList button").count() == 0                              # no Open / Copy link in customer-facing results
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        assert page.locator("#linksJson").count() == 0 and page.locator("#downloadIlie").count() == 0    # no customer-facing JSON
        assert "max_videos" in posted[0] and "ted" in posted[0]
        expect(page.locator("#results")).to_be_hidden()                       # nothing was queued or charged
        page.screenshot(path=os.path.join(os.path.dirname(__file__), "..", "screenshots", "final", "profile-links-390.png"))
        ctx.browser.close()


def _profile_page(p, base, data, email, entitled, width=390):
    ctx = p.webkit.launch().new_context(viewport={"width": width, "height": 800}, device_scale_factor=2, has_touch=True, is_mobile=True,
                                        service_workers="block")
    page = ctx.new_page()
    status = {"available": True, "connected": True, "expired": False, "username": "stot_demo", "accounts": [], "selected_account": None}
    yts = {"enabled": True, "payments_enabled": False, "sizes": [10, 20, 50, 100], "owner_unlimited": entitled, "entitled": entitled,
           "plan": None, "videos_remaining": None, "period_end": None, "notice": "YouTube transcription is not available yet. It is being tested and will be enabled once it works reliably."}
    page.route("**/api/instagram/status", lambda r: r.fulfill(content_type="application/json", body=json.dumps(status)))
    page.route("**/api/youtube/status", lambda r: r.fulfill(content_type="application/json", body=json.dumps(yts)))
    sign_in(page, base, data, email)
    page.goto(base + "/")
    page.wait_for_timeout(900)
    page.fill("#urlInput", "https://www.instagram.com/ted/")
    return ctx, page


@pytest.mark.parametrize("width", [320, 390])
def test_batch_selector_free_user(server, width):
    base, data = server
    posted = []
    with sync_playwright() as p:
        ctx, page = _profile_page(p, base, data, f"free{width}@example.com", entitled=False, width=width)
        page.route("**/api/jobs", lambda r: (posted.append(1), r.continue_())[1] if r.request.method == "POST" else r.continue_())
        inp = page.locator("#maxVideos")
        expect(inp).to_have_value("5")                                           # default 5
        expect(page.locator("#mvGem")).to_be_hidden()
        assert page.locator("#mvChips").count() == 0 and page.locator("#mvTierText").count() == 0     # one selector, no extra labels
        assert page.locator("[data-own]").count() == 0                           # no Latest 5 / Latest 10 buttons
        page.click("#mvPlus")
        expect(inp).to_have_value("6")
        expect(page.locator("#mvGem")).to_be_visible()                           # more than 5: small gold diamond beside the number
        inp.fill("999"); inp.blur()
        expect(inp).to_have_value("50")                                          # clamped to the maximum
        inp.fill("0"); inp.blur()
        expect(inp).to_have_value("1")
        inp.fill("5"); inp.blur()
        expect(page.locator("#mvGem")).to_be_hidden()
        inp.fill("12"); inp.blur()                                               # directly editable
        expect(inp).to_have_value("12")
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        # no plans page in the self-hosted edition: the legacy "free user is sent to Plans" step was removed
        ctx.browser.close()


def test_batch_selector_owner_keeps_diamond_and_starts_directly(server):
    base, data = server
    posted = []
    with sync_playwright() as p:
        ctx, page = _profile_page(p, base, data, "ownerview@example.com", entitled=True)

        def jobs(route):
            if route.request.method == "POST":
                posted.append(route.request.post_data or "")
                return route.fulfill(status=200, content_type="application/json", body=json.dumps({"links_only": True, "account": {"username": "ted"}, "items": [], "message": ""}))
            route.continue_()

        page.route("**/api/jobs", jobs)
        page.locator("#maxVideos").fill("25"); page.locator("#maxVideos").blur()
        expect(page.locator("#mvGem")).to_be_visible()                            # the diamond stays visible for the owner
        page.click("#startBtn")                                                   # Start Transcription uses the selected number directly
        for _ in range(30):
            if posted:
                break
            page.wait_for_timeout(100)
        assert posted and "25" in posted[0] and page.evaluate("location.hash") != "#subscription"
        ctx.browser.close()


def test_youtube_packages_use_gold_diamond_chips_up_to_100(server):
    base, data = server
    with sync_playwright() as p:
        ctx, page = _profile_page(p, base, data, "yt100@example.com", entitled=True)
        page.click("#ptab-youtube")
        page.fill("#ytInput", "https://www.youtube.com/@Google")
        chips = page.locator("#ytChips .chip")
        assert [c.get_attribute("data-n") for c in chips.all()] == ["10", "20", "50", "100"]     # 100 stays: the 50 cap is Instagram only
        assert all(c.locator(".gem").count() == 1 for c in chips.all())
        page.click('#ytChips .chip[data-n="100"]')
        assert page.input_value("#ytSize") == "100"
        expect(page.locator("#ytNotice")).to_be_visible()
        ctx.browser.close()


def test_copy_button_copies_the_transcript_inside_the_tap(server):
    """Safari only allows a clipboard write inside the tap. The transcript arrives later (slow API), yet the clipboard item must be
    created immediately and must end up holding the TRANSCRIPT, not whatever was copied before (e.g. the post link)."""
    base, data = server
    with sync_playwright() as p:
        ctx, page = page_for(p, base)
        page.add_init_script("""
          window.__events = [];
          window.__clip = null;
          window.ClipboardItem = function (obj) { this.obj = obj; window.__events.push('item-created'); };
          navigator.clipboard.write = function (items) {
            window.__events.push('write-called');
            return items[0].obj['text/plain'].then(function (blob) { return blob.text(); }).then(function (t) { window.__clip = t; window.__events.push('written'); });
          };
          navigator.clipboard.writeText = function (t) { window.__events.push('writeText-fallback'); window.__clip = t; return Promise.resolve(); };""")
        sign_in(page, base, data, "copy@example.com")

        def slow(route):
            import time

            time.sleep(0.8)                                                      # the transcript arrives after the tap has finished
            route.fulfill(content_type="application/json", body=json.dumps({"id": "t1", "text": "Hello world.\n\nSecond paragraph, bonjour!", "language": "en"}))

        page.route("**/api/transcripts/t1", slow)
        page.goto(base + "/#history")
        page.wait_for_selector("#historyList .item")
        page.locator("#historyList .item").nth(0).locator('[aria-label="Copy text"]').tap()
        for _ in range(60):
            if page.evaluate("window.__clip"):
                break
            page.wait_for_timeout(100)
        ev = page.evaluate("window.__events")
        assert page.evaluate("window.__clip") == "Hello world.\n\nSecond paragraph, bonjour!"
        assert ev[:2] == ["item-created", "write-called"] and "writeText-fallback" not in ev     # created in the tap, before the data arrived
        expect(page.locator(".toast, #toast").first).to_contain_text("Copied")
        ctx.browser.close()


def test_connected_account_row_and_no_customer_json(server):
    base, data = server
    with sync_playwright() as p:
        ctx, page = _profile_page(p, base, data, "conn@example.com", entitled=True)
        expect(page.locator("#igConnectBtn")).to_be_hidden()                      # connected: no Connect button
        expect(page.locator("#igUser")).to_have_text("Connected: @stot_demo")
        expect(page.locator("#igDisconnect")).to_be_visible()
        assert page.locator("#igConnected .btn-secondary").count() == 0           # nothing but the name and Disconnect
        for sel in ("#downloadIlie", "#linksJson", "[data-own]", "#profileYes", "#profileNo", "#profileConfirm"):
            assert page.locator(sel).count() == 0, sel
        assert "JSON" not in page.inner_text("body")
        ctx.browser.close()


def test_skipped_post_with_reachable_video_gets_only_the_video_arrow(server):
    base, data = server
    recs = [rec(1, "instagram.com/reel/NOSPEECH1/", status="skipped", error_code="no_speech", can_video=True),
            rec(2, "instagram.com/reel/GONE0001/", status="skipped", error_code="media_unavailable", can_video=False),
            rec(3, "instagram.com/reel/OKAY0001/", can_video=True, media_formats=["mp3"])]
    with sync_playwright() as p:
        ctx = p.webkit.launch().new_context(**p.devices["iPhone 15"], service_workers="block")
        page = ctx.new_page()
        page.route("**/api/history*", lambda r: r.fulfill(content_type="application/json", body=json.dumps({"items": recs})))
        sign_in(page, base, data, "skipvid@example.com")
        page.goto(base + "/#history")
        page.wait_for_selector("#historyList .item")
        rows = page.locator("#historyList .item")
        assert rows.nth(0).locator('[aria-label="Download Video"]').count() == 1       # no speech, video still downloadable
        assert rows.nth(0).locator('[aria-label="Copy text"]').count() == 0 and rows.nth(0).locator('[aria-label="Download TXT"]').count() == 0
        assert rows.nth(1).locator(".item-actions .icon-btn").count() == 1               # only Delete: no stale download button
        rows.nth(2).locator(".dl > button").tap()
        assert [t.strip() for t in rows.nth(2).locator(".dl-item").all_inner_texts()] == ["Download TXT", "Download MP3", "Download Video"]
        ctx.browser.close()


def test_release_serves_fresh_page_assets_and_worker(server):
    import re
    import urllib.request

    base, _ = server
    r = urllib.request.urlopen(base + "/")
    build = r.headers["X-Build"]
    assert "no-cache" in r.headers["Cache-Control"]                                  # the page itself is always revalidated
    html = r.read().decode()
    assert f"app.js?v={build}" in html and f"app.css?v={build}" in html
    js = urllib.request.urlopen(f"{base}/static/js/app.js?v={build}")
    assert "immutable" in js.headers["Cache-Control"]                                # versioned URL: cached for good, replaced next release
    assert "no-cache" in urllib.request.urlopen(base + "/static/img/stot-wordmark.png").headers["Cache-Control"]
    sw = urllib.request.urlopen(base + "/sw.js")
    assert f"it-static-{build}" in sw.read().decode() and "no-cache" in sw.headers["Cache-Control"]
    cfg = json.load(urllib.request.urlopen(base + "/api/config"))
    assert cfg["build"] == build                                                      # the About screen shows the same identifier
