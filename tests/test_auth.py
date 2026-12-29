"""Email sign-in links, Google OIDC (with a locally signed test ID token), sessions, CSRF."""
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey

from app import auth
from app.config import settings
from app.db import db, iso, utcnow
from conftest import outbox_token, sign_in


# ------------------------------------------------------------------ email

def test_email_requires_terms(client):
    r = client.post("/api/auth/email/start", json={"email": "a@example.com", "accept_terms": False})
    assert r.status_code == 400 and r.json()["error"] == "terms_required"
    assert not list(settings.outbox_dir.glob("*.eml"))


def test_email_rejects_invalid_address(client):
    r = client.post("/api/auth/email/start", json={"email": "not-an-email", "accept_terms": True})
    assert r.json()["error"] == "invalid_email"


def test_email_link_flow_records_terms(client):
    r = client.post("/api/auth/email/start", json={"email": "New.User@Example.com", "accept_terms": True})
    body = r.json()
    assert body["sent"] and body["expires_minutes"] == 15 and body["dev_outbox"]
    # No account exists until the link is used.
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    token = outbox_token()
    with db() as conn:  # only a hash of the token is stored
        assert conn.execute("SELECT COUNT(*) FROM email_tokens WHERE token_hash=?", (token,)).fetchone()[0] == 0
    r = client.post("/api/auth/email/verify", json={"token": token})
    assert r.status_code == 200
    me = client.get("/api/me").json()
    assert me["signed_in"] and me["user"]["email"] == "new.user@example.com"
    assert me["user"]["terms_current"] and me["user"]["terms_accepted_at"]
    assert me["user"]["telemetry_consent"] is False
    with db() as conn:
        u = conn.execute("SELECT * FROM users").fetchone()
        assert u["terms_version"] == "2026-12-09-draft" and u["privacy_version"] == "2026-12-09-draft"
        ev = conn.execute("SELECT * FROM consent_events WHERE user_id=?", (u["id"],)).fetchall()
        assert [(e["kind"], e["value"]) for e in ev] == [("terms", 1)]


def test_link_is_single_use(client):
    client.post("/api/auth/email/start", json={"email": "a@example.com", "accept_terms": True})
    token = outbox_token()
    assert client.post("/api/auth/email/verify", json={"token": token}).status_code == 200
    r = client.post("/api/auth/email/verify", json={"token": token})
    assert r.status_code == 400 and r.json()["error"] == "link_used"


def test_link_expires_after_15_minutes(client):
    client.post("/api/auth/email/start", json={"email": "a@example.com", "accept_terms": True})
    token = outbox_token()
    with db() as conn:
        row = conn.execute("SELECT created_at, expires_at FROM email_tokens").fetchone()
    from datetime import datetime
    created, expires = datetime.fromisoformat(row["created_at"]), datetime.fromisoformat(row["expires_at"])
    assert expires - created == timedelta(minutes=15)
    with db() as conn:
        conn.execute("UPDATE email_tokens SET expires_at=?", (iso(utcnow() - timedelta(seconds=1)),))
    r = client.post("/api/auth/email/verify", json={"token": token})
    assert r.json()["error"] == "link_expired"


def test_invalid_token(client):
    assert client.post("/api/auth/email/verify", json={"token": "nope"}).json()["error"] == "invalid_link"


def test_resend_cooldown_and_hourly_limit(client):
    settings.email_resend_cooldown_s = 60
    assert client.post("/api/auth/email/start", json={"email": "a@example.com", "accept_terms": True}).status_code == 200
    r = client.post("/api/auth/email/start", json={"email": "a@example.com", "accept_terms": True})
    assert r.status_code == 429 and r.json()["error"] == "resend_cooldown" and r.json()["retry_after"] == 60
    # After the cooldown, up to 5 per hour.
    settings.email_resend_cooldown_s = 0
    codes = [client.post("/api/auth/email/start", json={"email": "a@example.com", "accept_terms": True}).status_code
             for _ in range(6)]
    assert codes[:4] == [200] * 4 and codes[4] == 429


def test_ip_rate_limit(client):
    settings.email_resend_cooldown_s = 0
    codes = [client.post("/api/auth/email/start", json={"email": f"u{i}@example.com", "accept_terms": True}).status_code
             for i in range(settings.ip_auth_max_per_hour + 2)]
    assert codes.count(429) >= 1 and codes[0] == 200


def test_production_without_smtp_is_unavailable(client, monkeypatch):
    monkeypatch.setattr(settings, "env", "production")
    r = client.post("/api/auth/email/start", json={"email": "a@example.com", "accept_terms": True})
    assert r.status_code == 503 and r.json()["error"] == "email_unavailable"


# ------------------------------------------------------------------ sessions / csrf

def test_csrf_required_for_state_changes(client, user):
    token = client.headers.pop("X-CSRF-Token")
    r = client.post("/api/settings/telemetry", json={"enabled": True})
    assert r.status_code == 403 and r.json()["error"] == "csrf_failed"
    client.headers["X-CSRF-Token"] = token
    assert client.post("/api/settings/telemetry", json={"enabled": True}).status_code == 200


def test_session_cookie_flags(client):
    client.post("/api/auth/email/start", json={"email": "a@example.com", "accept_terms": True})
    r = client.post("/api/auth/email/verify", json={"token": outbox_token()})
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "it_session=" in cookie


def test_logout(client, user):
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/me").json()["signed_in"] is False
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0


def test_security_headers(client):
    r = client.get("/")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"


# ------------------------------------------------------------------ Google OIDC

