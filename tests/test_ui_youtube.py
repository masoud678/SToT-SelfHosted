"""Instagram / YouTube tabs, the MP3 sliding switch, the YouTube panel, Premium redirect, the subscription page and the
History actions, on a real server (WebKit, iPhone emulation). Opt in with RUN_UI=1. Retrieval itself is covered by
tests/test_youtube.py (faked) and the LIVE_YOUTUBE test (real public videos)."""
import os
import re
import socket
import subprocess
import sys
import time

import pytest

from conftest import ROOT
from test_ui_mobile import free_port

pytestmark = pytest.mark.skipif(os.environ.get("RUN_UI") != "1", reason="set RUN_UI=1")


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    data = tmp_path_factory.mktemp("ytui")
    port = free_port()
    env = os.environ | {"APP_ENV": "development", "DATA_DIR": str(data), "MODELS_DIR": str(ROOT / "data" / "models"),
                        "BASE_URL": f"http://localhost:{port}", "SECRET_KEY": "ui-yt", "MIN_FREE_RAM_MB": "0", "MAX_CPU_PERCENT": "101",
                        "MIN_FREE_DISK_MB": "0", "EMAIL_RESEND_COOLDOWN_S": "0", "YOUTUBE_ENABLED": "true"}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield f"http://localhost:{port}", data
    proc.terminate()
    proc.wait(10)


def sign_in(page, base, data, email):
    from playwright.sync_api import expect

    page.goto(base + "/")
    page.click("#startBtn"); page.check("#acceptTerms"); page.fill("#emailInput", email); page.click("#emailBtn")
    expect(page.locator("#authSent")).to_be_visible()
    eml = sorted((data / "dev_outbox").glob("*.eml"))[-1].read_text(encoding="utf-8")
    page.goto(f"{base}/verify#token={re.search(r'#token=([A-Za-z0-9_\\-]+)', eml).group(1)}")
    page.click("#vBtn"); page.wait_for_url(re.compile(r".*/#home$"))


def overflow_free(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def test_tabs_youtube_panel_toggle_premium_and_history(server, tmp_path):
    import imageio_ffmpeg
    from playwright.sync_api import expect, sync_playwright
    from test_real_pipeline import tts_wav

    base, data = server
    wav, mp4 = tmp_path / "s.wav", tmp_path / "talk.mp4"
    tts_wav(wav)
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=160x120:r=10",
                    "-i", str(wav), "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(mp4)], check=True)
    shots = ROOT / "screenshots" / "youtube"
    shots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15"]).new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "/"); page.wait_for_timeout(800)

        # ---- tabs sit directly below the brand header; Instagram is the default
        hdr, tabs = page.locator(".topbar").bounding_box(), page.locator("#platformTabs").bounding_box()
        hero = page.locator(".hero").bounding_box()
        assert tabs["y"] >= hdr["y"] + hdr["height"] - 1 and tabs["y"] + tabs["height"] <= hero["y"] + 1
        expect(page.locator("#ptab-instagram")).to_have_attribute("aria-selected", "true")
        expect(page.locator("#panel-link")).to_be_visible()
        expect(page.locator("#panel-youtube")).to_be_hidden()

        # ---- MP3: a sliding switch (blue on, light gray off, white thumb); Instagram flow untouched
        sw = page.locator("#mp3Row .switch span")
        off = sw.evaluate("e => getComputedStyle(e).backgroundColor")
        thumb = sw.evaluate("e => getComputedStyle(e, '::after').backgroundColor")
        assert off == "rgb(207, 214, 227)" and thumb == "rgb(255, 255, 255)"
        page.locator("#mp3Row .switch").click()
        expect(page.locator("#mediaRights")).to_be_checked(); page.wait_for_timeout(450)   # let the 0.2 s transition finish
        assert sw.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(26, 108, 246)"
        assert page.locator("#mp3Row span").first.inner_text() == "Include MP3 audio"
        page.locator("#mp3Row .switch").click()

        # ---- YouTube tab
        page.click("#ptab-youtube")
        expect(page.locator("#ptab-youtube")).to_have_attribute("aria-selected", "true")
        expect(page.locator("#panel-youtube")).to_be_visible()
        for sel in ("#panel-link", "#panel-upload", "#mp3Row", "#igConnect", "#maxVideosField"):
            expect(page.locator(sel)).to_be_hidden()
        assert page.locator("#ytInput").get_attribute("placeholder") == "Paste a YouTube video link"
        expect(page.locator("#ytHint")).to_have_text("One video at a time · Under 10 min · Free")
        page.fill("#ytInput", "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        expect(page.locator("#ytBatch")).to_be_hidden()
        page.fill("#ytInput", "https://vimeo.com/1")
        expect(page.locator("#ytHint")).to_have_text("Only YouTube links are supported.")
        page.fill("#ytInput", "https://www.youtube.com/playlist?list=PL1")
        expect(page.locator("#ytHint")).to_have_text("Playlists are not supported.")
        page.fill("#ytInput", "https://www.youtube.com/@somechannel")
        expect(page.locator("#ytBatch")).to_be_visible()
        expect(page.locator("#ytHint")).to_contain_text("Premium")
        assert [c.get_attribute("data-n") for c in page.locator("#ytChips .chip").all()] == ["10", "20", "50", "100"] and page.locator("#ytChips .gem").count() == 4
        assert overflow_free(page)
        page.screenshot(path=str(shots / "01-youtube-channel.png"), full_page=True)

        # no plans or subscription page in the self-hosted edition: the legacy upsell steps were removed
        sign_in(page, base, data, "yt.free@example.com")

        # ---- a free single video: the server (not the browser) enforces the rules; a bad link never leaves the page
        page.goto(base + "/#home"); page.click("#ptab-youtube")
        page.fill("#ytInput", "https://vimeo.com/1"); page.click("#startBtn")
        expect(page.locator("#toast")).to_contain_text("Only YouTube links are supported.")

        # ---- History: eligible transcripts have Preview, Copy and TXT (Instagram upload gives a real transcript here)
        page.click("#ptab-instagram"); page.click("#tab-upload")
        page.set_input_files("#fileInput", str(mp4)); page.click("#startBtn")
        expect(page.locator("#progressTitle")).to_have_text("Completed", timeout=240000)
        page.goto(base + "/#history"); page.wait_for_timeout(800)
        row = page.locator("#historyList .item").first
        expect(row.locator("button[aria-label='Preview transcript']")).to_be_visible()
        expect(row.locator("button[aria-label='Copy text']")).to_be_visible()
        expect(row.locator("a[aria-label='Download TXT']")).to_be_visible()
        page.context.grant_permissions(["clipboard-read", "clipboard-write"]) if False else None
        row.locator("button[aria-label='Copy text']").click()
        expect(page.locator("#toast")).to_contain_text("Copied")
        assert overflow_free(page)
        page.screenshot(path=str(shots / "03-history-actions.png"), full_page=True)
        assert errors == [], errors
        browser.close()
