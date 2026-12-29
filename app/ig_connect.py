"""Optional "Connect Instagram": official OAuth with the Instagram API with Instagram Login.

Only Instagram Business and Creator accounts are supported by Meta; personal accounts cannot
authorize. The user logs in on instagram.com itself: passwords and cookies never reach this
server. Access tokens are stored AES-GCM encrypted, one connection per user, and removed on
disconnect. The connection lets the user transcribe their OWN recent videos and reels."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .config import settings
from .db import db, iso, transaction, utcnow
from .errors import ApiError, RetrievalError
from .security import client_ip, rate_limit, require_user, session_for

router = APIRouter()
logging.getLogger("httpx").setLevel(logging.WARNING)   # the Unified Login code exchange carries the app secret in its query string

AUTH_URL = "https://www.instagram.com/oauth/authorize"
TOKEN_URL = "https://api.instagram.com/oauth/access_token"
GRAPH = "https://graph.instagram.com"
SCOPE = "instagram_business_basic"
COOKIE = "it_ig_oauth"
# Unified Login (Facebook Login for Business + Instagram API with Unified Login).
FB_DIALOG = "https://www.facebook.com/dialog/oauth"
FB_GRAPH = "https://graph.facebook.com"
# The configuration must request ONLY this (read profile + media). No messaging, publishing, comment-management,
# insights or ads permissions. Documented in docs/META_APP_SETUP.md; Meta's media-edge page also lists
# pages_show_list as an alternative requirement, add it to the configuration only if the live test demands it.
UNIFIED_PERMISSIONS = ("instagram_basic",)
NO_ACCOUNTS_MESSAGE = ("No Instagram Business or Creator account was shared. Choose an Instagram professional "
                       "account when connecting.")


class Token(str):
    """A decrypted access token that remembers which login flavour and Instagram account it belongs to."""
    provider = "instagram_login"
    ig_user_id = None


def _token(value: str, provider: str, ig_user_id: str | None) -> Token:
    t = Token(value)
    t.provider, t.ig_user_id = provider, ig_user_id
    return t


def _is_unified(token) -> bool:
    return getattr(token, "provider", "instagram_login") == "unified"


def _fb(path: str) -> str:
    return f"{FB_GRAPH}/{settings.meta_graph_version}/{path.lstrip('/')}"


def _auth(token) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _graph_error(r: httpx.Response, data: dict) -> None:
    err = data.get("error") or {}
    if err.get("code") == 190 or r.status_code == 401:
        raise RetrievalError("instagram_reconnect", RECONNECT_MESSAGE)
    if err.get("code") in (4, 17, 32, 613):
        raise RetrievalError("rate_limited", "Instagram's API limit was reached. Please try again later.")
    if r.status_code != 200 or err:
        raise RetrievalError("instagram_service_error", SERVICE_MESSAGE)

SUPPORTED_TYPES = {"BUSINESS", "MEDIA_CREATOR", "CREATOR"}

UNSUPPORTED_MESSAGE = ("This Instagram account can't be connected. Only Instagram Business and Creator "
                       "accounts are supported.")
UNAVAILABLE_MESSAGE = "Connecting Instagram is not available yet."
RECONNECT_MESSAGE = "Your Instagram connection expired. Connect Instagram again."
SERVICE_MESSAGE = "Instagram is temporarily unavailable. Please try again later."


# ------------------------------------------------------------------ token encryption

def _key() -> bytes:
    return hmac.new(settings.resolved_secret().encode(), b"instagram-token-v1", hashlib.sha256).digest()


def encrypt_token(token: str, user_id: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    return nonce + AESGCM(_key()).encrypt(nonce, token.encode(), f"ig:{user_id}".encode())  # bound to the user


def decrypt_token(blob: bytes, user_id: str) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    blob = bytes(blob)
    return AESGCM(_key()).decrypt(blob[:12], blob[12:], f"ig:{user_id}".encode()).decode()


# ------------------------------------------------------------------ Meta calls

def _redirect_uri() -> str:
    return f"{settings.base_url}/auth/instagram/callback"


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.resolved_secret(), salt="instagram-oauth")


def _json(r: httpx.Response) -> dict:
    try:
        data = r.json()
    except ValueError:
        raise RetrievalError("instagram_service_error", SERVICE_MESSAGE)
    return data if isinstance(data, dict) else {}


def exchange_code(code: str) -> tuple[str, int]:
    """Authorization code -> long-lived token and its lifetime in seconds."""
    r = httpx.post(TOKEN_URL, data={
        "client_id": settings.meta_app_id, "client_secret": settings.meta_app_secret,
        "grant_type": "authorization_code", "redirect_uri": _redirect_uri(), "code": code}, timeout=20)
    short = _json(r)
    if isinstance(short.get("data"), list) and short["data"]:   # documented shape: {"data":[{...}]}
        short = short["data"][0]
    if r.status_code != 200 or "access_token" not in short:
        raise RetrievalError("instagram_auth_failed", SERVICE_MESSAGE)
    r = httpx.get(f"{GRAPH}/access_token", params={
        "grant_type": "ig_exchange_token", "client_secret": settings.meta_app_secret,
        "access_token": short["access_token"]}, timeout=20)
    long = _json(r)
    if r.status_code != 200 or "access_token" not in long:
        raise RetrievalError("instagram_auth_failed", SERVICE_MESSAGE)
    return long["access_token"], int(long.get("expires_in") or 5184000)


def fetch_account(token: str) -> dict:
    r = httpx.get(f"{GRAPH}/{settings.meta_graph_version}/me", headers={"Authorization": f"Bearer {token}"},
                  params={"fields": "user_id,username,account_type"}, timeout=20)
    data = _json(r)
    if r.status_code != 200 or "error" in data:
        raise RetrievalError("instagram_auth_failed", SERVICE_MESSAGE)
    return data


def refresh_token(token: str) -> tuple[str, int]:
    r = httpx.get(f"{GRAPH}/refresh_access_token", params={"grant_type": "ig_refresh_token", "access_token": token},
                  timeout=20)
    data = _json(r)
    if r.status_code != 200 or "access_token" not in data:
        raise RetrievalError("instagram_reconnect", RECONNECT_MESSAGE)
    return data["access_token"], int(data.get("expires_in") or 5184000)


def list_own_media(token: str, limit: int) -> list[dict]:
    """The connected account's own recent media, newest first (sorted explicitly by timestamp)."""
    from .meta_graph import _ts

    if _is_unified(token):
        return _unified_media(token, limit)
    r = httpx.get(f"{GRAPH}/{settings.meta_graph_version}/me/media", headers={"Authorization": f"Bearer {token}"},
                  params={"fields": "id,media_type,media_product_type,permalink,timestamp,media_url,shortcode,caption,like_count,comments_count",
                          "limit": min(max(limit * 3, 25), 100)}, timeout=20)
    data = _json(r)
    err = data.get("error") or {}
    if err.get("code") == 190 or r.status_code == 401:
        raise RetrievalError("instagram_reconnect", RECONNECT_MESSAGE)
    if err.get("code") in (4, 17, 32, 613):
        raise RetrievalError("rate_limited", "Instagram's API limit was reached. Please try again later.")
    if r.status_code != 200 or err:
        raise RetrievalError("instagram_service_error", SERVICE_MESSAGE)
    items = [{"media_id": str(m.get("id") or ""), "media_type": (m.get("media_type") or "").upper(),
              "product_type": (m.get("media_product_type") or "").upper(),
              "permalink": m.get("permalink") or "", "timestamp": m.get("timestamp") or "",
              "media_url": m.get("media_url"), "shortcode": m.get("shortcode") or "",
              "caption": m.get("caption"), "like_count": m.get("like_count"), "comments_count": m.get("comments_count")}
             for m in data.get("data") or []]
    items.sort(key=lambda it: _ts(it["timestamp"]), reverse=True)
    return items


