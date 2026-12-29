"""Job queue and the single global transcription worker.

Stages: Retrieving media -> Extracting audio -> Transcribing -> Preparing TXT -> Completed.
`percent` is only set when it is measured (download bytes, transcribed seconds);
otherwise it is NULL and the UI shows an indeterminate bar."""
from __future__ import annotations

import json
import logging
import shutil
import threading
import time
import uuid
from datetime import timedelta
from pathlib import Path

from . import instagram, quota, research, telemetry, youtube, media_exports
from .config import settings
from .db import db, iso, transaction, utcnow
from .errors import JobCancelled
from .errors import RetrievalError
from .instagram import InstagramLink, MediaEntry
from .transcriber import probe_duration, transcriber

log = logging.getLogger("instatranscribe.jobs")

STAGE_QUEUED = "Queued"
STAGE_RETRIEVING = "Retrieving media"
STAGE_EXTRACTING = "Extracting audio"
STAGE_TRANSCRIBING = "Transcribing"
STAGE_PREPARING = "Preparing TXT"
STAGE_COMPLETED = "Completed"

ACTIVE = ("queued", "running")

# Replaced in tests with a fake engine that does not load Whisper.
ENGINE = transcriber


def job_dir(job_id: str) -> Path:
    return settings.tmp_dir / job_id


def new_id() -> str:
    return uuid.uuid4().hex


# ------------------------------------------------------------------ reads

def queue_position(conn, job_id: str) -> int | None:
    """Jobs ahead of this one (FIFO by insertion order), counting a running job."""
    row = conn.execute("SELECT rowid, status FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row or row["status"] != "queued":
        return None
    ahead = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='queued' AND rowid < ?", (row["rowid"],)).fetchone()[0]
    running = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='running'").fetchone()[0]
    return ahead + running


def job_view(conn, job_row) -> dict:
    items = conn.execute(
        "SELECT id, idx, source_label, language, duration_s, status, error_code, "
        "substr(text, 1, 400) AS preview, length(text) AS chars, (media_id IS NOT NULL) AS has_video, meta_json, "
        "(SELECT source_type FROM jobs WHERE id=transcripts.job_id) AS source_type FROM transcripts WHERE job_id=? ORDER BY idx",
        (job_row["id"],)).fetchall()
    transcripts = [dict(r) for r in items]
    media_exports.annotate(conn, transcripts)
    return {
        "id": job_row["id"],
        "status": job_row["status"],
        "stage": job_row["stage"],
        "current_video": job_row["current_video"],
        "total_videos": job_row["total_videos"],
        "percent": job_row["percent"],
        "queue_position": queue_position(conn, job_row["id"]),
        "error_code": job_row["error_code"],
        "message": job_row["message"],
        "source_type": job_row["source_type"],
        "media_exports_requested": bool(job_row["media_exports_requested"]),
        "source_label": job_row["source_label"],
        "next_at": job_row["not_before"] if "not_before" in job_row.keys() and job_row["status"] == "queued" else None,
        "model": job_row["model"],
        "language": job_row["language"],
        "created_at": job_row["created_at"],
        "finished_at": job_row["finished_at"],
        "transcripts": transcripts,
        "summary": _summary(transcripts, job_row["total_videos"]),
        "retry": ({"round": job_row["attempts"], "of": len(DEFER_BACKOFF_S)}
                  if job_row["status"] in ("queued", "running") and (job_row["attempts"] or 0) else None),
    }


def _summary(transcripts: list[dict], requested: int | None) -> dict:
    """Batch totals shown to the user: every requested post is in exactly one bucket."""
    out = {"requested": requested or len(transcripts), "completed": 0, "deferred": 0, "failed": 0, "skipped": 0, "reasons": {}}
    for t in transcripts:
        st = t["status"] if t["status"] in ("completed", "deferred", "failed", "skipped") else "failed"
        out[st] += 1
        if st != "completed":
            key = t.get("error_code") or st
            out["reasons"][key] = out["reasons"].get(key, 0) + 1
    out["pending"] = max(0, out["requested"] - sum(out[k] for k in ("completed", "deferred", "failed", "skipped")))
    return out


# ------------------------------------------------------------------ writes

def _update(job_id: str, **fields) -> None:
    cols = ", ".join(f"{k}=?" for k in fields)
    with db() as conn:
        conn.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))


def cancel(job_id: str, user_id: str) -> bool:
    """Cancel a job owned by user_id. Queued jobs stop at once and get the request
    refunded; running jobs stop at the next checkpoint."""
    with transaction() as conn:
        row = conn.execute("SELECT status FROM jobs WHERE id=? AND user_id=?", (job_id, user_id)).fetchone()
        if not row or row["status"] not in ACTIVE:
            return False
        if row["status"] == "queued":
            delivered = conn.execute("SELECT COUNT(*) FROM transcripts WHERE job_id=? AND status='completed'", (job_id,)).fetchone()[0]
            if not delivered:
                quota.refund_request(conn, job_id)
            conn.execute("UPDATE transcripts SET status='skipped', error_code='cancelled' WHERE job_id=? AND status='deferred'", (job_id,))
            conn.execute("UPDATE jobs SET status='cancelled', stage=NULL, percent=NULL, cancel_requested=1, "
                         "message=?, finished_at=? WHERE id=?",
                         ("Cancelled before processing started." if not delivered else f"Cancelled. {delivered} videos completed.",
                          iso(utcnow()), job_id))
            queued_cancel = True
        else:
            conn.execute("UPDATE jobs SET cancel_requested=1, message='Cancelling…' WHERE id=?", (job_id,))
            queued_cancel = False
    if queued_cancel:
        shutil.rmtree(job_dir(job_id), ignore_errors=True)
    return True


# ------------------------------------------------------------------ worker

