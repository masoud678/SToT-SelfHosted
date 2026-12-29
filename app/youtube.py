"""YouTube support: link handling, public-media retrieval, Premium entitlements, resumable batch jobs.

Design (see docs/YOUTUBE.md):
- ONE transcription engine: media audio goes through the same Whisper pipeline as Instagram (jobs._process_one).
  The HVAC scraper in "AI agent/Datebase/Script/Script.py" (YouTube caption scraping) is NOT reused: it relies on an
  unofficial caption endpoint and would be a second engine. Its good habits are kept: pacing between videos
  (configurable, default 45 s), longer back-off after an error, skip-what-is-done, "title - id" file names.
- Provider authorization: public videos only. No cookies, no login, no age-restricted, members-only, private, live or
  region-blocked videos. Channel batches need the user's confirmation that they have permission for the channel.
- Batches are resumable: one video per worker step, then the job goes back to the queue with `not_before`, so the
  45-second interval never blocks other users' jobs and the single worker stays sequential.
- Provider-aware limiting: a global minimum gap between YouTube requests and an exponential cool-down (persisted)
  when YouTube asks for a sign-in/bot check or answers 429; every YouTube job waits for it."""
from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from . import quota
from .config import settings
from .db import db, iso, transaction, utcnow
from .errors import ApiError, JobCancelled, RetrievalError
from .instagram import LinkError, MediaEntry, _base_opts

log = logging.getLogger("instatranscribe.youtube")

SOURCE_TYPES = ("yt_video", "yt_channel")
PACKAGE_SIZES = (10, 20, 50, 100)
HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
FREE_LIMIT_SECONDS = 600            # "under 10 minutes"
MAX_ATTEMPTS = 3

DISABLED_MESSAGE = "YouTube is temporarily unavailable."
BLOCKED_MESSAGE = "YouTube is not accepting requests from our server right now. Please try again later."
SUBSCRIPTION_MESSAGE = "Subscription required."


# ------------------------------------------------------------------ links

@dataclass
class YtLink:
    kind: str          # video | channel
    url: str           # canonical URL
    ref: str           # video id or channel reference
    label: str         # short label shown in the UI / transcript list


def classify(raw: str) -> YtLink:
    text = (raw or "").strip()
    if not text:
        raise LinkError("empty_url", "Paste a YouTube video link.")
    if not re.match(r"^https?://", text, re.I):
        text = "https://" + text
    try:
        u = urlsplit(text)
    except ValueError:
        raise LinkError("invalid_url", "This does not look like a valid link.")
    host = (u.hostname or "").lower()
    if host not in HOSTS:
        raise LinkError("unsupported_platform", "Only YouTube links are supported.")
    segs = [s for s in u.path.split("/") if s]
    q = parse_qs(u.query)

    def video(vid: str) -> YtLink:
        return YtLink("video", f"https://www.youtube.com/watch?v={vid}", vid, f"youtube.com/watch?v={vid}")

    if host == "youtu.be":
        if segs and VIDEO_ID.match(segs[0]):
            return video(segs[0])
        raise LinkError("invalid_url", "This does not look like a YouTube video link.")
    if not segs:
        raise LinkError("invalid_url", "Add a video or channel link.")
    first = segs[0]
    if first == "watch":
        vid = (q.get("v") or [""])[0]
        if VIDEO_ID.match(vid):
            return video(vid)
        raise LinkError("invalid_url", "This does not look like a YouTube video link.")
    if first in ("shorts", "live", "embed", "v") and len(segs) > 1 and VIDEO_ID.match(segs[1]):
        return video(segs[1])
    if first == "playlist":
        raise LinkError("playlist_unsupported", "Playlists are not supported.")
    if re.fullmatch(r"@[A-Za-z0-9._-]{1,60}", first):
        return YtLink("channel", f"https://www.youtube.com/{first}/videos", first, f"youtube.com/{first}")
    if first == "channel" and len(segs) > 1 and re.fullmatch(r"UC[A-Za-z0-9_-]{22}", segs[1]):
        return YtLink("channel", f"https://www.youtube.com/channel/{segs[1]}/videos", segs[1], f"youtube.com/channel/{segs[1]}")
    if first in ("c", "user") and len(segs) > 1 and re.fullmatch(r"[A-Za-z0-9._-]{1,60}", segs[1]):
        return YtLink("channel", f"https://www.youtube.com/{first}/{segs[1]}/videos", segs[1], f"youtube.com/{first}/{segs[1]}")
    raise LinkError("unsupported_link", "Use a video or channel link.")