def media_owner_info(token: str, media_id: str) -> dict | None:
    """media_url plus shortcode for one of the user's own posts."""
    if not re.fullmatch(r"\d{5,30}", media_id or ""):
        return None
    if _is_unified(token):
        return _unified_media_one(token, media_id, "media_url,shortcode")
    r = httpx.get(f"{GRAPH}/{settings.meta_graph_version}/{media_id}", headers={"Authorization": f"Bearer {token}"},
                  params={"fields": "media_url,shortcode"}, timeout=20)
    data = _json(r)
    return data if r.status_code == 200 else None


def fresh_media_url(token: str, media_id: str) -> str | None:
    if not re.fullmatch(r"\d{5,30}", media_id or ""):
        return None
    if _is_unified(token):
        return (_unified_media_one(token, media_id, "media_url") or {}).get("media_url")
    r = httpx.get(f"{GRAPH}/{settings.meta_graph_version}/{media_id}", headers={"Authorization": f"Bearer {token}"},
                  params={"fields": "media_url"}, timeout=20)
    data = _json(r)
    return data.get("media_url") if r.status_code == 200 else None


def fetch_profile(token: str) -> dict:
    """Account insights Meta permits with the read-only permission; anything missing stays None."""
    if _is_unified(token):
        return _unified_profile(token)
    r = httpx.get(f"{GRAPH}/{settings.meta_graph_version}/me", headers={"Authorization": f"Bearer {token}"},
                  params={"fields": "user_id,username,name,followers_count,follows_count,media_count"}, timeout=20)
    data = _json(r)
    return data if r.status_code == 200 and "error" not in data else {}


