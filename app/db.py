"""SQLite storage. One short-lived connection per operation; WAL mode lets the worker
thread and request handlers share the file safely."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id                     TEXT PRIMARY KEY,           -- internal user ID (random)
    email                  TEXT NOT NULL UNIQUE,       -- verified email, lower-case
    created_at             TEXT NOT NULL,
    status                 TEXT NOT NULL DEFAULT 'active',  -- active | suspended
    privacy_version        TEXT,
    terms_version          TEXT,
    terms_accepted_at      TEXT,
    telemetry_consent      INTEGER NOT NULL DEFAULT 0,
    telemetry_consent_at   TEXT,
    training_consent       INTEGER NOT NULL DEFAULT 0  -- legacy, unused (research consent: research_consent table)
);

-- Audit trail of consent decisions (acceptance, opt-in, withdrawal).
-- Research participation decision (Mission 03.2). Account data, kept in the main DB;
-- research RECORDS live in a separate directory (app/research.py).
CREATE TABLE IF NOT EXISTS research_consent (
    user_id            TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    status             TEXT NOT NULL,          -- shown | granted | declined | dismissed | withdrawn
    categories         TEXT NOT NULL DEFAULT '[]',  -- JSON list of approved category ids
    rights_confirmed   INTEGER NOT NULL DEFAULT 0,
    policy_version     TEXT NOT NULL,
    prompt_shown_at    TEXT,
    decided_at         TEXT,
    granted_at         TEXT,
    withdrawn_at       TEXT
);

-- Self-hosted edition: local password credentials (scrypt), one row per local account.
CREATE TABLE IF NOT EXISTS local_credentials (
    user_id    TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    salt       TEXT NOT NULL,
    hash       TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- Administrator two-factor authentication (optional on a private address, see ADMIN_REQUIRE_2FA).
CREATE TABLE IF NOT EXISTS owner_sessions (
    token_hash TEXT PRIMARY KEY,
    csrf_token TEXT NOT NULL,
    credential_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    admin_verified_at TEXT
);

CREATE TABLE IF NOT EXISTS owner_totp (
    user_id TEXT PRIMARY KEY,
    secret_enc BLOB NOT NULL,
    enrolled_at TEXT,
    last_step INTEGER,
    recovery_hashes TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS admin_totp (
    user_id         TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    secret_enc      BLOB NOT NULL,      -- AES-GCM encrypted base32 TOTP secret
    enrolled_at     TEXT,               -- NULL while enrollment is pending
    last_step       INTEGER,            -- last accepted TOTP time step (replay protection)
    recovery_hashes TEXT NOT NULL DEFAULT '[]'   -- SHA-256 of unused single-use recovery codes
);

-- Administrator activity log (Mission 03.3). Append-only from the application.
CREATE TABLE IF NOT EXISTS admin_audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_id    TEXT NOT NULL,           -- internal user ID of the administrator
    action      TEXT NOT NULL,
    detail      TEXT,
    ip          TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS consent_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,     -- terms | telemetry
    value       INTEGER NOT NULL,  -- 1 = given, 0 = withdrawn
    version     TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf_token  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL
);

-- Pending email sign-in links. Only the SHA-256 hash of the token is stored.
CREATE TABLE IF NOT EXISTS email_tokens (
    token_hash      TEXT PRIMARY KEY,
    email           TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    expires_at      TEXT NOT NULL,
    used_at         TEXT,
    accept_terms    INTEGER NOT NULL DEFAULT 0,
    telemetry_opt_in INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_email_tokens_email ON email_tokens(email, created_at);

-- Daily usage counters. quota_key is an HMAC of the email so that deleting and
-- re-creating an account the same day does not reset the quota. Rows are purged
-- once their day has ended.
CREATE TABLE IF NOT EXISTS usage_daily (
    quota_key      TEXT NOT NULL,
    day            TEXT NOT NULL,
    requests       INTEGER NOT NULL DEFAULT 0,
    audio_seconds  REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (quota_key, day)
);

CREATE TABLE IF NOT EXISTS global_usage (
    day            TEXT PRIMARY KEY,
    requests       INTEGER NOT NULL DEFAULT 0,
    audio_seconds  REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS jobs (
    id              TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    quota_key       TEXT NOT NULL,
    quota_day       TEXT NOT NULL,
    source_type     TEXT NOT NULL,      -- profile | post | upload
    source_label    TEXT NOT NULL,      -- normalized URL or original file name
    source_ref      TEXT NOT NULL,      -- URL or stored upload path
    max_videos      INTEGER NOT NULL,
    language        TEXT,
    model           TEXT NOT NULL,
    status          TEXT NOT NULL,      -- queued | running | completed | failed | cancelled
    stage           TEXT,
    current_video   INTEGER NOT NULL DEFAULT 0,
    total_videos    INTEGER NOT NULL DEFAULT 0,
    percent         REAL,               -- NULL = not measurable (indeterminate)
    error_code      TEXT,
    message         TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    request_refunded INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    started_at      TEXT,
    finished_at     TEXT
);
-- Hard guarantee: at most one active job per user.
CREATE UNIQUE INDEX IF NOT EXISTS uq_jobs_one_active_per_user
    ON jobs(user_id) WHERE status IN ('queued', 'running');
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);

CREATE TABLE IF NOT EXISTS transcripts (
    id              TEXT PRIMARY KEY,
    job_id          TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    user_id         TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    idx             INTEGER NOT NULL,
    source_label    TEXT NOT NULL,
    language        TEXT,
    duration_s      REAL,
    status          TEXT NOT NULL,      -- completed | failed
    error_code      TEXT,
    text            TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_transcripts_user ON transcripts(user_id, created_at);

-- Optional Instagram connection (official OAuth). One row per user; the access token is
-- stored AES-GCM encrypted and the row is deleted on disconnect or account deletion.
-- Meta data-deletion requests (status page shows the code only; no user identifiers are kept).
CREATE TABLE IF NOT EXISTS ig_deletion_requests (
    code          TEXT PRIMARY KEY,
    status        TEXT NOT NULL,        -- completed | nothing_to_delete
    created_at    TEXT NOT NULL,
    completed_at  TEXT
);

CREATE TABLE IF NOT EXISTS youtube_entitlements (
    user_id          TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    plan             TEXT NOT NULL,            -- monthly | one_time (granted by the owner; payments are not active)
    videos_remaining INTEGER NOT NULL DEFAULT 0,
    period_end       TEXT,
    updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS provider_state (
    provider         TEXT PRIMARY KEY,
    cooldown_until   TEXT,
    failures         INTEGER NOT NULL DEFAULT 0,
    last_request_at  TEXT
);

CREATE TABLE IF NOT EXISTS notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    job_id      TEXT,
    kind        TEXT NOT NULL,
    message     TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    read_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, read_at);

CREATE TABLE IF NOT EXISTS ig_connections (
    user_id       TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    ig_user_id    TEXT NOT NULL,
    username      TEXT NOT NULL,
    account_type  TEXT NOT NULL,
    token_enc     BLOB NOT NULL,
    expires_at    TEXT NOT NULL,
    connected_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS media_exports (
    transcript_id TEXT NOT NULL REFERENCES transcripts(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('mp3','mp4')),
    expires_at TEXT NOT NULL,
    payload BLOB NOT NULL,
    PRIMARY KEY(transcript_id, kind)
);
CREATE INDEX IF NOT EXISTS idx_media_exports_expiry ON media_exports(expires_at);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def iso_us(dt: datetime) -> str:
    """Microsecond precision, for ordering events that can happen within the same second."""
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(settings.db_path, timeout=10, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE takes the write lock up front, so check-then-write sequences
    (quota checks, active-job checks) are atomic across threads and requests."""
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")
    finally:
        conn.close()


