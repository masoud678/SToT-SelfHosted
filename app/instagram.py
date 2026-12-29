"""Instagram link validation, link-type detection and anonymous media retrieval.

Only publicly reachable content is requested, without cookies, credentials or any
attempt to bypass Instagram authentication or access controls. Keep the URL rules in
sync with `static/js/linktype.js`."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from .errors import JobCancelled, RetrievalError

INSTAGRAM_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com"}
# Path segments that are Instagram features, not usernames.
RESERVED = {
    "accounts", "explore", "direct", "stories", "about", "developer", "legal", "p",
    "reel", "reels", "tv", "tags", "locations", "web", "challenge", "emails", "session",
    "privacy", "terms", "help", "api", "graphql", "oauth", "static", "invites", "ar",
}
USERNAME_RE = re.compile(r"^(?!.*\.\.)(?!\.)[A-Za-z0-9._]{1,30}(?<!\.)$")
SHORTCODE_RE = re.compile(r"^[A-Za-z0-9_-]{5,64}$")


class LinkError(ValueError):
    """The link is not a supported Instagram profile, post or reel URL."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class InstagramLink:
    kind: str          # "profile" | "post"
    url: str           # normalized URL without tracking parameters
    username: str | None = None
    shortcode: str | None = None


def normalize_username(raw: str) -> str | None:
    """'@Name', 'name ', 'instagram.com/name/' or a profile/post URL of that account -> 'name'; None when not a username."""
    text = (raw or "").strip()
    if not text:
        return None
    if re.search(r"instagram\.com", text, re.I):
        segs = [s for s in urlsplit(text if re.match(r"^https?://", text, re.I) else "https://" + text).path.split("/") if s]
        text = segs[0] if segs and segs[0].lower() not in RESERVED | {"p", "reel", "reels", "tv", "share"} else ""
    text = text.strip().lstrip("@").strip().lower()
    return text if text and USERNAME_RE.match(text) else None


def classify(raw: str) -> InstagramLink:
    text = (raw or "").strip()
    if not text:
        raise LinkError("empty_url", "Paste an Instagram profile, reel, or post link.")
    if len(text) > 2048:
        raise LinkError("invalid_url", "This link is too long.")
    if not re.match(r"^https?://", text, re.I):
        text = "https://" + text
    try:
        parts = urlsplit(text)
    except ValueError:
        raise LinkError("invalid_url", "This does not look like a valid link.")
    host = (parts.hostname or "").lower()
    if host not in INSTAGRAM_HOSTS:
        raise LinkError("unsupported_platform", "Only Instagram links are supported.")
    segs = [s for s in parts.path.split("/") if s]
    if not segs:
        raise LinkError("invalid_url", "Add a profile name, reel, or post to the Instagram link.")

    first = segs[0].lower()
    # /p/<code>, /reel/<code>, /reels/<code>, /tv/<code>
    if first in {"p", "reel", "reels", "tv"} and len(segs) >= 2 and SHORTCODE_RE.match(segs[1]):
        kind_path = "reel" if first in {"reel", "reels"} else first
        return InstagramLink("post", f"https://www.instagram.com/{kind_path}/{segs[1]}/", shortcode=segs[1])
    # /<username>/p/<code> and /<username>/reel/<code> ("share" and other reserved first segments are never usernames)
    if (len(segs) >= 3 and first not in RESERVED and first not in {"share", "stories", "s"} and USERNAME_RE.match(segs[0]) and segs[1].lower() in {"p", "reel", "tv"}
            and SHORTCODE_RE.match(segs[2])):
        kind_path = "reel" if segs[1].lower() == "reel" else segs[1].lower()
        return InstagramLink("post", f"https://www.instagram.com/{kind_path}/{segs[2]}/", shortcode=segs[2],
                             username=segs[0].lower())
    if first == "share":
        if len(segs) == 2 and SHORTCODE_RE.fullmatch(segs[1]):
            return InstagramLink("post", f"https://www.instagram.com/share/{segs[1]}/")
        if len(segs) == 3 and segs[1] in {"p", "reel"} and SHORTCODE_RE.fullmatch(segs[2]):
            return InstagramLink("post", f"https://www.instagram.com/share/{segs[1]}/{segs[2]}/")
        raise LinkError("invalid_url", "Invalid Instagram share link.")
    if first in {"stories", "s"}:
        raise LinkError("unsupported_link", "Stories and highlights are not supported. Use a profile, reel, or post link.")
    if first in RESERVED:
        raise LinkError("unsupported_link", "This Instagram page is not a profile, reel, or post.")
    # /<username>/ or /<username>/reels/
    if USERNAME_RE.match(segs[0]) and (len(segs) == 1 or segs[1].lower() in {"reels", "tagged", "videos"}):
        user = segs[0].lower()
        return InstagramLink("profile", f"https://www.instagram.com/{user}/", username=user)
    raise LinkError("invalid_url", "This Instagram link is not a profile, reel, or post.")


