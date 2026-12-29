"""Who owns a post? Shortcode -> account username, through AUTHORIZED sources only (never scraping, never cookies).

Order: (1) mappings SToT already holds from earlier authorized lookups (profile batches, earlier single-post jobs), then
(2) Meta's oEmbed Read API with the user's own connection. When Meta does not permit (2) the caller asks the user for the
@username instead. Negative results are cached so a missing permission or a rate limit never causes repeated API calls."""
from __future__ import annotations

import re
import time

import httpx

from .config import settings
from .db import db
from .ig_connect import FB_GRAPH, _auth, _json
from .instagram import USERNAME_RE

NOT_PERMITTED_TTL_S = 3600
_oembed_cache: dict[str, tuple[float, str | None, str | None]] = {}      # url -> (expires, username, note)
_oembed_block_until = 0.0                                                   # whole-API pause after a rate limit / missing permission
_oembed_block_note = ""


def cached_owner(shortcode: str) -> str | None:
    """Username already known from an earlier authorized lookup (public posts of Business/Creator accounts)."""
    if not shortcode or not re.fullmatch(r"[A-Za-z0-9_-]{5,64}", shortcode):
        return None
    with db() as conn:
        row = conn.execute(
            "SELECT j.source_ref FROM transcripts t JOIN jobs j ON j.id = t.job_id "
            "WHERE j.source_type = 'discover' AND t.source_label LIKE ? ORDER BY t.created_at DESC LIMIT 1",
            (f"%/{shortcode}/",)).fetchone()
        if row and USERNAME_RE.match(row["source_ref"] or ""):
            return row["source_ref"].lower()
        row = conn.execute(
            "SELECT source_ref FROM jobs WHERE source_type = 'post' AND source_ref LIKE ? ORDER BY created_at DESC LIMIT 1",
            (f"%/{shortcode}/#u=%",)).fetchone()
    if row:
        name = row["source_ref"].partition("#u=")[2].strip().lower()
        if USERNAME_RE.match(name):
            return name
    return None


def oembed_owner(token, url: str) -> tuple[str | None, str]:
    """(username | None, note). Meta's `instagram_oembed` needs the oEmbed Read feature; without it Meta answers with a
    permission error and the user is asked for the username. Never raises."""
    global _oembed_block_until, _oembed_block_note
    now = time.monotonic()
    if now < _oembed_block_until:
        return None, _oembed_block_note
    hit = _oembed_cache.get(url)
    if hit and hit[0] > now:
        return hit[1], hit[2] or ""
    try:
        r = httpx.get(f"{FB_GRAPH}/{settings.meta_graph_version}/instagram_oembed", headers=_auth(token),
                      params={"url": url, "fields": "author_name", "omitscript": "true"}, timeout=20)
        data = _json(r)
    except (httpx.HTTPError, ValueError):
        return None, "oembed_unreachable"
    err = data.get("error") or {}
    if r.status_code == 200 and not err:
        name = str(data.get("author_name") or "").lstrip("@").lower()
        name = name if USERNAME_RE.match(name) else None
        if len(_oembed_cache) >= 500:
            _oembed_cache.pop(next(iter(_oembed_cache)))
        _oembed_cache[url] = (now + 86400, name, None if name else "oembed_no_author")
        return name, "" if name else "oembed_no_author"
    code = err.get("code")
    if code in (4, 17, 32, 613) or r.status_code == 429:
        try:
            wait = int(r.headers.get("Retry-After", ""))
        except ValueError:
            wait = 300
        _oembed_block_until, _oembed_block_note = now + min(max(wait, 30), 3600), "oembed_rate_limited"
        return None, "oembed_rate_limited"
    if code in (3, 10, 200, 283, 100) or r.status_code in (400, 403, 404):
        _oembed_block_until, _oembed_block_note = now + NOT_PERMITTED_TTL_S, "oembed_not_permitted"   # missing feature/permission
        return None, "oembed_not_permitted"
    return None, "oembed_error"


KNOWN_ACCOUNT_LIMIT = 4         # accounts tried per link: each costs at most one budgeted Business Discovery scan


def known_accounts(user_id: str, exclude: str = "") -> list[str]:
    """Public accounts this user already looked up through their own authorized connection (profile batches and earlier
    single posts), most recent first. These are the only accounts a link without a username can be matched against."""
    names: list[str] = []
    with db() as conn:
        rows = conn.execute(
            "SELECT source_type, source_ref FROM jobs WHERE user_id = ? AND source_type IN ('discover', 'post') "
            "ORDER BY created_at DESC LIMIT 60", (user_id,)).fetchall()
    for r in rows:
        ref = r["source_ref"] or ""
        name = (ref if r["source_type"] == "discover" else ref.partition("#u=")[2]).strip().lower()
        if name and name != exclude and USERNAME_RE.match(name) and name not in names:
            names.append(name)
        if len(names) >= KNOWN_ACCOUNT_LIMIT:
            break
    return names


def scan_known_accounts(user_id: str, token, shortcode: str, exclude: str = "") -> tuple[str | None, str]:
    """(username | None, note). Looks for the post on the user's known accounts with the official Business Discovery
    lookup (its own budget and cool-down apply; results are cached, so the caller's later lookup costs nothing)."""
    from . import ig_discovery
    from .errors import RetrievalError

    for name in known_accounts(user_id, exclude):
        try:
            res = ig_discovery.find_post(user_id, name, shortcode, token=token)
        except RetrievalError as exc:
            return None, exc.code                      # permission, reconnect or rate limit: stop, never hammer
        if res["status"] == "found":
            return name, ""
    return None, ""


def resolve(token, shortcode: str, url: str, user_id: str | None = None, own_name: str = "") -> tuple[str | None, str, str]:
    """(username | None, how, note). `how` is 'cache', 'oembed' or 'known_account' when found."""
    name = cached_owner(shortcode)
    if name:
        return name, "cache", ""
    name, note = oembed_owner(token, url)
    if name:
        return name, "oembed", ""
    if user_id:
        name, why = scan_known_accounts(user_id, token, shortcode, own_name)
        if name:
            return name, "known_account", ""
        note = why or note
    return None, "", note