# ------------------------------------------------------------------ errors and provider cool-down

def classify_error(message: str) -> RetrievalError:
    m = (message or "").lower()
    if "not a bot" in m or "sign in to confirm" in m:
        # An IP-level block (typical for datacenter addresses). Cookies/logins are never used to get around it.
        return RetrievalError("youtube_blocked", BLOCKED_MESSAGE)
    if "429" in m or "too many requests" in m or "rate-limit" in m:
        return RetrievalError("youtube_rate_limited", "YouTube asked us to slow down. Retrying shortly.")
    if "private video" in m or "private" in m and "video" in m:
        return RetrievalError("youtube_private", "This video is private.")
    if "members-only" in m or "join this channel" in m or "members only" in m:
        return RetrievalError("youtube_members", "This video is for channel members only.")
    if "confirm your age" in m or "age-restricted" in m or "inappropriate for some users" in m:
        return RetrievalError("youtube_age", "Age-restricted videos are not supported.")
    if "live event" in m or "is live" in m or "premieres in" in m:
        return RetrievalError("youtube_live", "Live and upcoming videos are not supported.")
    if "not available in your country" in m or "blocked it" in m or "geo" in m:
        return RetrievalError("youtube_region", "This video is not available in our region.")
    if "unavailable" in m or "removed" in m or "does not exist" in m or "terminated" in m or "404" in m:
        return RetrievalError("youtube_unavailable", "This video is unavailable.")
    return RetrievalError("youtube_failed", "We could not retrieve this video. Try again later.")


def _state():
    with db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS provider_state (provider TEXT PRIMARY KEY, cooldown_until TEXT, failures INTEGER NOT NULL DEFAULT 0, last_request_at TEXT)")
        return conn.execute("SELECT * FROM provider_state WHERE provider='youtube'").fetchone()


def cooldown_until() -> datetime | None:
    row = _state()
    if row and row["cooldown_until"] and row["failures"] < 100:
        t = datetime.fromisoformat(row["cooldown_until"])
        return t if t > utcnow() else None
    return None


def block_active() -> bool:
    """True while a recent attempt was blocked at IP level: new requests are refused at once instead of queueing doomed jobs."""
    row = _state()
    if row and row["cooldown_until"] and row["failures"] >= 100:
        return datetime.fromisoformat(row["cooldown_until"]) > utcnow()
    return False


def trip_block() -> None:
    until = utcnow() + timedelta(minutes=settings.youtube_block_minutes)
    with transaction() as conn:
        conn.execute("INSERT INTO provider_state(provider, cooldown_until, failures) VALUES('youtube',?,100) "
                     "ON CONFLICT(provider) DO UPDATE SET cooldown_until=excluded.cooldown_until, failures=100", (iso(until),))
    log.warning("YouTube blocked this server's IP; new requests refused until %s", until)


def trip_cooldown() -> datetime:
    """YouTube pushed back: pause ALL YouTube work, 5 min doubling up to 1 hour."""
    row = _state()
    fails = min(99, (row["failures"] if row else 0) + 1)
    until = utcnow() + timedelta(seconds=min(3600, settings.youtube_cooldown_base_s * 2 ** (fails - 1)))
    with transaction() as conn:
        conn.execute("INSERT INTO provider_state(provider, cooldown_until, failures) VALUES('youtube',?,?) "
                     "ON CONFLICT(provider) DO UPDATE SET cooldown_until=excluded.cooldown_until, failures=excluded.failures",
                     (iso(until), fails))
    log.warning("YouTube cool-down until %s (failure %s)", until, fails)
    return until


def note_request(success: bool) -> None:
    with transaction() as conn:
        conn.execute("INSERT INTO provider_state(provider, last_request_at, failures) VALUES('youtube',?,0) "
                     "ON CONFLICT(provider) DO UPDATE SET last_request_at=excluded.last_request_at"
                     + (", failures=0" if success else ""), (iso(utcnow()),))


def next_allowed_request() -> datetime | None:
    """Global minimum gap between two YouTube requests, whoever makes them."""
    row = _state()
    if row and row["last_request_at"]:
        t = datetime.fromisoformat(row["last_request_at"]) + timedelta(seconds=settings.youtube_min_gap_s)
        return t if t > utcnow() else None
    return None


