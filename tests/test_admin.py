"""Owner administration (production design): independent scrypt password login, origin check,
CSRF, mandatory TOTP two-factor, IP allow-list, audit log, consent-respecting encrypted export,
retention actions, and credential rotation."""
import base64
import json
import time

import pytest
from fastapi.testclient import TestClient

from app import instagram, jobs, owner_auth, research, totp
from app.config import settings
from app.db import db
from conftest import sign_in, submit_link

OWNER = "owner@example.org"
PASSWORD = "correct-horse-battery-staple-17"
KEY = base64.urlsafe_b64encode(b"k" * 32).decode()
BASE = "https://testserver"        # the owner cookie is Secure, so the owner talks HTTPS


@pytest.fixture(autouse=True)
def owner_env(client, monkeypatch):   # after the app has started (dev mode refuses an https BASE_URL at startup)
    monkeypatch.setattr(settings, "base_url", BASE)
    client.base_url = BASE
    monkeypatch.setattr(settings, "admin_emails", (OWNER,))
    monkeypatch.setattr(settings, "email_resend_cooldown_s", 0)


@pytest.fixture
def research_on(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "research_program_enabled", True)
    monkeypatch.setattr(settings, "research_collection_enabled", True)
    monkeypatch.setattr(settings, "research_encryption_key", KEY)
    monkeypatch.setattr(settings, "research_dir", tmp_path / "research")


@pytest.fixture
def ig(monkeypatch):
    def download(entry, dest, max_bytes, on_progress, should_cancel, **kw):
        p = dest / "media.mp4"
        p.write_bytes(b"x")
        return p
    monkeypatch.setattr(instagram, "download_media", download)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 20.0)


def provision(password=PASSWORD):
    settings.ensure_dirs()
    owner_auth.provision(OWNER, password)


def new_owner_client(app, *, login=True, password=PASSWORD):
    c = TestClient(app, base_url=BASE)
    if login:
        r = c.post("/api/admin/login", json={"email": OWNER, "password": password}, headers={"origin": BASE})
        assert r.status_code == 200, r.text
        c.headers["X-CSRF-Token"] = c.get("/api/admin/session").json()["csrf_token"]
    return c


