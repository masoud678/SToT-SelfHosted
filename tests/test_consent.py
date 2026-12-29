"""Mandatory terms (backend enforcement), optional telemetry, withdrawal, research default-off."""
import json

from app import jobs
from app.auth import TELEMETRY_NOTICE_VERSION
from app.config import settings
from app.db import db
from conftest import sign_in, submit_link


def _telemetry_lines():
    lines = []
    for f in settings.telemetry_dir.glob("*.jsonl"):
        lines += [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x]
    return lines


def _fake_instagram(monkeypatch):
    from app import instagram

    def download(entry, dest, max_bytes, on_progress, should_cancel, **kw):
        on_progress(50.0)
        p = dest / "media.mp4"
        p.write_bytes(b"x")
        return p

    monkeypatch.setattr(instagram, "download_media", download)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 20.0)


def test_outdated_terms_block_jobs_on_backend(client, user):
    with db() as conn:
        conn.execute("UPDATE users SET terms_version='old'")
    r = submit_link(client)
    assert r.status_code == 403 and r.json()["error"] == "terms_required"
    assert client.get("/api/me").json()["quota"]["requests_remaining"] == 5  # not charged
    assert client.post("/api/consent/terms", json={"accept_terms": False}).status_code == 400
    assert client.post("/api/consent/terms", json={"accept_terms": True}).status_code == 200
    assert submit_link(client).status_code == 200


def test_signed_out_cannot_submit(client):
    r = submit_link(client)
    assert r.status_code == 401 and r.json()["error"] == "not_signed_in"


def test_telemetry_off_by_default_writes_nothing(client, user, monkeypatch):
    _fake_instagram(monkeypatch)
    submit_link(client)
    jobs.worker.run_once()
    assert _telemetry_lines() == []


def test_telemetry_opt_in_records_only_allowed_fields(client, monkeypatch):
    sign_in(client, telemetry=True)
    _fake_instagram(monkeypatch)
    url = "https://www.instagram.com/reel/SECRETcode1/"
    submit_link(client, url)
    jobs.worker.run_once()
    lines = _telemetry_lines()
    assert len(lines) == 1
    ev = lines[0]
    assert set(ev) == {"schema", "event_id", "hour", "app_version", "event", "model", "detected_language",
                       "audio_duration_s", "processing_duration_s", "outcome", "error_code", "source_type"}
    assert ev["outcome"] == "success" and ev["model"] == "base" and ev["audio_duration_s"] == 20
    raw = json.dumps(lines)
    with db() as conn:
        uid = conn.execute("SELECT id FROM users").fetchone()["id"]
    for secret in ("SECRETcode1", "instagram", "user@example.com", uid, "hello transcript"):
        assert secret not in raw


def test_withdrawal_stops_collection(client, monkeypatch):
    sign_in(client, telemetry=True)
    _fake_instagram(monkeypatch)
    assert client.post("/api/settings/telemetry", json={"enabled": False}).json() == {"telemetry_consent": False}
    submit_link(client)
    jobs.worker.run_once()
    assert _telemetry_lines() == []
    with db() as conn:
        ev = conn.execute("SELECT kind, value, version FROM consent_events WHERE kind='telemetry' ORDER BY id").fetchall()
    assert [(e["kind"], e["value"]) for e in ev] == [("telemetry", 1), ("telemetry", 0)]
    assert ev[0]["version"] == TELEMETRY_NOTICE_VERSION


def test_unchecked_optional_box_does_not_revoke_existing_consent(client):
    settings.email_resend_cooldown_s = 0
    sign_in(client, "x@example.com", telemetry=True)
    client.post("/api/auth/logout")
    sign_in(client, "x@example.com", telemetry=False)
    assert client.get("/api/me").json()["user"]["telemetry_consent"] is True


def test_research_program_off_by_default(client, user):
    """Mission 03.2: the research popup and collection stay off unless the owner enables them."""
    me = client.get("/api/me").json()
    assert me["research_program_enabled"] is False and me["research_prompt_due"] is False
    st = client.get("/api/research").json()
    assert st["program_enabled"] is False and st["collection_enabled"] is False
    r = client.post("/api/research/consent", json={"decision": "granted", "categories": ["detected_language"]})
    assert r.status_code == 403 and r.json()["error"] == "program_disabled"
