"""Owner dashboard on iPhone 17 and desktop against the production admin design: independent password login,
mandatory TOTP, consent-respecting export. Real server and real Whisper. Opt in with RUN_UI=1.
Screenshots: PREVIEW/admin/. The test server enables research with a throwaway key only so the research
panels show real (test) data; production defaults are unchanged."""
import base64
import os
import re
import subprocess
import sys

import pytest

from conftest import ROOT
from test_ui_mobile import free_port

pytestmark = pytest.mark.skipif(os.environ.get("RUN_UI") != "1", reason="set RUN_UI=1")
OUT = ROOT / "PREVIEW" / "admin"
OWNER = "owner@example.org"
OWNER_PASSWORD = "ui-test-owner-password-2026"


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    import socket
    import time

    data = tmp_path_factory.mktemp("adata")
    port = free_port()
    env = os.environ | {
        "APP_ENV": "development", "DATA_DIR": str(data / "app"), "MODELS_DIR": str(ROOT / "data" / "models"),
        "BASE_URL": f"http://localhost:{port}", "SECRET_KEY": "ui-admin", "EMAIL_RESEND_COOLDOWN_S": "0",
        "MIN_FREE_RAM_MB": "0", "MAX_CPU_PERCENT": "101", "MIN_FREE_DISK_MB": "0", "MAX_REQUESTS_PER_DAY": "10",
        "RESEARCH_PROGRAM_ENABLED": "true", "RESEARCH_COLLECTION_ENABLED": "true",
        "RESEARCH_ENCRYPTION_KEY": base64.urlsafe_b64encode(b"a" * 32).decode(),
        "RESEARCH_DATA_DIR": str(data / "research"),
        "RESEARCH_ENABLED_CATEGORIES": "ilie_education_insights",      # production configuration
    }
    # provision the owner credential exactly as the server operator would
    subprocess.run([sys.executable, "-c",
                    "from app import owner_auth; from app.config import settings; settings.ensure_dirs(); "
                    f"owner_auth.provision('{OWNER}', '{OWNER_PASSWORD}')"], cwd=ROOT, env=env, check=True)
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield f"http://localhost:{port}", data       # Secure cookies are accepted on localhost without TLS
    proc.terminate()
    proc.wait(10)


