"""Independent owner authentication."""
import hashlib
import json
import os
import secrets
import tempfile
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from .config import ROOT, settings
from .db import db, transaction, iso, utcnow
from .errors import ApiError
from .security import client_ip, rate_limit

router = APIRouter()
COOKIE = "it_owner_session"
MIN_PASSWORD = 12


def credential_path():
    return settings.data_dir / "owner_auth.json"


def password_hash(password, salt):
    return hashlib.scrypt(
        password.encode(), salt=salt,
        n=32768, r=8, p=1,
        maxmem=128 * 1024 * 1024
    ).hex()


def provision(email, password):
    if len(password) < MIN_PASSWORD or len(password) > 256:
        raise ValueError(f"Use {MIN_PASSWORD}-256 characters.")
    salt = secrets.token_bytes(32)
    data = {
        "email": email.strip().lower(),
        "salt": salt.hex(),
        "hash": password_hash(password, salt),
        "version": secrets.token_hex(16)
    }
    fd, name = tempfile.mkstemp(
        prefix=".owner-", dir=settings.data_dir
    )
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.chmod(name, 0o600)
    os.replace(name, credential_path())


def credentials():
    try:
        return json.loads(credential_path().read_text())
    except (OSError, ValueError):
        return None


def token_hash(request):
    token = request.cookies.get(COOKIE)
    return hashlib.sha256(token.encode()).hexdigest() if token else None


def session_for(request):
    if not settings.admin_available:
        return None
    if settings.admin_allowed_ips and client_ip(request) not in settings.admin_allowed_ips:
        return None
    token = token_hash(request)
    cred = credentials()
    if not token or not cred:
        return None
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM owner_sessions WHERE token_hash=?",
            (token,)
        ).fetchone()
    if not row or row["expires_at"] <= iso(utcnow()):
        return None
    if row["credential_version"] != cred["version"]:
        return None
    if not row["admin_verified_at"] and row["created_at"] < iso(utcnow()-timedelta(minutes=10)):
        return None
    return {
        **dict(row), "id": "owner",
        "email": cred["email"], "status": "active"
    }


def check_origin(request):
    if request.headers.get("origin") not in settings.allowed_origins:
        raise ApiError(403, "invalid_origin", "Request rejected.")


class LoginBody(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)


@router.get("/admin/login", include_in_schema=False)
def login_page():
    return FileResponse(
        ROOT / "admin_ui" / "admin_login.html",
        headers={"Cache-Control": "no-store"}
    )


@router.post("/api/admin/login")
def login(body: LoginBody, request: Request):
    check_origin(request)
    rate_limit("owner-login-global", 15, 900)
    rate_limit("owner-login:" + client_ip(request), 5, 900)

    cred = credentials()
    if settings.admin_allowed_ips and client_ip(request) not in settings.admin_allowed_ips:
        raise ApiError(401, "invalid_login", "Invalid administrator credentials.")

    salt = bytes.fromhex(cred["salt"]) if cred else bytes(32)
    candidate = password_hash(body.password, salt)

    if not cred or not (
        secrets.compare_digest(body.email.strip().lower().encode(), cred["email"].encode())
        and secrets.compare_digest(candidate, cred["hash"])
    ):
        raise ApiError(401, "invalid_login", "Invalid administrator credentials.")

    token = secrets.token_urlsafe(48)
    now = utcnow()

    with transaction() as conn:
        conn.execute("DELETE FROM owner_sessions")
        conn.execute(
            "INSERT INTO owner_sessions VALUES(?,?,?,?,?,NULL)",
            (
                hashlib.sha256(token.encode()).hexdigest(),
                secrets.token_urlsafe(32),
                cred["version"],
                iso(now),
                iso(now + timedelta(hours=12))
            )
        )

    response = JSONResponse(
        {"ok": True},
        headers={"Cache-Control": "no-store"}
    )
    response.set_cookie(
        COOKIE, token, max_age=43200,
        httponly=True, secure=settings.cookie_secure,
        samesite="strict", path="/"
    )
    return response


@router.get("/api/admin/session")
def admin_session(request: Request):
    user = session_for(request)
    if not user:
        raise ApiError(404, "not_found", "Not found.")
    return JSONResponse(
        {"csrf_token": user["csrf_token"]},
        headers={"Cache-Control": "no-store"}
    )


@router.post("/api/admin/logout")
def logout(request: Request):
    check_origin(request)
    user = session_for(request)
    if not user:
        raise ApiError(404, "not_found", "Not found.")
    sent = request.headers.get("x-csrf-token", "")
    if not secrets.compare_digest(sent, user["csrf_token"]):
        raise ApiError(403, "csrf_failed", "Request rejected.")
    with transaction() as conn:
        conn.execute(
            "DELETE FROM owner_sessions WHERE token_hash=?",
            (token_hash(request),)
        )
    response = JSONResponse({"ok": True})
    response.delete_cookie(
        COOKIE, path="/", secure=settings.cookie_secure,
        httponly=True, samesite="strict"
    )
    return response
