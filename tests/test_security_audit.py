"""Security audit tests: SSRF allow-lists, CSRF on state-changing endpoints, cross-account isolation of every per-record endpoint, upload
validation, secrets never reaching logs or responses, cookie flags, and a scan of the shipped source for committed secrets.
OAuth state binding, signed-request verification and admin separation are covered in test_ig_connect/test_ig_unified/test_admin."""
import json
import logging
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import instagram, meta_graph, youtube
from app.config import settings
from app.db import db
from app.main import create_app
from conftest import ROOT, make_video, sign_in, submit_link
from test_ig_unified import SECRET, meta, unified_on, _connect  # noqa: F401  (fixtures)


# ------------------------------------------------------------------ SSRF
@pytest.mark.parametrize("url,ok", [
    ("https://scontent-yyz1-1.cdninstagram.com/v/t50/x.mp4?oh=1&oe=2", True),
    ("https://video.fbcdn.net/v/x.mp4", True),
    ("http://scontent.cdninstagram.com/x.mp4", False),                                  # plain http
    ("https://scontent.cdninstagram.com.evil.example/x.mp4", False),                    # suffix trick
    ("https://evilcdninstagram.com/x.mp4", False),                                      # missing dot boundary
    ("https://scontent.cdninstagram.com@evil.example/x.mp4", False),                    # userinfo trick: real host is evil.example
    ("https://evil.example/https://scontent.cdninstagram.com/x.mp4", False),
    ("https://127.0.0.1/x.mp4", False), ("https://localhost/x.mp4", False), ("https://169.254.169.254/latest/meta-data/", False),
    ("https://[::1]/x.mp4", False), ("file:///etc/passwd", False), ("ftp://scontent.cdninstagram.com/x", False), ("", False), (None, False)])
def test_media_urls_are_restricted_to_meta_cdns(url, ok):
    assert bool(meta_graph.safe_media_url(url)) is ok


@pytest.mark.parametrize("raw", ["https://evil.example/instagram.com/reel/ABCdef123/", "http://localhost:8000/reel/ABCdef123/", "https://instagram.com.evil.example/reel/ABCdef123/",
                                 "https://169.254.169.254/", "javascript:alert(1)", "https://www.instagram.com@evil.example/reel/ABCdef123/"])
def test_link_classifiers_reject_foreign_hosts(raw):
    with pytest.raises(instagram.LinkError):
        instagram.classify(raw)
    with pytest.raises(Exception):
        youtube.classify(raw)


# ------------------------------------------------------------------ CSRF
def test_state_changing_endpoints_require_the_csrf_token(client, user):
    token = client.headers.pop("X-CSRF-Token")
    for method, path, kw in [("post", "/api/jobs", {"data": {"mode": "link", "url": "https://www.instagram.com/reel/ABCdef123/", "max_videos": "1", "language": "auto", "model": "base"}}),
                             ("post", "/api/feedback", {"json": {"category": "General feedback", "message": "hello world", "allow_contact": False}}),
                             ("post", "/api/instagram/disconnect", {}), ("post", "/api/research/consent", {"json": {"decision": "declined"}}),
                             ("post", "/api/account/delete", {"json": {"confirm": "DELETE"}}), ("delete", "/api/transcripts/anything", {})]:
        r = getattr(client, method)(path, **kw)
        assert r.status_code == 403 and r.json()["error"] == "csrf_failed", (path, r.status_code, r.text)
    client.headers["X-CSRF-Token"] = "wrong-token"
    assert client.post("/api/instagram/disconnect").status_code == 403
    client.headers["X-CSRF-Token"] = token
    assert client.post("/api/instagram/disconnect").status_code != 403


def test_cookies_are_httponly_and_samesite(client):
    r = client.post("/api/auth/email/start", json={"email": "c@example.com", "accept_terms": True, "telemetry": False})
    from conftest import outbox_token

    r = client.post("/api/auth/email/verify", json={"token": outbox_token()})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/" in cookie


# ------------------------------------------------------------------ account isolation on every per-record endpoint
def test_another_account_cannot_reach_any_record_of_this_one(client, user, monkeypatch, tmp_path):
    from app import jobs
    from conftest import job as job_view

    def fake_list(link, n):
        from app.instagram import MediaEntry
        return [MediaEntry(link.url, link.url.replace("https://www.", ""))]

    def fake_dl(entry, dest, *a, **k):
        p = dest / "media.mp4"; p.write_bytes(b"x"); return p

    monkeypatch.setattr(instagram, "list_media", fake_list); monkeypatch.setattr(instagram, "download_media", fake_dl)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: None)
    r = submit_link(client, "https://www.instagram.com/reel/ABCdef123/", max_videos=1)
    jobs.worker.run_once()
    j = job_view(client, r.json()["job"]["id"])
    tid, jid = j["transcripts"][0]["id"], j["id"]
    assert client.get(f"/api/transcripts/{tid}").status_code == 200
    with TestClient(create_app(start_worker=False)) as other:
        sign_in(other, "intruder@example.com")
        for path in (f"/api/transcripts/{tid}", f"/api/transcripts/{tid}/txt", f"/api/transcripts/{tid}/video", f"/api/transcripts/{tid}/video-link",
                     f"/api/transcripts/{tid}/media/mp3", f"/api/jobs/{jid}", f"/api/jobs/{jid}/txt", f"/api/jobs/{jid}/ilie", f"/api/jobs/{jid}/json"):
            assert other.get(path, follow_redirects=False).status_code in (403, 404), path
        assert other.delete(f"/api/transcripts/{tid}").status_code == 404
        assert other.post(f"/api/jobs/{jid}/cancel").status_code == 404
        assert all(t["id"] != tid for t in other.get("/api/history").json()["items"])
    assert client.get(f"/api/transcripts/{tid}").status_code == 200                         # still intact for the owner of the record


