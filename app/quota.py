"""Backend-enforced daily quotas, global limits and emergency resource protection.

All check-and-reserve operations run inside one `BEGIN IMMEDIATE` transaction, so
concurrent requests cannot both pass a limit check."""
from __future__ import annotations

import os
import hashlib
import hmac
import shutil
import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import settings
from .db import db, utcnow
from .errors import ApiError


def quota_key(email: str) -> str:
    return hmac.new(settings.resolved_secret().encode(), email.lower().encode(), hashlib.sha256).hexdigest()


def is_owner_key(key: str) -> bool:
    email = os.environ.get("OWNER_TRANSCRIPTION_EMAIL", "").strip().lower()
    return bool(email) and hmac.compare_digest(key, quota_key(email))


def _tz():
    try:
        return ZoneInfo(settings.reset_timezone)
    except Exception:
        return ZoneInfo("UTC")


def current_day(now: datetime | None = None) -> str:
    local = (now or utcnow()).astimezone(_tz())
    return (local - timedelta(hours=settings.reset_hour)).date().isoformat()


def next_reset(now: datetime | None = None) -> datetime:
    local = (now or utcnow()).astimezone(_tz())
    reset = local.replace(hour=settings.reset_hour, minute=0, second=0, microsecond=0)
    if reset <= local:
        reset += timedelta(days=1)
    return reset


def _usage(conn: sqlite3.Connection, key: str, day: str) -> tuple[int, float]:
    row = conn.execute("SELECT requests, audio_seconds FROM usage_daily WHERE quota_key=? AND day=?", (key, day)).fetchone()
    return (row["requests"], row["audio_seconds"]) if row else (0, 0.0)


def _global(conn: sqlite3.Connection, day: str) -> tuple[int, float]:
    row = conn.execute("SELECT requests, audio_seconds FROM global_usage WHERE day=?", (day,)).fetchone()
    return (row["requests"], row["audio_seconds"]) if row else (0, 0.0)


def status_for(email: str) -> dict:
    day = current_day()
    with db() as conn:
        used_req, used_audio = _usage(conn, quota_key(email), day)
    owner = is_owner_key(quota_key(email))
    limit_audio = settings.max_audio_minutes_per_day * 60
    reset = next_reset()
    return {
        "owner_unlimited": owner,
        "requests_limit": None if owner else settings.max_requests_per_day,
        "requests_remaining": None if owner else max(0, settings.max_requests_per_day - used_req),
        "audio_minutes_limit": None if owner else settings.max_audio_minutes_per_day,
        "audio_seconds_remaining": None if owner else max(0.0, limit_audio - used_audio),
        "max_videos_per_request": settings.max_videos_per_request,
        "max_video_minutes": settings.max_video_minutes,
        "max_upload_mb": settings.max_upload_mb,
        "reset_at": reset.isoformat(),
        "reset_timezone": settings.reset_timezone,
        "reset_hour": settings.reset_hour,
    }


# ------------------------------------------------------------------ resource guard

def resource_problem() -> str | None:
    """Return a reason string when the server must not accept or start work."""
    if settings.emergency_stop or (settings.data_dir / "EMERGENCY_STOP").exists():
        return "emergency_stop"
    # data_dir holds job files and needs MIN_FREE_DISK_MB; the system temp dir only has to hold
    # one upload while it is parsed (it may be a small tmpfs in Docker).
    temp_need = max(100, settings.max_upload_mb * 2)
    for path, need in ((settings.data_dir, settings.min_free_disk_mb), (Path(tempfile.gettempdir()), temp_need)):
        try:
            if shutil.disk_usage(path).free / 1_048_576 < need:
                return "low_disk"
        except OSError:
            return "low_disk"
    try:
        import psutil

        if psutil.virtual_memory().available / 1_048_576 < settings.min_free_ram_mb:
            return "low_memory"
        if psutil.cpu_percent(interval=0.2) > settings.max_cpu_percent:
            return "high_cpu"
    except ImportError:
        pass
    return None


# ------------------------------------------------------------------ reservations

