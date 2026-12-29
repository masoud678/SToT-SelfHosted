"""Passwordless authentication: Google OpenID Connect and email sign-in links.

Accepting the Privacy Policy & Terms of Use is required to start either flow and is
recorded when the account is created or signs in."""
from __future__ import annotations

import base64
import hashlib
import re
import secrets
import shutil
import uuid
from datetime import timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel

from . import jobs, mailer, quota, research
from .config import PRIVACY_POLICY_VERSION, TELEMETRY_NOTICE_VERSION, TERMS_VERSION, settings
from .db import db, iso, transaction, utcnow
from .errors import ApiError
from .security import client_ip, create_session, destroy_session, rate_limit, require_user, session_for, sha256, terms_current

router = APIRouter()

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = {"accounts.google.com", "https://accounts.google.com"}
OAUTH_COOKIE = "it_oauth"
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")


# ------------------------------------------------------------------ accounts

def sign_in_user(email: str, accept_terms: bool, telemetry_opt_in: bool) -> str:
    """Create or load the account for a verified email and record consent.
    Returns the internal user ID."""
    if not accept_terms:
        raise ApiError(400, "terms_required", "You must accept the Privacy Policy & Terms of Use.")
    email = email.strip().lower()
    now = iso(utcnow())
    with transaction() as conn:
        user = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if user is None:
            user_id = uuid.uuid4().hex
            conn.execute("INSERT INTO users(id, email, created_at, status) VALUES(?,?,?, 'active')",
                         (user_id, email, now))
            user = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not terms_current(user):
            record_terms(conn, user["id"], now)
        # The optional box only ever turns telemetry on; turning it off is done in Settings.
        if telemetry_opt_in and not user["telemetry_consent"]:
            set_telemetry(conn, user["id"], True, now)
        return user["id"]


def record_terms(conn, user_id: str, now: str) -> None:
    conn.execute("UPDATE users SET privacy_version=?, terms_version=?, terms_accepted_at=? WHERE id=?",
                 (PRIVACY_POLICY_VERSION, TERMS_VERSION, now, user_id))
    conn.execute("INSERT INTO consent_events(user_id, kind, value, version, created_at) VALUES(?,?,?,?,?)",
                 (user_id, "terms", 1, f"privacy={PRIVACY_POLICY_VERSION};terms={TERMS_VERSION}", now))


def set_telemetry(conn, user_id: str, enabled: bool, now: str) -> None:
    conn.execute("UPDATE users SET telemetry_consent=?, telemetry_consent_at=? WHERE id=?",
                 (1 if enabled else 0, now, user_id))
    conn.execute("INSERT INTO consent_events(user_id, kind, value, version, created_at) VALUES(?,?,?,?,?)",
                 (user_id, "telemetry", 1 if enabled else 0, TELEMETRY_NOTICE_VERSION, now))


def _signed_in_response(user_id: str, payload: dict | None = None, redirect: str | None = None):
    resp = RedirectResponse(redirect, status_code=303) if redirect else JSONResponse(payload or {"ok": True})
    create_session(resp, user_id)
    return resp


# ------------------------------------------------------------------ email sign-in

class EmailStart(BaseModel):
    email: str
    accept_terms: bool = False
    telemetry: bool = False


class EmailVerify(BaseModel):
    token: str


@router.post("/api/auth/email/start")
def email_start(body: EmailStart, request: Request):
    if not settings.email_available:
        raise ApiError(503, "email_unavailable", "Email sign-in is not available right now.")
    if not body.accept_terms:
        raise ApiError(400, "terms_required", "You must accept the Privacy Policy & Terms of Use.")
    email = body.email.strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise ApiError(400, "invalid_email", "Enter a valid email address.")
    rate_limit(f"auth-ip:{client_ip(request)}", settings.ip_auth_max_per_hour, 3600)

    now = utcnow()
    cooldown = settings.email_resend_cooldown_s
    with transaction() as conn:
        last = conn.execute("SELECT created_at FROM email_tokens WHERE email=? ORDER BY created_at DESC LIMIT 1",
                            (email,)).fetchone()
        if last and last["created_at"] > iso(now - timedelta(seconds=cooldown)):
            raise ApiError(429, "resend_cooldown", "Please wait before requesting another link.",
                           retry_after=cooldown)
        recent = conn.execute("SELECT COUNT(*) FROM email_tokens WHERE email=? AND created_at > ?",
                              (email, iso(now - timedelta(hours=1)))).fetchone()[0]
        if recent >= settings.email_max_per_hour:
            raise ApiError(429, "email_rate_limited", "Too many sign-in links were requested for this address. Try again later.")
        token = secrets.token_urlsafe(32)
        # A new link replaces any earlier unused ones for this address.
        conn.execute("UPDATE email_tokens SET used_at=? WHERE email=? AND used_at IS NULL", (iso(now), email))
        conn.execute(
            "INSERT INTO email_tokens(token_hash, email, created_at, expires_at, accept_terms, telemetry_opt_in) "
            "VALUES(?,?,?,?,?,?)",
            (sha256(token), email, iso(now), iso(now + timedelta(minutes=settings.magic_link_minutes)),
             1, 1 if body.telemetry else 0))
    # The token travels in the URL fragment, so it never reaches server logs or Referer headers.
    link = f"{settings.base_url}/verify#token={token}"
    try:
        delivery = mailer.send_sign_in_link(email, link)
    except Exception:
        with db() as conn:
            conn.execute("DELETE FROM email_tokens WHERE token_hash=?", (sha256(token),))
        raise ApiError(502, "email_send_failed", "We could not send the email. Please try again later.")
    return {"sent": True, "cooldown_s": cooldown, "expires_minutes": settings.magic_link_minutes,
            "dev_outbox": delivery == "dev_outbox"}