class Worker:
    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._last_maintenance = 0.0
        self.waiting_reason: str | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        recover_after_restart()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="transcription-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=10)

    def notify(self) -> None:
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                if time.monotonic() - self._last_maintenance > 3600:
                    maintenance()
                    self._last_maintenance = time.monotonic()
                if not self.run_once():
                    self._wake.wait(timeout=2.0)
                    self._wake.clear()
            except Exception:  # keep the worker alive
                log.exception("worker loop error")
                time.sleep(2)

    def run_once(self) -> bool:
        """Process the next queued job. Returns False when there was nothing to do."""
        problem = quota.resource_problem()
        self.waiting_reason = problem
        if problem:
            return False
        with transaction() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE status='queued' AND (not_before IS NULL OR not_before <= ?) "
                               "ORDER BY rowid LIMIT 1", (iso(utcnow()),)).fetchone()
            if not row:
                return False
            conn.execute("UPDATE jobs SET status='running', stage=?, started_at=?, percent=NULL WHERE id=?",
                         (STAGE_RETRIEVING, iso(utcnow()), row["id"]))
        try:
            process_job(row["id"])
        except Exception:
            log.exception("job %s escaped its error handling", row["id"])
            force_fail(row["id"])
        milestone_check()
        return True


worker = Worker()


def milestone_check() -> str | None:
    """Owner notification for every 100 eligible ILIE research records. ilie_milestone.notify() is the
    existing (unchanged) mechanism; it was only reachable from a command line that nothing scheduled, so it is
    now evaluated after each processed job. It sends at most once per milestone, only aggregate counts, and
    needs SMTP. Never affects the job."""
    try:
        from . import ilie_milestone

        # Cheap pre-check without decrypting anything: the number of record files bounds the eligible count, so
        # nothing is read until another 100 files exist since the last notification.
        root = settings.research_dir / "records"
        files = sum(1 for _ in root.rglob("*.rec")) if root.exists() else 0
        if files < ilie_milestone.THRESHOLD:
            return "NO_MILESTONE"
        with db() as conn:
            try:
                row = conn.execute("SELECT sent FROM ilie_milestone WHERE id=1").fetchone()
            except Exception:
                row = None
        if files < ((row[0] if row else 0) + 1) * ilie_milestone.THRESHOLD:
            return "NO_MILESTONE"
        try:                                              # an in-app alert exists even when e-mail cannot be sent
            st = ilie_milestone.status()
            if st.get("ready"):
                from . import admin_events

                admin_events.emit("ilie_milestone", f"ILIE archive reached {st['eligible_records']} eligible research records "
                                  f"(milestone {st['milestone'] * ilie_milestone.THRESHOLD}). E-mail notification: "
                                  f"{'will be attempted' if st.get('smtp_configured') else 'not possible (SMTP is not configured)'}.",
                                  "info", {"eligible": st["eligible_records"]}, dedupe_key=f"ilie-milestone-{st['milestone']}")
        except Exception:
            log.exception("milestone event failed (ignored)")
        result = ilie_milestone.notify()
        if result == "MILESTONE_SENT":
            log.info("ILIE milestone notification sent")
        return result
    except Exception:
        log.exception("ILIE milestone check failed (ignored)")
        return None


def force_fail(job_id: str) -> None:
    """Last-resort terminal state so a job can never stay 'running' and lock its owner out."""
    for _ in range(5):
        try:
            with transaction() as conn:
                row = conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
                if not row or row["status"] not in ACTIVE:
                    return
                done = conn.execute("SELECT COUNT(*) FROM transcripts WHERE job_id=? AND status='completed'",
                                    (job_id,)).fetchone()[0]
                if not done:
                    quota.refund_request(conn, job_id)
                conn.execute("UPDATE jobs SET status=?, stage=NULL, percent=NULL, error_code='internal_error', "
                             "message=?, finished_at=? WHERE id=?",
                             ("completed" if done else "failed",
                              "Processing stopped because of a server error.", iso(utcnow()), job_id))
            shutil.rmtree(job_dir(job_id), ignore_errors=True)
            return
        except Exception:
            log.exception("force_fail retry for job %s", job_id)
            time.sleep(1)


def _user_telemetry_consent(user_id: str) -> bool:
    with db() as conn:
        r = conn.execute("SELECT telemetry_consent FROM users WHERE id=?", (user_id,)).fetchone()
    return bool(r and r["telemetry_consent"])


class _Progress:
    """Throttled progress writer (at most ~3 DB writes per second)."""

    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        self._last = 0.0

    def stage(self, stage: str, percent: float | None = None, **extra) -> None:
        _update(self.job_id, stage=stage, percent=percent, **extra)
        self._last = time.monotonic()

    def percent(self, value: float | None) -> None:
        now = time.monotonic()
        if now - self._last >= 0.3:
            _update(self.job_id, percent=None if value is None else round(value, 1))
            self._last = now


