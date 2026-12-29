"""Transcription API: submit, progress, cancel, history and TXT downloads.
Every query is scoped to the signed-in user's ID (user data isolation)."""
from __future__ import annotations

import json
import re
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from . import ig_connect, ig_discovery, instagram, jobs, meta_graph, quota, media_exports
from .config import APP_VERSION, BACKEND_VERSION, settings
from .db import db, iso, iso_us, transaction, utcnow
from .errors import ApiError, RetrievalError
from .instagram import LinkError, classify, resolve_share
from .security import rate_limit, require_user
from .transcriber import LANGUAGES, has_audio, model_catalog, model_enabled, probe_duration

router = APIRouter(prefix="/api")

PROFILES_UNAVAILABLE_MESSAGE = (
    "Profile transcription is currently unavailable. Please use individual video links."
)
UPLOAD_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".3gp", ".avi"}


def _ig_batch_size(user, n: int) -> int:
    """Instagram profile batch size: 1..instagram_batch_max for everyone, above instagram_batch_free only with Premium
    (the owner counts as Premium without payment). Enforced here, never trusted from the browser."""
    from . import youtube

    if not 1 <= n <= settings.instagram_batch_max:
        raise ApiError(400, "invalid_max_videos", f"Choose between 1 and {settings.instagram_batch_max} videos.")
    if n > settings.instagram_batch_free and not youtube.status_for(user)["premium"]:
        raise ApiError(402, "subscription_required",
                       f"More than {settings.instagram_batch_free} videos is a Premium feature. Plans are coming soon.",
                       redirect="/#subscription")
    return n


@router.get("/config")
def config():
    from . import youtube

    return {
        "version": APP_VERSION,
        "backend": BACKEND_VERSION,
        "build": __import__("app.build", fromlist=["build_id"]).build_id(),
        "models": model_catalog(),
        "instagram": {"links_enabled": settings.instagram_links_enabled,
                      "profiles_enabled": meta_graph.profiles_available(),
                      "profile_max_video_seconds": settings.profile_max_video_seconds,
                      "profiles_message": PROFILES_UNAVAILABLE_MESSAGE},
        "youtube": {"enabled": settings.youtube_enabled, "sizes": [10, 20, 50, 100], "payments_enabled": False,
                    "notice": youtube.availability_notice()},
        "instagram_batch": {"min": 1, "max": settings.instagram_batch_max, "free_max": settings.instagram_batch_free, "default": settings.instagram_batch_free,
                            "quick": [5, 10, 20, 50]},
        "instagram_connect": {"available": settings.instagram_connect_available and not settings.instagram_connect_owner_only, "choices": [5, 10],
                              "restricted": bool(settings.instagram_connect_available and settings.instagram_connect_owner_only)},
        "languages": [{"code": k, "name": v} for k, v in LANGUAGES.items()],
        "limits": {
            "requests_per_day": settings.max_requests_per_day,
            "videos_per_request": settings.max_videos_per_request,
            "audio_minutes_per_day": settings.max_audio_minutes_per_day,
            "video_minutes": settings.max_video_minutes,
            "upload_mb": settings.max_upload_mb,
            "upload_extensions": sorted(UPLOAD_EXTENSIONS),
        },
    }


def _check_media(dest: Path) -> float:
    """Blocking PyAV probe (run in a worker thread)."""
    if not has_audio(dest):
        raise ApiError(400, "no_audio", "This file has no audio track or is not a valid video.")
    duration = probe_duration(dest)
    if duration is not None and duration > settings.max_video_minutes * 60:
        raise ApiError(400, "video_too_long", f"Videos must be {settings.max_video_minutes} minutes or shorter.")
    return duration or 0.0