SHARE_UNAVAILABLE_MESSAGE = (
    "Instagram did not let SToT open this share link right now. Try again in a few minutes, "
    "or use Upload Video if you have the rights to the video."
)
_share_cooldown_until = 0.0


def resolve_share(link: InstagramLink) -> InstagramLink:
    if link.shortcode or link.kind != "post":
        return link

    import urllib.request
    import urllib.error
    from urllib.parse import urljoin

    global _share_cooldown_until
    message = SHARE_UNAVAILABLE_MESSAGE
    # The share redirect is a different request from a media download: a 429 on downloads must not block it. Only a 429
    # on the share request itself pauses further share lookups.
    if time.monotonic() < _share_cooldown_until:
        raise LinkError("share_unavailable", message)

    if not re.fullmatch(
        r"https://www[.]instagram[.]com/share/(?:(?:p|reel)/)?[A-Za-z0-9_-]{5,64}/",
        link.url
    ):
        raise LinkError("share_unavailable", message)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirect()
    )

    request = urllib.request.Request(
        link.url, headers={"User-Agent": "InstaTranscribe/0.1"}
    )

    location = ""
    try:
        with opener.open(request, timeout=10):
            pass
    except urllib.error.HTTPError as exc:
        if exc.code in {301, 302, 303, 307, 308}:
            location = exc.headers.get("Location", "")
        elif exc.code == 429:
            try:
                wait = int(exc.headers.get("Retry-After", ""))
            except ValueError:
                wait = 120
            _share_cooldown_until = time.monotonic() + min(max(wait, 30), 900)
        exc.close()
    except (OSError, ValueError):
        raise LinkError("share_unavailable", message) from None

    if not location:
        raise LinkError("share_unavailable", message)

    try:
        target = urlsplit(urljoin(link.url, location))
        if target.scheme != "https" or target.netloc.lower() not in INSTAGRAM_HOSTS:
            raise ValueError("Untrusted redirect")
        path = target.path
        if path.rstrip("/") == "/accounts/login":          # a login redirect still names the post it wanted in `next`
            from urllib.parse import parse_qs

            nxt = (parse_qs(target.query).get("next") or [""])[0]
            path = urlsplit(nxt).path if nxt.startswith("/") and not nxt.startswith("//") else ""
        if not re.fullmatch(r"(?:/[A-Za-z0-9._]{1,30})?/(?:p|reel|reels|tv)/[A-Za-z0-9_-]{5,64}/?", path):
            raise ValueError("Unsupported redirect")
        resolved = classify("https://www.instagram.com" + path)
        if resolved.kind != "post" or not resolved.shortcode:
            raise ValueError("Invalid destination")
        return resolved
    except ValueError:
        raise LinkError("share_unavailable", message) from None


# --------------------------------------------------------------------------- retrieval