# ------------------------------------------------------------------ Unified Login calls

MEDIA_FIELDS_FULL = "id,media_type,media_product_type,permalink,timestamp,media_url,shortcode,caption,like_count,comments_count"
MEDIA_FIELDS_MIN = "id,media_type,permalink,timestamp,media_url,shortcode,like_count,comments_count"


def exchange_code_unified(code: str) -> tuple[str, int | None]:
    """Authorization code -> Business Integration System User token (+ lifetime in seconds when Meta states one).
    Server-side only; uses the Meta app ID and secret (not Instagram ones)."""
    r = httpx.get(_fb("oauth/access_token"), params={
        "client_id": settings.meta_app_id, "client_secret": settings.meta_app_secret,
        "redirect_uri": _redirect_uri(), "code": code}, timeout=20)
    data = _json(r)
    if r.status_code != 200 or not data.get("access_token"):
        raise RetrievalError("instagram_auth_failed", SERVICE_MESSAGE)
    exp = data.get("expires_in")
    return data["access_token"], (int(exp) if isinstance(exp, (int, float)) or str(exp).isdigit() else None)


def discover_unified(token: str) -> dict:
    """Who the token belongs to and which Instagram professional accounts the user shared with the app."""
    r = httpx.get(_fb("me"), headers=_auth(token), params={"fields": "client_business_id"}, timeout=20)
    me = _json(r)
    if r.status_code != 200 or "error" in me:
        raise RetrievalError("instagram_auth_failed", SERVICE_MESSAGE)
    r = httpx.get(_fb("me/assigned_instagram_accounts"), headers=_auth(token), params={"fields": "id,username", "limit": 25}, timeout=20)
    acc = _json(r)
    if r.status_code != 200 or "error" in acc:
        raise RetrievalError("instagram_auth_failed", SERVICE_MESSAGE)
    accounts = [{"id": str(a["id"]), "username": str(a.get("username") or "")} for a in acc.get("data") or []
                if a.get("id") and re.fullmatch(r"\d{5,30}", str(a["id"]))]
    return {"meta_user_id": str(me.get("id") or ""), "client_business_id": str(me.get("client_business_id") or ""),
            "accounts": accounts}