def process_job(job_id: str) -> None:
    with db() as conn:
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if job["source_type"] in youtube.SOURCE_TYPES:       # resumable, one video per worker step
        return youtube.process_step(job_id)
    progress = _Progress(job_id)
    workdir = job_dir(job_id)

    def cancelled() -> bool:
        with db() as c:
            r = c.execute("SELECT cancel_requested FROM jobs WHERE id=?", (job_id,)).fetchone()
        return r is None or bool(r["cancel_requested"])  # a missing row means the account was deleted

    completed = 0
    failures: list[str] = []
    resumed = None
    try:
        workdir.mkdir(parents=True, exist_ok=True)
        # 1. Work out which media to process.
        resumed = _load_resume(job)                       # a retry round: only the deferred posts, same post numbers
        if resumed:
            with db() as conn:
                conn.execute("DELETE FROM transcripts WHERE job_id=? AND status='deferred'", (job_id,))
            _update(job_id, not_before=None, message="Retrying posts that were waiting for Instagram.")
            entries = [e for _, e in resumed]
        elif job["source_type"] == "upload":
            entries = [MediaEntry(job["source_ref"], job["source_label"])]
        elif job["source_type"] == "own":
            progress.stage(STAGE_RETRIEVING, None)
            entries = _list_own(job)
        elif job["source_type"] == "discover":
            progress.stage(STAGE_RETRIEVING, None)
            entries = _list_discover(job)
        elif job["source_type"] == "post":
            progress.stage(STAGE_RETRIEVING, None)
            entries = [_resolve_post(job)]
        else:
            progress.stage(STAGE_RETRIEVING, None)
            link = instagram.classify(job["source_ref"]) if job["source_type"] == "profile" else InstagramLink(job["source_type"], job["source_ref"])
            try:
                entries = instagram.list_media(link, job["max_videos"])
            except RetrievalError as exc:
                telemetry.record(_user_telemetry_consent(job["user_id"]), model=job["model"],
                                 detected_language=None, audio_duration_s=None, processing_duration_s=None,
                                 outcome="failure", error_code=exc.code, source_type=job["source_type"])
                raise
        if resumed:
            pairs = resumed
        else:
            _update(job_id, total_videos=len(entries))
            pairs = list(enumerate(entries, start=1))

        deferred: list[tuple[int, MediaEntry]] = []
        for pos, (i, entry) in enumerate(pairs, start=1):  # sequential, in listing order (newest first)
            if cancelled():
                raise JobCancelled()
            _update(job_id, current_video=i)
            ok, code = _process_one(job, entry, i, workdir, progress, cancelled)
            if ok:
                completed += 1
            elif code == "deferred":
                deferred.append((i, entry))
            elif code not in SKIP_REASONS:
                failures.append(code or "failed")
            if (pos < len(pairs) and code not in SKIP_REASONS and code != "deferred" and settings.instagram_batch_interval_s > 0
                    and job["source_type"] in ("own", "discover", "profile")):
                deadline = time.monotonic() + settings.instagram_batch_interval_s       # configurable gap between API/CDN fetches
                while time.monotonic() < deadline and not cancelled():
                    time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))

        attempts = job["attempts"] or 0
        if deferred and attempts < len(DEFER_BACKOFF_S):
            wait = max(DEFER_BACKOFF_S[attempts], instagram.anonymous_cooldown_s() + 30)
            _schedule_retry(job_id, deferred, attempts + 1, wait)
            return
        if deferred:                                       # retries used up: report the real reason for each post
            with db() as conn:
                conn.execute("UPDATE transcripts SET status='skipped', error_code='rate_limit_skipped' WHERE job_id=? AND status='deferred'",
                             (job_id,))
        t = _totals(job_id)
        completed, skipped = t["completed"], t["skipped"]
        n = job["total_videos"] or len(pairs)
        noun = "post" if job["source_type"] in ("profile", "own", "discover") else "video"
        detail = _reason_breakdown(job_id)
        if completed:
            with db() as conn:  # drives the one-time research prompt (Mission 03.2)
                conn.execute("UPDATE users SET successful_jobs = successful_jobs + 1 WHERE id=?", (job["user_id"],))
            msg = f"Completed {completed} of {n} {noun}{'s' if n != 1 else ''}."
            if skipped:
                msg += f" {skipped} skipped{(' (' + detail + ')') if detail else ''}."
            if t["failed"]:
                msg += f" {t['failed']} failed."
            _finish(job_id, "completed", STAGE_COMPLETED, 100.0, None, msg)
        elif skipped and not t["failed"] and not failures:
            _finish(job_id, "failed", None, None, "no_eligible_videos",
                    f"None of the {n} recent {noun}{'s' if n != 1 else ''} could be transcribed"
                    f"{(' (' + detail + ')') if detail else ''}. Your request was not charged.")
        else:
            code = failures[0] if failures else "failed"
            _finish(job_id, "failed", None, None, code, _failure_message(code))
    except JobCancelled:
        completed = _totals(job_id)["completed"]
        with db() as conn:
            conn.execute("UPDATE transcripts SET status='skipped', error_code='cancelled' WHERE job_id=? AND status='deferred'", (job_id,))
        _finish(job_id, "cancelled", None, None, None,
                f"Cancelled. {completed} video{'s' if completed != 1 else ''} completed before cancelling.")
    except RetrievalError as exc:
        completed = _totals(job_id)["completed"]
        if completed:  # e.g. the account turned private part-way: keep what was delivered
            _finish(job_id, "completed", STAGE_COMPLETED, 100.0, exc.code,
                    f"Completed {completed} video{'s' if completed != 1 else ''}. {exc.message}")
        else:
            _finish(job_id, "failed", None, None, exc.code, exc.message)
    except Exception:
        log.exception("job %s failed", job_id)
        completed = _totals(job_id)["completed"]
        if completed:
            _finish(job_id, "completed", STAGE_COMPLETED, 100.0, "internal_error",
                    f"Completed {completed} video{'s' if completed != 1 else ''} before a server error stopped processing.")
        else:
            _finish(job_id, "failed", None, None, "internal_error",
                    "Something went wrong on our side. Your request was not charged.")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        _ANON_BREAKER.pop(job_id, None)
        _ANON_DEFER.discard(job_id)

    # Refund the request when nothing was delivered, unless the user cancelled mid-run.
    with db() as conn:
        row = conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row and _totals(job_id)["completed"] == 0 and row["status"] == "failed":
        with transaction() as conn:
            quota.refund_request(conn, job_id)


def _list_own(job) -> list[MediaEntry]:
    """Recent videos/reels of the user's own connected account, newest first. Only the owner's
    stored token is used, so one user can never list another user's account."""
    from . import ig_connect, meta_graph

    token = ig_connect.valid_token(job["user_id"])
    entries = []
    for item in ig_connect.list_own_media(token, job["max_videos"]):
        if item["media_type"] == "IMAGE":
            continue  # image-only posts are not work items
        try:
            post = instagram.classify(item["permalink"])
        except instagram.LinkError:
            continue
        if post.kind != "post":
            continue
        entries.append(MediaEntry(post.url, post.url.replace("https://www.", ""), media_type=item["media_type"],
                                  media_url=meta_graph.safe_media_url(item["media_url"]),
                                  timestamp=item["timestamp"], media_id=item.get("media_id"),
                                  meta={k: item.get(k) for k in ("caption", "like_count", "comments_count", "timestamp", "shortcode", "permalink", "media_type")}))
        if len(entries) >= job["max_videos"]:
            break
    if not entries:
        raise RetrievalError("no_videos", "No recent videos or reels were found on your account.")
    return entries


