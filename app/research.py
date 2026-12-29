"""Research participation (Mission 03.2): consent management and an isolated research store.

Isolation: research records are encrypted JSON files under RESEARCH_DATA_DIR, separate from
the application database (which only holds the user's consent DECISION). Participants are
identified by a pseudonymous HMAC of the internal user ID, never by email or user ID.

Collection happens only when ALL of these hold:
  RESEARCH_PROGRAM_ENABLED and RESEARCH_COLLECTION_ENABLED are true, an encryption key is
  configured, the user's consent is "granted", the category is approved by the user AND
  enabled by the owner, and the job was created after consent was granted (prospective only).
Nothing is transmitted anywhere: there is no upload/transmission code path."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import shutil
import threading
import time
from dataclasses import dataclass

from .config import RESEARCH_POLICY_VERSION, settings
from .db import db, iso, iso_us, transaction, utcnow


@dataclass(frozen=True)
class Category:
    id: str
    label: str
    description: str
    requires_rights: bool = False
    collector: bool = True   # False = storage prepared, no feature produces this data yet


CATEGORIES: tuple[Category, ...] = (
    Category("ilie_education_insights", "Educational and research insights", "General topic labels, fixed-vocabulary keywords, language, duration and processing-time ranges. No original transcript, audio, video, link or account metadata."),
    Category("request_inputs", "Request settings",
             "The model, language setting and source type (link or upload) you chose."),
    Category("instagram_url", "Instagram links",
             "The public Instagram post or reel link you submitted."),
    Category("detected_language", "Detected language", "The language detected in the audio."),
    Category("transcript_text", "Transcript text",
             "Transcripts of videos you uploaded and have the rights to share. "
             "Transcripts of other people's Instagram content are never included.", requires_rights=True),
    Category("model_performance", "Model performance",
             "Audio length, processing time and success or failure."),
    Category("content_topics", "Content topics",
             "General topic labels from videos you uploaded and have rights to share.",
             requires_rights=True, collector=True),
    Category("publication_metadata", "Video publication metadata",
             "The submitted or processed public Instagram video link and its reported publication date and time."),
    Category("content_keywords", "Content keyword analysis",
             "Rule-based topic labels and matched keywords from videos you uploaded and have rights to share.",
             requires_rights=True),
    Category("ilie_video_record", "Full ILIE upload analysis",
             "Structured transcript, detected language, duration, extractive summary, keywords, spoken hook, call to action, estimated audience and business sectors, and model performance for videos you upload and have rights to share.", requires_rights=True),
    Category("ilie_instagram_record", "ILIE Instagram metadata",
             "Authorized public Instagram video link, caption, hashtags, mentions, publication time, account and engagement metadata if available, detected language, duration and model performance. No transcript or transcript analysis.", requires_rights=True),
    Category("transcript_corrections", "Transcript corrections",
             "Corrections you submit to a transcript.", requires_rights=True, collector=False),
    Category("quality_feedback", "Quality feedback", "Ratings you give a transcript.", collector=False),
)
BY_ID = {c.id: c for c in CATEGORIES}

# Fields a research record may contain, per category. Anything else is dropped.
_ALLOWED_FIELDS = {
    "ilie_education_insights": {"record"},
    "request_inputs": {"model", "language_setting", "source_type"},
    "instagram_url": {"url"},
    "detected_language": {"language"},
    "transcript_text": {"text"},
    "model_performance": {"audio_seconds", "processing_seconds", "outcome", "model"},
    "content_topics": {"topics"},
    "publication_metadata": {"schema_version", "engine", "url", "video_id", "content_type", "published_at", "published_date", "publication_date_source"},
    "content_keywords": {"schema_version", "engine", "method", "topics", "keywords"},
    "ilie_video_record": {"record"},
    "ilie_instagram_record": {"record"},
    "transcript_corrections": {"original_text", "corrected_text"},
    "quality_feedback": {"rating"},
}
_lock = threading.Lock()


class ResearchError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ------------------------------------------------------------------ owner configuration

def enabled_categories() -> list[Category]:
    return [BY_ID[c] for c in settings.research_enabled_categories if c in BY_ID]


def collection_active() -> bool:
    return (settings.research_program_enabled and settings.research_collection_enabled
            and bool(settings.research_encryption_key))


def check_startup() -> None:
    if settings.research_collection_enabled and not settings.research_encryption_key:
        raise RuntimeError("RESEARCH_COLLECTION_ENABLED requires RESEARCH_ENCRYPTION_KEY.")


# ------------------------------------------------------------------ consent (main DB)

def consent_row(user_id: str):
    with db() as conn:
        return conn.execute("SELECT * FROM research_consent WHERE user_id=?", (user_id,)).fetchone()


def status_for(user) -> dict:
    row = consent_row(user["id"])
    return {
        "program_enabled": settings.research_program_enabled,
        "collection_enabled": collection_active(),
        "policy_version": RESEARCH_POLICY_VERSION,
        "prompt_due": prompt_due(user, row),
        "categories_available": [
            {"id": c.id, "label": c.label, "description": c.description, "requires_rights": c.requires_rights}
            for c in enabled_categories()],
        "consent": None if row is None else {
            "status": row["status"],
            "categories": json.loads(row["categories"]),
            "rights_confirmed": bool(row["rights_confirmed"]),
            "policy_version": row["policy_version"],
            "decided_at": row["decided_at"],
            "granted_at": row["granted_at"],
            "withdrawn_at": row["withdrawn_at"],
        },
        "contributions": count_records(user["id"]),
    }


def prompt_due(user, row=None) -> bool:
    """Show the popup once per account, after N successful transcriptions."""
    if not settings.research_program_enabled:
        return False
    if row is None:
        row = consent_row(user["id"])
    if row is not None and not (row["status"] == "granted" and row["policy_version"] != RESEARCH_POLICY_VERSION):
        return False
    with db() as conn:
        n = conn.execute("SELECT successful_jobs FROM users WHERE id=?", (user["id"],)).fetchone()[0]
    return n >= (1 if "ilie_education_insights" in settings.research_enabled_categories else settings.research_prompt_after)


def mark_prompt_shown(user_id: str) -> bool:
    with transaction() as conn:
        return conn.execute("INSERT INTO research_consent(user_id, status, policy_version, prompt_shown_at) "
                     "VALUES(?, 'shown', ?, ?) ON CONFLICT(user_id) DO UPDATE SET status='shown', categories='[]', rights_confirmed=0, policy_version=excluded.policy_version, prompt_shown_at=excluded.prompt_shown_at, granted_at=NULL WHERE research_consent.status='granted' AND research_consent.policy_version<>excluded.policy_version",
                     (user_id, RESEARCH_POLICY_VERSION, iso(utcnow()))).rowcount == 1


def _validate(categories: list[str], rights_confirmed: bool) -> list[str]:
    allowed = {c.id for c in enabled_categories()}
    cats = sorted(set(categories))
    bad = [c for c in cats if c not in allowed]
    if bad:
        raise ResearchError("category_not_enabled", "One or more data categories are not available.")
    if not cats:
        raise ResearchError("no_categories", "Choose at least one type of data to share.")
    if any(BY_ID[c].requires_rights for c in cats) and not rights_confirmed:
        raise ResearchError("rights_required", "Confirm that you have the rights to share this content.")
    return cats


def decide(user_id: str, decision: str, categories: list[str] | None = None, rights_confirmed: bool = False) -> None:
    """decision: granted | declined | dismissed. Only "granted" with categories is consent."""
    if not settings.research_program_enabled:
        raise ResearchError("program_disabled", "Research participation is not available.")
    now = iso(utcnow())
    granted_at = iso_us(utcnow())
    if decision == "granted":
        cats = _validate(categories or [], rights_confirmed)
    elif decision in ("declined", "dismissed"):
        cats, rights_confirmed = [], False
    else:
        raise ResearchError("invalid_decision", "Invalid choice.")
    with transaction() as conn:
        conn.execute(
            "INSERT INTO research_consent(user_id, status, categories, rights_confirmed, policy_version, "
            "prompt_shown_at, decided_at, granted_at, withdrawn_at) VALUES(?,?,?,?,?,?,?,?,NULL) "
            "ON CONFLICT(user_id) DO UPDATE SET status=excluded.status, categories=excluded.categories, "
            "rights_confirmed=excluded.rights_confirmed, policy_version=excluded.policy_version, "
            "decided_at=excluded.decided_at, granted_at=excluded.granted_at, withdrawn_at=NULL, "
            "prompt_shown_at=COALESCE(research_consent.prompt_shown_at, excluded.prompt_shown_at)",
            (user_id, decision, json.dumps(cats), 1 if rights_confirmed else 0, RESEARCH_POLICY_VERSION,
             now, now, granted_at if decision == "granted" else None))
        conn.execute("INSERT INTO consent_events(user_id, kind, value, version, created_at) VALUES(?,?,?,?,?)",
                     (user_id, f"research:{decision}:{','.join(cats)}", 1 if decision == "granted" else 0,
                      RESEARCH_POLICY_VERSION, now))


def withdraw(user_id: str) -> None:
    now = iso(utcnow())
    with transaction() as conn:
        row = conn.execute("SELECT status FROM research_consent WHERE user_id=?", (user_id,)).fetchone()
        if row is None or row["status"] != "granted":
            raise ResearchError("not_participating", "You are not participating in research.")
        conn.execute("UPDATE research_consent SET status='withdrawn', categories='[]', rights_confirmed=0, "
                     "withdrawn_at=?, decided_at=? WHERE user_id=?", (now, now, user_id))
        conn.execute("INSERT INTO consent_events(user_id, kind, value, version, created_at) VALUES(?,?,?,?,?)",
                     (user_id, "research:withdrawn", 0, RESEARCH_POLICY_VERSION, now))


# ------------------------------------------------------------------ isolated encrypted store

def participant_id(user_id: str) -> str:
    """Pseudonymous, stable per user; cannot be reversed to the user ID without the secret."""
    key = (settings.research_encryption_key or settings.resolved_secret()).encode()
    return hmac.new(key, f"research-participant:{user_id}".encode(), hashlib.sha256).hexdigest()[:32]


def _key() -> bytes:
    raw = settings.research_encryption_key
    try:
        k = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except Exception:
        k = b""
    if len(k) != 32:
        k = hashlib.sha256(raw.encode()).digest()  # accept passphrases; prefer a 32-byte base64 key
    return k


def _encrypt(data: dict) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    return nonce + AESGCM(_key()).encrypt(nonce, json.dumps(data, separators=(",", ":")).encode(), b"research-v1")


def _decrypt(blob: bytes) -> dict:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return json.loads(AESGCM(_key()).decrypt(blob[:12], blob[12:], b"research-v1"))


def _pdir(pid: str):
    return settings.research_dir / "records" / pid


def _store_size_mb() -> float:
    root = settings.research_dir / "records"
    if not root.exists():
        return 0.0
    return sum(f.stat().st_size for f in root.rglob("*.rec")) / 1_048_576


def _consented(user_id: str, category: str, job_created_at: str | None) -> bool:
    row = consent_row(user_id)
    if row is None or row["status"] != "granted":
        return False
    if category == "ilie_education_insights" and row["policy_version"] != RESEARCH_POLICY_VERSION:
        return False
    if category not in json.loads(row["categories"]) or category not in settings.research_enabled_categories:
        return False
    if job_created_at and row["granted_at"] and job_created_at <= row["granted_at"]:
        return False  # prospective only: nothing from before consent
    if BY_ID[category].requires_rights and not row["rights_confirmed"]:
        return False
    return True


def record(user_id: str, category: str, payload: dict, *, job_created_at: str | None = None, event_key: str | None = None) -> str | None:
    """Store one research record if every gate passes. Returns the record id, or None."""
    if category not in BY_ID or not collection_active():
        return None
    if category in ("ilie_video_record", "ilie_instagram_record"):
        obj = payload.get("record") or {}
        source = obj.get("source") or {}
        if not job_created_at or source.get("purpose") != "research" or not source.get("rights_confirmed") or not source.get("consent_given"):
            return None
        if category == "ilie_video_record" and (obj.get("platform") != "upload" or source.get("source_type") != "upload"):
            return None
        if category == "ilie_instagram_record" and (obj.get("platform") != "instagram" or obj.get("analysis") is not None or (obj.get("transcript") or {}).get("text") is not None):
            return None
    if category == "ilie_education_insights" and (not job_created_at or not event_key):
        return None
    if not _consented(user_id, category, job_created_at):
        return None
    clean = {k: v for k, v in payload.items() if k in _ALLOWED_FIELDS[category]}
    if not clean:
        return None
    pid = participant_id(user_id)
    canonical = json.dumps({"c": category, "p": clean}, sort_keys=True, separators=(",", ":"))
    # One record per successful media item per job; timestamps must not defeat retry deduplication.
    identity = f"event:{category}:{event_key}" if event_key and category in ("ilie_video_record", "ilie_instagram_record", "ilie_education_insights") else canonical
    digest = hmac.new(_key(), f"{pid}:{identity}".encode(), hashlib.sha256).hexdigest()[:32]
    folder = _pdir(pid)
    path = folder / f"{digest}.rec"
    with _lock, transaction() as conn:
        # Serialize this final consent check with withdrawal/consent updates.
        row = conn.execute("SELECT * FROM research_consent WHERE user_id=?", (user_id,)).fetchone()
        if row is None or row["status"] != "granted" or category not in json.loads(row["categories"]):
            return None
        if category == "ilie_education_insights" and row["policy_version"] != RESEARCH_POLICY_VERSION:
            return None
        if category not in settings.research_enabled_categories or (BY_ID[category].requires_rights and not row["rights_confirmed"]):
            return None
        if job_created_at and row["granted_at"] and job_created_at <= row["granted_at"]:
            return None
        if path.exists():
            return None  # duplicate
        if _store_size_mb() >= settings.research_max_mb:
            return None
        if folder.exists() and sum(1 for _ in folder.glob("*.rec")) >= settings.research_max_records_per_participant:
            return None
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(settings.research_dir, 0o700)
            os.chmod(folder, 0o700)
        except OSError:
            pass
        data = {
            "schema": 1,
            "record_id": secrets.token_hex(8),
            "participant": pid,
            "category": category,
            "consent_version": row["policy_version"],
            "created": utcnow().strftime("%Y-%m-%dT%H:00Z"),   # coarse time
            "data": clean,
        }
        blob = _encrypt(data)
        if _store_size_mb() + len(blob) / 1_048_576 > settings.research_max_mb:
            return None
        tmp = path.with_suffix(".tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    return data["record_id"]


def read_records(user_id: str) -> list[dict]:
    folder = _pdir(participant_id(user_id))
    if not folder.exists() or not settings.research_encryption_key:
        return []
    return [_decrypt(f.read_bytes()) for f in sorted(folder.glob("*.rec"))]


def count_records(user_id: str) -> int:
    folder = _pdir(participant_id(user_id))
    return sum(1 for _ in folder.glob("*.rec")) if folder.exists() else 0


def delete_contributions(user_id: str) -> int:
    folder = _pdir(participant_id(user_id))
    n = count_records(user_id)
    shutil.rmtree(folder, ignore_errors=True)
    return n


def purge_expired() -> int:
    root = settings.research_dir / "records"
    if not root.exists():
        return 0
    cutoff = time.time() - settings.research_retention_days * 86400
    removed = 0
    for f in root.rglob("*.rec"):
        if f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)
            removed += 1
    return removed


# ------------------------------------------------------------------ collection hook

def collect_for_transcript(job, *, text: str, language: str | None, duration: float | None,
                           processing_seconds: float, outcome: str, entry=None, segments=(), entry_index=None) -> None:
    """Called by the worker after each processed video. Each category is gated separately."""
    if not collection_active():
        return
    uid, created = job["user_id"], job["created_at"]
    from . import ilie_insights
    if outcome == "success" and entry_index is not None and _consented(uid, ilie_insights.CATEGORY, created):
        payload = ilie_insights.build(job, text=text, language=language, duration=duration, processing_seconds=processing_seconds)
        record(uid, ilie_insights.CATEGORY, {"record": payload}, job_created_at=created, event_key=f"{job['id']}:{entry_index}")
    record(uid, "request_inputs", {"model": job["model"], "language_setting": job["language"] or "auto",
                                   "source_type": job["source_type"]}, job_created_at=created)
    if job["source_type"] == "post":
        from .ilie import analyze_link
        if _consented(uid, "instagram_url", created):
            link_data = analyze_link(job["source_ref"])
            if link_data["content_type"] != "share":
                record(uid, "instagram_url",
                       {"url": link_data["normalized_url"]},
                       job_created_at=created)
    if entry is not None and job["source_type"] in ("post", "profile") and _consented(uid, "publication_metadata", created):
        from .ilie import publication_record
        metadata = publication_record(entry)
        if metadata:
            record(uid, "publication_metadata", metadata, job_created_at=created)
    if language:
        record(uid, "detected_language", {"language": language[:8]}, job_created_at=created)
    record(uid, "model_performance", {"audio_seconds": None if duration is None else round(duration, 1),
                                      "processing_seconds": round(processing_seconds, 1), "outcome": outcome,
                                      "model": job["model"]}, job_created_at=created)
    # New, explicit consent categories; not enabled by default.
    cat = "ilie_video_record" if job["source_type"] == "upload" else "ilie_instagram_record"
    if outcome == "success" and entry is not None and "research_rights" in job.keys() and job["research_rights"] and _consented(uid, cat, created):
        from .ilie_record import build
        payload = build(job, entry, text=text, language=language, duration=duration,
                        processing_seconds=processing_seconds, segments=segments,
                        full=(cat == "ilie_video_record"), consent_given=True, rights_confirmed=True)
        job_id = job["id"] if "id" in job.keys() else None
        event_key = f"{job_id}:{entry_index}" if job_id is not None and entry_index is not None else None
        record(uid, cat, {"record": payload}, job_created_at=created, event_key=event_key)
    # Third-party Instagram content is never treated as shareable: uploads only.
    if text and job["source_type"] == "upload":
        record(uid, "transcript_text", {"text": text}, job_created_at=created)
        if _consented(uid, "content_topics", created):
            from .ilie import analyze_text
            analysis = analyze_text(text)
            if analysis["topics"]:
                record(uid, "content_topics",
                       {"topics": analysis["topics"]},
                       job_created_at=created)
        if _consented(uid, "content_keywords", created):
            from .ilie import analyze_text
            analysis = analyze_text(text)
            record(uid, "content_keywords", analysis, job_created_at=created)


# ------------------------------------------------------------------ administration (Mission 03.3)

def storage_stats() -> dict:
    root = settings.research_dir / "records"
    recs = list(root.rglob("*.rec")) if root.exists() else []
    size = sum(f.stat().st_size for f in recs)
    oldest = min((f.stat().st_mtime for f in recs), default=None)
    return {
        "records": len(recs),
        "participants_with_records": len({f.parent.name for f in recs}),
        "bytes": size,
        "quota_bytes": settings.research_max_mb * 1_048_576,
        "oldest_record_days": None if oldest is None else round((time.time() - oldest) / 86400, 1),
        "retention_days": settings.research_retention_days,
    }


def _granted_participants() -> dict[str, dict]:
    """participant code -> current consent (granted only)."""
    with db() as conn:
        rows = conn.execute("SELECT user_id, categories, rights_confirmed FROM research_consent "
                            "WHERE status='granted'").fetchall()
    return {participant_id(r["user_id"]): {"categories": set(json.loads(r["categories"])),
                                           "rights": bool(r["rights_confirmed"])} for r in rows}


def iter_eligible_records(*, predicate=None):
    """Records still covered by the participant's CURRENT consent and within retention.
    Withdrawn participants, de-selected categories and expired records are excluded."""
    root = settings.research_dir / "records"
    if not root.exists() or not settings.research_encryption_key:
        return []
    granted = _granted_participants()
    cutoff = time.time() - settings.research_retention_days * 86400
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        consent = granted.get(folder.name)
        if consent is None:
            continue
        for f in sorted(folder.glob("*.rec")):
            if f.stat().st_mtime < cutoff:
                continue
            rec = _decrypt(f.read_bytes())
            cat = rec.get("category")
            if cat not in consent["categories"] or cat not in settings.research_enabled_categories:
                continue
            if BY_ID[cat].requires_rights and not consent["rights"]:
                continue
            if predicate is not None and not predicate(rec):
                continue
            yield rec, f.stat().st_size


def eligible_records(*, predicate=None, max_bytes=None, max_records=None) -> list[dict]:
    out = []
    total_bytes = 0
    for rec, size in iter_eligible_records(predicate=predicate):
        total_bytes += size
        if (max_bytes is not None and total_bytes > max_bytes) or (max_records is not None and len(out) >= max_records):
            raise ResearchError("export_too_large", "Export too large. Narrow the filters and try again.")
        out.append(rec)
    return out


def purge_unconsented() -> int:
    """Delete records of participants who no longer have granted consent."""
    root = settings.research_dir / "records"
    if not root.exists():
        return 0
    granted = _granted_participants()
    removed = 0
    for folder in [p for p in root.iterdir() if p.is_dir() and p.name not in granted]:
        removed += sum(1 for _ in folder.glob("*.rec"))
        shutil.rmtree(folder, ignore_errors=True)
    return removed


EXPORT_MAGIC = b"ITRX1"


def encrypt_export(payload: dict, passphrase: str) -> bytes:
    """Passphrase-encrypted export bundle: MAGIC | salt(16) | nonce(12) | AES-256-GCM(JSON).
    Key = scrypt(passphrase, salt, n=2**15, r=8, p=1). Decrypt with tools/decrypt_research_export.py."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    salt, nonce = os.urandom(16), os.urandom(12)
    key = Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(passphrase.encode())
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    return EXPORT_MAGIC + salt + nonce + AESGCM(key).encrypt(nonce, data, EXPORT_MAGIC)


def decrypt_export(blob: bytes, passphrase: str) -> dict:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    if not blob.startswith(EXPORT_MAGIC):
        raise ValueError("not an InstaTranscribe research export")
    salt, nonce, ct = blob[5:21], blob[21:33], blob[33:]
    key = Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(passphrase.encode())
    return json.loads(AESGCM(key).decrypt(nonce, ct, EXPORT_MAGIC))