def check_request_allowed(conn: sqlite3.Connection, key: str, user_id: str, day: str) -> None:
    """Raise ApiError if a new request would be refused. Read-only."""
    active = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE user_id=? AND status IN ('queued','running')", (user_id,)
    ).fetchone()[0]
    if active >= settings.max_active_jobs_per_user:
        raise ApiError(409, "active_job_exists", "You already have a transcription in progress. Wait for it to finish or cancel it.")
    used_req, used_audio = _usage(conn, key, day)
    if not is_owner_key(key) and used_req >= settings.max_requests_per_day:
        raise ApiError(429, "daily_request_limit", "You have used all of today's requests.")
    if not is_owner_key(key) and used_audio >= settings.max_audio_minutes_per_day * 60:
        raise ApiError(429, "daily_audio_limit", "You have used all of today's processing minutes.")
    g_req, g_audio = _global(conn, day)
    if g_req >= settings.global_max_requests_per_day or g_audio >= settings.global_max_audio_minutes_per_day * 60:
        raise ApiError(503, "global_daily_limit", "InstaTranscribe has reached its daily processing capacity. Try again after the reset.")
    queued = conn.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
    if queued >= settings.global_max_queue:
        raise ApiError(503, "queue_full", "The queue is full right now. Try again in a few minutes.")


def reserve_request(conn: sqlite3.Connection, key: str, user_id: str, day: str) -> None:
    """Check every request-level limit and charge one request. Must be called inside
    an IMMEDIATE transaction together with the job insert."""
    check_request_allowed(conn, key, user_id, day)
    conn.execute(
        "INSERT INTO usage_daily(quota_key, day, requests) VALUES(?,?,1) "
        "ON CONFLICT(quota_key, day) DO UPDATE SET requests = requests + 1", (key, day))
    conn.execute(
        "INSERT INTO global_usage(day, requests) VALUES(?,1) "
        "ON CONFLICT(day) DO UPDATE SET requests = requests + 1", (day,))


def refund_request(conn: sqlite3.Connection, job_id: str) -> None:
    """Return the request charge for a job (once)."""
    row = conn.execute("SELECT quota_key, quota_day, request_refunded FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row or row["request_refunded"]:
        return
    conn.execute("UPDATE usage_daily SET requests = MAX(0, requests - 1) WHERE quota_key=? AND day=?",
                 (row["quota_key"], row["quota_day"]))
    conn.execute("UPDATE global_usage SET requests = MAX(0, requests - 1) WHERE day=?", (row["quota_day"],))
    conn.execute("UPDATE jobs SET request_refunded = 1 WHERE id=?", (job_id,))


def reserve_audio(conn: sqlite3.Connection, key: str, day: str, seconds: float) -> bool:
    """Reserve audio time for one video. Returns False when the user or global daily
    audio budget cannot cover it."""
    _, used = _usage(conn, key, day)
    _, g_used = _global(conn, day)
    if not is_owner_key(key) and used + seconds > settings.max_audio_minutes_per_day * 60:
        return False
    if g_used + seconds > settings.global_max_audio_minutes_per_day * 60:
        return False
    conn.execute(
        "INSERT INTO usage_daily(quota_key, day, audio_seconds) VALUES(?,?,?) "
        "ON CONFLICT(quota_key, day) DO UPDATE SET audio_seconds = audio_seconds + excluded.audio_seconds",
        (key, day, seconds))
    conn.execute(
        "INSERT INTO global_usage(day, audio_seconds) VALUES(?,?) "
        "ON CONFLICT(day) DO UPDATE SET audio_seconds = audio_seconds + excluded.audio_seconds", (day, seconds))
    return True


def release_audio(conn: sqlite3.Connection, key: str, day: str, seconds: float) -> None:
    conn.execute("UPDATE usage_daily SET audio_seconds = MAX(0, audio_seconds - ?) WHERE quota_key=? AND day=?",
                 (seconds, key, day))
    conn.execute("UPDATE global_usage SET audio_seconds = MAX(0, audio_seconds - ?) WHERE day=?", (seconds, day))


def purge_old_usage(conn: sqlite3.Connection) -> None:
    day = current_day()
    conn.execute("DELETE FROM usage_daily WHERE day < ?", (day,))


def audio_remaining(conn: sqlite3.Connection, key: str, day: str) -> float:
    _, used = _usage(conn, key, day)
    if is_owner_key(key):
        _, global_used = _global(conn, day)
        return max(0.0, settings.global_max_audio_minutes_per_day * 60 - global_used)
    return max(0.0, settings.max_audio_minutes_per_day * 60 - used)