async def _stage_upload(upload: UploadFile) -> tuple[Path, str]:
    """Save the upload to a staging directory with a hard size cap and check it is a
    decodable video with audio no longer than the per-video limit."""
    name = Path(upload.filename or "video").name[:120]
    ext = Path(name).suffix.lower()
    if ext not in UPLOAD_EXTENSIONS:
        raise ApiError(400, "unsupported_file", "Upload an MP4, MOV, M4V, WEBM, MKV, 3GP or AVI video.")
    limit = settings.max_upload_mb * 1_048_576
    staging = settings.tmp_dir / f"staging-{uuid.uuid4().hex}"
    staging.mkdir(parents=True)
    dest = staging / f"upload{ext}"
    size = 0
    try:
        with dest.open("wb") as out:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise ApiError(413, "file_too_large", f"Videos must be {settings.max_upload_mb} MB or smaller.")
                await run_in_threadpool(out.write, chunk)
        if size == 0:
            raise ApiError(400, "empty_file", "The uploaded file is empty.")
        await run_in_threadpool(_check_media, dest)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return dest, name


def _int_field(value, default: int) -> int:
    try:
        return int(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        raise ApiError(400, "invalid_request", "The request was not valid.")


def _precheck_quota(user) -> None:
    with db() as conn:
        quota.check_request_allowed(conn, quota.quota_key(user["email"]), user["id"], quota.current_day())


def _enqueue(user, job_id: str, source_type: str, source_label: str, source_ref: str, max_videos: int,
             language: str, model: str, staged: Path | None, media_requested: bool = False, research_rights: bool = False) -> dict:
    """Atomically reserve quota, insert the job and move the staged upload (blocking)."""
    key = quota.quota_key(user["email"])
    day = quota.current_day()
    try:
        with transaction() as conn:
            quota.reserve_request(conn, key, user["id"], day)
            conn.execute(
                "INSERT INTO jobs(id, user_id, quota_key, quota_day, source_type, source_label, source_ref, max_videos, "
                "language, model, status, stage, created_at, media_exports_requested, research_rights) VALUES(?,?,?,?,?,?,?,?,?,?, 'queued', 'Queued', ?, ?, ?)",
                (job_id, user["id"], key, day, source_type, source_label, source_ref, max_videos, language, model,
                 iso_us(utcnow()), int(media_requested), int(research_rights)))
            if staged:
                staged.parent.rename(jobs.job_dir(job_id))
    except BaseException:
        if staged:
            shutil.rmtree(staged.parent, ignore_errors=True)
        raise
    jobs.worker.notify()
    with db() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return {"job": jobs.job_view(conn, row), "quota": quota.status_for(user["email"])}


@router.post("/jobs")
async def create_job(request: Request):
    # Authenticate and check server resources BEFORE the request body is read, so
    # anonymous or rejected clients cannot make the server store uploads.
    user = await run_in_threadpool(require_user, request)
    rate_limit(f"jobs:{user['id']}", 30, 3600)
    problem = await run_in_threadpool(quota.resource_problem)
    if problem:
        raise ApiError(503, "server_busy", "SToT is temporarily not accepting new jobs. Please try again later.",
                       reason=problem)
    await run_in_threadpool(_precheck_quota, user)  # refuse before accepting a 50 MB upload

    form = await request.form(max_files=1, max_fields=10)
    try:
        mode = str(form.get("mode") or "")
        url = str(form.get("url") or "")
        max_videos = _int_field(form.get("max_videos"), 1)
        language = str(form.get("language") or "auto")
        model = str(form.get("model") or "base")
        file = form.get("file")
        media_requested = form.get("media_rights") == "yes"
        research_rights = form.get("research_rights") == "yes"

        # ---- validation: nothing below is charged until the reservation succeeds
        if not model_enabled(model):
            raise ApiError(400, "model_unavailable", "This model is coming soon. Whisper Base is available now.")
        if language not in LANGUAGES:
            raise ApiError(400, "invalid_language", "Choose a supported language or Auto-detect.")
        staged: Path | None = None
        job_id = jobs.new_id()
        if mode == "link":
            # A post link may be followed by its account's profile link ("<post> <profile>"): the username then lets the
            # post be matched through the user's authorized connection (Business Discovery).
            account_hint = None
            parts = url.split()
            if len(parts) == 2:
                try:
                    a, b = classify(parts[0]), classify(parts[1])
                except LinkError:
                    a = b = None
                if a and b and {a.kind, b.kind} == {"post", "profile"}:
                    post_l, prof_l = (a, b) if a.kind == "post" else (b, a)
                    url, account_hint = post_l.url, prof_l.username
            try:
                link = classify(url)
            except LinkError as exc:
                raise ApiError(400, exc.code, exc.message)
            account_hint = account_hint or (link.username if link.kind == "post" else None)
            # No manual username: the post's account is resolved automatically (own media, earlier authorized lookups,
            # known accounts). A legacy `account` form field from an old cached page is ignored.
            mine = None
            if link.kind == "profile" and ig_connect.available_for(user):
                mine = await run_in_threadpool(ig_connect.connection, user["id"])
                if mine and link.username and link.username.lower() != mine["username"].lower():
                    # ANOTHER public Business/Creator profile: Business Discovery through the user's own authorised connection.
                    rate_limit(f"discovery:{user['id']}", 20, 3600)
                    n_videos = _ig_batch_size(user, max_videos)
                    try:
                        disc = await run_in_threadpool(ig_discovery.discover, user["id"], link.username, n_videos)
                    except RetrievalError as exc:
                        raise ApiError(400, exc.code, exc.message)
                    if not disc["items"]:
                        raise ApiError(404, "no_videos", "No recent videos were found on this profile.")
                    if not any(i["media_url"] for i in disc["items"]) and not settings.instagram_links_enabled:
                        # Meta shares the links but not the files: show the posts, transcribe nothing, charge nothing.
                        return {"links_only": True, **ig_discovery.public_view(disc),
                                "requested": n_videos, "found": len(disc["items"]),
                                "message": "Instagram does not provide direct media access for these posts. "
                                           "Open a post, then paste its link in SToT to transcribe it."
                                           + (f" Found {len(disc['items'])} of the {n_videos} videos requested in this profile's latest {disc['scanned']} posts."
                                              if len(disc["items"]) < n_videos else "")}
                    mode = "discover"
                    max_videos = n_videos
                    source_type, source_label, source_ref = "discover", f"instagram.com/{disc['account']['username']}", link.username
                elif mine and link.username and link.username.lower() == mine["username"].lower():
                    # The user's OWN connected account: the latest N videos through their authorised token.
                    max_videos = _ig_batch_size(user, max_videos)
                    mode = "own"
                    source_type, source_label, source_ref = "own", f"instagram.com/{mine['username']}", mine["username"]
            # The anonymous-retrieval switch covers single post/reel links; profile batches use
            # the official Graph API and have their own switch.
            if mode in ("own", "discover"):
                pass                                 # converted above; nothing else applies
            elif link.kind == "post" and not settings.instagram_links_enabled:
                raise ApiError(503, "links_disabled",
                               "Instagram link transcription is not available right now. Use Upload Video instead.")
            elif link.kind == "profile" and not meta_graph.profiles_available():
                raise ApiError(400, "profiles_unavailable", PROFILES_UNAVAILABLE_MESSAGE)
            if mode not in ("own", "discover"):
                if link.kind == "post" and link.shortcode is None:
                    try:
                        link = await run_in_threadpool(resolve_share, link)
                    except LinkError as exc:
                        raise ApiError(400, exc.code, exc.message)
                    account_hint = account_hint or link.username
                source_type, source_label, source_ref = link.kind, link.url.replace("https://www.", ""), link.url
                if link.kind == "post" and account_hint and instagram.USERNAME_RE.match(account_hint):
                    source_ref = f"{link.url}#u={account_hint.lower()}"
                if link.kind == "profile":
                    max_videos = _ig_batch_size(user, max_videos)
                else:
                    max_videos = 1
        elif mode == "own":
            # Latest 5 or 10 videos/reels of the user's own connected Instagram account.
            if not ig_connect.available_for(user):
                raise ApiError(503, "connect_unavailable", ig_connect.UNAVAILABLE_MESSAGE)
            max_videos = _ig_batch_size(user, max_videos)
            conn_row = await run_in_threadpool(ig_connect.connection, user["id"])
            if conn_row is None:
                raise ApiError(400, "instagram_not_connected", "Connect Instagram first.")
            source_type, source_label, source_ref = "own", f"instagram.com/{conn_row['username']}", conn_row["username"]
        elif mode == "youtube":
            from . import youtube

            source_type, source_label, source_ref, max_videos = await run_in_threadpool(
                youtube.prepare_request, user, url, max_videos, str(form.get("channel_rights") or ""))
            media_requested = False                      # YouTube: TXT and Copy only, never video or MP3
        elif mode == "upload":
            if not isinstance(file, UploadFile):
                raise ApiError(400, "no_file", "Choose a video to upload.")
            staged, source_label = await _stage_upload(file)
            source_type, max_videos = "upload", 1
            source_ref = str(jobs.job_dir(job_id) / staged.name)
        else:
            raise ApiError(400, "invalid_mode", "Choose Instagram Link or Upload Video.")
    finally:
        await form.close()

    return await run_in_threadpool(_enqueue, user, job_id, source_type, source_label, source_ref, max_videos,
                                   language, model, staged, media_requested, research_rights)


def _own_job(conn, job_id: str, user_id: str):
    row = conn.execute("SELECT * FROM jobs WHERE id=? AND user_id=?", (job_id, user_id)).fetchone()
    if row is None:
        raise ApiError(404, "not_found", "Not found.")
    return row


@router.get("/jobs/active")
def active_job(request: Request):
    user = require_user(request, terms=False)
    with db() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE user_id=? AND status IN ('queued','running') LIMIT 1",
                           (user["id"],)).fetchone()
        return {"job": jobs.job_view(conn, row) if row else None}