PRIVATE_MESSAGE = "This Instagram account is private. We cannot retrieve its content."
RESTRICTED_MESSAGE = (
    "Instagram did not allow anonymous access to this content right now. "
    "If you have the rights to the video, use Upload Video instead."
)

# Only an explicit statement from Instagram that the account is private counts as
# "private". Login walls, rate limits and empty responses are reported as
# "restricted" so public content is never mislabelled as private.
_PRIVATE_RE = re.compile(r"\b(account|profile|user)\s+is\s+private\b|\bis_private['\"]?\s*:\s*true\b", re.I)
_RESTRICTED_RE = re.compile(r"login|log in|logged-in|rate.?limit|cookies|authentication|not available|empty media|429|401|403", re.I)
_RATE_RE = re.compile(r"\b429\b|too many requests", re.I)
_NO_VIDEO_RE = re.compile(r"no video formats found|there'?s no video in this post", re.I)
_NOT_FOUND_RE = re.compile(r"404|not found|does not exist|no video", re.I)
# yt-dlp's Instagram profile extractor can break when Instagram changes its pages.
_EXTRACTOR_RE = re.compile(r"unable to extract|marked as broken", re.I)
NO_AUDIO_TRACK_MESSAGE = (
    "Instagram provided this video without an audio track, so there is nothing to transcribe. "
    "If you have the rights to the video, use Upload Video instead."
)
PROFILE_UNAVAILABLE_MESSAGE = (
    "Profile retrieval is not working right now. Paste a single reel or post link, "
    "or use Upload Video if you have the rights to the video."
)


RATE_LIMITED_MESSAGE = (
    "Instagram is limiting requests from our server right now (HTTP 429). This is a temporary rate limit, not a problem "
    "with your link or account. Try again in a few minutes, or use Upload Video if you have the rights to the video."
)
POST_NOT_RECENT_MESSAGE = (
    "This post is too far back in the account's history for SToT to scan. "
    "Use Upload Video if you have the rights to the video."
)
POST_NOT_ON_ACCOUNT_MESSAGE = "This post was not found on @{name}. Use Upload Video if you have the rights to the video."
POST_OWNER_UNKNOWN_MESSAGE = (
    "Instagram does not let SToT identify and open this post automatically: the account is not one SToT can look up for you. "
    "Use Upload Video if you have the rights to the video."
)

# Anonymous retrieval is best effort only: after an HTTP 429 it pauses for the Retry-After time (or a default) so the
# server IP is not hammered.
ANON_DEFAULT_COOLDOWN_S = 300
_anon_cooldown_until = 0.0


def anonymous_cooldown_s() -> int:
    """Seconds the anonymous path must still stay idle (0 when it may be tried)."""
    import time

    return max(0, int(_anon_cooldown_until - time.monotonic()))


def note_rate_limit(message: str = "") -> int:
    """Start (or extend) the anonymous cool-down; honours a Retry-After value found in the error text."""
    global _anon_cooldown_until
    import time

    m = re.search(r"retry-after\D{0,5}(\d{1,5})", message or "", re.I)
    wait = min(max(int(m.group(1)) if m else ANON_DEFAULT_COOLDOWN_S, 30), 3600)
    _anon_cooldown_until = max(_anon_cooldown_until, time.monotonic() + wait)
    return wait


def classify_error(message: str, kind: str = "post") -> RetrievalError:
    if _PRIVATE_RE.search(message):
        return RetrievalError("private_account", PRIVATE_MESSAGE)
    if _NO_VIDEO_RE.search(message):
        return RetrievalError("not_a_video", "This post has no video to transcribe.")
    if kind == "profile" and _EXTRACTOR_RE.search(message):
        return RetrievalError("profile_unavailable", PROFILE_UNAVAILABLE_MESSAGE)
    if _RATE_RE.search(message):
        note_rate_limit(message)
        return RetrievalError("rate_limited", RATE_LIMITED_MESSAGE)
    if _RESTRICTED_RE.search(message):
        return RetrievalError("instagram_restricted", RESTRICTED_MESSAGE)
    if _NOT_FOUND_RE.search(message):
        return RetrievalError("not_found", "We could not find a video at this link. Check that it is public and still online.")
    return RetrievalError("retrieval_failed", "We could not retrieve this video from Instagram. Try again later or use Upload Video.")