# ------------------------------------------------------------------ retrieval (public media only)

def _opts(extra: dict | None = None) -> dict:
    o = _base_opts() | {"allowed_extractors": ["youtube.*"], "noplaylist": True, "cookiefile": None} | (extra or {})
    if settings.youtube_proxy:
        o["proxy"] = settings.youtube_proxy
    return o


def limit_seconds(job) -> float:
    """Per-video length limit: Free < 10 minutes; Premium/owner up to YOUTUBE_PREMIUM_MAX_MINUTES."""
    if job["source_type"] == "yt_channel" or _is_owner(job["quota_key"]):
        return settings.youtube_premium_max_minutes * 60
    return FREE_LIMIT_SECONDS


def too_long(job, duration: float | None) -> bool:
    if duration is None:
        return False
    if limit_seconds(job) == FREE_LIMIT_SECONDS:
        return duration >= FREE_LIMIT_SECONDS          # strictly under 10 minutes
    return duration > limit_seconds(job)


def too_long_message(job) -> str:
    lim = limit_seconds(job)
    return "Free videos must be under 10 minutes." if lim == FREE_LIMIT_SECONDS else f"Videos must be {int(lim // 60)} minutes or shorter."


def _check_info(info: dict, job_limit: float | None, strict: bool) -> None:
    if not isinstance(info, dict):
        raise RetrievalError("youtube_unavailable", "This video is unavailable.")
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise RetrievalError("youtube_live", "Live and upcoming videos are not supported.")
    avail = info.get("availability")
    if avail == "private":
        raise RetrievalError("youtube_private", "This video is private.")
    if avail in ("subscriber_only", "premium_only"):
        raise RetrievalError("youtube_members", "This video is for channel members only.")
    if avail == "needs_auth" or (info.get("age_limit") or 0) >= 18:
        raise RetrievalError("youtube_age", "Age-restricted videos are not supported.")
    dur = info.get("duration")
    if job_limit is not None and dur is not None and (dur >= job_limit if strict else dur > job_limit):
        raise RetrievalError("video_too_long", "Free videos must be under 10 minutes." if strict
                             else f"Videos must be {int(job_limit // 60)} minutes or shorter.")


def video_info(url: str) -> dict:
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    try:
        with YoutubeDL(_opts({"skip_download": True})) as ydl:
            return ydl.extract_info(url, download=False)
    except DownloadError as exc:
        raise classify_error(str(exc)) from None


def list_channel(url: str, n: int) -> list[dict]:
    """The channel's `n` newest public videos (flat listing, nothing downloaded)."""
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    try:
        with YoutubeDL(_opts({"extract_flat": "in_playlist", "skip_download": True, "noplaylist": False,
                              "playlistend": n + 10})) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as exc:
        raise classify_error(str(exc)) from None
    out = []
    for e in (info or {}).get("entries") or []:
        vid = (e or {}).get("id")
        if not vid or not VIDEO_ID.match(str(vid)) or (e.get("live_status") in ("is_live", "is_upcoming")):
            continue
        out.append({"id": vid, "title": e.get("title") or vid, "duration": e.get("duration")})
        if len(out) >= n:
            break
    return out


def download_media(entry: MediaEntry, dest_dir: Path, max_bytes: int, on_progress: Callable[[float | None], None],
                   should_cancel: Callable[[], bool], *, max_seconds: float | None = None, strict: bool = False) -> Path:
    """Download the audio of one public video into dest_dir. Fills entry.meta with provider-reported metadata."""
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

    opts = _opts({"format": "bestaudio/best", "outtmpl": str(dest_dir / "media.%(ext)s"), "progress_hooks": [hook],
                  "max_filesize": max_bytes})
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(entry.url, download=False)
            _check_info(info, max_seconds, strict)
            ydl.process_ie_result(info, download=True)
    except (JobCancelled, RetrievalError):
        raise
    except DownloadError as exc:
        cause = (getattr(exc, "exc_info", None) or (None, None))[1]
        if isinstance(cause, (JobCancelled, RetrievalError)):
            raise cause from None
        raise classify_error(str(exc)) from None
    entry.meta = {
        "title": info.get("title"), "channel": info.get("channel") or info.get("uploader"),
        "channel_id": info.get("channel_id"), "uploader_id": info.get("uploader_id"),
        "channel_followers": info.get("channel_follower_count"), "upload_date": info.get("upload_date"),
        "timestamp": info.get("timestamp"), "views": info.get("view_count"), "likes": info.get("like_count"),
        "comments": info.get("comment_count"), "duration": info.get("duration"), "video_id": info.get("id"),
        "language": info.get("language"), "permalink": info.get("webpage_url") or entry.url,
    }
    files = [p for p in dest_dir.iterdir() if p.name.startswith("media.") and not p.name.endswith(".part")]
    if not files:
        raise RetrievalError("youtube_failed", "YouTube did not return a downloadable video.")
    from .transcriber import has_audio

    if not has_audio(files[0]):
        raise RetrievalError("no_audio_track", "This video has no audio track.")
    return files[0]