def _list_discover(job) -> list[MediaEntry]:
    """Latest videos of another public Business/Creator profile (Business Discovery). Only posts for which Meta
    returns an authorised media_url are downloaded; the others are listed as skipped (their links are shown to the user)."""
    from . import ig_discovery, meta_graph

    disc = ig_discovery.discover(job["user_id"], job["source_ref"], job["max_videos"])
    entries = []
    for item in disc["items"]:
        try:
            post = instagram.classify(item["permalink"])
        except instagram.LinkError:
            continue
        if post.kind != "post":
            continue
        entries.append(MediaEntry(post.url, post.url.replace("https://www.", ""), media_type=item["media_type"],
                                  media_url=meta_graph.safe_media_url(item["media_url"]), timestamp=item["timestamp"],
                                  media_id=None,       # someone else's media: never re-fetched with the user's token
                                  meta={**{k: item.get(k) for k in ("caption", "like_count", "comments_count", "view_count", "timestamp", "shortcode", "permalink", "media_type")},
                                        "product_type": item.get("product_type"), "media_url_available": bool(item.get("media_url")),
                                        "account": disc["account"]}))
    if not entries:
        raise RetrievalError("no_videos", "No recent videos were found on this profile.")
    return entries


def post_ref(job) -> tuple[str, str | None]:
    """(clean post URL, account username hint). The hint rides in the URL fragment: `.../reel/CODE/#u=username`."""
    url, _, frag = (job["source_ref"] or "").partition("#u=")
    hint = frag.strip().lower()
    return url, (hint if hint and instagram.USERNAME_RE.match(hint) else None)


def _resolve_post(job) -> MediaEntry:
    """Single post/reel. Order: (1) the user's own authorized media (shortcode match), (2) Business Discovery of the
    account named in the link or profile hint, (3) anonymous retrieval as best effort (cool-down aware). Meta never
    gets worked around: when it does not offer the file, the entry simply carries no media_url."""
    from . import ig_connect, ig_discovery, meta_graph

    url, hint = post_ref(job)
    link = instagram.classify(url)
    entry = MediaEntry(link.url, link.url.replace("https://www.", ""),
                       meta={"post_route": "anonymous", "shortcode": link.shortcode, "account_hint": hint})
    with db() as conn:
        user = conn.execute("SELECT * FROM users WHERE id=?", (job["user_id"],)).fetchone()
    conn_row = ig_connect.connection(job["user_id"]) if user is not None and ig_connect.available_for(user) else None
    if conn_row is None:
        entry.meta["route_note"] = "not_connected"
        return entry
    code, notes = link.shortcode, []
    try:
        token = ig_connect.valid_token(job["user_id"])
    except RetrievalError as exc:
        entry.meta["route_note"] = exc.code
        entry.meta["route_error"] = [exc.code, exc.message]
        return entry
    own_name = (conn_row["username"] or "").lower()
    # (1) the user's own account (also when the link carries no username: the shortcode is matched against their media)
    if not hint or hint == own_name:
        try:
            for item in ig_connect.list_own_media(token, 50):
                sc = item.get("shortcode") or ig_discovery._shortcode(item.get("permalink") or "")
                if sc != code:
                    continue
                if item["media_type"] == "IMAGE":
                    raise RetrievalError("not_a_video", "This post has no video to transcribe.")
                murl = meta_graph.safe_media_url(item.get("media_url")) or meta_graph.safe_media_url(
                    ig_connect.fresh_media_url(token, item["media_id"]))
                entry.media_type, entry.media_id, entry.media_url = item["media_type"], item["media_id"], murl
                entry.timestamp = item["timestamp"]
                entry.meta.update(post_route="own", media_url_available=bool(murl),
                                  **{k: item.get(k) for k in ("caption", "like_count", "comments_count", "timestamp", "permalink", "media_type")})
                return entry
            notes.append("not_in_own_media")
        except RetrievalError as exc:
            if exc.code == "not_a_video":
                raise
            entry.meta["route_error"] = [exc.code, exc.message]
            notes.append(exc.code)
    # (1b) a link without a username: previous authorized lookups first, then Meta's oEmbed Read API
    if not hint:
        from . import post_owner

        owner, how, why = post_owner.resolve(token, code, link.url, user_id=job["user_id"], own_name=own_name)
        if owner:
            hint = owner
            entry.meta.update(account_hint=owner, owner_via=how)
            if owner != own_name:
                with db() as conn:                  # remember the mapping for next time (and for the Download button)
                    conn.execute("UPDATE jobs SET source_ref = ? WHERE id = ? AND source_ref NOT LIKE '%#u=%'",
                                 (f"{job['source_ref']}#u={owner}", job["id"]))
        elif why:
            notes.append(why)
    # (2) another public Business/Creator account whose username is known
    if hint and hint != own_name:
        try:
            res = ig_discovery.find_post(job["user_id"], hint, code, token=token)
        except RetrievalError as exc:
            entry.meta["route_error"] = [exc.code, exc.message]
            notes.append(exc.code)
        else:
            item = res["item"]
            if item:
                if item["media_type"] == "IMAGE":
                    raise RetrievalError("not_a_video", "This post has no video to transcribe.")
                if item["media_type"] == "CAROUSEL_ALBUM":
                    raise RetrievalError("carousel_post", "Carousel posts are not supported yet.")
                murl = meta_graph.safe_media_url(item["media_url"])
                entry.media_type, entry.media_url, entry.timestamp = item["media_type"], murl, item["timestamp"]
                entry.meta.update(post_route="discover", media_url_available=bool(murl), account=res["account"],
                                  matched_after_posts=res["scanned"], pages=res["pages"],
                                  **{k: item.get(k) for k in ("caption", "like_count", "comments_count", "view_count", "timestamp", "permalink", "media_type")})
                if not murl:
                    notes.append("meta_no_media_url")        # Meta lists the post but offers no file: best effort below
                return _noted(entry, notes)
            notes.append("not_on_account" if res["status"] == "not_on_account" else "scan_limit")
    elif not hint:
        notes.append("username_unknown")
    return _noted(entry, notes)


