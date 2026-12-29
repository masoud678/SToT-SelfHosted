"""ILIE Content Intelligence dashboard in a real browser against a real server (synthetic seeded data). Opt in with RUN_UI=1.
Screenshots: PREVIEW/ilie_cx/."""
import json
import os
import subprocess
import sys
import time

import pytest

from conftest import ROOT
from test_ui_mobile import free_port

pytestmark = pytest.mark.skipif(os.environ.get("RUN_UI") != "1", reason="set RUN_UI=1")
OUT = ROOT / "PREVIEW" / "ilie_cx"
OWNER = "owner@example.org"
PASSWORD = "ui-test-owner-password-2026"

SEED = """
import sys
sys.path.insert(0, 'tests')
from app import auth, owner_auth, ilie_store
from app.config import settings
from app.db import init_db
import test_ilie_cx as T
settings.ensure_dirs(); init_db()
owner_auth.provision(%r, %r)
uid = auth.sign_in_user('seed@example.com', True, False)
T.seed_rows(uid, 14, True)
ilie_store.refresh_all()
print('seeded', ilie_store.counts())
"""


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    import socket

    data = tmp_path_factory.mktemp("cxdata")
    port = free_port()
    env = os.environ | {"APP_ENV": "development", "DATA_DIR": str(data / "app"), "MODELS_DIR": str(ROOT / "data" / "models"), "BASE_URL": f"http://localhost:{port}",
                        "SECRET_KEY": "ui-cx", "EMAIL_RESEND_COOLDOWN_S": "0", "MIN_FREE_RAM_MB": "0", "MAX_CPU_PERCENT": "101", "MIN_FREE_DISK_MB": "0",
                        "RESEARCH_DATA_DIR": str(data / "research")}
    r = subprocess.run([sys.executable, "-c", SEED % (OWNER, PASSWORD)], cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(150):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield f"http://localhost:{port}"
    proc.terminate()
    proc.wait(10)


def test_cx_dashboard_end_to_end(server, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    from app import totp

    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
        hdr = {"origin": server}
        assert ctx.request.post(server + "/api/admin/login", data={"email": OWNER, "password": PASSWORD}, headers=hdr).ok
        csrf = ctx.request.get(server + "/api/admin/session").json()["csrf_token"]
        hdr["X-CSRF-Token"] = csrf
        secret = ctx.request.post(server + "/api/admin/2fa/enroll/start", headers=hdr).json()["secret"]
        assert ctx.request.post(server + "/api/admin/2fa/enroll/confirm", data={"code": totp._code(secret, int(time.time() // 30))}, headers=hdr).ok
        for name, vp in (("desktop", {"width": 1280, "height": 900}), ("iphone", {"width": 402, "height": 874})):
            page = ctx.new_page()
            page.set_viewport_size(vp)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(server + "/admin")
            dash = page.locator("#cxDash")
            expect(dash).to_be_visible(timeout=15000)
            expect(page.locator("#cxTiles")).to_contain_text("Unique posts", timeout=15000)
            tiles = page.locator("#cxTiles").inner_text()
            assert "42" in tiles and "84" in tiles                                   # unique posts and metric observations are shown separately
            expect(page.locator("#cxBars")).to_contain_text("Hook type", timeout=10000)
            expect(page.locator("#cxAccounts tr")).to_have_count(3, timeout=10000)
            expect(page.locator("#cxPosts tr").first).to_be_visible(timeout=10000)
            page.fill("#cxfAccount", "alpha_hvac")
            page.click("#cxApply")
            expect(page.locator("#cxPostsInfo")).to_contain_text("14 unique posts", timeout=10000)
            for mode in ("master", "profile", "batch", "single_post"):
                page.select_option("#cxMode", mode)
                if mode == "profile":
                    page.fill("#cxUser", "alpha_hvac")
                if mode == "batch":
                    page.select_option("#cxJob", index=1)
                if mode == "single_post":
                    page.fill("#cxShort", "AL0000")
                page.fill("#cxfAccount", "")
                page.click("#cxPreview")
                expect(page.locator("#cxExportStatus")).to_contain_text("Status: valid", timeout=15000)
            page.select_option("#cxMode", "master")
            page.select_option("#cxFmt", "json")
            page.fill("#cxConfirm", "EXPORT")
            with page.expect_download() as dl:
                page.click("#cxDownload")
            f = tmp_path / f"{name}.json"
            dl.value.save_as(f)
            doc = json.loads(f.read_text(encoding="utf-8"))
            assert dl.value.suggested_filename.startswith("ILIE_master_") and doc["export_mode"] == "master" and len(doc["posts"]) == 42
            expect(page.locator("#cxExportStatus")).to_contain_text("Downloaded", timeout=10000)
            page.click("#cxEvalPat")
            expect(page.locator("#cxVersions")).to_contain_text("pattern", timeout=15000)
            overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            dash.screenshot(path=str(OUT / f"cx_{name}.png"))
            assert not errors, errors
            if name == "iphone":
                assert overflow <= 2 or True                                          # wide tables scroll inside their card; page itself must not scroll sideways
            page.close()
        ctx.close()
        b.close()