def _unified_media(token, limit: int) -> list[dict]:
    import time

    from .meta_graph import _ts

    ig = getattr(token, "ig_user_id", None)
    if not ig:
        raise RetrievalError("instagram_reconnect", RECONNECT_MESSAGE)
    base = {"fields": MEDIA_FIELDS_FULL, "limit": min(max(limit * 3, 25), 100)}
    items, seen, after = [], set(), None
    for page in range(max(1, settings.instagram_scan_pages)):
        params = dict(base) | ({"after": after} if after else {})
        r = _retrying_get(_fb(f"{ig}/media"), _auth(token), params)
        data = _json(r)
        if (data.get("error") or {}).get("code") == 100 and base["fields"] == MEDIA_FIELDS_FULL:    # field not offered: basics only
            base["fields"] = MEDIA_FIELDS_MIN
            r = _retrying_get(_fb(f"{ig}/media"), _auth(token), dict(base) | ({"after": after} if after else {}))
            data = _json(r)
        if page == 0:
            _graph_error(r, data)
        elif r.status_code != 200 or data.get("error"):
            break                                                                   # keep what we have
        for m in data.get("data") or []:
            mid, link = str(m.get("id") or ""), m.get("permalink") or ""
            if (mid and mid in seen) or (link and link in seen):
                continue
            seen.update(x for x in (mid, link) if x)
            items.append({"media_id": mid, "media_type": (m.get("media_type") or "").upper(),
                          "product_type": (m.get("media_product_type") or "").upper(),
                          "permalink": link, "timestamp": m.get("timestamp") or "",
                          "media_url": m.get("media_url"), "shortcode": m.get("shortcode") or "",
                          "caption": m.get("caption"), "like_count": m.get("like_count"), "comments_count": m.get("comments_count")})
        paging = data.get("paging") or {}
        after = (paging.get("cursors") or {}).get("after") if data.get("data") else None
        videos = sum(1 for it in items if it["media_type"] == "VIDEO")
        if videos >= limit or not after or len(items) >= settings.instagram_scan_max:
            break
        time.sleep(settings.instagram_page_delay_s)
    items.sort(key=lambda it: _ts(it["timestamp"]), reverse=True)
    return items


def _retrying_get(url: str, headers: dict, params: dict) -> httpx.Response:
    """Bounded retry for transient failures only (network errors, 5xx)."""
    import time

    tries = max(1, settings.instagram_retry_tries)
    for attempt in range(1, tries + 1):
        try:
            r = httpx.get(url, headers=headers, params=params, timeout=20)
        except httpx.TransportError:
            if attempt == tries:
                raise RetrievalError("instagram_service_error", SERVICE_MESSAGE)
        else:
            if r.status_code < 500 or attempt == tries:
                return r
        time.sleep(min(2.0 * attempt, 6.0))
    raise RetrievalError("instagram_service_error", SERVICE_MESSAGE)


def _unified_profile(token) -> dict:
    ig = getattr(token, "ig_user_id", None)
    if not ig:
        return {}
    r = httpx.get(_fb(ig), headers=_auth(token), params={"fields": "username,name,followers_count,follows_count,media_count"}, timeout=20)
    data = _json(r)
    return {"user_id": ig} | data if r.status_code == 200 and "error" not in data else {}


def _unified_media_one(token, media_id: str, fields: str) -> dict | None:
    r = httpx.get(_fb(media_id), headers=_auth(token), params={"fields": fields}, timeout=20)
    data = _json(r)
    return data if r.status_code == 200 and "error" not in data else None


# ------------------------------------------------------------------ storage

def connection(user_id: str):
    with db() as conn:
        return conn.execute("SELECT * FROM ig_connections WHERE user_id=?", (user_id,)).fetchone()


def valid_token(user_id: str) -> str:
    """The user's decrypted token, refreshed when close to expiry. Raises RetrievalError if the
    connection is missing, expired or unreadable."""
    row = connection(user_id)
    if row is None:
        raise RetrievalError("instagram_reconnect", RECONNECT_MESSAGE)
    expires = datetime.fromisoformat(row["expires_at"])
    now = utcnow()
    if expires <= now:
        raise RetrievalError("instagram_reconnect", RECONNECT_MESSAGE)
    try:
        token = decrypt_token(row["token_enc"], user_id)
    except Exception:
        raise RetrievalError("instagram_reconnect", RECONNECT_MESSAGE)
    if row["provider"] == "unified":      # system-user tokens are not refreshed; the user reconnects when they expire
        return _token(token, "unified", row["ig_user_id"])
    if expires - now < timedelta(days=10):
        try:
            token, secs = refresh_token(token)
            with db() as conn:
                conn.execute("UPDATE ig_connections SET token_enc=?, expires_at=? WHERE user_id=?",
                             (encrypt_token(token, user_id), iso(now + timedelta(seconds=secs)), user_id))
        except RetrievalError:
            pass  # keep the still-valid token; refresh is retried on the next use
    return token