def _base_opts() -> dict:
    import imageio_ffmpeg

    return {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": False,
        "cookiefile": None,          # never use cookies
        "ffmpeg_location": imageio_ffmpeg.get_ffmpeg_exe(),
        "socket_timeout": 30,
        "retries": 2,
        "allowed_extractors": ["Instagram.*"],  # never fall back to the generic extractor
    }


@dataclass
class MediaEntry:
    url: str
    label: str
    media_type: str | None = None     # IMAGE | VIDEO | CAROUSEL_ALBUM (profile listings only)
    media_url: str | None = None      # direct file URL from the Graph API, when Meta provides it
    timestamp: str | None = None
    publication_date: str | None = None
    publication_date_source: str | None = None
    ilie_metadata: dict | None = None
    meta: dict | None = None          # caption, counts, timestamp (connected-account listings)
    media_id: str | None = None       # Graph media id (connected-account listings)


def list_media(link: InstagramLink, max_videos: int) -> list[MediaEntry]:
    """Return up to `max_videos` video entries for the link."""
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    if link.kind == "post":
        return [MediaEntry(link.url, link.url.replace("https://www.", ""))]
    # Profiles: listed through the official Meta Graph API (Business Discovery). yt-dlp's
    # profile extractor is not used: it is marked broken upstream (InstagramUserIE._WORKING=False).
    from . import meta_graph

    if not meta_graph.configured():
        raise RetrievalError("profile_unavailable", PROFILE_UNAVAILABLE_MESSAGE)
    entries = []
    for item in meta_graph.list_recent(link.username or "", max_videos):
        try:  # only ever fetch Instagram post/reel URLs, whatever the API returned
            post = classify(item["permalink"])
        except LinkError:
            continue
        if post.kind != "post":
            continue
        entries.append(MediaEntry(post.url, post.url.replace("https://www.", ""), media_type=item["media_type"],
                                  media_url=meta_graph.safe_media_url(item["media_url"]),
                                  timestamp=item["timestamp"], publication_date_source="meta_graph"))
    if not entries:
        raise RetrievalError("no_videos", "No recent posts were found on this profile.")
    return entries