@router.get("/jobs/{job_id}")
def get_job(job_id: str, request: Request):
    user = require_user(request, terms=False)
    with db() as conn:
        view = jobs.job_view(conn, _own_job(conn, job_id, user["id"]))
    view["waiting_reason"] = jobs.worker.waiting_reason if view["status"] == "queued" else None
    return {"job": view, "quota": quota.status_for(user["email"])}


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, request: Request):
    user = require_user(request, terms=False)
    with db() as conn:
        _own_job(conn, job_id, user["id"])
    if not jobs.cancel(job_id, user["id"]):
        raise ApiError(409, "not_active", "This job is no longer running.")
    return {"ok": True}


@router.get("/history")
def history(request: Request, q: str = "", limit: int = 50):
    user = require_user(request, terms=False)
    limit = max(1, min(limit, 200))
    sql = ("SELECT t.id, t.job_id, t.idx, t.source_label, t.language, t.duration_s, t.status, t.error_code, "
           "t.created_at, substr(t.text, 1, 160) AS preview, t.meta_json, "
           "(SELECT source_type FROM jobs WHERE id=t.job_id) AS source_type FROM transcripts t WHERE t.user_id=?")
    args: list = [user["id"]]
    if q.strip():
        sql += " AND (t.source_label LIKE ? OR t.text LIKE ?)"
        like = f"%{q.strip()[:100]}%"
        args += [like, like]
    sql += " ORDER BY t.created_at DESC, t.idx DESC LIMIT ?"
    args.append(limit)
    with db() as conn:
        items = [dict(r) for r in conn.execute(sql, args).fetchall()]
        media_exports.annotate(conn, items)
        return {"items": items}


