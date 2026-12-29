"""YouTube endpoints: status/plans, structured JSON export, completion notifications."""
from __future__ import annotations

import json
import re

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from . import ilie_v4, youtube
from .db import db, iso, transaction, utcnow
from .errors import ApiError
from .security import require_user

router = APIRouter(prefix="/api")


@router.get("/youtube/status")
def youtube_status(request: Request):
    user = require_user(request, terms=False)
    return youtube.status_for(user)


@router.get("/notifications")
def notifications(request: Request):
    user = require_user(request, terms=False)
    with db() as conn:
        rows = conn.execute("SELECT id, job_id, kind, message, created_at FROM notifications WHERE user_id=? AND read_at IS NULL "
                            "ORDER BY id DESC LIMIT 20", (user["id"],)).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("/notifications/read")
def notifications_read(request: Request):
    user = require_user(request, terms=False)
    with transaction() as conn:
        conn.execute("UPDATE notifications SET read_at=? WHERE user_id=? AND read_at IS NULL", (iso(utcnow()), user["id"]))
    return {"ok": True}


def _date(upload_date: str | None, ts) -> str | None:
    if isinstance(ts, (int, float)):
        from datetime import datetime, timezone

        return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")
    if upload_date and re.fullmatch(r"\d{8}", upload_date):
        return f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:]}"
    return None


def doc_for(row) -> dict:
    """ILIE v4 style record for one YouTube transcript of the signed-in user (rule-based analysis only)."""
    meta = json.loads(row["meta_json"] or "{}")
    vid = meta.get("video_id")
    return ilie_v4.build(
        platform="youtube", url=meta.get("permalink"), shortcode=vid, collected_at=iso(utcnow()),
        authorization_type="public_video_user_request",
        media_type="VIDEO", caption=meta.get("title"), published_at=_date(meta.get("upload_date"), meta.get("timestamp")),
        duration_seconds=row["duration_s"], language=row["language"],
        account={"creator_username": meta.get("uploader_id"), "creator_id": meta.get("channel_id"), "display_name": meta.get("channel"),
                 "followers_count": meta.get("channel_followers"), "following_count": None, "posts_count": None},
        engagement={"views": meta.get("views"), "likes": meta.get("likes"), "comments": meta.get("comments"),
                    "snapshot_at": row["created_at"] if meta.get("views") is not None else None},
        transcript_text=row["text"], model="base", processing_seconds=None, outcome="completed",
        metadata_provider="yt_dlp_public_metadata")


@router.get("/jobs/{job_id}/json")
def job_json(job_id: str, request: Request):
    """Structured JSON for a finished YouTube job: one record per completed video."""
    from .api import _own_job, _slug

    user = require_user(request, terms=False)
    with db() as conn:
        job = _own_job(conn, job_id, user["id"])
        rows = conn.execute("SELECT * FROM transcripts WHERE job_id=? AND user_id=? AND status='completed' ORDER BY idx",
                            (job_id, user["id"])).fetchall()
    if job["source_type"] not in youtube.SOURCE_TYPES or not rows:
        raise ApiError(404, "not_found", "Nothing to export for this job.")
    body = json.dumps([doc_for(r) for r in rows], ensure_ascii=False, indent=2)
    return PlainTextResponse(body, media_type="application/json",
                             headers={"Content-Disposition": f'attachment; filename="{_slug(job["source_label"])}.json"'})
