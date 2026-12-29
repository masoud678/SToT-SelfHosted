"""Server-side sessions, CSRF protection, rate limiting and request helpers."""
from __future__ import annotations

import hashlib
import ipaddress
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import timedelta

from fastapi import Request, Response

from .config import PRIVACY_POLICY_VERSION, TERMS_VERSION, settings
from .db import db, iso, utcnow
from .errors import ApiError

SESSION_COOKIE = "it_session"


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def client_ip(request: Request) -> str:
    """Client address used for rate limiting. IPv6 addresses are grouped by /64, because
    a single customer usually controls a whole /64."""
    return _group(_raw_ip(request))


def _group(ip: str) -> str:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if addr.version == 6:
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return ip


def _raw_ip(request: Request) -> str:
    if settings.trust_proxy:
        # Use the right-most entry: the one appended by our own trusted proxy. Entries to
        # its left are supplied by the client and can be forged.
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


# ------------------------------------------------------------------ rate limiting

class RateLimiter:
    """In-memory sliding-window limiter (single-process deployment)."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()
        self._calls = 0

    def hit(self, key: str, limit: int, window_s: int) -> bool:
        """Record a hit; return False when the key is over its limit."""
        now = time.monotonic()
        with self._lock:
            self._calls += 1
            if self._calls % 1000 == 0:  # drop idle keys so memory stays bounded
                for k in [k for k, q in self._hits.items() if not q or now - q[-1] > 3600]:
                    del self._hits[k]
            q = self._hits[key]
            while q and now - q[0] > window_s:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def rate_limit(key: str, limit: int, window_s: int) -> None:
    if not limiter.hit(key, limit, window_s):
        raise ApiError(429, "rate_limited", "Too many attempts. Please wait and try again.")


# ------------------------------------------------------------------ sessions

def create_session(response: Response, user_id: str) -> None:
    token = secrets.token_urlsafe(32)
    now = utcnow()
    with db() as conn:
        conn.execute(
            "INSERT INTO sessions(token_hash, user_id, csrf_token, created_at, expires_at) VALUES(?,?,?,?,?)",
            (sha256(token), user_id, secrets.token_urlsafe(24), iso(now), iso(now + timedelta(days=settings.session_days))))
    response.set_cookie(
        SESSION_COOKIE, token, max_age=settings.session_days * 86400, httponly=True,
        secure=settings.cookie_secure, samesite="lax", path="/")


def destroy_session(request: Request, response: Response) -> None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with db() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (sha256(token),))
    response.delete_cookie(SESSION_COOKIE, path="/")


def session_token_hash(request: Request) -> str | None:
    token = request.cookies.get(SESSION_COOKIE)
    return sha256(token) if token else None


def session_for(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    with db() as conn:
        row = conn.execute(
            "SELECT s.csrf_token, s.expires_at, s.admin_verified_at, u.* FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token_hash=?", (sha256(token),)).fetchone()
    if not row or row["expires_at"] < iso(utcnow()):
        return None
    return row


def terms_current(user) -> bool:
    return user["terms_version"] == TERMS_VERSION and user["privacy_version"] == PRIVACY_POLICY_VERSION


def require_user(request: Request, *, csrf: bool = True, terms: bool = True):
    """Return the signed-in user row or raise. State-changing calls must send the
    session's CSRF token in the X-CSRF-Token header."""
    user = session_for(request)
    if user is None:
        raise ApiError(401, "not_signed_in", "Please sign in to continue.")
    if user["status"] != "active":
        raise ApiError(403, "account_inactive", "This account is not active.")
    if csrf and request.method not in ("GET", "HEAD", "OPTIONS"):
        sent = request.headers.get("x-csrf-token", "")
        if not sent or not secrets.compare_digest(sent, user["csrf_token"]):
            raise ApiError(403, "csrf_failed", "Your session could not be verified. Reload the page and try again.")
    if terms and not terms_current(user):
        raise ApiError(403, "terms_required", "Please accept the Privacy Policy & Terms of Use to continue.")
    return user


SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self' https://accounts.google.com"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