def test_admin_dashboard(server, tmp_path):
    import imageio_ffmpeg
    from playwright.sync_api import expect, sync_playwright
    from test_real_pipeline import tts_wav

    base, data = server
    OUT.mkdir(parents=True, exist_ok=True)
    wav, mp4 = tmp_path / "s.wav", tmp_path / "talk.mp4"
    tts_wav(wav)
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=blue:s=160x120:r=10", "-i", str(wav), "-shortest", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(mp4)], check=True)
    n_clip = {"n": 0}

    def clip():
        n_clip["n"] += 1
        p2 = tmp_path / f"talk{n_clip['n']}.mp4"
        p2.write_bytes(mp4.read_bytes())
        return str(p2)

    with sync_playwright() as p:
        browser = p.webkit.launch()

        def signed_in_page(email, **ctx_args):
            ctx = browser.new_context(**ctx_args, accept_downloads=True)
            page = ctx.new_page()
            page.goto(base + "/")
            page.click("#startBtn")
            page.check("#acceptTerms")
            page.fill("#emailInput", email)
            page.click("#emailBtn")
            expect(page.locator("#authSent")).to_be_visible()
            eml = sorted((data / "app" / "dev_outbox").glob("*.eml"))[-1].read_text(encoding="utf-8")
            page.goto(f"{base}/verify#token={re.search(r'#token=([A-Za-z0-9_\-]+)', eml).group(1)}")
            page.click("#vBtn")
            page.wait_for_url(re.compile(r".*/#home$"))
            return page

        def owner_login(page):
            """The owner cookie is Secure, and WebKit does not send Secure cookies over plain http, so the test
            server (http) cannot complete the browser form login: the form's error path is checked in the browser,
            the successful login goes through the real API and its cookie is handed to the browser. Browser-level
            login over https is covered by the deployment smoke test."""
            import httpx
            r = httpx.post(base + "/api/admin/login", json={"email": OWNER, "password": OWNER_PASSWORD},
                           headers={"origin": base})
            assert r.status_code == 200, r.text
            assert "httponly" in r.headers["set-cookie"].lower()
            page.context.add_cookies([{"name": "it_owner_session", "value": r.cookies["it_owner_session"], "url": base}])
            page.goto(base + "/admin")

        # real usage: a participant (agrees at the second transcription) and a visitor each transcribe real videos
        for email, join in (("participant@example.com", True), ("visitor@example.com", False)):
            page = signed_in_page(email, **p.devices["iPhone 17"])
            page.click("#tab-upload")
            page.set_input_files("#fileInput", clip())
            page.click("#startBtn")
            expect(page.locator("#progressTitle")).to_have_text("Completed", timeout=180000)
            if join:
                page.set_input_files("#fileInput", clip())            # preparing the second transcription
                expect(page.locator("#researchSheet")).to_be_visible(timeout=8000)
                page.click("#researchAllow")
                expect(page.locator("#toast")).to_contain_text("research choices are saved")
                page.click("#startBtn")
                expect(page.locator("#quotaLine")).to_contain_text("8 of 10 requests remaining")
                expect(page.locator("#progressTitle")).to_have_text("Completed", timeout=180000)
            page.context.close()

        # a regular user cannot see the dashboard, and the owner's email alone grants nothing
        page = signed_in_page("visitor@example.com", **p.devices["iPhone 17"])
        assert page.goto(base + "/api/admin/metrics").status == 404
        page.goto(base + "/admin")
        assert page.url.endswith("/admin/login")                      # redirected to the owner login
        page.context.close()
        page = signed_in_page(OWNER, **p.devices["iPhone 17"])
        assert page.goto(base + "/api/admin/metrics").status == 404
        page.context.close()

        # a wrong password is refused with a generic message
        ctx = browser.new_context(**p.devices["iPhone 17"])
        page = ctx.new_page()
        page.goto(base + "/admin/login")
        page.fill("#email", OWNER)
        page.fill("#password", "definitely-the-wrong-password")
        page.click("#loginBtn")
        expect(page.locator("#message")).to_contain_text("Invalid administrator credentials")
        page.screenshot(path=str(OUT / "08-owner-login-error-iphone.png"), full_page=False)

        # owner, iPhone 17: password, then mandatory two-factor setup
        owner_login(page)
        expect(page.locator("#enroll")).to_be_visible()
        expect(page.locator("#secret")).not_to_have_text("…")
        secret = page.locator("#secret").inner_text().replace(" ", "")
        page.wait_for_timeout(300)
        page.screenshot(path=str(OUT / "05-2fa-setup-iphone.png"), full_page=False)
        import time
        sys.path.insert(0, str(ROOT))
        from app import totp
        page.fill("#enrollCode", totp._code(secret, int(time.time() // 30)))
        page.click("#enrollForm button")
        expect(page.locator("#recovery")).to_be_visible()
        recovery = page.locator("#codes li").first.inner_text()
        page.screenshot(path=str(OUT / "06-2fa-recovery-codes-iphone.png"), full_page=False)
        page.click("#recovery a")
        expect(page.locator("#kUsers")).to_have_text("3")
        expect(page.locator("#kRecords")).not_to_have_text("–")
        page.wait_for_timeout(600)
        page.screenshot(path=str(OUT / "01-dashboard-iphone-top.png"), full_page=False)
        page.screenshot(path=str(OUT / "02-dashboard-iphone-full.png"), full_page=True)
        page.fill("#exPass", "correct horse battery staple")
        page.fill("#exConfirm", "EXPORT")
        with page.expect_download() as dl:
            page.click("#exBtn")
        saved = tmp_path / dl.value.suggested_filename
        dl.value.save_as(str(saved))
        assert saved.read_bytes().startswith(b"ITRX1")
        expect(page.locator("#actionResult")).to_contain_text("eligible record")
        page.locator("#exportForm").scroll_into_view_if_needed()
        page.wait_for_timeout(400)
        page.screenshot(path=str(OUT / "03-dashboard-export-done.png"), full_page=False)
        ctx.close()

        # owner, desktop: a new login must verify again (single-use recovery code)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        owner_login(page)
        expect(page.locator("#verify")).to_be_visible()
        page.wait_for_timeout(300)
        page.screenshot(path=str(OUT / "07-2fa-verify-desktop.png"), full_page=False)
        page.fill("#verifyCode", recovery)
        page.click("#verifyForm button")
        expect(page.locator("#kUsers")).to_have_text("3")
        page.wait_for_timeout(600)
        page.screenshot(path=str(OUT / "04-dashboard-desktop.png"), full_page=True)
        browser.close()

    sys.path.insert(0, str(ROOT))
    from app.config import settings
    settings.research_encryption_key = base64.urlsafe_b64encode(b"a" * 32).decode()
    from app.research import decrypt_export
    exported = decrypt_export(saved.read_bytes(), "correct horse battery staple")
    assert exported["record_count"] >= 1
    assert {r["category"] for r in exported["records"]} <= {"ilie_education_insights"}
    raw = str(exported)
    assert "participant@example.com" not in raw and "quick brown fox" not in raw     # no identity, no transcript