def _noted(entry: MediaEntry, notes: list[str]) -> MediaEntry:
    entry.meta["route_note"] = ",".join(notes)
    return entry


def _post_failure(job, entry: MediaEntry, exc: RetrievalError) -> RetrievalError:
    """Turn a failed best-effort anonymous attempt into the most useful, distinct message."""
    meta = entry.meta or {}
    rerr = meta.get("route_error")
    if exc.code in ("instagram_restricted", "rate_limited", "retrieval_failed", "not_found"):
        if rerr and rerr[0] in ("instagram_reconnect", "discovery_not_permitted", "profile_not_professional", "rate_limited"):
            if rerr[0] == "rate_limited" or exc.code != "rate_limited":
                return RetrievalError(rerr[0], rerr[1])         # Meta's reason (permission / reconnect / API limit) is more actionable
        note = meta.get("route_note") or ""
        if "username_unknown" in note and exc.code in ("instagram_restricted", "rate_limited", "retrieval_failed"):
            return RetrievalError("post_owner_unknown", instagram.POST_OWNER_UNKNOWN_MESSAGE)
        if "not_on_account" in note:
            return RetrievalError("post_not_on_account", instagram.POST_NOT_ON_ACCOUNT_MESSAGE.format(name=meta.get("account_hint") or ""))
        if "scan_limit" in note:
            return RetrievalError("post_not_recent", instagram.POST_NOT_RECENT_MESSAGE)
        if "meta_no_media_url" in note and exc.code != "rate_limited":
            return RetrievalError("post_media_unavailable", "Instagram lists this post but does not provide its video file through "
                                  "the official API. Use Upload Video if you have the rights to the video.")
    return exc


# Profile posts that are not transcribed by design; shown as "Skipped" with this reason.
SKIP_REASONS = {
    "image_post": "Image post",
    "carousel_post": "Carousel post (not supported yet)",
    "over_180s": "Video longer than 180 seconds",
    "no_speech": "No speech detected",
    "media_unavailable": "Video not available from Instagram",
    "provider_restricted": "Instagram restricted access to this video",
    "rate_limit_skipped": "Instagram rate limit: not retrieved after the allowed retries",
    "no_audio_track": "Video has no audio track",
    "audio_failed": "Audio could not be extracted",
    "cancelled": "Cancelled before it was processed",
}

# Posts that need the anonymous Instagram path while it is rate limited are DEFERRED (nothing is requested), then retried
# in a bounded number of rounds. After the last round they are reported as skipped with the real reason.
DEFER_BACKOFF_S = (600, 1200, 2400)


def _has_speech(text: str | None) -> bool:
    """True when the model output contains at least one letter or digit in ANY script. Empty text, whitespace, '. . ....' and other
    punctuation-only artefacts are not a transcript; short phrases and non-Latin scripts are."""
    import re

    return bool(text) and re.search(r"[^\W_]", text) is not None


def _skip(job, idx: int, entry: MediaEntry, reason: str, duration: float | None = None) -> tuple[bool, str]:
    _save_transcript(job, idx, entry.label, "skipped", error_code=reason, duration=duration,
                     media_id=entry.media_id, meta=entry.meta)          # keep the post data: the video stays reachable
    return False, reason


def _resave_as_skip(job, idx: int, reason: str) -> str:
    with db() as conn:
        conn.execute("UPDATE transcripts SET status='skipped', error_code=? WHERE job_id=? AND idx=?",
                     (reason, job["id"], idx))
    return reason


def _too_long(job, duration: float) -> bool:
    if job["source_type"] in youtube.SOURCE_TYPES:
        return youtube.too_long(job, duration)
    return duration > settings.max_video_minutes * 60


def _too_long_message(job) -> str:
    if job["source_type"] in youtube.SOURCE_TYPES:
        return youtube.too_long_message(job)
    return _failure_message("video_too_long")


def _failure_message(code: str) -> str:
    return {
        "video_too_long": f"The video is longer than {settings.max_video_minutes} minutes.",
        "daily_audio_limit": "Not enough processing minutes left today.",
        "no_audio": "This video has no audio track.",
        "private_account": instagram.PRIVATE_MESSAGE,
        "instagram_restricted": instagram.RESTRICTED_MESSAGE,
        "media_too_large": "This video is too large to process.",
        "profile_unavailable": instagram.PROFILE_UNAVAILABLE_MESSAGE,
        "no_audio_track": instagram.NO_AUDIO_TRACK_MESSAGE,
        "not_a_video": "This post has no video to transcribe.",
        "profile_not_supported": "This profile can't be listed. Only public Instagram Business or Creator accounts are supported.",
        "rate_limited": instagram.RATE_LIMITED_MESSAGE,
        "post_owner_unknown": instagram.POST_OWNER_UNKNOWN_MESSAGE,
        "post_not_recent": instagram.POST_NOT_RECENT_MESSAGE,
        "post_not_on_account": "This post was not found on the account it was matched to. Use Upload Video if you have the rights to the video.",
        "post_media_unavailable": "Instagram lists this post but does not provide its video file through the official API. Use Upload Video if you have the rights to the video.",
        "transcription_failed": "The video was retrieved but could not be transcribed. Your request was not charged.",
        "discovery_not_permitted": "Instagram did not allow this profile lookup for your connection.",
        "profile_not_professional": "This profile is private or is not a Business or Creator account.",
        "youtube_private": "This video is private.",
        "youtube_members": "This video is for channel members only.",
        "youtube_age": "Age-restricted videos are not supported.",
        "youtube_live": "Live and upcoming videos are not supported.",
        "youtube_region": "This video is not available in our region.",
        "youtube_unavailable": "This video is unavailable.",
        "youtube_rate_limited": "YouTube asked us to slow down. Please try again later.",
        "youtube_blocked": "YouTube is not accepting requests from our server right now. Please try again later.",
        "youtube_failed": "We could not retrieve this video. Try again later.",
        "no_videos": "No public videos were found on this channel.",
        "instagram_reconnect": "Your Instagram connection expired. Connect Instagram again.",
        "instagram_service_error": "Instagram is temporarily unavailable. Please try again later.",
        "profile_service_error": "Profile listing is temporarily unavailable. Please try again later.",
    }.get(code, "No video could be transcribed. Your request was not charged.")


