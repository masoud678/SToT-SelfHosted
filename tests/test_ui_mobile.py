"""iPhone Safari layout and end-to-end UI flow, using Playwright WebKit (Safari's engine)
with iPhone device emulation. Opt in with RUN_UI=1. Screenshots go to screenshots/after/.

This is emulation, not a physical iPhone: test on a real device before release."""
import os
import re
import socket
import subprocess
import sys
import time

import pytest

from conftest import ROOT

pytestmark = pytest.mark.skipif(os.environ.get("RUN_UI") != "1", reason="set RUN_UI=1")
SHOTS = ROOT / "screenshots" / "after"
LIVE = os.environ.get("LIVE_INSTAGRAM") == "1"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    data = tmp_path_factory.mktemp("uidata")
    port = free_port()
    env = os.environ | {
        "APP_ENV": "development", "DATA_DIR": str(data), "MODELS_DIR": str(ROOT / "data" / "models"),
        "BASE_URL": f"http://127.0.0.1:{port}", "SECRET_KEY": "ui-test", "EMAIL_RESEND_COOLDOWN_S": "5",
        "MIN_FREE_RAM_MB": "0", "MAX_CPU_PERCENT": "101", "MIN_FREE_DISK_MB": "0",
        "MAX_REQUESTS_PER_DAY": "2",  # small limit so the daily-limit error state can be captured
    }
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}", data
    proc.terminate()
    proc.wait(10)


def no_horizontal_overflow(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def shot(page, name, full=True):
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / name), full_page=full)