@router.post("/api/auth/email/verify")
def email_verify(body: EmailVerify, request: Request):
    rate_limit(f"verify-ip:{client_ip(request)}", 60, 3600)
    token_hash = sha256(body.token.strip())
    now = iso(utcnow())
    with transaction() as conn:
        row = conn.execute("SELECT * FROM email_tokens WHERE token_hash=?", (token_hash,)).fetchone()
        if row is None:
            raise ApiError(400, "invalid_link", "This sign-in link is not valid.")
        if row["used_at"]:
            raise ApiError(400, "link_used", "This sign-in link has already been used. Request a new one.")
        if row["expires_at"] < now:
            raise ApiError(400, "link_expired", "This sign-in link has expired. Request a new one.")
        conn.execute("UPDATE email_tokens SET used_at=? WHERE token_hash=?", (now, token_hash))
    user_id = sign_in_user(row["email"], bool(row["accept_terms"]), bool(row["telemetry_opt_in"]))
    return _signed_in_response(user_id, {"ok": True})


# ------------------------------------------------------------------ Google OIDC

def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.resolved_secret(), salt="google-oauth")


def _redirect_uri() -> str:
    return f"{settings.base_url}/auth/google/callback"


@router.get("/auth/google/start")
def google_start(request: Request, accept_terms: int = 0, telemetry: int = 0):
    if not settings.google_configured:
        return RedirectResponse("/?auth_error=google_unavailable", status_code=303)
    if accept_terms != 1:
        return RedirectResponse("/?auth_error=terms_required", status_code=303)
    try:
        rate_limit(f"auth-ip:{client_ip(request)}", settings.ip_auth_max_per_hour, 3600)
    except ApiError:
        return RedirectResponse("/?auth_error=rate_limited", status_code=303)
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": _redirect_uri(),
        "response_type": "code",
        "scope": "openid email",          # minimum identity scopes only
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",       # always show the account chooser
    }
    resp = RedirectResponse(f"{GOOGLE_AUTH_URL}?{urlencode(params)}", status_code=303)
    cookie = _serializer().dumps({"s": state, "n": nonce, "v": verifier, "t": 1 if telemetry == 1 else 0})
    resp.set_cookie(OAUTH_COOKIE, cookie, max_age=600, httponly=True, secure=settings.cookie_secure,
                    samesite="lax", path="/auth/google")
    return resp


def exchange_code(code: str, verifier: str) -> dict:
    r = httpx.post(GOOGLE_TOKEN_URL, data={
        "code": code, "client_id": settings.google_client_id, "client_secret": settings.google_client_secret,
        "redirect_uri": _redirect_uri(), "grant_type": "authorization_code", "code_verifier": verifier,
    }, timeout=15)
    r.raise_for_status()
    return r.json()


_jwks_cache: dict = {}


def fetch_jwks(force: bool = False) -> dict:
    if force or not _jwks_cache.get("keys") or _jwks_cache.get("at", 0) < utcnow().timestamp() - 3600:
        r = httpx.get(GOOGLE_JWKS_URL, timeout=15)
        r.raise_for_status()
        _jwks_cache.update(keys=r.json(), at=utcnow().timestamp())
    return _jwks_cache["keys"]


def verify_id_token(id_token: str, nonce: str) -> dict:
    from joserfc import jwt
    from joserfc.errors import InvalidKeyIdError
    from joserfc.jwk import KeySet

    try:
        token = jwt.decode(id_token, KeySet.import_key_set(fetch_jwks()), algorithms=["RS256"])
    except InvalidKeyIdError:
        # Unknown key ID: Google may have rotated its keys since we cached them.
        token = jwt.decode(id_token, KeySet.import_key_set(fetch_jwks(force=True)), algorithms=["RS256"])
    jwt.JWTClaimsRegistry(
        leeway=60,
        iss={"essential": True, "values": sorted(GOOGLE_ISSUERS)},
        aud={"essential": True, "value": settings.google_client_id},
        exp={"essential": True},
        nonce={"essential": True, "value": nonce},
    ).validate(token.claims)
    claims = dict(token.claims)
    if not claims.get("email") or claims.get("email_verified") is not True:
        raise ValueError("email not verified")
    return claims