# ------------------------------------------------------------------ uploads
def test_upload_validation(client, user, tmp_path):
    def up(name, data, ctype="video/mp4"):
        return client.post("/api/jobs", data={"mode": "upload", "language": "auto", "model": "base"}, files={"file": (name, data, ctype)})

    assert up("run.exe", b"MZ" + b"\0" * 100, "application/octet-stream").status_code == 400                     # wrong type
    assert up("shell.php", b"<?php echo 1;", "text/x-php").status_code == 400
    assert up("noext", b"abc").status_code == 400
    r = up("../../etc/passwd.mp4", make_video(tmp_path / "a.mp4").read_bytes())                                       # traversal in the file name
    assert r.status_code == 200
    with db() as conn:
        label = conn.execute("SELECT source_label FROM jobs ORDER BY created_at DESC LIMIT 1").fetchone()[0]
    assert "/" not in label and ".." not in label
    monkey = settings.max_upload_mb
    settings.max_upload_mb = 1
    try:
        big = client.post("/api/jobs", data={"mode": "upload", "language": "auto", "model": "base"}, files={"file": ("big.mp4", b"\0" * (2 * 1048576), "video/mp4")})
        assert big.status_code in (400, 413)
    finally:
        settings.max_upload_mb = monkey


# ------------------------------------------------------------------ secrets never reach logs or responses
def test_no_token_or_secret_in_logs_or_error_responses(client, user, meta, caplog):
    caplog.set_level(logging.DEBUG)
    r = _connect(client)
    assert "ig=connected" in r.headers["location"]
    # the production safeguards that keep codes and the app secret (which travel in query strings) out of logs
    assert logging.getLogger("httpx").level >= logging.WARNING                                                    # outgoing request URLs are never logged
    import inspect

    from app import main as main_module
    assert "--no-access-log" in (ROOT / "Dockerfile").read_text() and "access_log=False" in (ROOT / "run.py").read_text()   # incoming URLs are never logged
    blob = " ".join(rec.getMessage() for rec in caplog.records if not rec.name.startswith("httpx")) + json.dumps(dict(r.headers))   # (httpx here is the TEST client)
    for secret in ("BISU-TOKEN-VALUE", SECRET, "goodcode"):
        bad = [(rec.name, rec.getMessage()[:90]) for rec in caplog.records if secret in rec.getMessage() and not rec.name.startswith("httpx")]
        assert secret not in blob, (secret, bad, [rec.name for rec in caplog.records][:6])
    st = client.get("/api/instagram/status").text
    assert "BISU-TOKEN-VALUE" not in st and "token" not in st.lower()
    with db() as conn:
        enc = conn.execute("SELECT token_enc FROM ig_connections").fetchone()[0]
    assert b"BISU-TOKEN-VALUE" not in bytes(enc)                                                                  # encrypted at rest


def test_sign_in_tokens_and_codes_are_not_logged(client, caplog):
    caplog.set_level(logging.DEBUG)
    from conftest import outbox_token

    client.post("/api/auth/email/start", json={"email": "l@example.com", "accept_terms": True, "telemetry": False})
    tok = outbox_token()
    client.post("/api/auth/email/verify", json={"token": tok})
    assert tok not in " ".join(r.getMessage() for r in caplog.records)


# ------------------------------------------------------------------ committed secrets
SECRET_PATTERNS = [r"-----BEGIN (RSA |EC |OPENSSH |)PRIVATE KEY-----", r"\bAKIA[0-9A-Z]{16}\b", r"\bsk_(live|test)_[0-9a-zA-Z]{16,}", r"\bwhsec_[0-9a-zA-Z]{16,}",
                   r"\bEAA[0-9A-Za-z]{40,}", r"\bghp_[0-9A-Za-z]{30,}", r"AIza[0-9A-Za-z_\-]{30,}", r"xox[baprs]-[0-9A-Za-z-]{10,}",
                   r"(?i)(password|passwd|secret|api[_-]?key)\s*[:=]\s*['\"][^'\"\s]{12,}['\"]"]


def test_shipped_source_contains_no_committed_secrets():
    hits = []
    for base in ("app", "static", "admin_ui", "tools", "legal", "deploy", "schemas", "docs"):
        for f in (ROOT / base).rglob("*"):
            if not f.is_file() or f.suffix in (".png", ".ico", ".wav", ".mp4", ".webmanifest", ".enc", ".pyc") or "benchmarks" in f.parts:
                continue
            try:
                text = f.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for pat in SECRET_PATTERNS:
                for m in re.finditer(pat, text):
                    hits.append((str(f.relative_to(ROOT)), pat[:24], m.group(0)[:20]))
    assert not hits, hits[:5]
    for name in (".env", ".env.production", "info.txt"):
        assert not (ROOT / name).exists() or name == "info.txt"                                                        # env files are never part of the source tree