def test_iphone_flow(server, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    base, data = server
    with sync_playwright() as p:
        browser = p.webkit.launch()
        ctx = browser.new_context(**p.devices["iPhone 15"], accept_downloads=True)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))

        # ---- signed-out home
        page.goto(base + "/")
        expect(page.locator(".hero h1")).to_have_text("Transcribe Instagram Videos")
        assert page.locator(".hero p").count() == 0, "descriptive paragraph must be removed"
        assert [t.inner_text().strip() for t in page.locator(".ptab").all()] == ["Instagram", "YouTube"], "only the two supported platforms"
        assert "tiktok" not in page.content().lower() and "facebook.com" not in page.content().lower()
        assert page.locator("#linkCaution").count() == 0, "no permanent warning is shown"
        expect(page.locator(".footer-name")).to_have_text("SToT open source")
        expect(page.locator("#maxVideosField")).to_be_hidden()
        expect(page.locator("#quotaLine")).to_contain_text("Limits: 2 requests and 30 minutes")
        assert no_horizontal_overflow(page)
        shot(page, "01-home-signed-out.png")

        # ---- link type detection
        page.fill("#urlInput", "https://www.instagram.com/natgeo/")
        # Profile batches are switched off by default: the confirmation is shown but cannot be used.
        expect(page.locator("#maxVideosField")).to_be_visible()
        expect(page.locator("#maxVideos")).to_be_disabled()
        expect(page.locator("#mvPlus")).to_be_visible()
        expect(page.locator("#linkHint")).to_have_text("Profile transcription is currently unavailable. Please use individual video links.")
        shot(page, "02-profile-detected.png", full=False)
        page.fill("#urlInput", "https://www.instagram.com/reel/C1a2B3c4D5e/")
        expect(page.locator("#maxVideosField")).to_be_hidden()
        expect(page.locator("#linkHint")).to_contain_text("Reel detected")
        page.fill("#urlInput", "https://youtube.com/watch?v=1")
        expect(page.locator("#linkHint")).to_have_text("Only Instagram links are supported.")
        shot(page, "13-error-invalid-link.png", full=False)

        # ---- model picker
        page.click("#modelBtn")
        opts = page.locator(".model-opt")
        expect(opts).to_have_count(3)
        expect(opts.nth(0)).to_contain_text("Standard")
        expect(opts.nth(0)).to_contain_text("Whisper Base")
        expect(opts.nth(0)).to_contain_text("Local")
        for i, (tier, name) in enumerate([("Advanced", "Whisper Large V3 Turbo"), ("Professional", "Whisper Large V3")], start=1):
            expect(opts.nth(i)).to_contain_text(tier)
            expect(opts.nth(i)).to_contain_text(name)
            expect(opts.nth(i)).to_contain_text("Not enabled")
            expect(opts.nth(i)).to_have_attribute("aria-disabled", "true")
            expect(opts.nth(i).locator("img.diamond")).to_have_count(1)
        assert opts.nth(0).locator("img.diamond").count() == 0
        shot(page, "03-model-picker.png")
        opts.nth(2).click(force=True)  # a user tapping a disabled premium option
        expect(page.locator("#modelBtnText")).to_have_text("Standard — Whisper Base")
        page.keyboard.press("Escape")

        # ---- sign-in sheet: mandatory checkbox gates both methods
        page.click("#startBtn")
        expect(page.locator("#authSheet")).to_be_visible()
        expect(page.locator("#acceptTerms")).not_to_be_checked()
        expect(page.locator("#optTelemetry")).not_to_be_checked()
        expect(page.locator("#authSheet .check").first).to_have_text("I agree to the Privacy Policy & Terms of Use.")
        expect(page.locator("#authSheet .check.optional")).to_contain_text(
            "Help improve SToT by sharing anonymous performance data. (Optional)")
        expect(page.locator("#emailBtn")).to_be_disabled()
        expect(page.locator("#googleBtn")).to_be_disabled()
        expect(page.locator("#googleHint")).to_be_visible()     # no Google credentials configured locally
        link = page.locator('#authSheet a[href="/legal"]').first
        assert link.evaluate("e => getComputedStyle(e).color") in ("rgb(26, 108, 246)",)
        shot(page, "04-sign-in-sheet.png", full=False)
        page.check("#acceptTerms")
        expect(page.locator("#emailBtn")).to_be_enabled()
        page.fill("#emailInput", "iphone.tester@example.com")
        page.click("#emailBtn")
        expect(page.locator("#authSent")).to_be_visible()
        expect(page.locator("#resendBtn")).to_be_disabled()
        expect(page.locator("#resendBtn")).to_contain_text("Resend link in")
        shot(page, "05-email-sent.png", full=False)
        expect(page.locator("#resendBtn")).to_be_enabled(timeout=8000)

        eml = sorted((data / "dev_outbox").glob("*.eml"))[-1].read_text(encoding="utf-8")
        token = re.search(r"#token=([A-Za-z0-9_\-]+)", eml).group(1)
        page.goto(f"{base}/verify#token={token}")
        page.click("#vBtn")
        page.wait_for_url(re.compile(r".*/#home$"))
        expect(page.locator("#quotaLine")).to_contain_text("2 of 2 requests remaining today.")
        expect(page.locator("#quotaLine")).to_contain_text("resets in")
        shot(page, "06-home-signed-in.png")

        # Live Instagram steps need network access to instagram.com: opt in with LIVE_INSTAGRAM=1.
        if LIVE:
            # ---- real TED reel link -> real retrieval -> Whisper -> transcript (Mission 03)
            page.fill("#urlInput", "https://www.instagram.com/ted/reel/Dgi2Wm0hl-7/")
            expect(page.locator("#linkHint")).to_contain_text("Reel detected")
            page.click("#startBtn")
            expect(page.locator("#progressTitle")).to_contain_text("Processing video 1 of 1", timeout=60000)
            shot(page, "16-link-progress.png", full=False)
            expect(page.locator("#progressTitle")).to_have_text("Completed", timeout=240000)
            expect(page.locator("#resultList")).to_contain_text("instagram.com/reel/Dgi2Wm0hl-7")
            expect(page.locator("#resultList")).to_contain_text("cheat")
            expect(page.locator("#quotaLine")).to_contain_text("1 of 2 requests remaining today.")
            shot(page, "17-link-transcript.png")

            # ---- real silent Instagram reel: error state, request refunded
            page.fill("#urlInput", "https://www.instagram.com/reel/Chunk8-jurw/")
            page.click("#startBtn")
            expect(page.locator("#progressTitle")).to_have_text(re.compile("Failed|Completed"), timeout=120000)
            if page.locator("#progressTitle").inner_text() == "Failed":
                expect(page.locator("#progressMsg")).not_to_contain_text("private")
                expect(page.locator("#quotaLine")).to_contain_text("1 of 2 requests remaining today.")
                expect(page.locator("#resultList")).to_contain_text("Instagram provided no audio")
                shot(page, "14-error-instagram-reel.png")

        # ---- upload a real speech video and watch real progress
        from test_real_pipeline import tts_wav
        import imageio_ffmpeg
        wav, mp4 = tmp_path / "s.wav", tmp_path / "speech.mp4"
        tts_wav(wav)
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                        "color=c=blue:s=160x120:r=10", "-i", str(wav), "-shortest", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", str(mp4)], check=True)
        page.click("#tab-upload")
        if not LIVE:   # without the live reel, spend the first of the two daily requests on a first upload
            page.set_input_files("#fileInput", str(mp4))
            page.click("#startBtn")
            expect(page.locator("#progressTitle")).to_have_text("Completed", timeout=180000)
            expect(page.locator("#quotaLine")).to_contain_text("1 of 2 requests remaining today.")
        page.set_input_files("#fileInput", str(mp4))
        expect(page.locator("#fileName")).to_contain_text("speech.mp4")
        page.click("#startBtn")
        expect(page.locator("#progress")).to_be_visible()
        expect(page.locator("#cancelBtn")).to_be_visible()
        expect(page.locator("#progressTitle")).to_contain_text("Processing video 1 of 1", timeout=60000)
        shot(page, "07-progress.png")
        expect(page.locator("#progressTitle")).to_have_text("Completed", timeout=180000)
        expect(page.locator("#quotaLine")).to_contain_text("0 of 2 requests remaining today.")
        expect(page.locator("#resultList")).to_contain_text("quick brown fox")
        assert no_horizontal_overflow(page)
        shot(page, "08-completed-results.png")

        with page.expect_download() as dl:
            page.locator('#resultList a[aria-label="Download TXT"]').first.click()      # one compact arrow: with TXT as the only format it downloads directly
        path = dl.value.path()
        assert dl.value.suggested_filename.endswith(".txt")
        assert "quick brown fox" in open(path, encoding="utf-8").read().lower()

        page.locator("#resultList button", has_text="Preview").first.click()
        expect(page.locator("#viewerSheet")).to_be_visible()
        expect(page.locator("#viewerText")).to_contain_text("quick brown fox")
        shot(page, "09-transcript-preview.png", full=False)
        page.locator("#viewerSheet [data-close]").click()

        # ---- daily limit reached: rejected by the backend, shown to the user
        page.click("#startBtn")
        expect(page.locator("#toast")).to_contain_text("You have used all of today's requests.")
        shot(page, "15-error-daily-limit.png", full=False)

        # ---- settings, consent withdrawal
        page.goto(base + "/#settings")
        expect(page.locator("#acctEmail")).to_have_text("iphone.tester@example.com")
        expect(page.locator("#telemetryToggle")).not_to_be_checked()
        page.locator("#telemetryToggle").check()
        expect(page.locator("#toast")).to_contain_text("anonymous performance data is on")
        page.locator("#telemetryToggle").uncheck()
        expect(page.locator("#toast")).to_contain_text("Consent withdrawn")
        assert no_horizontal_overflow(page)
        shot(page, "10-settings.png")

        # ---- legal page
        page.goto(base + "/legal")
        expect(page.locator(".draft-banner")).to_contain_text("DRAFT")
        expect(page.locator("#legalBody h1")).to_have_count(2)       # Privacy Policy + Terms of Use
        expect(page.locator("#legalBody h1").nth(0)).to_have_text("Privacy Policy")
        expect(page.locator("#legalBody h1").nth(1)).to_have_text("Terms of Use")
        assert no_horizontal_overflow(page)
        shot(page, "11-legal.png", full=False)

        # ---- delete account
        page.goto(base + "/#settings")
        page.locator(".danger-zone summary").click()
        expect(page.locator("#deleteBtn")).to_be_disabled()
        page.fill("#deleteConfirm", "DELETE")
        page.click("#deleteBtn")
        expect(page.locator("#toast")).to_contain_text("deleted")
        expect(page.locator("#quotaLine")).to_contain_text("Sign in to start")

        # Playwright's screenshot() injects a <style> element, which our CSP (correctly) refuses.
        # Verified separately: without screenshots the app logs no console errors at all.
        errors = [e for e in errors if not e.startswith("Refused to apply a stylesheet")]
        # The daily-limit step deliberately triggers a 429, which WebKit logs as a resource error.
        errors = [e for e in errors if "status of 429" not in e]
        assert errors == [], errors

        # ---- desktop reference layout
        desk = browser.new_page(viewport={"width": 1440, "height": 900})
        desk.goto(base + "/")
        expect(desk.locator(".sidebar")).to_be_visible()
        shot(desk, "12-desktop.png", full=False)
        browser.close()
