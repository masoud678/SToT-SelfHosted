"""Instagram Business Discovery through the user's own authorised connection.

Reads PUBLIC metadata of OTHER Business/Creator accounts (permalinks, dates, media types, public counts) with the
connected user's token. `media_url` is only present when Meta allows it; it is never worked around: when it is missing
the caller shows the post links instead of transcribing. Nothing here downloads media or stores it.
"""
from __future__ import annotations

import re

import httpx

from app.ig_connect import _auth, _fb, _json, valid_token
from app.errors import RetrievalError

USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
LATEST = 5

_cache: dict = {}          # (instagram id, username, limit) -> (expires monotonic, result): repeated lookups cost no API call
_cooldown_until = 0.0     # monotonic time before which Meta asked us to stop (Retry-After / rate-limit codes)

NOT_PROFESSIONAL = "This profile is private or is not a Business or Creator account, so Instagram does not share its posts."
NOT_PERMITTED = "Instagram did not allow this profile lookup for your connection."
RECONNECT = "Your Instagram connection expired. Please connect Instagram again."
RATE_LIMITED = "Instagram's API limit was reached. Please try again later."
SERVICE = "Instagram is not responding right now. Please try again later."

_ACCOUNT_FULL = "username,name,biography,website,followers_count,follows_count,media_count,profile_picture_url"
_MEDIA_FULL = "id,media_type,media_product_type,permalink,timestamp,caption,like_count,comments_count,view_count,media_url"
_ACCOUNT_MIN = "username,followers_count,media_count"
_MEDIA_MIN = "id,media_type,permalink,timestamp,media_url"


def _query(username: str, account: str, media: str, scan: int = 50, after: str | None = None) -> str:
    edge = f"media.after({after}).limit({scan})" if after else f"media.limit({scan})"
    return f"business_discovery.username({username}){{{account},{edge}{{{media}}}}}"


def _get(url: str, headers: dict, params: dict) -> httpx.Response:
    """GET with a small, bounded retry for TRANSIENT failures only (network errors, 5xx). Client errors, rate limits and
    permission problems are never retried; they are mapped to user-facing codes by _raise()."""
    import time

    from app.config import settings

    tries = max(1, settings.instagram_retry_tries)
    for attempt in range(1, tries + 1):
        try:
            r = httpx.get(url, headers=headers, params=params, timeout=25)
        except httpx.TransportError:
            if attempt == tries:
                raise RetrievalError("instagram_service_error", SERVICE)
        else:
            if r.status_code < 500 or attempt == tries:
                return r
        time.sleep(min(2.0 * attempt, 6.0))                  # 2 s, 4 s, ...
    raise RetrievalError("instagram_service_error", SERVICE)


def _raise(r: httpx.Response, data: dict) -> None:
    global _cooldown_until
    import time

    err = data.get("error") or {}
    code, sub = err.get("code"), err.get("error_subcode")
    if code == 190 or r.status_code == 401:
        raise RetrievalError("instagram_reconnect", RECONNECT)
    if code in (4, 17, 32, 613) or sub == 2207051 or r.status_code == 429:
        try:
            wait = int(r.headers.get("Retry-After", ""))
        except ValueError:
            wait = 300                                         # Meta gave no hint: back off five minutes
        wait = min(max(wait, 30), 3600)
        _cooldown_until = time.monotonic() + wait
        raise RetrievalError("rate_limited", f"{RATE_LIMITED} (about {max(1, round(wait / 60))} min)")
    if code == 10:
        raise RetrievalError("discovery_not_permitted", NOT_PERMITTED)
    if code in (100, 110) or sub in (2207013, 2207024):
        raise RetrievalError("profile_not_professional", NOT_PROFESSIONAL)
    raise RetrievalError("instagram_service_error", SERVICE)


def _shortcode(permalink: str) -> str:
    m = re.search(r"/(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)", permalink)
    return m.group(1) if m else ""


