"""Owner-only administration dashboard (Mission 03.3).

Authorization is enforced on the server for every request:
  * the caller must be signed in with a VERIFIED email listed in ADMIN_EMAILS
    (there is no admin registration and no way to grant admin rights from the UI);
  * optional ADMIN_ALLOWED_IPS allow-list;
  * state-changing calls require the session CSRF token;
  * non-admins get 404 for /admin and /api/admin/* (the dashboard is not advertised).
Every admin request is written to the admin_audit table. Responses contain aggregates only:
no user emails, transcripts, links or credentials."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import statistics
from datetime import datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from . import jobs, meta_graph, research, totp
from .config import APP_VERSION, RESEARCH_POLICY_VERSION, ROOT, settings
from .db import db, iso, utcnow
from .errors import ApiError
from .security import client_ip, rate_limit, session_for, session_token_hash

from . import owner_auth
from fastapi.responses import RedirectResponse

router = APIRouter()
router.include_router(owner_auth.router)
NOT_FOUND = ApiError(404, "not_found", "Not found.")


def is_admin(user) -> bool:
    return bool(user) and user["status"] == "active"


ADMIN_2FA_HOURS = 12


def two_factor_ok(user) -> bool:
    """This session passed the admin TOTP check within the last ADMIN_2FA_HOURS (always true when 2FA is not required)."""
    if not settings.admin_2fa_required:
        return True
    ts = user["admin_verified_at"]
    if not ts:
        return False
    try:
        return datetime.fromisoformat(ts) > utcnow() - timedelta(hours=ADMIN_2FA_HOURS)
    except ValueError:
        return False


def require_admin(request: Request, *, write: bool = False, second_factor: bool = True):
    if not settings.admin_available:
        raise NOT_FOUND
    user = owner_auth.session_for(request)
    if not is_admin(user):
        raise NOT_FOUND
    if settings.admin_allowed_ips and client_ip(request) not in settings.admin_allowed_ips:
        raise NOT_FOUND
    if write:
        sent = request.headers.get("x-csrf-token", "")
        if not sent or not secrets.compare_digest(sent, user["csrf_token"]):
            raise ApiError(403, "csrf_failed", "Your session could not be verified. Reload the page.")
    if second_factor and not two_factor_ok(user):
        raise ApiError(401, "two_factor_required", "Two-factor verification is required.")
    return user


def audit(user, request: Request, action: str, detail: dict | None = None) -> None:
    with db() as conn:
        conn.execute("INSERT INTO admin_audit(admin_id, action, detail, ip, created_at) VALUES(?,?,?,?,?)",
                     (user["id"], action, json.dumps(detail or {}, separators=(",", ":")), client_ip(request),
                      iso(utcnow())))


# ------------------------------------------------------------------ page

@router.get("/admin", include_in_schema=False)
def admin_page(request: Request):
    if not owner_auth.session_for(request):
        return RedirectResponse("/admin/login", status_code=303, headers={"Cache-Control": "no-store"})
    user = require_admin(request, second_factor=False)
    # The pages live outside /static so they are only ever served through this gated route.
    if not two_factor_ok(user):
        return FileResponse(ROOT / "admin_ui" / "admin_2fa.html", headers={"Cache-Control": "no-store"})
    audit(user, request, "view_dashboard_page")
    return FileResponse(ROOT / "admin_ui" / "admin.html", headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ mandatory two-factor (Mission 04)

def _totp_key() -> bytes:
    return hashlib.sha256(b"admin-totp:" + settings.resolved_secret().encode()).digest()


def _enc(secret: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    return nonce + AESGCM(_totp_key()).encrypt(nonce, secret.encode(), b"admin-totp")


def _dec(blob: bytes) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(_totp_key()).decrypt(blob[:12], blob[12:], b"admin-totp").decode()


def _totp_row(user_id: str):
    with db() as conn:
        return conn.execute("SELECT * FROM owner_totp WHERE user_id=?", (user_id,)).fetchone()


def _mark_verified(request: Request) -> None:
    with db() as conn:
        conn.execute("UPDATE owner_sessions SET admin_verified_at=? WHERE token_hash=?",
                     (iso(utcnow()), owner_auth.token_hash(request)))


@router.get("/api/admin/2fa/status")
def twofa_status(request: Request):
    user = require_admin(request, second_factor=False)
    row = _totp_row(user["id"])
    return {"enrolled": bool(row and row["enrolled_at"]), "verified": two_factor_ok(user)}


@router.post("/api/admin/2fa/enroll/start")
def twofa_enroll_start(request: Request):
    user = require_admin(request, write=True, second_factor=False)
    row = _totp_row(user["id"])
    if row and row["enrolled_at"]:
        raise ApiError(409, "already_enrolled", "Two-factor authentication is already set up.")
    secret = totp.new_secret()
    with db() as conn:
        conn.execute("INSERT INTO owner_totp(user_id, secret_enc) VALUES(?,?) "
                     "ON CONFLICT(user_id) DO UPDATE SET secret_enc=excluded.secret_enc, last_step=NULL",
                     (user["id"], _enc(secret)))
    audit(user, request, "2fa_enroll_start")
    return {"secret": secret, "uri": totp.provisioning_uri(secret, user["email"])}


class CodeBody(BaseModel):
    code: str


@router.post("/api/admin/2fa/enroll/confirm")
def twofa_enroll_confirm(body: CodeBody, request: Request):
    user = require_admin(request, write=True, second_factor=False)
    rate_limit(f"admin-2fa:{user['id']}", 5, 900)
    row = _totp_row(user["id"])
    if row is None or row["enrolled_at"]:
        raise ApiError(409, "not_pending", "Start the setup again.")
    step = totp.verify(_dec(row["secret_enc"]), body.code, None)
    if step is None:
        audit(user, request, "2fa_enroll_failed")
        raise ApiError(400, "invalid_code", "That code is not valid. Check your authenticator app's time.")
    codes = [f"{secrets.token_hex(3)}-{secrets.token_hex(3)}" for _ in range(8)]
    with db() as conn:
        conn.execute("UPDATE owner_totp SET enrolled_at=?, last_step=?, recovery_hashes=? WHERE user_id=?",
                     (iso(utcnow()), step, json.dumps([_h(c) for c in codes]), user["id"]))
    _mark_verified(request)
    audit(user, request, "2fa_enrolled")
    return {"recovery_codes": codes}   # shown once; only hashes are stored


def _h(code: str) -> str:
    return hashlib.sha256(code.strip().lower().encode()).hexdigest()


@router.post("/api/admin/2fa/verify")
def twofa_verify(body: CodeBody, request: Request):
    user = require_admin(request, write=True, second_factor=False)
    rate_limit(f"admin-2fa:{user['id']}", 5, 900)
    row = _totp_row(user["id"])
    if row is None or not row["enrolled_at"]:
        raise ApiError(409, "not_enrolled", "Set up two-factor authentication first.")
    step = totp.verify(_dec(row["secret_enc"]), body.code, row["last_step"])
    if step is not None:
        with db() as conn:
            conn.execute("UPDATE owner_totp SET last_step=? WHERE user_id=?", (step, user["id"]))
        _mark_verified(request)
        audit(user, request, "2fa_verified")
        return {"ok": True}
    hashes = json.loads(row["recovery_hashes"])
    if _h(body.code) in hashes:                      # single-use recovery code
        hashes.remove(_h(body.code))
        with db() as conn:
            conn.execute("UPDATE owner_totp SET recovery_hashes=? WHERE user_id=?", (json.dumps(hashes), user["id"]))
        _mark_verified(request)
        audit(user, request, "2fa_recovery_code_used", {"remaining": len(hashes)})
        return {"ok": True, "recovery_codes_remaining": len(hashes)}
    audit(user, request, "2fa_failed")
    raise ApiError(400, "invalid_code", "That code is not valid.")


# ------------------------------------------------------------------ metrics

def _since(days: int) -> str:
    return iso(utcnow() - timedelta(days=days))


def _parse(ts: str | None):
    try:
        return datetime.fromisoformat(ts) if ts else None
    except ValueError:
        return None


def metrics() -> dict:
    with db() as conn:
        users_total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        lifetime_success = conn.execute("SELECT COALESCE(SUM(successful_jobs),0) FROM users").fetchone()[0]
        active7 = conn.execute("SELECT COUNT(DISTINCT user_id) FROM jobs WHERE created_at >= ?", (_since(7),)).fetchone()[0]
        active30 = conn.execute("SELECT COUNT(DISTINCT user_id) FROM jobs WHERE created_at >= ?", (_since(30),)).fetchone()[0]
        signed_in = conn.execute("SELECT COUNT(DISTINCT user_id) FROM sessions WHERE expires_at >= ?", (iso(utcnow()),)).fetchone()[0]
        by_status = {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status")}
        by_source = {r[0]: r[1] for r in conn.execute("SELECT source_type, COUNT(*) FROM jobs GROUP BY source_type")}
        langs = [{"language": r[0] or "unknown", "count": r[1]} for r in conn.execute(
            "SELECT language, COUNT(*) FROM transcripts WHERE status='completed' GROUP BY language ORDER BY 2 DESC LIMIT 12")]
        t_status = {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM transcripts GROUP BY status")}
        perf_rows = conn.execute(
            "SELECT j.started_at, j.finished_at, SUM(t.duration_s) AS audio FROM jobs j JOIN transcripts t ON t.job_id=j.id "
            "WHERE j.status='completed' AND t.status='completed' GROUP BY j.id").fetchall()
        consent = {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM research_consent GROUP BY status")}
        cat_rows = conn.execute("SELECT categories FROM research_consent WHERE status='granted'").fetchall()
        telemetry_on = conn.execute("SELECT COUNT(*) FROM users WHERE telemetry_consent=1").fetchone()[0]
        audit_rows = conn.execute("SELECT action, created_at FROM admin_audit ORDER BY id DESC LIMIT 15").fetchall()

    rtf, proc, audio = [], [], []
    for r in perf_rows:
        s, f = _parse(r["started_at"]), _parse(r["finished_at"])
        if s and f and r["audio"]:
            secs = (f - s).total_seconds()
            proc.append(secs)
            audio.append(r["audio"])
            rtf.append(secs / r["audio"])
    cat_counts = {c.id: 0 for c in research.CATEGORIES}
    for r in cat_rows:
        for c in json.loads(r[0]):
            cat_counts[c] = cat_counts.get(c, 0) + 1
    granted = consent.get("granted", 0)
    asked = sum(consent.values())

    import psutil

    vm = psutil.virtual_memory()
    du = shutil.disk_usage(settings.data_dir)
    done = by_status.get("completed", 0)
    failed = by_status.get("failed", 0)
    return {
        "generated_at": iso(utcnow()),
        "version": APP_VERSION,
        "window_note": f"Job statistics cover the last {settings.transcript_retention_days} days (job retention).",
        "users": {"total": users_total, "active_7d": active7, "active_30d": active30, "signed_in_now": signed_in,
                  "telemetry_opt_in": telemetry_on},
        "requests": {"total": sum(by_status.values()), "completed": done, "failed": failed,
                     "cancelled": by_status.get("cancelled", 0), "queued": by_status.get("queued", 0),
                     "running": by_status.get("running", 0),
                     "success_rate": round(done / (done + failed) * 100, 1) if done + failed else None,
                     "by_source": by_source, "lifetime_successful": lifetime_success,
                     "videos_completed": t_status.get("completed", 0), "videos_failed": t_status.get("failed", 0),
                     "videos_skipped": t_status.get("skipped", 0)},
        "languages": langs,
        "performance": {
            "jobs_measured": len(rtf),
            "median_audio_s": round(statistics.median(audio), 1) if audio else None,
            "median_processing_s": round(statistics.median(proc), 1) if proc else None,
            "median_real_time_factor": round(statistics.median(rtf), 2) if rtf else None,
            "worker_waiting_reason": jobs.worker.waiting_reason,
            "whisper_threads": settings.whisper_threads,
        },
        "system": {
            "cpu_percent": psutil.cpu_percent(interval=0.3),
            "cpu_count": psutil.cpu_count(),
            "ram_used_mb": round((vm.total - vm.available) / 1_048_576),
            "ram_total_mb": round(vm.total / 1_048_576),
            "process_rss_mb": round(psutil.Process().memory_info().rss / 1_048_576),
            "disk_free_mb": round(du.free / 1_048_576),
            "disk_total_mb": round(du.total / 1_048_576),
            "data_dir_mb": round(sum(f.stat().st_size for f in settings.data_dir.rglob("*") if f.is_file()) / 1_048_576, 1),
        },
        "research": {
            "policy_version": RESEARCH_POLICY_VERSION,
            "organization": "SToT self-hosted",
            "purpose": "Speech recognition improvement and AI research",
            "participants": granted,
            "decisions": consent,
            "participation_rate": round(granted / users_total * 100, 1) if users_total else None,
            "acceptance_rate_of_asked": round(granted / asked * 100, 1) if asked else None,
            "categories": [{"id": c.id, "label": c.label, "enabled": c.id in settings.research_enabled_categories,
                            "prepared_only": not c.collector, "participants": cat_counts.get(c.id, 0)}
                           for c in research.CATEGORIES],
            "storage": research.storage_stats(),
            "eligible_for_export": None,  # computed on export (requires decryption)
        },
        "flags": {
            "APP_ENV": settings.env,
            "RESEARCH_PROGRAM_ENABLED": settings.research_program_enabled,
            "RESEARCH_COLLECTION_ENABLED": settings.research_collection_enabled,
            "RESEARCH_ENCRYPTION_KEY set": bool(settings.research_encryption_key),
            "INSTAGRAM_LINKS_ENABLED": settings.instagram_links_enabled,
            "INSTAGRAM_PROFILES_ENABLED": settings.instagram_profiles_enabled,
            "Meta Graph credentials set": meta_graph.configured(),
            "Google sign-in configured": settings.google_configured,
            "SMTP configured": settings.smtp_configured,
            "EMERGENCY_STOP": settings.emergency_stop or (settings.data_dir / "EMERGENCY_STOP").exists(),
            "ENABLED_MODELS": ",".join(settings.enabled_models),
        },
        "audit": [{"action": r["action"], "at": r["created_at"]} for r in audit_rows],
    }


@router.get("/api/admin/metrics")
def admin_metrics(request: Request):
    user = require_admin(request)
    audit(user, request, "view_metrics")
    return metrics()


# ------------------------------------------------------------------ research export & retention

class ExportBody(BaseModel):
    passphrase: str
    confirm: str
    ilie_only: bool = False
    date_from: str = ""
    date_to: str = ""
    language: str = ""
    topic: str = ""
    min_views: int | None = None


@router.post("/api/admin/research/export")
def research_export(body: ExportBody, request: Request):
    user = require_admin(request, write=True)
    rate_limit(f"admin-export:{user['id']}", 10, 3600)
    if body.confirm != "EXPORT":
        raise ApiError(400, "confirm_required", "Type EXPORT to confirm.")
    if len(body.passphrase) < 12:
        raise ApiError(400, "weak_passphrase", "Use an export passphrase of at least 12 characters.")
    if not settings.research_encryption_key:
        raise ApiError(409, "no_research_key", "Research storage is not configured (no encryption key).")
    from .ilie_filters import predicate_for
    try:
        predicate = predicate_for(body)
        records = research.eligible_records(predicate=predicate, max_bytes=8*1024*1024, max_records=500)
    except (ValueError, research.ResearchError) as exc:
        raise ApiError(400, "export_filter", str(exc)) from None
    from .ilie_insights import export_record
    records = [export_record(r) for r in records]
    payload = {"format": "instatranscribe-research-export/1", "organization": "SToT self-hosted",
               "purpose": "Speech recognition improvement and AI research",
               "policy_version": RESEARCH_POLICY_VERSION, "exported_at": iso(utcnow()),
               "record_count": len(records), "records": records}
    blob = research.encrypt_export(payload, body.passphrase)
    audit(user, request, "research_export", {"records": len(records), "bytes": len(blob)})
    name = f"instatranscribe-research-{utcnow():%Y%m%dT%H%M%SZ}.itrx"
    return Response(blob, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store",
                             "X-Record-Count": str(len(records))})


class ConfirmBody(BaseModel):
    confirm: str


@router.post("/api/admin/research/purge-expired")
def research_purge_expired(body: ConfirmBody, request: Request):
    user = require_admin(request, write=True)
    if body.confirm != "PURGE":
        raise ApiError(400, "confirm_required", "Type PURGE to confirm.")
    n = research.purge_expired()
    audit(user, request, "research_purge_expired", {"deleted": n})
    return {"deleted": n, "storage": research.storage_stats()}


@router.post("/api/admin/research/purge-unconsented")
def research_purge_unconsented(body: ConfirmBody, request: Request):
    user = require_admin(request, write=True)
    if body.confirm != "PURGE":
        raise ApiError(400, "confirm_required", "Type PURGE to confirm.")
    n = research.purge_unconsented()
    audit(user, request, "research_purge_unconsented", {"deleted": n})
    return {"deleted": n, "storage": research.storage_stats()}


from . import feedback as feedback_store, ilie_milestone
class FeedbackStatusBody(BaseModel):
    status: str

@router.get('/api/admin/feedback')
def admin_feedback(request: Request):
    user=require_admin(request); audit(user,request,'view_feedback')
    return {'items':feedback_store.list_items()}

@router.post('/api/admin/feedback/{item}/status')
def admin_feedback_status(item: int, body: FeedbackStatusBody, request: Request):
    user=require_admin(request,write=True)
    result=feedback_store.change_status(item,body.status); audit(user,request,'feedback_status',{'id':item,'status':body.status}); return result

@router.get('/api/admin/feedback/export')
def admin_feedback_export(request: Request):
    user=require_admin(request); audit(user,request,'export_feedback')
    return Response(json.dumps({'items':feedback_store.list_items(5000)},ensure_ascii=False,indent=2),media_type='application/json',headers={'Content-Disposition':'attachment; filename="feedback.json"','Cache-Control':'no-store'})

@router.get('/api/admin/ilie/milestone')
def admin_ilie_milestone(request: Request):
    require_admin(request); return ilie_milestone.status()