def _own_transcript(conn, tid: str, user_id: str):
    row = conn.execute("SELECT * FROM transcripts WHERE id=? AND user_id=?", (tid, user_id)).fetchone()
    if row is None:
        raise ApiError(404, "not_found", "Not found.")
    return row


@router.get("/transcripts/{tid}")
def get_transcript(tid: str, request: Request):
    user = require_user(request, terms=False)
    with db() as conn:
        return dict(_own_transcript(conn, tid, user["id"]))


@router.delete("/transcripts/{tid}")
def delete_transcript(tid: str, request: Request):
    user = require_user(request, terms=False)
    with db() as conn:
        _own_transcript(conn, tid, user["id"])
        conn.execute("DELETE FROM transcripts WHERE id=? AND user_id=?", (tid, user["id"]))
    return {"ok": True}


def _slug(label: str) -> str:
    s = re.sub(r"^(instagram\.com/)", "", label)
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", s).strip("-")
    return (s or "transcript")[:60]


def _txt(text: str, filename: str) -> PlainTextResponse:
    return PlainTextResponse(text, media_type="text/plain; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/transcripts/{tid}/txt")
def download_txt(tid: str, request: Request):
    user = require_user(request, terms=False)
    with db() as conn:
        row = _own_transcript(conn, tid, user["id"])
    if row["status"] != "completed":
        raise ApiError(404, "not_found", "No transcript for this video.")
    name = f"instatranscribe-{_slug(row['source_label'])}.txt"
    try:
        meta = json.loads(row["meta_json"] or "{}") if "meta_json" in row.keys() else {}
        if meta.get("video_id"):
            title = re.sub(r'[\\/*?:"<>|\r\n]', "", str(meta.get("title") or "")).strip()[:80]
            name = f"{title} - {meta['video_id']}.txt" if title else f"{meta['video_id']}.txt"
    except Exception:
        pass
    return _txt(row["text"] or "", name)