def init_db() -> None:
    settings.ensure_dirs()
    with db() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        # Additive migrations for databases created before a column existed.
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
        if "successful_jobs" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN successful_jobs INTEGER NOT NULL DEFAULT 0")
        jcols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)")}
        if "media_exports_requested" not in jcols:
            conn.execute("ALTER TABLE jobs ADD COLUMN media_exports_requested INTEGER NOT NULL DEFAULT 0")
        if "research_rights" not in jcols:
            conn.execute("ALTER TABLE jobs ADD COLUMN research_rights INTEGER NOT NULL DEFAULT 0")
        tcols = {r["name"] for r in conn.execute("PRAGMA table_info(transcripts)")}
        if "media_id" not in tcols:
            conn.execute("ALTER TABLE transcripts ADD COLUMN media_id TEXT")  # Instagram media id (connected accounts)
        if "meta_json" not in tcols:
            conn.execute("ALTER TABLE transcripts ADD COLUMN meta_json TEXT")  # connected-account post metadata (JSON)
        jc = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)")}
        for col, ddl in (("not_before", "TEXT"), ("entries_json", "TEXT"), ("next_index", "INTEGER NOT NULL DEFAULT 0"),
                         ("attempts", "INTEGER NOT NULL DEFAULT 0"), ("authorization", "TEXT")):
            if col not in jc:
                conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {ddl}")
        icols = {r["name"] for r in conn.execute("PRAGMA table_info(ig_connections)")}
        for col, ddl in (("provider", "TEXT NOT NULL DEFAULT 'instagram_login'"), ("meta_user_id", "TEXT"),
                         ("client_business_id", "TEXT"), ("accounts_json", "TEXT")):
            if col not in icols:
                conn.execute(f"ALTER TABLE ig_connections ADD COLUMN {col} {ddl}")
        scols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}
        if "admin_verified_at" not in scols:
            conn.execute("ALTER TABLE sessions ADD COLUMN admin_verified_at TEXT")
