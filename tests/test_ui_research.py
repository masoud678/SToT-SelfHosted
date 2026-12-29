"""Mission 03.2 UI: research popup + Settings, iPhone 17 (Playwright WebKit), real server,
real Whisper. Opt in with RUN_UI=1. Screenshots: PREVIEW/research/."""
import base64
import os
import re
import subprocess
import sys

import pytest

from conftest import ROOT
from test_ui_mobile import free_port

pytestmark = pytest.mark.skipif(os.environ.get("RUN_UI") != "1", reason="set RUN_UI=1")
OUT = ROOT / "PREVIEW" / "research"


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    import socket
    import time

    data = tmp_path_factory.mktemp("rdata")
    port = free_port()
    env = os.environ | {
        "APP_ENV": "development", "DATA_DIR": str(data / "app"), "MODELS_DIR": str(ROOT / "data" / "models"),
        "BASE_URL": f"http://127.0.0.1:{port}", "SECRET_KEY": "ui-research", "EMAIL_RESEND_COOLDOWN_S": "0",
        "MIN_FREE_RAM_MB": "0", "MAX_CPU_PERCENT": "101", "MIN_FREE_DISK_MB": "0", "MAX_REQUESTS_PER_DAY": "10",
        "RESEARCH_PROGRAM_ENABLED": "true", "RESEARCH_COLLECTION_ENABLED": "true",
        "RESEARCH_ENCRYPTION_KEY": base64.urlsafe_b64encode(b"r" * 32).decode(),
        "RESEARCH_DATA_DIR": str(data / "research"),
        # Production configuration: only the educational-insights category is enabled, so the consent
        # request appears after the FIRST success, when the user prepares the second transcription.
        "RESEARCH_ENABLED_CATEGORIES": "ilie_education_insights",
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


def test_research_popup_iphone(server, tmp_path):
    from playwright.sync_api import expect, sync_playwright
    from test_real_pipeline import tts_wav
    import imageio_ffmpeg

    base, data = server
    OUT.mkdir(parents=True, exist_ok=True)
    wav, mp4 = tmp_path / "s.wav", tmp_path / "talk.mp4"
    tts_wav(wav)
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=blue:s=160x120:r=10", "-i", str(wav), "-shortest", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(mp4)], check=True)

    with sync_playwright() as p:
        browser = p.webkit.launch()
        ctx = browser.new_context(**p.devices["iPhone 17"], accept_downloads=True)

        def sign_in(page, email):
            page.goto(base + "/")
            page.click("#startBtn")
            page.check("#acceptTerms")
            page.fill("#emailInput", email)
            page.click("#emailBtn")
            expect(page.locator("#authSent")).to_be_visible()
            emls = sorted((data / "app" / "dev_outbox").glob("*.eml"))
            token = re.search(r"#token=([A-Za-z0-9_\-]+)", emls[-1].read_text(encoding="utf-8")).group(1)
            page.goto(f"{base}/verify#token={token}")
            page.click("#vBtn")
            page.wait_for_url(re.compile(r".*/#home$"))
            expect(page.locator("#quotaLine")).to_contain_text("requests remaining today")

        counter = {"n": 0}

        def choose_file(page):
            # A new file each time, as a real user picks a new video (re-selecting the same path fires no change event).
            counter["n"] += 1
            clip = tmp_path / f"talk{counter['n']}.mp4"
            clip.write_bytes(mp4.read_bytes())
            page.click("#tab-upload")
            page.set_input_files("#fileInput", str(clip))

        def transcribe(page, expect_prompt=False):
            choose_file(page)
            if expect_prompt:
                return
            page.click("#startBtn")
            expect(page.locator("#progressTitle")).to_have_text("Completed", timeout=180000)

        def shot(page, name):
            page.wait_for_timeout(500)
            page.screenshot(path=str(OUT / name), full_page=False)

        # ---- account A: accepts
        page = ctx.new_page()
        sign_in(page, "researcher.a@example.com")
        choose_file(page)
        page.wait_for_timeout(2500)
        expect(page.locator("#researchSheet")).to_be_hidden()            # never before the first success
        page.click("#startBtn")
        expect(page.locator("#progressTitle")).to_have_text("Completed", timeout=180000)
        page.wait_for_timeout(1500)
        expect(page.locator("#researchSheet")).to_be_hidden()            # never during or right after processing
        choose_file(page)                                                # preparing the SECOND transcription
        expect(page.locator("#researchSheet")).to_be_visible(timeout=8000)
        expect(page.locator("#researchTitle")).to_have_text("Help improve SToT")
        expect(page.locator(".research-text").first).to_contain_text("never transcripts, audio, video, links or account details")
        expect(page.locator("#researchAllow")).to_have_text("Allow")
        expect(page.locator("#researchDecline")).to_have_text("Not Now")
        expect(page.locator(".research-foot").first).to_have_text(
            "Optional. Change or withdraw anytime in Settings.")
        expect(page.locator(".research-link")).to_have_text(["Privacy Policy", "Research & Data Policy"])
        page.wait_for_timeout(400)   # let the opening animation finish before measuring
        a, d = page.locator("#researchAllow").bounding_box(), page.locator("#researchDecline").bounding_box()
        assert abs(a["width"] - d["width"]) < 1 and abs(a["height"] - d["height"]) < 1   # equally accessible
        vh = page.viewport_size["height"]
        for sel in ("#researchAllow", "#researchDecline"):               # both actions fully visible (no clipping)
            box = page.locator(sel).bounding_box()
            assert box["y"] >= 0 and box["y"] + box["height"] <= vh, (sel, box, vh)
        shot(page, "01-research-popup.png")
        page.click("#researchAllow")                                     # one explicit category: consent is recorded directly
        expect(page.locator("#researchSheet")).to_be_hidden()
        expect(page.locator("#toast")).to_contain_text("research choices are saved")

        # the second transcription runs and the popup is not shown again
        page.click("#startBtn")
        expect(page.locator("#quotaLine")).to_contain_text("8 of 10 requests remaining")   # the 2nd job really started
        expect(page.locator("#progressTitle")).to_have_text("Completed", timeout=180000)
        choose_file(page)
        page.wait_for_timeout(2500)
        expect(page.locator("#researchSheet")).to_be_hidden()
        page.goto(base + "/#settings")
        expect(page.locator("#researchSection")).to_be_visible()
        expect(page.locator("#researchStatus")).to_contain_text("You are participating")
        expect(page.locator("#researchCatsSummary")).to_contain_text("Educational and research insights")
        expect(page.locator("#researchDelete")).to_contain_text("(1)")   # one insight record from the second transcription
        page.locator("#researchSection").scroll_into_view_if_needed()
        shot(page, "04-settings-participating.png")
        page.click("#researchWithdraw")
        expect(page.locator("#researchStatus")).to_contain_text("You withdrew your consent")
        page.click("#researchDelete")
        page.click("#researchDelete")
        expect(page.locator("#toast")).to_contain_text("contributions were deleted")
        expect(page.locator("#researchDelete")).to_be_hidden()
        page.locator("#researchSection").scroll_into_view_if_needed()
        shot(page, "05-settings-withdrawn.png")
        assert not list((data / "research").rglob("*.rec"))

        # ---- account B: declines; app keeps working, never asked again
        ctx2 = browser.new_context(**p.devices["iPhone 17"])
        page2 = ctx2.new_page()
        sign_in(page2, "researcher.b@example.com")
        transcribe(page2)
        choose_file(page2)
        expect(page2.locator("#researchSheet")).to_be_visible(timeout=8000)
        page2.click("#researchDecline")
        expect(page2.locator("#toast")).to_contain_text("Nothing will be shared")
        shot(page2, "06-declined.png")
        page2.click("#startBtn")
        expect(page2.locator("#quotaLine")).to_contain_text("8 of 10 requests remaining")
        expect(page2.locator("#progressTitle")).to_have_text("Completed", timeout=180000)
        choose_file(page2)
        page2.wait_for_timeout(2500)
        expect(page2.locator("#researchSheet")).to_be_hidden()

        # ---- policy page
        page2.goto(base + "/legal?doc=research")
        expect(page2.locator("#legalBody h1")).to_have_text("Research & Data Policy")
        shot(page2, "07-research-policy.png")
        browser.close()