@router.get("/transcripts/{tid}/media/{kind}")
def download_media_export(tid: str, kind: str, request: Request):
    user = require_user(request)
    if kind != "mp3":
        raise ApiError(404, "not_found", "Not found.")
    rate_limit(f"media-download:{user['id']}", 20, 60)
    with db() as conn:
        row = _own_transcript(conn, tid, user["id"])
        if row["status"] != "completed":
            raise ApiError(404, "not_found", "No media available.")
        if kind not in media_exports.available(conn, tid):
            raise ApiError(404, "media_expired", "Media is unavailable or has expired.")
    return StreamingResponse(media_exports.stream(tid, user["id"], kind),
                             media_type="audio/mpeg",
                             headers={"Content-Disposition": f'attachment; filename="instatranscribe-{tid}.{kind}"',
                                      "Cache-Control": "private, no-store"})


@router.get("/jobs/{job_id}/txt")
def download_all_txt(job_id: str, request: Request):
    """All completed transcripts of a job in one TXT file, in original order."""
    user = require_user(request, terms=False)
    with db() as conn:
        job = _own_job(conn, job_id, user["id"])
        rows = conn.execute("SELECT * FROM transcripts WHERE job_id=? AND user_id=? AND status='completed' ORDER BY idx",
                            (job_id, user["id"])).fetchall()
    if not rows:
        raise ApiError(404, "not_found", "No transcripts for this job.")
    parts = []
    for r in rows:
        parts.append(f"===== Video {r['idx']}: {r['source_label']} =====\n\n{r['text'] or ''}\n")
    return _txt("\n".join(parts), f"instatranscribe-{_slug(job['source_label'])}-all.txt")


from pydantic import BaseModel, Field
from . import feedback as feedback_store
class FeedbackBody(BaseModel):
    category: str = Field(max_length=80)
    message: str = Field(max_length=2000)
    allow_contact: bool = False
    name: str | None = Field(default=None, max_length=80)

@router.post('/feedback')
def submit_feedback(body: FeedbackBody, request: Request):
    user=require_user(request)
    rate_limit(f"feedback:{user['id']}", 10, 3600)
    return feedback_store.submit(user['id'],body.category,body.message,body.allow_contact,body.name)