def _now_code(secret, offset=0):
    return totp._code(secret, int(time.time() // 30) + offset)


def owner_login(app):
    """Password login + mandatory TOTP enrolment, as the owner does it on first use."""
    provision()
    c = new_owner_client(app)
    secret = c.post("/api/admin/2fa/enroll/start").json()["secret"]
    r = c.post("/api/admin/2fa/enroll/confirm", json={"code": _now_code(secret)})
    assert r.status_code == 200, r.text
    c.secret, c.recovery = secret, r.json()["recovery_codes"]
    return c


def _uid(email):
    with db() as conn:
        return conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()["id"]


ADMIN_API = [("GET", "/api/admin/metrics"), ("POST", "/api/admin/research/export"),
             ("POST", "/api/admin/research/purge-expired"), ("POST", "/api/admin/research/purge-unconsented"),
             ("GET", "/api/admin/2fa/status")]


# ------------------------------------------------------------------ authorization

@pytest.mark.parametrize("method,path", ADMIN_API)
def test_anonymous_gets_404(client, method, path):
    provision()
    assert client.request(method, path, json={"confirm": "x", "passphrase": "x"}).status_code == 404


def test_admin_page_redirects_anonymous_to_login(client):
    provision()
    r = client.get("/admin", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/login"


@pytest.mark.parametrize("method,path", ADMIN_API)
def test_regular_user_gets_404(client, method, path):
    provision()
    sign_in(client, "someone@example.com")
    assert client.request(method, path, json={"confirm": "x", "passphrase": "x"}).status_code == 404
    r = client.get("/admin", follow_redirects=False)
    assert r.status_code == 303                                  # a normal session is not an owner session


def test_owner_email_signin_does_not_grant_admin(client):
    """Signing in to the product with the owner's email grants no administrator access."""
    provision()
    sign_in(client, OWNER)
    assert client.get("/api/admin/metrics").status_code == 404


def test_no_admin_without_provisioned_credentials(client):
    c = TestClient(client.app, base_url=BASE)
    r = c.post("/api/admin/login", json={"email": OWNER, "password": PASSWORD}, headers={"origin": BASE})
    assert r.status_code == 401 and r.json()["error"] == "invalid_login"
    assert c.get("/api/admin/metrics").status_code == 404


def test_admin_pages_not_in_static(client):
    for name in ("admin.html", "admin_2fa.html", "admin_login.html"):
        assert client.get(f"/static/{name}").status_code == 404


def test_frontend_cannot_grant_admin(client):
    provision()
    sign_in(client, "someone@example.com")
    r = client.get("/api/admin/metrics", headers={"X-Admin": "1", "X-Role": "admin"})
    assert r.status_code == 404


# ------------------------------------------------------------------ password login

def test_wrong_password_and_wrong_email_are_identical_401(client):
    provision()
    c = TestClient(client.app, base_url=BASE)
    a = c.post("/api/admin/login", json={"email": OWNER, "password": "x" * 20}, headers={"origin": BASE})
    b = c.post("/api/admin/login", json={"email": "nobody@example.com", "password": PASSWORD}, headers={"origin": BASE})
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


def test_login_requires_matching_origin(client):
    provision()
    c = TestClient(client.app, base_url=BASE)
    r = c.post("/api/admin/login", json={"email": OWNER, "password": PASSWORD}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["error"] == "invalid_origin"
    assert c.post("/api/admin/login", json={"email": OWNER, "password": PASSWORD}).status_code == 403


def test_login_is_rate_limited(client):
    provision()
    c = TestClient(client.app, base_url=BASE)
    codes = [c.post("/api/admin/login", json={"email": OWNER, "password": "bad" * 8},
                    headers={"origin": BASE}).status_code for _ in range(6)]
    assert codes == [401, 401, 401, 401, 401, 429]


def test_owner_cookie_flags_and_stored_hash_only(client):
    provision()
    c = TestClient(client.app, base_url=BASE)
    r = c.post("/api/admin/login", json={"email": OWNER, "password": PASSWORD}, headers={"origin": BASE})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
    raw = c.cookies.get("it_owner_session")
    with db() as conn:
        stored = [row[0] for row in conn.execute("SELECT token_hash FROM owner_sessions")]
    assert raw not in stored and len(stored) == 1                 # only the SHA-256 is stored; one session at a time
    cred = json.loads(owner_auth.credential_path().read_text())
    assert PASSWORD not in json.dumps(cred) and len(cred["hash"]) == 128   # scrypt hash (64 bytes hex), never the password


def test_password_rotation_invalidates_sessions_and_old_password(client):
    """The documented rotation procedure: provisioning a new password ends every owner session."""
    app = client.app
    c = owner_login(app)
    assert c.get("/api/admin/metrics").status_code == 200
    owner_auth.provision(OWNER, "a-brand-new-long-password-42")
    assert c.get("/api/admin/metrics").status_code == 404           # old session dead
    old = TestClient(app, base_url=BASE)
    assert old.post("/api/admin/login", json={"email": OWNER, "password": PASSWORD},
                    headers={"origin": BASE}).status_code == 401
    new = new_owner_client(app, password="a-brand-new-long-password-42")
    assert new.get("/api/admin/2fa/status").json()["enrolled"] is True   # 2FA enrolment survives rotation


def test_short_passwords_rejected_by_provisioning():
    with pytest.raises(ValueError):
        owner_auth.provision(OWNER, "short")


# ------------------------------------------------------------------ dashboard, csrf, ip list

def test_ip_allow_list(client, monkeypatch):
    c = owner_login(client.app)
    monkeypatch.setattr(settings, "admin_allowed_ips", ("203.0.113.5",))
    assert c.get("/api/admin/metrics").status_code == 404
    monkeypatch.setattr(settings, "admin_allowed_ips", ("testclient",))
    assert c.get("/api/admin/metrics").status_code == 200


def test_admin_writes_need_csrf(client):
    c = owner_login(client.app)
    token = c.headers.pop("X-CSRF-Token")
    assert c.post("/api/admin/research/purge-expired", json={"confirm": "PURGE"}).status_code == 403
    c.headers["X-CSRF-Token"] = token
    assert c.post("/api/admin/research/purge-expired", json={"confirm": "PURGE"}).status_code == 200


def test_metrics_aggregates_only(client, ig):
    sign_in(client, "user.one@example.com")
    submit_link(client)
    jobs.worker.run_once()
    other = owner_login(client.app)
    page = other.get("/admin")
    assert page.status_code == 200 and "Owner dashboard" in page.text and page.headers["cache-control"] == "no-store"
    m = other.get("/api/admin/metrics").json()
    assert m["users"]["total"] == 1 and m["requests"]["completed"] == 1 and m["requests"]["success_rate"] == 100.0
    assert m["languages"] == [{"language": "en", "count": 1}]
    assert m["research"]["storage"]["quota_bytes"] == 2048 * 1_048_576
    assert m["research"]["storage"]["retention_days"] == 365
    assert m["flags"]["RESEARCH_PROGRAM_ENABLED"] is False and m["flags"]["RESEARCH_COLLECTION_ENABLED"] is False
    raw = json.dumps(m)
    for secret in ("user.one@example.com", OWNER, PASSWORD, "ABCdef123", "hello transcript", "test-secret", "test-token"):
        assert secret not in raw                      # no emails, links, transcripts, credentials


def test_audit_log(client):
    c = owner_login(client.app)
    c.get("/admin")
    c.get("/api/admin/metrics")
    c.post("/api/admin/research/purge-expired", json={"confirm": "PURGE"})
    with db() as conn:
        actions = [r[0] for r in conn.execute("SELECT action FROM admin_audit ORDER BY id")]
    assert actions == ["2fa_enroll_start", "2fa_enrolled", "view_dashboard_page", "view_metrics", "research_purge_expired"]


def test_export_respects_consent_and_is_encrypted(client, research_on, ig):
    app = client.app
    sign_in(client, "a@example.com")
    client.post("/api/research/consent", json={"decision": "granted",
                                               "categories": ["detected_language", "model_performance"]})
    submit_link(client)
    jobs.worker.run_once()
    b = TestClient(app, base_url=BASE)
    sign_in(b, "b@example.com")
    b.post("/api/research/consent", json={"decision": "granted", "categories": ["detected_language"]})
    submit_link(b)
    jobs.worker.run_once()
    b.post("/api/research/withdraw")
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["detected_language"]})

    owner = owner_login(app)
    bad = owner.post("/api/admin/research/export", json={"passphrase": "short", "confirm": "EXPORT"})
    assert bad.json()["error"] == "weak_passphrase"
    assert owner.post("/api/admin/research/export",
                      json={"passphrase": "correct horse battery", "confirm": "nope"}).json()["error"] == "confirm_required"
    r = owner.post("/api/admin/research/export", json={"passphrase": "correct horse battery", "confirm": "EXPORT"})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    blob = r.content
    assert blob.startswith(b"ITRX1") and b"detected_language" not in blob      # encrypted
    data = research.decrypt_export(blob, "correct horse battery")
    assert data["record_count"] == 1
    rec = data["records"][0]
    assert rec["category"] == "detected_language" and rec["participant"] == research.participant_id(_uid("a@example.com"))
    with pytest.raises(Exception):
        research.decrypt_export(blob, "wrong passphrase!!")
    p = owner.post("/api/admin/research/purge-unconsented", json={"confirm": "PURGE"}).json()
    assert p["deleted"] == 1
    assert research.count_records(_uid("a@example.com")) == 2


def test_purge_requires_confirmation(client):
    c = owner_login(client.app)
    assert c.post("/api/admin/research/purge-unconsented", json={"confirm": "yes"}).json()["error"] == "confirm_required"


# ------------------------------------------------------------------ mandatory 2FA

def test_dashboard_requires_2fa(client):
    provision()
    c = new_owner_client(client.app)
    page = c.get("/admin")
    assert page.status_code == 200 and "Two-factor" in page.text and "Owner dashboard" in page.text
    assert "kUsers" not in page.text                                  # dashboard markup not served
    r = c.get("/api/admin/metrics")
    assert r.status_code == 401 and r.json()["error"] == "two_factor_required"
    assert c.post("/api/admin/research/export", json={"passphrase": "x" * 12, "confirm": "EXPORT"}).status_code == 401


def test_2fa_endpoints_hidden_from_non_owners(client):
    provision()
    sign_in(client, "someone@example.com")
    assert client.get("/api/admin/2fa/status").status_code == 404
    for path in ("/api/admin/2fa/enroll/start", "/api/admin/2fa/enroll/confirm", "/api/admin/2fa/verify"):
        assert client.post(path, json={"code": "123456"}).status_code == 404


def test_enrollment_flow_and_secret_encrypted(client):
    provision()
    c = new_owner_client(client.app)
    start = c.post("/api/admin/2fa/enroll/start").json()
    assert start["uri"].startswith("otpauth://totp/") and f"secret={start['secret']}" in start["uri"]
    assert c.post("/api/admin/2fa/enroll/confirm", json={"code": "000000"}).json()["error"] == "invalid_code"
    r = c.post("/api/admin/2fa/enroll/confirm", json={"code": _now_code(start["secret"])}).json()
    assert len(r["recovery_codes"]) == 8 and len(set(r["recovery_codes"])) == 8
    assert c.get("/api/admin/metrics").status_code == 200
    with db() as conn:
        row = conn.execute("SELECT secret_enc, recovery_hashes FROM owner_totp").fetchone()
    assert start["secret"].encode() not in bytes(row["secret_enc"])
    assert r["recovery_codes"][0] not in row["recovery_hashes"]
    assert c.post("/api/admin/2fa/enroll/start").json()["error"] == "already_enrolled"


def test_new_session_must_verify_again_and_replay_rejected(client):
    first = owner_login(client.app)
    second = new_owner_client(client.app)                          # a new login replaces the owner session
    assert second.get("/api/admin/metrics").status_code == 401
    assert second.get("/api/admin/2fa/status").json() == {"enrolled": True, "verified": False}
    replay = _now_code(first.secret)
    r = second.post("/api/admin/2fa/verify", json={"code": replay})
    if r.status_code == 200:
        assert second.post("/api/admin/2fa/verify", json={"code": replay}).status_code == 400
    else:
        assert r.json()["error"] == "invalid_code"
        assert second.post("/api/admin/2fa/verify", json={"code": _now_code(first.secret, 1)}).status_code == 200
    assert second.get("/api/admin/metrics").status_code == 200


def test_recovery_code_single_use(client):
    first = owner_login(client.app)
    code = first.recovery[0]
    second = new_owner_client(client.app)
    r = second.post("/api/admin/2fa/verify", json={"code": code}).json()
    assert r["ok"] and r["recovery_codes_remaining"] == 7
    third = new_owner_client(client.app)
    assert third.post("/api/admin/2fa/verify", json={"code": code}).status_code == 400


def test_verification_expires_after_12_hours(client):
    c = owner_login(client.app)
    with db() as conn:
        conn.execute("UPDATE owner_sessions SET admin_verified_at='2000-01-01T00:00:00+00:00'")
    assert c.get("/api/admin/metrics").status_code == 401


def test_2fa_rate_limited(client):
    owner_login(client.app)
    second = new_owner_client(client.app)
    # 5 attempts per 15 minutes; the enrolment confirmation already used one (same key "owner").
    codes = [second.post("/api/admin/2fa/verify", json={"code": "111111"}).status_code for _ in range(5)]
    assert codes == [400, 400, 400, 400, 429]


def test_rfc6238_vectors():
    sec = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
    for ts, code in [(59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")]:
        assert totp.verify(sec, code, None, now=ts, window=0) == ts // 30


# ------------------------------------------------------------------ operator tools (server shell)

def _run_tool(name, args, data_dir, stdin=None, env_extra=None):
    import os, subprocess, sys
    from conftest import ROOT
    env = os.environ | {"DATA_DIR": str(data_dir), "SECRET_KEY": "test-secret", "APP_ENV": "development"} | (env_extra or {})
    return subprocess.run([sys.executable, str(ROOT / "tools" / name), *args], input=stdin, env=env,
                          capture_output=True, text=True, cwd=ROOT)


def test_rotation_tool_rejects_weak_password_without_changing_anything(client):
    provision()
    # an interactive getpass cannot be fed here, so exercise the same validation through the module
    with pytest.raises(ValueError):
        owner_auth.provision(OWNER, "too-short")
    assert new_owner_client(client.app).get("/api/admin/2fa/status").status_code == 200   # old password still valid


def test_2fa_reset_tool(client):
    c = owner_login(client.app)
    out = _run_tool("stot_admin.py", ["reset-2fa"], settings.data_dir)
    assert out.returncode == 0, out.stderr
    assert c.get("/api/admin/2fa/status").status_code == 404                    # sessions ended
    again = new_owner_client(client.app)
    assert again.get("/api/admin/2fa/status").json() == {"enrolled": False, "verified": False}
