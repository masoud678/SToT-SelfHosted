"""Local administrator setup and password sign-in for the self-hosted edition.

First run: the server writes a one-time setup token to `data/SETUP_TOKEN.txt` (and prints it in the log).
The setup page (/setup) asks for it together with the administrator's email and password, so nobody who can merely
reach the port can claim a fresh instance. The same password then signs in to the app and to the admin pages (/admin).
No data leaves this computer: there is no Google, e-mail or other external dependency in this flow."""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
import tempfile

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import auth, owner_auth
from .config import ROOT, settings
from .db import db, iso, transaction, utcnow
from .errors import ApiError
from .security import client_ip, create_session, rate_limit

router = APIRouter()
log = logging.getLogger("instatranscribe.local")
STATIC = ROOT / "static"
MIN_PASSWORD = owner_auth.MIN_PASSWORD


def token_path():
    return settings.data_dir / "SETUP_TOKEN.txt"


def _hash(password: str, salt: bytes) -> str:
    return owner_auth.password_hash(password, salt)


def setup_needed() -> bool:
    return settings.selfhosted and owner_auth.credentials() is None


def _require_selfhosted() -> None:
    if not settings.selfhosted:
        raise ApiError(404, "not_found", "Not found.")


def startup_notice() -> None:
    """Create the one-time setup token on a fresh instance and say how to finish the setup."""
    if not settings.selfhosted:
        return
    settings.ensure_dirs()
    if not settings.admin_available:
        log.warning("BASE_URL %s is neither https nor a private address: the admin pages are disabled. "
                    "Put SToT behind HTTPS (docs/HTTPS.md) or use http://localhost.", settings.base_url)
    if not setup_needed():
        return
    token = secrets.token_urlsafe(18)
    path = token_path()
    path.write_text(token + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    log.warning("FIRST RUN: finish the setup at %s/setup  (one-time setup token: %s, also stored in %s)",
                settings.base_url, token, path)


def _check_token(given: str) -> None:
    try:
        expected = token_path().read_text(encoding="utf-8").strip()
    except OSError:
        expected = ""
    if not expected or not secrets.compare_digest(given.strip().encode(), expected.encode()):
        raise ApiError(403, "invalid_setup_token", "The setup token is not correct. Find it in data/SETUP_TOKEN.txt "
                       "or in the server log (docker compose logs).")


def set_password(user_id: str, password: str) -> None:
    if len(password) < MIN_PASSWORD or len(password) > 256:
        raise ApiError(400, "weak_password", f"Use {MIN_PASSWORD} to 256 characters.")
    salt = secrets.token_bytes(32)
    with transaction() as conn:
        conn.execute("INSERT INTO local_credentials(user_id, salt, hash, created_at) VALUES(?,?,?,?) "
                     "ON CONFLICT(user_id) DO UPDATE SET salt=excluded.salt, hash=excluded.hash",
                     (user_id, salt.hex(), _hash(password, salt), iso(utcnow())))


def verify_password(email: str, password: str) -> str | None:
    """Return the user id when email and password match. Constant work whether or not the account exists."""
    with db() as conn:
        row = conn.execute("SELECT u.id, u.status, c.salt, c.hash FROM users u JOIN local_credentials c ON c.user_id=u.id "
                           "WHERE u.email=?", (email.strip().lower(),)).fetchone()
    salt = bytes.fromhex(row["salt"]) if row else bytes(32)
    candidate = _hash(password, salt)
    if row and row["status"] == "active" and secrets.compare_digest(candidate, row["hash"]):
        return row["id"]
    return None


def create_local_user(email: str, password: str, *, admin: bool = False) -> str:
    """Create (or update the password of) a local account. Used by the setup wizard and tools/stot_admin.py."""
    email = email.strip().lower()
    if not auth.EMAIL_RE.match(email) or len(email) > 254:
        raise ApiError(400, "invalid_email", "Enter a valid email address.")
    if len(password) < MIN_PASSWORD or len(password) > 256:
        raise ApiError(400, "weak_password", f"Use {MIN_PASSWORD} to 256 characters.")
    user_id = auth.sign_in_user(email, True, False)
    set_password(user_id, password)
    if admin:
        owner_auth.provision(email, password)
    return user_id


class SetupBody(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)
    setup_token: str = Field(max_length=200)
    accept_terms: bool = False


class LoginBody(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)
    accept_terms: bool = False
    telemetry: bool = False


@router.get("/setup", include_in_schema=False)
def setup_page():
    _require_selfhosted()
    if not setup_needed():
        return RedirectResponse("/", status_code=303)
    return FileResponse(STATIC / "setup.html", headers={"Cache-Control": "no-store"})


@router.get("/api/local/state")
def state():
    return {"selfhosted": settings.selfhosted, "setup_needed": setup_needed(), "admin_available": settings.admin_available,
            "admin_2fa_required": settings.admin_2fa_required}


@router.post("/api/local/setup")
def setup(body: SetupBody, request: Request):
    _require_selfhosted()
    owner_auth.check_origin(request)
    rate_limit("local-setup:" + client_ip(request), 10, 900)
    if not setup_needed():
        raise ApiError(409, "already_set_up", "This instance is already set up.")
    if not body.accept_terms:
        raise ApiError(400, "terms_required", "You must accept the Privacy Policy & Terms of Use.")
    _check_token(body.setup_token)
    user_id = create_local_user(body.email, body.password, admin=True)
    try:
        token_path().unlink()
    except OSError:
        pass
    log.warning("local administrator created")
    resp = JSONResponse({"ok": True})
    create_session(resp, user_id)
    return resp


@router.post("/api/local/login")
def login(body: LoginBody, request: Request):
    _require_selfhosted()
    owner_auth.check_origin(request)
    rate_limit("local-login-global", 60, 900)
    rate_limit("local-login:" + client_ip(request), 10, 900)
    user_id = verify_password(body.email, body.password)
    if not user_id:
        raise ApiError(401, "invalid_login", "Email or password is not correct.")
    if body.accept_terms or _terms_ok(user_id):
        auth.sign_in_user(body.email, True, body.telemetry)
    else:
        raise ApiError(400, "terms_required", "You must accept the Privacy Policy & Terms of Use.")
    resp = JSONResponse({"ok": True})
    create_session(resp, user_id)
    return resp


def _terms_ok(user_id: str) -> bool:
    from .security import terms_current

    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return bool(row) and terms_current(row)