_FILENAME_PART = re.compile(r"[^A-Za-z0-9._-]+")


def _video_target(user, tid: str) -> tuple[str, str]:
    """(direct media URL on Meta's CDN, suggested filename) for a completed transcript.
    Connected-account videos use the user's own token; single public links use a metadata-only
    lookup. Nothing is stored or proxied. Raises 404 with the contextual message otherwise."""
    unavailable = ApiError(404, "video_unavailable", "Direct video download is unavailable for this post.")
    with db() as conn:
        row = _own_transcript(conn, tid, user["id"])
        job = conn.execute("SELECT source_type, source_ref, max_videos FROM jobs WHERE id=? AND user_id=?", (row["job_id"], user["id"])).fetchone()
    video_ok = row["status"] == "completed" or (row["status"] == "skipped" and row["error_code"] in media_exports.VIDEO_SKIP_CODES)
    if not video_ok or job is None or job["source_type"] in ("upload",) or job["source_type"].startswith("yt_"):
        raise unavailable
    url = username = shortcode = None
    try:
        if job["source_type"] == "discover":
            # Someone else's public post: the file URL is only valid for a while, so it is looked up again (cached lookup, one
            # Business Discovery call) and only returned when Meta currently offers it. Nothing is stored.
            if not ig_connect.available_for(user):
                raise unavailable
            m = re.search(r"/(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)", row["source_label"])
            code = m.group(1) if m else None
            item = ig_discovery.find_item(user["id"], job["source_ref"], code, max(job["max_videos"], 5)) if code else None
            if item:
                url, shortcode, username = item["media_url"], item["shortcode"], job["source_ref"]
        elif row["media_id"]:
            info = ig_connect.media_owner_info(ig_connect.valid_token(user["id"]), row["media_id"]) or {}
            url, shortcode = info.get("media_url"), info.get("shortcode")
            c = ig_connect.connection(user["id"])
            username = c["username"] if c else None
        elif job["source_type"] == "post":
            _, hint = jobs.post_ref(job)
            item = None
            if hint and ig_connect.available_for(user):      # a third-party post matched through the authorized connection
                m = re.search(r"/(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)", row["source_label"])
                item = ig_discovery.find_post_item(user["id"], hint, m.group(1)) if m else None
            if item:
                url, shortcode, username = item["media_url"], item["shortcode"], hint
            else:
                info = instagram.direct_video_info("https://www." + row["source_label"]) or {}
                url, username, shortcode = info.get("url"), info.get("username"), info.get("shortcode")
    except Exception:
        url = None
    safe = meta_graph.safe_media_url(url)
    if not safe:
        raise unavailable
    shortcode = shortcode or _slug(row["source_label"])
    name = "-".join(p for p in (_FILENAME_PART.sub("", username or ""), _FILENAME_PART.sub("", shortcode)) if p)
    return safe, f"{name or 'instagram-video'}.mp4"


@router.get("/transcripts/{tid}/video")
def download_video(tid: str, request: Request):
    """Redirect the browser to the original file on Meta's CDN (never proxied by this server)."""
    user = require_user(request, terms=False)
    rate_limit(f"video:{user['id']}", 60, 3600)
    url, _ = _video_target(user, tid)
    return RedirectResponse(url, status_code=303)


@router.get("/transcripts/{tid}/video-link")
def video_link(tid: str, request: Request):
    """Same target as JSON, with a suggested filename (creator username + shortcode). The browser
    decides whether a cross-origin download honours the name; it is never embedded in the video."""
    user = require_user(request, terms=False)
    rate_limit(f"video:{user['id']}", 60, 3600)
    url, name = _video_target(user, tid)
    # `download_url` makes Meta's CDN answer with Content-Disposition: attachment so a phone browser saves the file
    # instead of playing it (verified against scontent*.cdninstagram.com). Same host, same signature, still never proxied.
    sep = "&" if "?" in url else "?"
    return {"url": url, "download_url": f"{url}{sep}dl=1", "filename": name}