def _ts(value: str) -> float:
    from datetime import datetime

    try:
        return datetime.fromisoformat((value or "").replace("Z", "+00:00").replace("+0000", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def discover(user_id: str, username: str, limit: int = LATEST, token=None) -> dict:
    """{account: {...}, items: [latest `limit` VIDEO posts, newest first], scanned: n}. Raises RetrievalError."""
    import time

    from app.config import settings

    if not USERNAME_RE.match(username or ""):
        raise RetrievalError("profile_not_professional", NOT_PROFESSIONAL)
    limit = max(1, min(int(limit), settings.instagram_batch_max))
    if time.monotonic() < _cooldown_until:
        raise RetrievalError("rate_limited", f"{RATE_LIMITED} (about {max(1, round((_cooldown_until - time.monotonic()) / 60))} min)")
    token = token or valid_token(user_id)
    ig_id = getattr(token, "ig_user_id", None)
    key = (str(ig_id), username.lower(), limit)
    hit = _cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    if not ig_id or getattr(token, "provider", "") != "unified":
        raise RetrievalError("discovery_not_permitted", NOT_PERMITTED)      # needs the Unified Login (Facebook) token
    scan = min(100, max(50, limit * 3))
    fields_pair = None
    first = None
    for pair in ((_ACCOUNT_FULL, _MEDIA_FULL), (_ACCOUNT_MIN, _MEDIA_MIN)):
        r = _get(_fb(str(ig_id)), _auth(token), {"fields": _query(username, pair[0], pair[1], scan)})
        first = _json(r)
        if r.status_code == 200 and not first.get("error"):
            fields_pair = pair
            break
        if (first.get("error") or {}).get("code") == 100 and pair[1] is _MEDIA_FULL:
            continue                                        # a field is not available to this token: retry with the basics
        _raise(r, first)
    else:
        _raise(r, first)
    bd = first.get("business_discovery") or {}
    account = {k: bd.get(k) for k in ("username", "name", "biography", "website", "followers_count", "follows_count",
                                       "media_count", "profile_picture_url")}
    items, seen, pages = [], set(), 0
    while True:
        pages += 1
        media_edge = bd.get("media") or {}
        for m in media_edge.get("data") or []:
            mid, link = str(m.get("id") or ""), m.get("permalink") or ""
            if (mid and mid in seen) or (link and link in seen):
                continue                                    # a post is only ever counted once
            seen.update(x for x in (mid, link) if x)
            items.append({
                "media_id": mid, "media_type": (m.get("media_type") or "").upper(),
                "product_type": (m.get("media_product_type") or "").upper(), "permalink": link,
                "timestamp": m.get("timestamp") or "", "caption": m.get("caption"), "like_count": m.get("like_count"),
                "comments_count": m.get("comments_count"), "view_count": m.get("view_count"),
                "shortcode": _shortcode(link), "media_url": m.get("media_url") or None,
            })
        videos = sum(1 for it in items if it["media_type"] == "VIDEO")
        # Business Discovery returns only `cursors.after` (no `next` link) while more posts exist: the cursor alone drives paging.
        cursor = ((media_edge.get("paging") or {}).get("cursors") or {}).get("after")
        if not (media_edge.get("data") or []):
            cursor = None                                   # an empty page means the end
        if (videos >= limit or not cursor or pages >= settings.instagram_scan_pages or len(items) >= settings.instagram_scan_max
                or time.monotonic() < _cooldown_until):
            break
        time.sleep(settings.instagram_page_delay_s)         # courtesy gap between pages
        r = _get(_fb(str(ig_id)), _auth(token), {"fields": _query(username, "username", fields_pair[1], scan, after=cursor)})
        page = _json(r)
        if r.status_code != 200 or page.get("error"):
            if (page.get("error") or {}).get("code") in (4, 17, 32, 613) or r.status_code == 429:
                try:
                    _raise(r, page)                         # records the Retry-After cool-down
                except RetrievalError:
                    pass
            break                                           # keep what was found; never fail the whole lookup on a later page
        bd = page.get("business_discovery") or {}
    items.sort(key=lambda it: _ts(it["timestamp"]), reverse=True)           # Meta does not document the order
    all_videos = [it for it in items if it["media_type"] == "VIDEO"]
    result = {"account": account, "items": all_videos[:limit], "scanned": len(items), "pages": pages, "videos_seen": len(all_videos)}
    ttl = settings.instagram_discovery_cache_s
    if ttl > 0:
        if len(_cache) >= 200:
            _cache.pop(next(iter(_cache)))
        _cache[key] = (time.monotonic() + ttl, result)
    return result


POST_SCAN_PAGES = 8             # one Business Discovery call per page (up to 100 posts each), 0.5 s apart
POST_SCAN_MAX = 800
POST_SCAN_PAGES_PER_HOUR = 60   # per user: single-post scans can never exhaust the API budget the profile batches rely on
_post_cooldown_until = 0.0      # single-post scans have their OWN cool-down: a limit hit there never blocks profile batches
_post_pages_used: dict[str, list[float]] = {}


def _raise_isolated(r, data) -> None:
    """_raise() for single-post scans: the rate-limit cool-down it records is kept apart from the batch engine's."""
    global _cooldown_until, _post_cooldown_until
    before = _cooldown_until
    try:
        _raise(r, data)
    except RetrievalError as exc:
        if exc.code == "rate_limited":
            _post_cooldown_until = _cooldown_until
        _cooldown_until = before
        raise


def _post_budget(user_id: str) -> None:
    import time

    now = time.monotonic()
    used = [t for t in _post_pages_used.get(user_id, []) if now - t < 3600]
    if len(used) >= POST_SCAN_PAGES_PER_HOUR:
        raise RetrievalError("rate_limited", f"{RATE_LIMITED} (single-post lookups: try again in a few minutes)")
    used.append(now)
    _post_pages_used[user_id] = used


def _to_item(m: dict) -> dict:
    link = m.get("permalink") or ""
    return {
        "media_id": str(m.get("id") or ""), "media_type": (m.get("media_type") or "").upper(),
        "product_type": (m.get("media_product_type") or "").upper(), "permalink": link,
        "timestamp": m.get("timestamp") or "", "caption": m.get("caption"), "like_count": m.get("like_count"),
        "comments_count": m.get("comments_count"), "view_count": m.get("view_count"),
        "shortcode": _shortcode(link), "media_url": m.get("media_url") or None,
    }


def find_post(user_id: str, username: str, shortcode: str, token=None) -> dict:
    """Locate ONE post by its exact shortcode on a public Business/Creator account, paging the account's media (newest
    first) until it is found. Unlike discover() it does not stop after the latest N videos.
    -> {"status": "found" | "not_on_account" | "scan_limit", "item": {...} | None, "account": {...}, "scanned": n, "pages": n}.
    "not_on_account": the whole account was read and the shortcode is not there (wrong username or deleted post).
    "scan_limit": the page/post caps were reached first. Raises RetrievalError for permission, reconnect and rate limits."""
    import time

    from app.config import settings

    username = (username or "").strip().lstrip("@").lower()
    shortcode = (shortcode or "").strip()
    if not USERNAME_RE.match(username):
        raise RetrievalError("profile_not_professional", NOT_PROFESSIONAL)
    wait_until = max(_cooldown_until, _post_cooldown_until)
    if time.monotonic() < wait_until:
        raise RetrievalError("rate_limited", f"{RATE_LIMITED} (about {max(1, round((wait_until - time.monotonic()) / 60))} min)")
    token = token or valid_token(user_id)
    ig_id = getattr(token, "ig_user_id", None)
    if not ig_id or getattr(token, "provider", "") != "unified":
        raise RetrievalError("discovery_not_permitted", NOT_PERMITTED)
    key = ("post", str(ig_id), username, shortcode)
    hit = _cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    scan = 100
    fields_pair, first, r = None, None, None
    _post_budget(user_id)
    for pair in ((_ACCOUNT_FULL, _MEDIA_FULL), (_ACCOUNT_MIN, _MEDIA_MIN)):
        r = _get(_fb(str(ig_id)), _auth(token), {"fields": _query(username, pair[0], pair[1], scan)})
        first = _json(r)
        if r.status_code == 200 and not first.get("error"):
            fields_pair = pair
            break
        if (first.get("error") or {}).get("code") == 100 and pair[1] is _MEDIA_FULL:
            continue
        _raise_isolated(r, first)
    else:
        _raise_isolated(r, first)
    bd = first.get("business_discovery") or {}
    account = {k: bd.get(k) for k in ("username", "name", "biography", "website", "followers_count", "follows_count",
                                       "media_count", "profile_picture_url")}
    scanned, pages, status, found = 0, 0, "scan_limit", None
    while True:
        pages += 1
        edge = bd.get("media") or {}
        data = edge.get("data") or []
        scanned += len(data)
        for m in data:
            if _shortcode(m.get("permalink") or "") == shortcode:
                found = _to_item(m)
                break
        cursor = ((edge.get("paging") or {}).get("cursors") or {}).get("after")
        if found:
            status = "found"
            break
        if not data or not cursor:
            status = "not_on_account"                          # the account's media ended: the post is not there
            break
        if pages >= POST_SCAN_PAGES or scanned >= POST_SCAN_MAX or time.monotonic() < max(_cooldown_until, _post_cooldown_until):
            break
        _post_budget(user_id)
        time.sleep(settings.instagram_page_delay_s)
        r = _get(_fb(str(ig_id)), _auth(token), {"fields": _query(username, "username", fields_pair[1], scan, after=cursor)})
        page = _json(r)
        if r.status_code != 200 or page.get("error"):
            if (page.get("error") or {}).get("code") in (4, 17, 32, 613) or r.status_code == 429:
                _raise_isolated(r, page)                       # records an ISOLATED cool-down and reports the rate limit
            break
        bd = page.get("business_discovery") or {}
    result = {"status": status, "item": found, "account": account, "scanned": scanned, "pages": pages}
    ttl = settings.instagram_discovery_cache_s
    if ttl > 0:                                                # also remember "not found"/"scan limit": repeats cost no API call
        if len(_cache) >= 200:
            _cache.pop(next(iter(_cache)))
        _cache[key] = (time.monotonic() + ttl, result)
    return result


def find_post_item(user_id: str, username: str, shortcode: str) -> dict | None:
    """The post with this shortcode when it is found AND Meta currently offers its media file (else None)."""
    try:
        res = find_post(user_id, username, shortcode)
    except RetrievalError:
        return None
    return res["item"] if res["item"] and res["item"]["media_url"] else None


def find_item(user_id: str, username: str, shortcode: str, limit: int = LATEST) -> dict | None:
    """The currently listed post with this shortcode (None when it is outside the scanned window or has no media_url now)."""
    try:
        disc = discover(user_id, username, limit)
    except RetrievalError:
        return None
    for it in disc["items"]:
        if it["shortcode"] == shortcode and it["media_url"]:
            return it
    return None


def public_view(disc: dict) -> dict:
    """What the browser may see: account facts and per-post links/dates, never the signed media URLs."""
    return {
        "account": {k: v for k, v in disc["account"].items() if k != "profile_picture_url"},
        "items": [{"permalink": i["permalink"], "timestamp": i["timestamp"], "media_type": i["media_type"],
                   "product_type": i["product_type"], "caption": (i["caption"] or "")[:300] or None,
                   "like_count": i["like_count"], "comments_count": i["comments_count"], "view_count": i["view_count"],
                   "media_available": bool(i["media_url"])} for i in disc["items"]],
    }
