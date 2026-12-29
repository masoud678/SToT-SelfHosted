"""Optional, consent-gated product telemetry stored as structured JSON lines.

Records contain no user ID, email, URL, transcript text, media, cookies or tokens.
Only the fields in ALLOWED_FIELDS are ever written."""
from __future__ import annotations

import json
import re
import secrets
import threading

from .config import APP_VERSION, settings
from .db import utcnow

SCHEMA_VERSION = 1
ALLOWED_FIELDS = {
    "schema", "event_id", "hour", "app_version", "event", "model", "detected_language",
    "audio_duration_s", "processing_duration_s", "outcome", "error_code", "source_type",
}
_ERROR_CODE_RE = re.compile(r"^[a-z_]{1,40}$")
_lock = threading.Lock()


def _sanitize_code(code: str | None) -> str | None:
    if code is None:
        return None
    return code if _ERROR_CODE_RE.match(code) else "other"


def record(consented: bool, *, model: str, detected_language: str | None, audio_duration_s: float | None,
           processing_duration_s: float | None, outcome: str, error_code: str | None, source_type: str) -> bool:
    """Write one event if (and only if) the user has opted in. Returns True if written."""
    if not consented:
        return False
    now = utcnow()
    event = {
        "schema": SCHEMA_VERSION,
        "event_id": secrets.token_hex(8),          # random, not linked to the user
        "hour": now.strftime("%Y-%m-%dT%H:00Z"),   # coarse time only
        "app_version": APP_VERSION,
        "event": "transcription",
        "model": model,
        "detected_language": (detected_language or None) and detected_language[:8],
        "audio_duration_s": None if audio_duration_s is None else round(audio_duration_s, 0),
        "processing_duration_s": None if processing_duration_s is None else round(processing_duration_s, 1),
        "outcome": outcome if outcome in {"success", "failure", "cancelled"} else "other",
        "error_code": _sanitize_code(error_code),
        "source_type": source_type if source_type in {"profile", "post", "upload"} else "other",
    }
    assert set(event) <= ALLOWED_FIELDS
    settings.telemetry_dir.mkdir(parents=True, exist_ok=True)
    path = settings.telemetry_dir / f"{now:%Y-%m-%d}.jsonl"
    with _lock, path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, separators=(",", ":")) + "\n")
    return True