@router.get("/auth/google/callback")
def google_callback(request: Request, state: str = "", code: str = "", error: str = ""):
    def fail(reason: str):
        r = RedirectResponse(f"/?auth_error={reason}", status_code=303)
        r.delete_cookie(OAUTH_COOKIE, path="/auth/google")
        return r

    if error:
        return fail("google_cancelled")
    raw = request.cookies.get(OAUTH_COOKIE)
    if not raw or not state or not code:
        return fail("google_failed")
    try:
        data = _serializer().loads(raw, max_age=600)
    except BadSignature:
        return fail("google_failed")
    if not secrets.compare_digest(state, data["s"]):
        return fail("google_failed")
    try:
        tokens = exchange_code(code, data["v"])
        claims = verify_id_token(tokens["id_token"], data["n"])
    except Exception:
        return fail("google_failed")
    # Google access/refresh tokens are not stored; only the verified email is kept.
    user_id = sign_in_user(claims["email"], True, bool(data.get("t")))
    resp = _signed_in_response(user_id, redirect="/#home")
    resp.delete_cookie(OAUTH_COOKIE, path="/auth/google")
    return resp


# ------------------------------------------------------------------ session, consent, account

@router.get("/api/me")
def me(request: Request):
    user = session_for(request)
    base = {
        "google_available": settings.google_configured,
        "email_available": settings.email_available,
        "privacy_version": PRIVACY_POLICY_VERSION,
        "terms_version": TERMS_VERSION,
        "research_program_enabled": settings.research_program_enabled,
        "selfhosted": settings.selfhosted,
        "setup_needed": __import__("app.local_auth", fromlist=["setup_needed"]).setup_needed(),
    }
    if user is None:
        return base | {"signed_in": False}
    return base | {
        "signed_in": True,
        "csrf_token": user["csrf_token"],
        "user": {
            "email": user["email"],
            "created_at": user["created_at"],
            "status": user["status"],
            "terms_accepted_at": user["terms_accepted_at"],
            "terms_current": terms_current(user),
            "telemetry_consent": bool(user["telemetry_consent"]),
        },
        "research_prompt_due": research.prompt_due(user),
        "quota": quota.status_for(user["email"]),
    }


class AcceptTerms(BaseModel):
    accept_terms: bool


@router.post("/api/consent/terms")
def accept_terms(body: AcceptTerms, request: Request):
    user = require_user(request, terms=False)
    if not body.accept_terms:
        raise ApiError(400, "terms_required", "You must accept the Privacy Policy & Terms of Use.")
    with transaction() as conn:
        record_terms(conn, user["id"], iso(utcnow()))
    return {"ok": True}


class Toggle(BaseModel):
    enabled: bool


@router.post("/api/settings/telemetry")
def telemetry_setting(body: Toggle, request: Request):
    user = require_user(request, terms=False)
    with transaction() as conn:
        set_telemetry(conn, user["id"], body.enabled, iso(utcnow()))
    return {"telemetry_consent": body.enabled}


@router.post("/api/auth/logout")
def logout(request: Request):
    require_user(request, terms=False)
    resp = JSONResponse({"ok": True})
    destroy_session(request, resp)
    return resp


class DeleteAccount(BaseModel):
    confirm: str


@router.post("/api/account/delete")
def delete_account(body: DeleteAccount, request: Request):
    user = require_user(request, terms=False)
    if body.confirm != "DELETE":
        raise ApiError(400, "confirm_required", 'Type DELETE to confirm.')
    with db() as conn:
        active = [r["id"] for r in conn.execute(
            "SELECT id FROM jobs WHERE user_id=? AND status IN ('queued','running')", (user["id"],)).fetchall()]
    for job_id in active:
        jobs.cancel(job_id, user["id"])
    # A running job stops at its next checkpoint; deleting the rows makes it end quietly.
    research.delete_contributions(user["id"])
    with transaction() as conn:
        conn.execute("DELETE FROM email_tokens WHERE email=?", (user["email"],))
        conn.execute("DELETE FROM users WHERE id=?", (user["id"],))  # cascades: sessions, jobs, transcripts, consent
    for job_id in active:
        shutil.rmtree(jobs.job_dir(job_id), ignore_errors=True)
    if settings.outbox_dir.exists():  # development outbox copies of this user's emails
        for f in settings.outbox_dir.glob("*.eml"):
            if f"To: {user['email']}" in f.read_text(encoding="utf-8", errors="ignore"):
                f.unlink(missing_ok=True)
    resp = JSONResponse({"deleted": True})
    destroy_session(request, resp)
    return resp