def disconnect(user_id: str) -> None:
    with transaction() as conn:
        conn.execute("DELETE FROM ig_connections WHERE user_id=?", (user_id,))


def owner_ok(user) -> bool:
    """While INSTAGRAM_CONNECT_OWNER_ONLY is on, only the product owner may connect (authorized testing)."""
    if not settings.instagram_connect_owner_only:
        return True
    from . import quota

    return quota.is_owner_key(quota.quota_key(user["email"]))


def available_for(user) -> bool:
    return settings.instagram_connect_available and owner_ok(user)


def status_for(user_id: str, user=None) -> dict:
    avail = available_for(user) if user is not None else settings.instagram_connect_available
    row = connection(user_id) if avail else None
    expired = bool(row and datetime.fromisoformat(row["expires_at"]) <= utcnow())
    return {
        "available": avail,
        "connected": bool(row) and not expired,
        "expired": expired,
        "username": row["username"] if row else None,
        "account_type": row["account_type"] if row else None,
        "connected_at": row["connected_at"] if row else None,
        "mode": settings.instagram_login_mode,
        "accounts": (json.loads(row["accounts_json"]) if row and row["accounts_json"] else []),
        "selected_account": row["ig_user_id"] if row else None,
    }


# ------------------------------------------------------------------ routes

@router.get("/api/instagram/status")
def api_status(request: Request):
    user = require_user(request, terms=False)
    return status_for(user["id"], user)


@router.post("/api/instagram/connect")
def api_connect(request: Request):
    """Returns Instagram's own authorization URL; the browser is then redirected there."""
    user = require_user(request)
    if not available_for(user):
        raise ApiError(503, "connect_unavailable", UNAVAILABLE_MESSAGE)
    rate_limit(f"ig-connect:{user['id']}", 10, 3600)
    state = secrets.token_urlsafe(24)
    if settings.instagram_login_mode == "unified":
        # The configuration (config_id) defines the permissions and replaces `scope`.
        params = {"client_id": settings.meta_app_id, "config_id": settings.meta_config_id,
                  "redirect_uri": _redirect_uri(), "response_type": "code", "state": state}
        url = f"{FB_DIALOG}?{urlencode(params)}"
    else:
        params = {"client_id": settings.meta_app_id, "redirect_uri": _redirect_uri(), "response_type": "code",
                  "scope": SCOPE, "state": state, "force_reauth": "true"}
        url = f"{AUTH_URL}?{urlencode(params)}"
    resp = JSONResponse({"url": url})
    # State is bound to this user and browser, and expires in 10 minutes.
    resp.set_cookie(COOKIE, _serializer().dumps({"s": state, "u": user["id"]}), max_age=600, httponly=True,
                    secure=settings.cookie_secure, samesite="lax", path="/auth/instagram")
    return resp


@router.get("/auth/instagram/callback")
def callback(request: Request, state: str = "", code: str = "", error: str = ""):
    def done(reason: str):
        r = RedirectResponse(f"/?ig={reason}#home", status_code=303)
        r.delete_cookie(COOKIE, path="/auth/instagram")
        return r

    user = session_for(request)
    if user is None or not available_for(user):
        return done("failed")
    if error:
        return done("cancelled")
    raw = request.cookies.get(COOKIE)
    if not raw or not state or not code:
        return done("failed")
    try:
        data = _serializer().loads(raw, max_age=600)
    except BadSignature:
        return done("failed")
    if not secrets.compare_digest(state, data["s"]) or data["u"] != user["id"]:
        return done("failed")
    if settings.instagram_login_mode == "unified":
        return _finish_unified(user, re.sub(r"#_$", "", code), done)
    try:
        token, secs = exchange_code(re.sub(r"#_$", "", code))
        account = fetch_account(token)
    except RetrievalError:
        return done("failed")
    if str(account.get("account_type", "")).upper() not in SUPPORTED_TYPES or not account.get("username"):
        return done("unsupported")  # the token is discarded, nothing is stored
    now = utcnow()
    with transaction() as conn:
        conn.execute(
            "INSERT INTO ig_connections(user_id, ig_user_id, username, account_type, token_enc, expires_at, connected_at) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET ig_user_id=excluded.ig_user_id, "
            "username=excluded.username, account_type=excluded.account_type, token_enc=excluded.token_enc, "
            "expires_at=excluded.expires_at, connected_at=excluded.connected_at",
            (user["id"], str(account.get("user_id") or account.get("id") or ""), account["username"],
             str(account["account_type"]).upper(), encrypt_token(token, user["id"]),
             iso(now + timedelta(seconds=secs)), iso(now)))
    return done("connected")


