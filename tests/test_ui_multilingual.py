"""Persian/Arabic/mixed-direction rendering and content integrity in the browser (Chromium, Firefox, WebKit engines; EMULATED, not physical devices).
A real transcript row is written into the test server's database, then: Preview, Copy and the TXT download are compared byte for byte
with the stored text; each line is checked for its own text direction; HTML in transcripts must never execute. Opt in with RUN_UI=1."""
import json
import os
import sqlite3
import uuid

import pytest
from playwright.sync_api import expect, sync_playwright

from test_ui_connect_button import sign_in, start

pytestmark = pytest.mark.skipif(os.environ.get("RUN_UI") != "1", reason="set RUN_UI=1")

PERSIAN = ("سلام به همه. امروز درباره ESP32 و Wi-Fi صحبت می‌کنیم.\n"
           "\n"
           "قیمت ۱۲۰ دلار است؛ آیا ارزش خرید دارد؟ «بله» گفت.\n"
           "The ESP-NOW protocol is fast: 250 kbps.\n"
           "برای نصب از Python 3.12 و pip استفاده کنید.\n"
           "مرحبا بالعالم، هذا نص عربي للاختبار.")
XSS = '<img src=x onerror="window.__xss=1"> <script>window.__xss2=1</script> **bold** &amp; <b>tag</b>'


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    proc, base, data = start(tmp_path_factory, "multiling", {})
    yield base, data
    proc.terminate()
    proc.wait(10)


def insert(data, email, label, text, lang="fa"):
    con = sqlite3.connect(data / "instatranscribe.db")
    uid = con.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()[0]
    jid, tid, now = uuid.uuid4().hex, uuid.uuid4().hex, "2026-12-20T10:00:00+00:00"
    con.execute("INSERT INTO jobs(id, user_id, quota_key, quota_day, source_type, source_label, source_ref, max_videos, language, model, status, stage, created_at, "
                "finished_at) VALUES(?,?,?,?,?,?,?,?,?,?, 'completed', 'Completed', ?, ?)", (jid, uid, "k", "2026-12-20", "upload", label, "ref", 1, "auto", "base", now, now))
    con.execute("INSERT INTO transcripts(id, job_id, user_id, idx, source_label, language, duration_s, status, error_code, text, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (tid, jid, uid, 1, label, lang, 41.0, "completed", None, text, now))
    con.commit(); con.close()
    return tid


@pytest.mark.parametrize("engine", ["webkit", "chromium", "firefox"])
def test_persian_and_mixed_text_renders_copies_and_downloads_identically(server, engine):
    base, data = server
    email = f"fa-{engine}@example.com"
    with sync_playwright() as p:
        browser = getattr(p, engine).launch()
        ctx = browser.new_context(viewport={"width": 390, "height": 844}, service_workers="block", has_touch=False)
        page = ctx.new_page()
        sign_in(page, base, data, email)
        tid = insert(data, email, "فایل صوتی نمونه.mp4", PERSIAN)
        page.add_init_script("""
          window.ClipboardItem = function (o) { this.o = o; };
          const def = (name, fn) => Object.defineProperty(navigator.clipboard, name, { value: fn, configurable: true, writable: true });   // works in every engine
          def('write', function (items) { return items[0].o['text/plain'].then(b => b.text()).then(t => { window.__clip = t; }); });
          def('writeText', function (t) { window.__clip = t; return Promise.resolve(); });""")
        page.goto(base + "/#history")
        page.reload()                                                                                        # a hash-only navigation would not re-run the init script
        page.wait_for_selector("#historyList .item")
        row = page.locator("#historyList .item").first
        expect(row.locator(".item-title")).to_have_text("فایل صوتی نمونه.mp4")                          # Persian label shown in History
        # --- Preview: one paragraph per line, each with its own direction
        row.locator('[aria-label="Preview transcript"]').click()
        expect(page.locator("#viewerMeta")).to_contain_text("Accuracy is limited for this language with the Standard model")     # honest note for Persian
        page.wait_for_selector("#viewerText p")
        paras = page.locator("#viewerText p")
        lines = PERSIAN.split("\n")
        assert paras.count() == len(lines)
        shown = [t.replace(" ", "") for t in paras.all_inner_texts()]
        assert shown == [l for l in lines]                                                                  # nothing translated, summarised or reordered
        rtl = page.evaluate("[...document.querySelectorAll('#viewerText p')].map(p => p.matches(':dir(rtl)'))")
        assert rtl == [True, False, True, False, True, True], rtl                                           # fa, blank, fa, EN line, mixed fa+EN, ar
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        # --- Copy (Preview sheet and History row) is the stored text exactly
        page.click("#viewerCopy")
        for _ in range(40):
            if page.evaluate("window.__clip"):
                break
            page.wait_for_timeout(100)
        assert page.evaluate("window.__clip") == PERSIAN
        page.evaluate("window.__clip = null")
        page.click("#viewerSheet [data-close]")
        row.locator('[aria-label="Copy text"]').click()
        for _ in range(40):
            if page.evaluate("window.__clip"):
                break
            page.wait_for_timeout(100)
        assert page.evaluate("window.__clip") == PERSIAN
        # --- TXT download: UTF-8 bytes, charset declared, identical text
        r = page.request.get(f"{base}/api/transcripts/{tid}/txt")
        assert r.status == 200 and "charset=utf-8" in r.headers["content-type"].lower() and "attachment" in r.headers["content-disposition"]
        assert r.body().decode("utf-8") == PERSIAN and r.body() == PERSIAN.encode("utf-8")
        assert "�" not in r.text()
        browser.close()


@pytest.mark.parametrize("engine", ["webkit", "chromium", "firefox"])
def test_html_in_transcripts_and_labels_is_displayed_as_text_never_executed(server, engine):
    base, data = server
    email = f"xss-{engine}@example.com"
    with sync_playwright() as p:
        browser = getattr(p, engine).launch()
        page = browser.new_context(service_workers="block").new_page()
        sign_in(page, base, data, email)
        insert(data, email, "<img src=x onerror=window.__xss=1>.mp4", XSS, "en")
        page.goto(base + "/#history")
        page.wait_for_selector("#historyList .item")
        row = page.locator("#historyList .item").first
        expect(row.locator(".item-title")).to_have_text("<img src=x onerror=window.__xss=1>.mp4")
        row.locator('[aria-label="Preview transcript"]').click()
        page.wait_for_selector("#viewerText p")
        assert page.locator("#viewerText p").first.inner_text() == XSS                                      # literal text
        expect(page.locator("#viewerMeta")).not_to_contain_text("Accuracy is limited")                       # no warning for a well-supported language
        page.wait_for_timeout(500)
        assert page.evaluate("window.__xss === undefined && window.__xss2 === undefined")
        assert page.locator("#viewerText img, #viewerText script, #viewerText b, #historyList img").count() == 0
        browser.close()


def test_youtube_tab_offers_the_users_own_file_as_the_lawful_alternative(server):
    base, data = server
    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15"], service_workers="block").new_page()
        page.goto(base + "/")
        page.wait_for_timeout(800)
        page.click("#ptab-youtube")
        expect(page.locator("#ytNotice")).to_be_visible()                                                    # honest: not available yet
        expect(page.locator("#ytUploadAlt")).to_be_visible()
        page.click("#ytUploadAlt")
        expect(page.locator("#panel-upload")).to_be_visible()                                                # lands on Upload Video
        expect(page.locator("#ptab-instagram")).to_have_attribute("aria-selected", "true")
        browser.close()
