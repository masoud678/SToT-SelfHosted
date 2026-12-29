"""Official Meta Graph API access for Instagram profile listings (Business Discovery).

Business Discovery lets the owner's Instagram professional account read basic data about
OTHER Instagram professional (Business/Creator) accounts, including their recent media:
media_type, permalink, timestamp and, when Meta allows it, media_url.
Docs: developers.facebook.com/docs/instagram-platform/instagram-api-with-facebook-login/business-discovery

Requirements (owner): a Meta app, an Instagram Business/Creator account connected to a
Facebook Page, a user access token with instagram_basic + pages_show_list/pages_read_engagement,
and App Review before non-developer users can use it. Personal and age-gated target
accounts are not returned by Meta."""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import httpx

from .config import settings
from .errors import JobCancelled, RetrievalError

GRAPH_HOST = "https://graph.facebook.com"
# Media files Meta returns in media_url are served from its CDNs only.
ALLOWED_MEDIA_HOSTS = re.compile(r"(^|\.)(cdninstagram\.com|fbcdn\.net)$", re.I)
USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")

NOT_SUPPORTED_MESSAGE = (
    "This profile can't be listed. Only public Instagram Business or Creator accounts are supported, "
    "and Meta does not return personal or age-restricted accounts."
)
RATE_LIMITED_MESSAGE = "Instagram's API limit was reached. Please try again later."
SERVICE_MESSAGE = "Profile listing is temporarily unavailable. Please try again later."


def configured() -> bool:
    return bool(settings.meta_graph_token and settings.meta_ig_user_id)


def profiles_available() -> bool:
    return settings.instagram_profiles_enabled and configured()


def _get(params: dict) -> dict:
    url = f"{GRAPH_HOST}/{settings.meta_graph_version}/{settings.meta_ig_user_id}"
    # Token in the Authorization header, never in the URL (keeps it out of logs).
    r = httpx.get(url, params=params, headers={"Authorization": f"OAuth {settings.meta_graph_token}"}, timeout=20)
    try:
        data = r.json()
    except ValueError:
        raise RetrievalError("profile_service_error", SERVICE_MESSAGE)
    if r.status_code != 200 or "error" in data:
        err = data.get("error") or {}
        code, sub = err.get("code"), err.get("error_subcode")
        if code in (4, 17, 32, 613) or sub in (2207051,):
            raise RetrievalError("rate_limited", RATE_LIMITED_MESSAGE)
        if code == 110 or sub in (2207013,) or code == 100:
            raise RetrievalError("profile_not_supported", NOT_SUPPORTED_MESSAGE)
        if code == 190:
            raise RetrievalError("profile_service_error", SERVICE_MESSAGE)  # owner's token expired/invalid
        raise RetrievalError("profile_service_error", SERVICE_MESSAGE)
    return data


def list_recent(username: str, limit: int) -> list[dict]:
    """The target account's `limit` most recent posts, newest first. Each item:
    {media_type, product_type, permalink, timestamp, media_url (may be None), shortcode}."""
    if not USERNAME_RE.match(username):
        raise RetrievalError("profile_not_supported", NOT_SUPPORTED_MESSAGE)
    fields = (f"business_discovery.username({username})"
              f"{{username,media.limit({max(50, int(limit))}){{id,media_type,media_product_type,permalink,timestamp,"
              f"media_url,shortcode}}}}")
    data = _get({"fields": fields})
    media = ((data.get("business_discovery") or {}).get("media") or {}).get("data") or []
    items = []
    for m in media:
        items.append({
            "media_type": (m.get("media_type") or "").upper(),          # IMAGE | VIDEO | CAROUSEL_ALBUM
            "product_type": (m.get("media_product_type") or "").upper(),  # FEED | REELS | ...
            "permalink": m.get("permalink") or "",
            "timestamp": m.get("timestamp") or "",
            "media_url": m.get("media_url"),
            "shortcode": m.get("shortcode") or "",
        })
    # Meta does not document the order, so sort explicitly: newest first.
    items.sort(key=lambda it: _ts(it["timestamp"]), reverse=True)
    return [item for item in items if item["media_type"] == "VIDEO"][:limit]


def _ts(value: str) -> float:
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except (TypeError, ValueError):
        return 0.0


def safe_media_url(url: str | None) -> str | None:
    """Only https URLs on Meta's media CDNs are fetched (SSRF defence)."""
    if not url:
        return None
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or not ALLOWED_MEDIA_HOSTS.search(parts.hostname):
        return None
    return url


def download(url: str, dest_dir: Path, max_bytes: int, on_progress: Callable[[float | None], None],
             should_cancel: Callable[[], bool]) -> Path:
    """Stream a media_url returned by the Graph API to dest_dir with a hard size cap."""
    safe = safe_media_url(url)
    if not safe:
        raise RetrievalError("media_unavailable", "Meta did not provide this video.")
    dest = dest_dir / "media.mp4"
    done = 0
    with httpx.stream("GET", safe, timeout=60, follow_redirects=False) as r:
        if r.status_code != 200:
            raise RetrievalError("media_unavailable", "Meta did not provide this video.")
        total = int(r.headers.get("content-length") or 0) or None
        with dest.open("wb") as out:
            for chunk in r.iter_bytes(1024 * 256):
                if should_cancel():
                    raise JobCancelled()
                done += len(chunk)
                if done > max_bytes:
                    raise RetrievalError("media_too_large", "This video is too large to process.")
                out.write(chunk)
                on_progress(done / total * 100.0 if total else None)
    return dest