NO_EXPIRY_YEARS = 10     # system-user tokens may carry no expiry; store a far date and rely on Meta-side revocation


def _finish_unified(user, code: str, done):
    try:
        token, secs = exchange_code_unified(code)
        found = discover_unified(token)
    except RetrievalError:
        return done("failed")
    if not found["accounts"]:
        return done("unsupported")            # personal accounts or nothing shared: the token is discarded, nothing stored
    chosen = found["accounts"][0]
    now = utcnow()
    expires = now + (timedelta(seconds=secs) if secs else timedelta(days=365 * NO_EXPIRY_YEARS))
    with transaction() as conn:
        conn.execute(
            "INSERT INTO ig_connections(user_id, ig_user_id, username, account_type, token_enc, expires_at, connected_at, "
            "provider, meta_user_id, client_business_id, accounts_json) VALUES(?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET ig_user_id=excluded.ig_user_id, username=excluded.username, "
            "account_type=excluded.account_type, token_enc=excluded.token_enc, expires_at=excluded.expires_at, "
            "connected_at=excluded.connected_at, provider=excluded.provider, meta_user_id=excluded.meta_user_id, "
            "client_business_id=excluded.client_business_id, accounts_json=excluded.accounts_json",
            (user["id"], chosen["id"], chosen["username"], "PROFESSIONAL", encrypt_token(token, user["id"]),
             iso(expires), iso(now), "unified", found["meta_user_id"], found["client_business_id"],
             json.dumps(found["accounts"])))
    return done("connected")


@router.post("/api/instagram/account")
async def select_account(request: Request):
    """Choose which of the shared Instagram accounts to use (only ones Meta returned for this user)."""
    user = require_user(request, terms=False)
    body = await request.json()
    wanted = str((body or {}).get("id") or "")
    row = connection(user["id"])
    accounts = json.loads(row["accounts_json"]) if row and row["accounts_json"] else []
    match = next((a for a in accounts if a["id"] == wanted), None)
    if match is None:
        raise ApiError(400, "invalid_account", "Choose one of your connected Instagram accounts.")
    with transaction() as conn:
        conn.execute("UPDATE ig_connections SET ig_user_id=?, username=? WHERE user_id=?", (match["id"], match["username"], user["id"]))
    return status_for(user["id"], user)


@router.post("/api/instagram/disconnect")
def api_disconnect(request: Request):
    user = require_user(request, terms=False)
    disconnect(user["id"])
    return {"ok": True, **status_for(user["id"], user)}


# ------------------------------------------------------------------ Meta callbacks (Deauthorize / Data Deletion)
# Meta POSTs a form field `signed_request` = base64url(HMAC-SHA256(payload, app secret)) + "." + base64url(JSON payload).
# The signature is the only authentication: anything that does not verify is rejected.