def _discovery_ilie(disc: dict) -> list[dict]:
    """ILIE v4 records (metadata only, no transcript) for posts found through Business Discovery."""
    from . import ilie_v4

    a = disc["account"]
    return [ilie_v4.build(
        url=i["permalink"] or None, shortcode=i["shortcode"] or None, collected_at=iso(utcnow()),
        authorization_type="instagram_business_discovery", media_type=i["media_type"] or None, caption=i["caption"],
        published_at=i["timestamp"] or None, duration_seconds=None, language=None,
        account={"creator_username": a.get("username"), "creator_id": None, "display_name": a.get("name"),
                 "followers_count": a.get("followers_count"), "following_count": a.get("follows_count"),
                 "posts_count": a.get("media_count")},
        engagement={"views": i.get("view_count"), "likes": i["like_count"], "comments": i["comments_count"], "snapshot_at": iso(utcnow())},
        transcript_text=None, model=None, processing_seconds=None, outcome="not_transcribed",
        metadata_provider="instagram_business_discovery") for i in disc["items"]]


def _ilie_v4_for(row, prof: dict, auth: str = "instagram_oauth_own_account", provider: str = "instagram_api_with_instagram_login") -> dict:
    """ILIE v4 record for one of the user's own connected-account transcripts."""
    import json as _json

    from . import ilie_v4

    meta = _json.loads(row["meta_json"] or "{}")
    return ilie_v4.build(
        url=meta.get("permalink") or None, shortcode=meta.get("shortcode") or None, collected_at=iso(utcnow()),
        authorization_type=auth,
        media_type=(meta.get("media_type") or None), caption=meta.get("caption"),
        published_at=meta.get("timestamp"), duration_seconds=row["duration_s"], language=row["language"],
        account={"creator_username": prof.get("username"), "creator_id": prof.get("user_id"),
                 "display_name": prof.get("name"), "followers_count": prof.get("followers_count"),
                 "following_count": prof.get("follows_count"), "posts_count": prof.get("media_count")},
        engagement={"views": None, "likes": meta.get("like_count"), "comments": meta.get("comments_count"),
                    "snapshot_at": row["created_at"] if meta.get("like_count") is not None else None},
        transcript_text=row["text"], model="base", processing_seconds=None, outcome="completed",
        metadata_provider=provider)


@router.get("/jobs/{job_id}/ilie")
def job_ilie(job_id: str, request: Request):
    """ILIE JSON v4 for the completed videos of the user's own connected-account job. Returned to
    the user only; never written to the research archive."""
    import json as _j

    user = require_user(request, terms=False)
    with db() as conn:
        job = _own_job(conn, job_id, user["id"])
        rows = conn.execute("SELECT * FROM transcripts WHERE job_id=? AND user_id=? AND status='completed' "
                            "ORDER BY idx", (job_id, user["id"])).fetchall()
    if job["source_type"] not in ("own", "discover") or not rows:
        raise ApiError(404, "not_found", "No account data is available for this job.")
    if job["source_type"] == "discover":
        first = _j.loads(rows[0]["meta_json"] or "{}").get("account") or {}
        prof = {"username": first.get("username"), "name": first.get("name"), "followers_count": first.get("followers_count"),
                "follows_count": first.get("follows_count"), "media_count": first.get("media_count")}
        docs = [_ilie_v4_for(r, prof, "instagram_business_discovery", "instagram_business_discovery") for r in rows]
    else:
        try:
            prof = ig_connect.fetch_profile(ig_connect.valid_token(user["id"]))
        except Exception:
            prof = {}
        docs = [_ilie_v4_for(r, prof) for r in rows]
    return PlainTextResponse(_j.dumps(docs, ensure_ascii=False, indent=2), media_type="application/json",
                             headers={"Content-Disposition": f'attachment; filename="ilie-{_slug(job["source_label"])}.json"'})