def _finish(job_id: str, status: str, stage, percent, error_code, message) -> None:
    _update(job_id, status=status, stage=stage, percent=percent, error_code=error_code,
            message=message, finished_at=iso(utcnow()))


def _save_transcript(job, idx: int, label: str, status: str, *, text=None, language=None,
                     duration=None, error_code=None, exports=None, media_id=None, meta=None) -> None:
    tid = new_id()
    with transaction() as conn:
        conn.execute(
            "INSERT INTO transcripts(id, job_id, user_id, idx, source_label, language, duration_s, status, "
            "error_code, text, created_at, media_id, meta_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, job["id"], job["user_id"], idx, label, language, duration, status, error_code, text,
             iso(utcnow()), media_id, json.dumps(meta) if meta else None))
        if status == "completed" and exports:
            conn.execute("SAVEPOINT media_export")
            try:
                media_exports.store(conn, tid, exports)
            except Exception:
                conn.execute("ROLLBACK TO media_export")
                log.exception("Optional media export storage failed")
            finally:
                conn.execute("RELEASE media_export")


_RESUME_FIELDS = ("url", "label", "media_type", "timestamp", "media_id", "publication_date", "publication_date_source")


def _defer(job, idx: int, entry: MediaEntry) -> tuple[bool, str]:
    """The post still needs Instagram's rate-limited anonymous path: nothing is requested now; a bounded retry follows."""
    _save_transcript(job, idx, entry.label, "deferred", error_code="rate_limited", media_id=entry.media_id, meta=entry.meta)
    return False, "deferred"


def _schedule_retry(job_id: str, deferred: list, attempt: int, wait_s: float) -> None:
    """Park the job (queued, with a not-before time) so the deferred posts are retried after the cool-down."""
    payload = [{"idx": i, **{k: getattr(e, k, None) for k in _RESUME_FIELDS}, "meta": e.meta} for i, e in deferred]
    at = utcnow() + timedelta(seconds=wait_s)
    t = _totals(job_id)
    done = t["completed"]
    with db() as conn:
        n = conn.execute("SELECT total_videos FROM jobs WHERE id=?", (job_id,)).fetchone()[0]
    _update(job_id, status="queued", stage=None, percent=None, entries_json=json.dumps(payload), attempts=attempt,
            not_before=iso(at), started_at=None,
            message=(f"Completed {done} of {n}. {len(deferred)} waiting for Instagram's rate limit: "
                     f"automatic retry {attempt} of {len(DEFER_BACKOFF_S)}."))
    log.info("job %s: %d posts deferred (Instagram rate limit), retry %d in %ds", job_id, len(deferred), attempt, int(wait_s))


def _load_resume(job) -> list[tuple[int, MediaEntry]] | None:
    if not (job["attempts"] or 0) or not job["entries_json"]:
        return None
    try:
        rows = json.loads(job["entries_json"])
        return [(int(d["idx"]), MediaEntry(**{k: d.get(k) for k in _RESUME_FIELDS}, meta=d.get("meta"))) for d in rows] or None
    except (ValueError, KeyError, TypeError):
        log.exception("job %s: retry list unreadable", job["id"])
        return None


def _totals(job_id: str) -> dict:
    """Authoritative per-job accounting from the stored per-post rows."""
    out = {"completed": 0, "skipped": 0, "failed": 0, "deferred": 0}
    with db() as conn:
        for r in conn.execute("SELECT status, COUNT(*) AS n FROM transcripts WHERE job_id=? GROUP BY status", (job_id,)):
            out[r["status"]] = r["n"]
    return out


def _reason_breakdown(job_id: str) -> str:
    """'3 Instagram rate limit, 2 no speech detected' for the posts that were not transcribed."""
    with db() as conn:
        rows = conn.execute("SELECT error_code, COUNT(*) AS n FROM transcripts WHERE job_id=? AND status IN ('skipped','failed') "
                            "GROUP BY error_code ORDER BY n DESC", (job_id,)).fetchall()
    short = {"rate_limit_skipped": "Instagram rate limit", "rate_limited": "Instagram rate limit", "media_unavailable": "video file not provided by Instagram",
             "provider_restricted": "Instagram restricted access", "no_speech": "no speech detected",
             "no_audio_track": "no audio track", "audio_failed": "audio extraction failed", "over_180s": "longer than 180 seconds",
             "image_post": "image post", "carousel_post": "carousel post", "cancelled": "cancelled"}
    return ", ".join(f"{r['n']} {short.get(r['error_code'], r['error_code'] or 'other')}" for r in rows)


_ANON_BREAKER: dict[str, int] = {}      # job id -> consecutive anonymous restrictions (batch fallback circuit breaker)
_ANON_DEFER: set[str] = set()           # jobs whose anonymous path hit a rate limit in this round: no further requests
_ANON_GAP_S = 8.0
_anon_last = 0.0