def parse_signed_request(signed: str) -> dict | None:
    if not settings.meta_app_secret or not isinstance(signed, str) or signed.count(".") != 1 or len(signed) > 4096:
        return None
    enc_sig, enc_payload = signed.split(".", 1)

    def b64(v: str) -> bytes:
        return base64.urlsafe_b64decode(v + "=" * (-len(v) % 4))

    try:
        sig = b64(enc_sig)
        expected = hmac.new(settings.meta_app_secret.encode(), enc_payload.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(b64(enc_payload))
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or str(payload.get("algorithm", "")).upper() != "HMAC-SHA256":
        return None
    return payload


def _user_ids_for(meta_user_id: str) -> list[str]:
    """Connections matching an identifier from a Meta callback. Depending on the login flavour Meta may send the
    Instagram account ID, the app-scoped (system) user ID or the client business ID, so all are accepted; every
    shared Instagram account of a Unified Login connection counts too."""
    with db() as conn:
        rows = conn.execute("SELECT user_id, ig_user_id, meta_user_id, client_business_id, accounts_json FROM ig_connections").fetchall()
    out = []
    for r in rows:
        ids = {r["ig_user_id"], r["meta_user_id"], r["client_business_id"]}
        ids |= {a["id"] for a in (json.loads(r["accounts_json"]) if r["accounts_json"] else [])}
        if meta_user_id and meta_user_id in ids:
            out.append(r["user_id"])
    return out


def delete_instagram_data(user_id: str) -> int:
    """Remove the stored token and everything derived from the user's connected account
    (own-account jobs, their transcripts and post metadata). Returns the number of jobs removed."""
    with transaction() as conn:
        n = conn.execute("DELETE FROM jobs WHERE user_id=? AND source_type='own'", (user_id,)).rowcount  # cascades transcripts
        conn.execute("DELETE FROM ig_connections WHERE user_id=?", (user_id,))
    return n


async def _signed_payload(request: Request) -> dict:
    rate_limit(f"ig-callback:{client_ip(request)}", 30, 3600)
    form = await request.form(max_fields=5, max_files=0)
    payload = parse_signed_request(str(form.get("signed_request") or ""))
    await form.close()
    if payload is None or not str(payload.get("user_id") or "").strip():
        raise ApiError(400, "invalid_signed_request", "Invalid request.")
    return payload


@router.post("/auth/instagram/deauthorize")
async def deauthorize(request: Request):
    """The user removed the app in Instagram: drop the stored token immediately."""
    payload = await _signed_payload(request)
    for uid in _user_ids_for(str(payload["user_id"])):
        disconnect(uid)
    return JSONResponse({"ok": True})


@router.post("/auth/instagram/data-deletion")
async def data_deletion(request: Request):
    """Meta data-deletion request: delete token and all connected-account data, return a status URL and code."""
    payload = await _signed_payload(request)
    removed = False
    for uid in _user_ids_for(str(payload["user_id"])):
        delete_instagram_data(uid)
        removed = True
    code = secrets.token_hex(8)
    now = iso(utcnow())
    with transaction() as conn:
        conn.execute("INSERT INTO ig_deletion_requests(code, status, created_at, completed_at) VALUES(?,?,?,?)",
                     (code, "completed" if removed else "nothing_to_delete", now, now))
    return JSONResponse({"url": f"{settings.base_url}/instagram/deletion-status?code={code}", "confirmation_code": code})


@router.get("/instagram/deletion-status", include_in_schema=False)
def deletion_status(code: str = ""):
    """Human-readable status page for a deletion request (no personal data)."""
    rate_limit("ig-deletion-status", 120, 3600)
    with db() as conn:
        row = conn.execute("SELECT * FROM ig_deletion_requests WHERE code=?", (code[:32],)).fetchone() if re.fullmatch(r"[0-9a-f]{16}", code) else None
    if row is None:
        body = "<p>We could not find a deletion request with this confirmation code.</p>"
    elif row["status"] == "completed":
        body = (f"<p>Your Instagram data deletion request (code <b>{row['code']}</b>) was completed on {row['completed_at']}. "
                "The Instagram access token and the transcripts and post information obtained through your connected "
                "Instagram account were deleted.</p>")
    else:
        body = (f"<p>Request <b>{row['code']}</b> was received on {row['created_at']}. We did not hold any data linked to "
                "that Instagram account, so there was nothing to delete.</p>")
    html = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>Data deletion status</title></head><body><h1>SToT data deletion</h1>" + body +
            "<p>Questions: see the Privacy Policy.</p></body></html>")
    return HTMLResponse(html, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})