# ------------------------------------------------------------------ entitlements (payments are NOT active)

def _is_owner(quota_key: str) -> bool:
    return quota.is_owner_key(quota_key)


def entitlement(user_id: str) -> dict:
    with db() as conn:
        row = conn.execute("SELECT * FROM youtube_entitlements WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        return {"plan": None, "videos_remaining": 0, "period_end": None, "active": False, "premium": False}
    in_period = not row["period_end"] or datetime.fromisoformat(row["period_end"]) > utcnow()
    active = row["videos_remaining"] > 0 and in_period
    premium = in_period and (row["plan"] == "monthly" or row["videos_remaining"] > 0)
    return {"plan": row["plan"], "videos_remaining": row["videos_remaining"], "period_end": row["period_end"], "active": active, "premium": premium}


def grant(user_id: str, plan: str, videos: int, days: int | None = None) -> None:
    end = iso(utcnow() + timedelta(days=days)) if days else None
    with transaction() as conn:
        conn.execute("INSERT INTO youtube_entitlements(user_id, plan, videos_remaining, period_end, updated_at) VALUES(?,?,?,?,?) "
                     "ON CONFLICT(user_id) DO UPDATE SET plan=excluded.plan, videos_remaining=excluded.videos_remaining, "
                     "period_end=excluded.period_end, updated_at=excluded.updated_at", (user_id, plan, videos, end, iso(utcnow())))


def consume(user_id: str, n: int = 1) -> None:
    with transaction() as conn:
        conn.execute("UPDATE youtube_entitlements SET videos_remaining = MAX(0, videos_remaining - ?), updated_at=? WHERE user_id=?",
                     (n, iso(utcnow()), user_id))


def availability_notice() -> str | None:
    """Plain statement shown on the YouTube tab while real retrieval from the server is not proven or is currently refused."""
    if block_active():
        return "YouTube is not accepting requests from our server right now. Transcription is unavailable."
    if not settings.youtube_retrieval_verified:
        return "YouTube transcription is not available yet. It is being tested and will be enabled once it works reliably."
    return None


def status_for(user) -> dict:
    owner = settings.selfhosted or _is_owner(quota.quota_key(user["email"]))   # self-hosted: no plans, limits come from the .env file
    ent = entitlement(user["id"])
    return {"enabled": settings.youtube_enabled, "payments_enabled": False, "sizes": list(PACKAGE_SIZES),
            "owner_unlimited": owner, "entitled": owner or ent["active"], "premium": owner or ent["premium"], "plan": ent["plan"],
            "videos_remaining": None if owner else ent["videos_remaining"], "period_end": ent["period_end"],
            "free_limit_minutes": 10, "premium_limit_minutes": settings.youtube_premium_max_minutes,
            "interval_seconds": settings.youtube_batch_interval_s, "notice": availability_notice()}


def prepare_request(user, url: str, max_videos: int, channel_rights: str) -> tuple[str, str, str, int]:
    """Validate a YouTube request and return (source_type, label, canonical url, videos). Enforced server-side."""
    if (not settings.youtube_enabled or block_active()
            or (settings.youtube_owner_only and not _is_owner(quota.quota_key(user["email"])))):
        raise ApiError(503, "youtube_disabled", DISABLED_MESSAGE)
    try:
        link = classify(url)
    except LinkError as exc:
        raise ApiError(400, exc.code, exc.message)
    if link.kind == "video":
        return "yt_video", link.label, link.url, 1
    st = status_for(user)
    if not st["entitled"]:
        raise ApiError(402, "subscription_required", SUBSCRIPTION_MESSAGE, redirect="/#subscription")
    if channel_rights != "yes":
        raise ApiError(400, "authorization_required", "Confirm you have permission for this channel.")
    if max_videos not in PACKAGE_SIZES:
        raise ApiError(400, "invalid_max_videos", "Choose 10, 20, 50 or 100 videos.")
    if not st["owner_unlimited"] and max_videos > st["videos_remaining"]:
        raise ApiError(402, "not_enough_videos", "Not enough videos left in your plan.", redirect="/#subscription")
    return "yt_channel", link.label, link.url, max_videos


# ------------------------------------------------------------------ notifications

def notify(user_id: str, job_id: str, kind: str, message: str) -> None:
    with transaction() as conn:
        conn.execute("INSERT INTO notifications(user_id, job_id, kind, message, created_at) VALUES(?,?,?,?,?)",
                     (user_id, job_id, kind, message, iso(utcnow())))
    try:   # e-mail only when SMTP is configured; failures never affect the job
        if settings.smtp_configured:
            import smtplib
            import ssl
            from email.message import EmailMessage

            with db() as conn:
                to = conn.execute("SELECT email FROM users WHERE id=?", (user_id,)).fetchone()
            if to:
                msg = EmailMessage()
                msg["Subject"], msg["From"], msg["To"] = "SToT: your batch is ready", settings.smtp_from, to["email"]
                msg.set_content(f"{message}\n\n{settings.base_url}\n")
                with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as s:
                    if settings.smtp_starttls:
                        s.starttls(context=ssl.create_default_context())
                    if settings.smtp_user:
                        s.login(settings.smtp_user, settings.smtp_password)
                    s.send_message(msg)
    except Exception:
        log.exception("notification e-mail failed (ignored)")


# ------------------------------------------------------------------ research (consent-gated, existing category)

def collect_insights(job, *, text: str, language: str | None, duration: float | None, processing_seconds: float, idx: int) -> None:
    """Same consent-gated, non-identifying category used for uploads and Instagram (ilie_education_insights):
    topic labels, language and duration bands only; platform recorded as 'youtube'. No link, title or channel."""
    try:
        from . import ilie_insights, research

        if not research.collection_active():
            return
        payload = ilie_insights.build({"source_type": "upload", "model": job["model"]}, text=text, language=language,
                                      duration=duration, processing_seconds=processing_seconds)
        payload["platform"] = "youtube"
        research.record(job["user_id"], ilie_insights.CATEGORY, {"record": payload}, job_created_at=job["created_at"],
                        event_key=f"{job['id']}:{idx}")
    except Exception:
        log.exception("youtube research collection failed (ignored)")


# ------------------------------------------------------------------ resumable batch worker step

def _reschedule(job_id: str, when: datetime, stage: str, **fields) -> None:
    from . import jobs

    jobs._update(job_id, status="queued", stage=stage, percent=None, not_before=iso(when), **fields)


def process_step(job_id: str) -> None:
    """Process ONE video of a YouTube job, then either finish or put the job back in the queue for the next one."""
    from . import jobs

    with db() as conn:
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    progress = jobs._Progress(job_id)
    workdir = jobs.job_dir(job_id)

    def cancelled() -> bool:
        with db() as c:
            r = c.execute("SELECT cancel_requested FROM jobs WHERE id=?", (job_id,)).fetchone()
        return r is None or bool(r["cancel_requested"])

    try:
        workdir.mkdir(parents=True, exist_ok=True)
        # provider-aware pacing: honour a cool-down or the global minimum gap before touching YouTube
        wait = cooldown_until() or next_allowed_request()
        if wait:
            _reschedule(job_id, wait, "Waiting for YouTube" if cooldown_until() else "Queued")
            return
        if cancelled():
            raise JobCancelled()
        entries = json.loads(job["entries_json"]) if job["entries_json"] else None
        if entries is None:
            progress.stage(jobs.STAGE_RETRIEVING, None)
            entries = _build_entries(job)
            jobs._update(job_id, entries_json=json.dumps(entries), total_videos=len(entries))
        idx = job["next_index"]
        if idx >= len(entries):
            return _finalize(job_id, entries)
        e = entries[idx]
        jobs._update(job_id, current_video=idx + 1)
        entry = MediaEntry(f"https://www.youtube.com/watch?v={e['id']}", f"youtube.com/watch?v={e['id']}", media_type="VIDEO")
        note_request(True)
        ok, code = jobs._process_one(job, entry, idx + 1, workdir, progress, cancelled)
        if code == "youtube_blocked":
            trip_block()
            with transaction() as conn:
                conn.execute("DELETE FROM transcripts WHERE job_id=? AND idx=?", (job_id, idx + 1))
            return _fail(job_id, "youtube_blocked", BLOCKED_MESSAGE)
        if code == "youtube_rate_limited":
            until = trip_cooldown()
            attempts = job["attempts"] + 1
            with transaction() as conn:   # the failed row is replaced when the same video is retried
                conn.execute("DELETE FROM transcripts WHERE job_id=? AND idx=?", (job_id, idx + 1))
            if attempts < MAX_ATTEMPTS:
                _reschedule(job_id, until, "Waiting for YouTube", attempts=attempts)
                return
            jobs._save_transcript(job, idx + 1, entry.label, "failed", error_code="youtube_rate_limited")
        elif ok:
            note_request(True)
            if job["source_type"] == "yt_channel" and not _is_owner(job["quota_key"]):
                consume(job["user_id"], 1)
        elif code and code != "youtube_rate_limited":
            # an error: wait twice as long before the next request (habit of the original scraper)
            pass
        nxt = idx + 1
        if nxt >= len(entries):
            jobs._update(job_id, next_index=nxt, attempts=0)
            return _finalize(job_id, entries)
        gap = settings.youtube_batch_interval_s * (2 if (not ok and code) else 1)
        _reschedule(job_id, utcnow() + timedelta(seconds=gap), f"Next video in {int(gap)} s", next_index=nxt, attempts=0)
    except JobCancelled:
        jobs._finish(job_id, "cancelled", None, None, None, f"Cancelled. {_completed(job_id)} videos completed before cancelling.")
    except RetrievalError as exc:
        if exc.code == "youtube_blocked":
            trip_block()
        _fail(job_id, exc.code, exc.message)
    except Exception:
        log.exception("youtube job %s failed", job_id)
        _fail(job_id, "internal_error", "Something went wrong on our side. Your request was not charged.")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _build_entries(job) -> list[dict]:
    if job["source_type"] == "yt_video":
        info = video_info(job["source_ref"])
        _check_info(info, limit_seconds(job), strict=limit_seconds(job) == FREE_LIMIT_SECONDS)
        return [{"id": info.get("id"), "title": info.get("title"), "duration": info.get("duration")}]
    entries = list_channel(job["source_ref"], job["max_videos"])
    if not entries:
        raise RetrievalError("no_videos", "No public videos were found on this channel.")
    return entries


def _completed(job_id: str) -> int:
    with db() as conn:
        return conn.execute("SELECT COUNT(*) FROM transcripts WHERE job_id=? AND status='completed'", (job_id,)).fetchone()[0]


def _fail(job_id: str, code: str, message: str) -> None:
    from . import jobs

    done = _completed(job_id)
    if done:
        jobs._finish(job_id, "completed", jobs.STAGE_COMPLETED, 100.0, code, f"Completed {done} video{'s' if done != 1 else ''}. {message}")
    else:
        jobs._finish(job_id, "failed", None, None, code, message)
        with transaction() as conn:
            quota.refund_request(conn, job_id)


def _finalize(job_id: str, entries: list[dict]) -> None:
    from . import jobs

    done, n = _completed(job_id), len(entries)
    with db() as conn:
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        failed_rows = conn.execute("SELECT error_code FROM transcripts WHERE job_id=? AND status!='completed'", (job_id,)).fetchall()
    if done:
        with db() as conn:
            conn.execute("UPDATE users SET successful_jobs = successful_jobs + 1 WHERE id=?", (job["user_id"],))
        skipped = len(failed_rows)
        msg = f"Completed {done} of {n} video{'s' if n != 1 else ''}." + (f" {skipped} failed or skipped." if skipped else "")
        jobs._finish(job_id, "completed", jobs.STAGE_COMPLETED, 100.0, None, msg)
        if job["source_type"] == "yt_channel":
            notify(job["user_id"], job_id, "job_completed", msg)
    else:
        code = (failed_rows[0]["error_code"] if failed_rows else None) or "youtube_failed"
        jobs._finish(job_id, "failed", None, None, code, jobs._failure_message(code))
        with transaction() as conn:
            quota.refund_request(conn, job_id)
        if job["source_type"] == "yt_channel":
            notify(job["user_id"], job_id, "job_failed", "Your YouTube batch could not be completed.")