def direct_video_info(url: str) -> dict | None:
    """Metadata lookup only (download=False): the direct, original-quality media URL Instagram
    serves anonymously for a public post, plus creator username and shortcode. Nothing is
    downloaded, stored or proxied by this server. Returns None when no combined audio+video
    file URL is available."""
    from yt_dlp import YoutubeDL

    from .meta_graph import safe_media_url

    try:
        with YoutubeDL(_base_opts() | {"noplaylist": True, "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception:
        return None
    if not isinstance(info, dict):
        return None
    best = None
    for f in info.get("formats") or [info]:
        if not f.get("url") or f.get("vcodec") == "none" or f.get("acodec") == "none":
            continue  # audio-only / video-only streams would need merging: not allowed (no processing on our side)
        if f.get("protocol") not in (None, "https", "http") or f.get("ext") not in (None, "mp4", "mov"):
            continue
        # Instagram's progressive files ("1", "2", "3") report unknown codecs (None) but are complete H.264+AAC MP4s
        # (verified live); DASH ("dash-*") streams are separate video/audio and are skipped unless they declare both.
        if str(f.get("format_id", "")).startswith("dash") and (f.get("vcodec") in (None,) or f.get("acodec") in (None,)):
            continue
        if best is None or (f.get("height") or 0, f.get("tbr") or 0) > (best.get("height") or 0, best.get("tbr") or 0):
            best = f
    media = safe_media_url(best["url"]) if best else None
    if not media:
        return None
    # Live check: for Instagram, `channel` is the @username ("ted") while `uploader_id` is the numeric user id.
    username = next((v for v in (info.get("channel"), info.get("uploader_id")) if isinstance(v, str)
                     and USERNAME_RE.fullmatch(v) and not v.isdigit()), None)
    return {"url": media, "username": username, "shortcode": info.get("id")}


def _is_silent(url: str) -> bool:
    """Metadata-only check (nothing downloaded): True when the post has video formats and every one of them
    is explicitly marked as having no audio."""
    from yt_dlp import YoutubeDL

    try:
        with YoutubeDL(_base_opts() | {"noplaylist": True, "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception:
        return False
    formats = [f for f in (info or {}).get("formats") or [] if f.get("vcodec") != "none" or f.get("acodec") != "none"]
    return bool(formats) and all(f.get("acodec") == "none" for f in formats)


def download_media(entry: MediaEntry, dest_dir: Path, max_bytes: int,
                   on_progress: Callable[[float | None], None],
                   should_cancel: Callable[[], bool], *, prefer_video: bool = False) -> Path:
    """Download audio by default; prefer a combined video/audio file for media exports."""
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    def hook(d: dict) -> None:
        if should_cancel():
            raise JobCancelled()
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes") or 0
            if done > max_bytes:
                raise RetrievalError("media_too_large", "This video is too large to process.")
            on_progress((done / total * 100.0) if total else None)

    if anonymous_cooldown_s():
        raise RetrievalError("rate_limited", RATE_LIMITED_MESSAGE)     # best effort only: never retry while cooling down
    opts = _base_opts() | {
        # Prefer an audio-only stream; otherwise merge separate video+audio; otherwise
        # the best single file. Anonymous clients sometimes get video-only streams.
        "format": ("best[ext=mp4][vcodec!=none][acodec!=none]/best[vcodec!=none][acodec!=none]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/bestaudio/best"
                   if prefer_video else "bestaudio/best[acodec!=none]"),
        "outtmpl": str(dest_dir / "media.%(ext)s"),
        "progress_hooks": [hook],
        "max_filesize": max_bytes,
        "noplaylist": True,
    }
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(entry.url, download=True)
            from .ilie_record import metadata_from_info
            entry.ilie_metadata = metadata_from_info(info or {})
            from .ilie import publication_from_info
            date = publication_from_info(info or {})
            if date["published_at"] or date["published_date"]:
                if date["published_at"] or not entry.timestamp:
                    entry.timestamp = date["published_at"]
                    entry.publication_date_source = "yt_dlp_metadata"
                entry.publication_date = date["published_date"]
    except (JobCancelled, RetrievalError):
        raise
    except DownloadError as exc:
        # yt-dlp wraps exceptions raised inside progress hooks.
        cause = (getattr(exc, "exc_info", None) or (None, None))[1]
        if isinstance(cause, (JobCancelled, RetrievalError)):
            raise cause from None
        if "requested format is not available" in str(exc).lower() and not prefer_video and _is_silent(entry.url):
            # Instagram reports has_audio=false: the audio-only request has nothing to return. This is a silent
            # video, not a login restriction, so say so instead of "restricted access".
            raise RetrievalError("no_audio_track", NO_AUDIO_TRACK_MESSAGE) from None
        raise classify_error(str(exc)) from None
    files = [p for p in dest_dir.iterdir() if p.name.startswith("media.") and not p.name.endswith(".part")]
    if not files:
        raise RetrievalError("retrieval_failed", "Instagram did not return a downloadable video.")
    from .transcriber import has_audio

    if not has_audio(files[0]):
        raise RetrievalError("no_audio_track", NO_AUDIO_TRACK_MESSAGE)
    return files[0]