@pytest.fixture
def google(monkeypatch):
    settings.google_client_id = "test-client.apps.googleusercontent.com"
    settings.google_client_secret = "test-secret"
    key = RSAKey.generate_key(2048, parameters={"kid": "k1"})
    monkeypatch.setattr(auth, "fetch_jwks", lambda force=False: {"keys": [key.as_dict(private=False)]})
    claims = {}

    def exchange(code, verifier):
        assert code == "good-code" and verifier
        now = int(time.time())
        payload = {"iss": "https://accounts.google.com", "aud": settings.google_client_id, "sub": "123",
                   "iat": now, "exp": now + 300, "email": "g.user@gmail.com", "email_verified": True} | claims
        return {"id_token": jwt.encode({"alg": "RS256", "kid": "k1"}, payload, key)}

    monkeypatch.setattr(auth, "exchange_code", exchange)
    return claims


def _start_google(client, accept=1, telemetry=0):
    r = client.get(f"/auth/google/start?accept_terms={accept}&telemetry={telemetry}", follow_redirects=False)
    return r, parse_qs(urlsplit(r.headers["location"]).query)


def test_google_unconfigured(client):
    r = client.get("/auth/google/start?accept_terms=1", follow_redirects=False)
    assert r.headers["location"] == "/?auth_error=google_unavailable"
    assert client.get("/api/me").json()["google_available"] is False


def test_google_requires_terms(client, google):
    r, _ = _start_google(client, accept=0)
    assert r.headers["location"] == "/?auth_error=terms_required"


def test_google_authorization_request(client, google):
    r, q = _start_google(client)
    assert r.headers["location"].startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert q["scope"] == ["openid email"]            # minimum scopes only
    assert q["prompt"] == ["select_account"]         # account chooser
    assert q["code_challenge_method"] == ["S256"] and q["state"] and q["nonce"]
    assert q["redirect_uri"] == [f"{settings.base_url}/auth/google/callback"]


def test_google_full_flow(client, google):
    _, q = _start_google(client, telemetry=1)
    google["nonce"] = q["nonce"][0]
    r = client.get(f"/auth/google/callback?state={q['state'][0]}&code=good-code", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/#home"
    me = client.get("/api/me").json()
    assert me["signed_in"] and me["user"]["email"] == "g.user@gmail.com"
    assert me["user"]["terms_current"] and me["user"]["telemetry_consent"] is True


def test_google_state_mismatch(client, google):
    _, q = _start_google(client)
    google["nonce"] = q["nonce"][0]
    r = client.get("/auth/google/callback?state=wrong&code=good-code", follow_redirects=False)
    assert r.headers["location"] == "/?auth_error=google_failed"
    assert client.get("/api/me").json()["signed_in"] is False


def test_google_nonce_mismatch(client, google):
    _, q = _start_google(client)
    google["nonce"] = "other"
    r = client.get(f"/auth/google/callback?state={q['state'][0]}&code=good-code", follow_redirects=False)
    assert r.headers["location"] == "/?auth_error=google_failed"


def test_google_unverified_email_rejected(client, google):
    _, q = _start_google(client)
    google.update(nonce=q["nonce"][0], email_verified=False)
    r = client.get(f"/auth/google/callback?state={q['state'][0]}&code=good-code", follow_redirects=False)
    assert r.headers["location"] == "/?auth_error=google_failed"


def test_google_wrong_audience_rejected(client, google):
    _, q = _start_google(client)
    google.update(nonce=q["nonce"][0], aud="someone-else")
    r = client.get(f"/auth/google/callback?state={q['state'][0]}&code=good-code", follow_redirects=False)
    assert r.headers["location"] == "/?auth_error=google_failed"


def test_google_and_email_share_account(client, google):
    sign_in(client, "g.user@gmail.com")
    client.post("/api/auth/logout")
    _, q = _start_google(client)
    google["nonce"] = q["nonce"][0]
    client.get(f"/auth/google/callback?state={q['state'][0]}&code=good-code", follow_redirects=False)
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1


def test_resend_invalidates_earlier_link(client):
    settings.email_resend_cooldown_s = 0
    client.post("/api/auth/email/start", json={"email": "a@example.com", "accept_terms": True})
    first = outbox_token()
    time.sleep(0.01)
    client.post("/api/auth/email/start", json={"email": "a@example.com", "accept_terms": True})
    second = outbox_token()
    assert first != second
    assert client.post("/api/auth/email/verify", json={"token": first}).json()["error"] == "link_used"
    assert client.post("/api/auth/email/verify", json={"token": second}).status_code == 200


def test_forwarded_for_uses_proxy_appended_address(monkeypatch):
    from types import SimpleNamespace
    from app.security import client_ip
    monkeypatch.setattr(settings, "trust_proxy", True)
    req = SimpleNamespace(headers={"x-forwarded-for": "6.6.6.6, 203.0.113.9"}, client=SimpleNamespace(host="10.0.0.1"))
    assert client_ip(req) == "203.0.113.9"


def test_google_key_rotation_refetches(client, google, monkeypatch):
    # The cached key set is stale (missing the new kid); the verifier must refetch once.
    current = auth.fetch_jwks()
    stale = {"keys": [RSAKey.generate_key(2048, parameters={"kid": "old"}).as_dict(private=False)]}
    calls = []
    monkeypatch.setattr(auth, "fetch_jwks", lambda force=False: calls.append(force) or (current if force else stale))
    _, q = _start_google(client)
    google["nonce"] = q["nonce"][0]
    r = client.get(f"/auth/google/callback?state={q['state'][0]}&code=good-code", follow_redirects=False)
    assert r.headers["location"] == "/#home" and calls == [False, True]