def _anon_wait() -> None:
    """Space anonymous Instagram retrievals so a batch never hammers the shared server IP."""
    global _anon_last
    gap = _ANON_GAP_S - (time.monotonic() - _anon_last)
    if gap > 0:
        time.sleep(gap)
    _anon_last = time.monotonic()


def _process_one(job, entry: MediaEntry, idx: int, workdir: Path, progress: _Progress, cancelled) -> tuple[bool, str | None]:
    started = time.monotonic()
    consent = _user_telemetry_consent(job["user_id"])
    reserved = 0.0
    duration: float | None = None
    language: str | None = None
    media: Path | None = None
    is_profile = job["source_type"] in ("profile", "own", "discover")
    try:
        # Skip non-video posts before downloading anything.
        if is_profile and entry.media_type == "IMAGE":
            return _skip(job, idx, entry, "image_post")
        if is_profile and entry.media_type == "CAROUSEL_ALBUM":
            return _skip(job, idx, entry, "carousel_post")
        # Retrieve
        if job["source_type"] == "upload":
            media = Path(entry.url)
        else:
            progress.stage(STAGE_RETRIEVING, None)
            vdir = workdir / f"v{idx}"
            vdir.mkdir(exist_ok=True)
            max_bytes = settings.max_upload_mb * 4 * 1_048_576
            if entry.media_url:            # official file URL from the Graph API
                from . import meta_graph
                try:
                    media = meta_graph.download(entry.media_url, vdir, max_bytes, progress.percent, cancelled)
                except RetrievalError as exc:
                    if exc.code != "media_unavailable":
                        raise
                    time.sleep(2.0)                                   # one bounded retry: a transient CDN hiccup must not lose a post
                    media = meta_graph.download(entry.media_url, vdir, max_bytes, progress.percent, cancelled)
            elif job["source_type"] == "discover" and settings.instagram_links_enabled:
                # Meta lists another account's post but often withholds the file URL: retrieve that post the same
                # best-effort anonymous way a pasted single link is, spaced out, and stop after repeated rate limits.
                # Every post gets its own distinct outcome. A rate limit DEFERS this and the remaining such posts (no
                # request is made while Instagram asks us to wait); only repeated hard restrictions stop the attempts,
                # and those posts are still listed with that reason, never silently dropped or called "no speech".
                if job["id"] in _ANON_DEFER or instagram.anonymous_cooldown_s():
                    _ANON_DEFER.add(job["id"])
                    return _defer(job, idx, entry)
                if _ANON_BREAKER.get(job["id"], 0) >= 3:
                    return _skip(job, idx, entry, "provider_restricted")
                _anon_wait()
                try:
                    media = instagram.download_media(entry, vdir, max_bytes, progress.percent, cancelled, prefer_video=False)
                    _ANON_BREAKER[job["id"]] = 0
                except RetrievalError as exc:
                    if exc.code == "rate_limited":
                        _ANON_DEFER.add(job["id"])
                        return _defer(job, idx, entry)
                    if exc.code in ("instagram_restricted", "retrieval_failed"):
                        _ANON_BREAKER[job["id"]] = _ANON_BREAKER.get(job["id"], 0) + 1
                        return _skip(job, idx, entry, "provider_restricted")
                    if exc.code == "not_found":
                        return _skip(job, idx, entry, "media_unavailable")
                    raise
            elif job["source_type"] in ("own", "discover"):  # never fall back to anonymous retrieval for a connected account
                return _skip(job, idx, entry, "media_unavailable")
            elif is_profile and not settings.instagram_links_enabled:
                return _skip(job, idx, entry, "media_unavailable")
            elif job["source_type"] in youtube.SOURCE_TYPES:
                lim = youtube.limit_seconds(job)
                media = youtube.download_media(entry, vdir, max_bytes, progress.percent, cancelled, max_seconds=lim,
                                               strict=lim == youtube.FREE_LIMIT_SECONDS)
            else:
                try:
                    media = instagram.download_media(entry, vdir, max_bytes, progress.percent, cancelled,
                                                     prefer_video=False)
                except RetrievalError as exc:
                    raise (_post_failure(job, entry, exc) if job["source_type"] == "post" else exc)
        # Extract audio
        progress.stage(STAGE_EXTRACTING, None)
        duration = probe_duration(media)
        if is_profile and duration is not None and duration > settings.profile_max_video_seconds:
            return _skip(job, idx, entry, "over_180s", duration)
        if duration is not None and _too_long(job, duration):
            raise RetrievalError("video_too_long", _too_long_message(job))
        audio = ENGINE.decode(media)
        if cancelled():
            raise JobCancelled()
        duration = len(audio) / 16000.0
        if duration <= 0.1:
            raise RetrievalError("no_audio", _failure_message("no_audio"))
        if _too_long(job, duration):
            raise RetrievalError("video_too_long", _too_long_message(job))
        if is_profile and duration > settings.profile_max_video_seconds:
            return _skip(job, idx, entry, "over_180s", duration)
        with transaction() as conn:
            if not quota.reserve_audio(conn, job["quota_key"], job["quota_day"], duration):
                raise RetrievalError("daily_audio_limit", _failure_message("daily_audio_limit"))
        reserved = duration

        # Transcribe
        progress.stage(STAGE_TRANSCRIBING, 0.0)
        language_arg = None if (job["language"] in (None, "", "auto")) else job["language"]
        result = ENGINE.transcribe(audio, job["model"], language_arg, progress.percent, cancelled)
        language = result.language
        if not _has_speech(result.text):
            # No speech (or only punctuation artefacts): not a transcript, not delivered, so the audio time is given back.
            with transaction() as conn:
                quota.release_audio(conn, job["quota_key"], job["quota_day"], reserved)
            reserved = 0.0
            return _skip(job, idx, entry, "no_speech", duration)

        # Prepare TXT
        progress.stage(STAGE_PREPARING, None)
        exports = {}
        if job["media_exports_requested"]:
            exports = media_exports.prepare(media, workdir / f"exports-{idx}", duration, cancelled)
        if cancelled():
            raise JobCancelled()
        _save_transcript(job, idx, entry.label, "completed", text=result.text, language=result.language,
                         duration=duration, exports=exports, media_id=entry.media_id, meta=entry.meta)
        telemetry.record(consent, model=job["model"], detected_language=language, audio_duration_s=duration,
                         processing_duration_s=time.monotonic() - started, outcome="success",
                         error_code=None, source_type=job["source_type"])
        if job["source_type"] in youtube.SOURCE_TYPES:
            youtube.collect_insights(job, text=result.text, language=result.language, duration=duration,
                                     processing_seconds=time.monotonic() - started, idx=idx)
        try:  # research collection never affects the user's job; connected-account data is never collected
            if job["source_type"] not in ("own", "discover", *youtube.SOURCE_TYPES):
              research.collect_for_transcript(job, text=result.text, language=result.language, duration=duration,
                                            processing_seconds=time.monotonic() - started, outcome="success", entry=entry,
                                            segments=result.segments, entry_index=idx)
        except Exception:
            log.exception("research collection failed (ignored)")
        try:
            from .ilie_preview import capture
            if job["source_type"] not in ("own", "discover", *youtube.SOURCE_TYPES):
              capture(job, entry, text=result.text, language=result.language, duration=duration,
                    processing_seconds=time.monotonic()-started, segments=result.segments)
        except Exception:
            log.warning("Owner ILIE QA capture failed (ignored)")
        return True, None
    except JobCancelled:
        if reserved:
            with transaction() as conn:
                quota.release_audio(conn, job["quota_key"], job["quota_day"], reserved)
        telemetry.record(consent, model=job["model"], detected_language=language, audio_duration_s=duration,
                         processing_duration_s=time.monotonic() - started, outcome="cancelled",
                         error_code=None, source_type=job["source_type"])
        raise
    except Exception as exc:
        if reserved:
            with transaction() as conn:
                quota.release_audio(conn, job["quota_key"], job["quota_day"], reserved)
        code = exc.code if isinstance(exc, RetrievalError) else "transcription_failed"
        if not isinstance(exc, RetrievalError):
            log.exception("video %s of job %s failed", idx, job["id"])
        _save_transcript(job, idx, entry.label, "failed", error_code=code, duration=duration)
        telemetry.record(consent, model=job["model"], detected_language=language, audio_duration_s=duration,
                         processing_duration_s=time.monotonic() - started, outcome="failure",
                         error_code=code, source_type=job["source_type"])
        if code in {"private_account"}:
            raise  # the whole profile is private; stop
        if is_profile and code == "no_audio_track":          # Instagram delivered a silent video: not the same as "no speech"
            return False, _resave_as_skip(job, idx, "no_audio_track")
        if is_profile and code == "no_audio":                # the file could not be decoded to audio: a processing failure
            return False, _resave_as_skip(job, idx, "audio_failed")
        if is_profile and code in ("rate_limited", "instagram_restricted", "retrieval_failed", "not_found"):
            return False, _resave_as_skip(job, idx, "rate_limit_skipped" if code == "rate_limited" else "provider_restricted")
        if is_profile and code == "media_unavailable":       # a batch post whose file Meta no longer offers is skipped, not failed
            return False, _resave_as_skip(job, idx, "media_unavailable")
        return False, code
    finally:
        # Delete downloaded media as soon as it is no longer needed.
        if media is not None and job["source_type"] != "upload":
            shutil.rmtree(media.parent, ignore_errors=True)


# ------------------------------------------------------------------ housekeeping

def recover_after_restart() -> None:
    """Jobs left 'running' by a crash or restart are failed and refunded; temp dirs
    that do not belong to a queued job are removed."""
    with transaction() as conn:
        rows = conn.execute("SELECT id FROM jobs WHERE status='running'").fetchall()
        for r in rows:
            done = conn.execute("SELECT COUNT(*) FROM transcripts WHERE job_id=? AND status='completed'",
                                (r["id"],)).fetchone()[0]
            if not done:
                quota.refund_request(conn, r["id"])
            conn.execute("UPDATE transcripts SET status='skipped', error_code='rate_limit_skipped' WHERE job_id=? AND status='deferred'", (r["id"],))
            conn.execute("UPDATE jobs SET status=?, stage=NULL, percent=NULL, error_code='server_restart', "
                         "message='Processing was interrupted by a server restart.', finished_at=? WHERE id=?",
                         ("completed" if done else "failed", iso(utcnow()), r["id"]))
        queued = {r["id"] for r in conn.execute("SELECT id FROM jobs WHERE status='queued'").fetchall()}
    if settings.tmp_dir.exists():
        for d in settings.tmp_dir.iterdir():
            if d.name not in queued:
                shutil.rmtree(d, ignore_errors=True) if d.is_dir() else d.unlink(missing_ok=True)


def maintenance() -> None:
    """Retention enforcement: old transcripts/jobs, expired sessions and sign-in links,
    and finished usage days."""
    now = utcnow()
    cutoff = iso(now - timedelta(days=settings.transcript_retention_days))
    with transaction() as conn:
        conn.execute("DELETE FROM jobs WHERE status NOT IN ('queued','running') AND created_at < ?", (cutoff,))
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (iso(now),))
        conn.execute("DELETE FROM email_tokens WHERE created_at < ?", (iso(now - timedelta(days=1)),))
        quota.purge_old_usage(conn)
        media_exports.purge(conn)
    research.purge_expired()
    from .ilie_preview import purge as purge_qa
    purge_qa()
    # Development-only outbox: sign-in emails are useless after the link expires.
    if settings.outbox_dir.exists():
        for f in settings.outbox_dir.glob("*.eml"):
            if f.stat().st_mtime < time.time() - 3600:
                f.unlink(missing_ok=True)
