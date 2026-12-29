"""Mission 03.2 — research participation: prompt rules, consent, category gating, isolation,
withdrawal, deletion. Uses the fake transcription engine (logic tests)."""
import base64
import json

import pytest

from app.config import RESEARCH_POLICY_VERSION

from app import instagram, jobs, research
from app.config import settings
from app.db import db
from conftest import make_video, sign_in, submit_link, job

KEY = base64.urlsafe_b64encode(b"k" * 32).decode()
ALL = ["request_inputs", "instagram_url", "detected_language", "transcript_text", "model_performance"]


@pytest.fixture
def program(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "research_program_enabled", True)
    monkeypatch.setattr(settings, "research_collection_enabled", True)
    monkeypatch.setattr(settings, "research_encryption_key", KEY)
    monkeypatch.setattr(settings, "research_dir", tmp_path / "research")


@pytest.fixture
def ig(monkeypatch):
    def download(entry, dest, max_bytes, on_progress, should_cancel, **kw):
        p = dest / "media.mp4"
        p.write_bytes(b"x")
        return p
    monkeypatch.setattr(instagram, "download_media", download)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 20.0)


def run_jobs(client, n, url="https://www.instagram.com/reel/ABCdef123/"):
    ids = []
    for _ in range(n):
        r = submit_link(client, url)
        assert r.status_code == 200, r.text
        jobs.worker.run_once()
        ids.append(r.json()["job"]["id"])
    return ids


def upload(client, tmp_path):
    v = make_video(tmp_path / "own.mp4", seconds=1)
    with v.open("rb") as fh:
        jid = client.post("/api/jobs", data={"mode": "upload"}, files={"file": ("own.mp4", fh)}).json()["job"]["id"]
    jobs.worker.run_once()
    return jid


def files(path):
    return sorted(path.rglob("*.rec")) if path.exists() else []


# ------------------------------------------------------------------ prompt rules

def test_prompt_after_third_success_only_once(client, user, program, ig):
    run_jobs(client, 2)
    assert client.get("/api/me").json()["research_prompt_due"] is False      # not premature
    run_jobs(client, 1)
    assert client.get("/api/me").json()["research_prompt_due"] is True
    assert client.post("/api/research/prompt-shown").json() == {"ok": True}
    assert client.get("/api/me").json()["research_prompt_due"] is False      # once per account
    assert client.post("/api/research/prompt-shown").json() == {"ok": False}
    run_jobs(client, 1)
    assert client.get("/api/me").json()["research_prompt_due"] is False


def test_failed_jobs_do_not_count(client, user, program, monkeypatch):
    def boom(entry, dest, *a):
        raise instagram.RetrievalError("instagram_restricted", "x")
    monkeypatch.setattr(instagram, "download_media", boom)
    run_jobs(client, 3)
    assert client.get("/api/me").json()["research_prompt_due"] is False


def test_prompt_not_shown_when_program_disabled(client, user, ig):
    run_jobs(client, 3)
    assert client.get("/api/me").json()["research_prompt_due"] is False


def test_dismiss_is_not_consent_and_never_asks_again(client, user, program, ig):
    run_jobs(client, 3)
    client.post("/api/research/prompt-shown")
    st = client.post("/api/research/consent", json={"decision": "dismissed"}).json()
    assert st["consent"]["status"] == "dismissed" and st["consent"]["categories"] == []
    assert st["prompt_due"] is False
    run_jobs(client, 1)
    assert files(settings.research_dir) == []


# ------------------------------------------------------------------ consent recording

def test_acceptance_recorded(client, user, program):
    st = client.post("/api/research/consent", json={"decision": "granted",
                                                     "categories": ["detected_language", "model_performance"]}).json()
    c = st["consent"]
    assert c["status"] == "granted" and c["categories"] == ["detected_language", "model_performance"]
    assert c["policy_version"] == RESEARCH_POLICY_VERSION and c["granted_at"] and c["withdrawn_at"] is None
    with db() as conn:
        ev = conn.execute("SELECT kind, version FROM consent_events WHERE kind LIKE 'research:%'").fetchall()
    assert [e["kind"] for e in ev] == ["research:granted:detected_language,model_performance"]


@pytest.mark.parametrize("body,code", [
    ({"decision": "granted", "categories": []}, "no_categories"),
    ({"decision": "granted", "categories": ["transcript_corrections"]}, "category_not_enabled"),   # prepared, not enabled
    ({"decision": "granted", "categories": ["browser_history"]}, "category_not_enabled"),
    ({"decision": "granted", "categories": ["transcript_text"]}, "rights_required"),
    ({"decision": "maybe"}, "invalid_decision"),
])
def test_consent_validation(client, user, program, body, code):
    r = client.post("/api/research/consent", json=body)
    assert r.status_code == 400 and r.json()["error"] == code


def test_decline_does_not_affect_functionality(client, user, program, ig):
    run_jobs(client, 3)
    client.post("/api/research/consent", json={"decision": "declined"})
    q_before = client.get("/api/me").json()["quota"]
    jid = run_jobs(client, 1)[0]
    assert job(client, jid)["status"] == "completed"
    q = client.get("/api/me").json()["quota"]
    assert q["requests_remaining"] == q_before["requests_remaining"] - 1      # same charge as anyone
    assert q["requests_limit"] == 5 and files(settings.research_dir) == []


# ------------------------------------------------------------------ collection gating

def test_no_collection_without_consent(client, user, program, ig, tmp_path):
    run_jobs(client, 2)
    upload(client, tmp_path)
    assert files(settings.research_dir) == []


def test_no_collection_when_collection_flag_off(client, user, program, ig, monkeypatch):
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["detected_language"]})
    monkeypatch.setattr(settings, "research_collection_enabled", False)
    run_jobs(client, 1)
    assert files(settings.research_dir) == []
    assert client.get("/api/research").json()["collection_enabled"] is False


def test_category_specific_consent(client, user, program, ig):
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["detected_language"]})
    run_jobs(client, 1)
    recs = research.read_records(_uid())
    assert [r["category"] for r in recs] == ["detected_language"]
    assert recs[0]["data"] == {"language": "en"}


def test_full_consent_upload_and_instagram(client, user, program, ig, tmp_path):
    client.post("/api/research/consent", json={"decision": "granted", "categories": ALL, "rights_confirmed": True})
    run_jobs(client, 1)                       # Instagram reel
    upload(client, tmp_path)                  # own upload
    recs = research.read_records(_uid())
    cats = sorted(r["category"] for r in recs)
    assert cats.count("transcript_text") == 1  # only the upload: third-party Instagram text never stored
    assert "instagram_url" in cats
    url = [r for r in recs if r["category"] == "instagram_url"][0]["data"]["url"]
    assert url == "https://www.instagram.com/reel/ABCdef123/"
    for r in recs:
        assert set(r) == {"schema", "record_id", "participant", "category", "consent_version", "created", "data"}
        assert r["consent_version"] == RESEARCH_POLICY_VERSION


def test_collection_is_prospective(client, user, program, ig, monkeypatch):
    jid = submit_link(client).json()["job"]["id"]             # created BEFORE consent
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["detected_language"]})
    jobs.worker.run_once()
    assert job(client, jid)["status"] == "completed"
    assert files(settings.research_dir) == []
    run_jobs(client, 1)                                       # after consent
    assert len(files(settings.research_dir)) == 1


def test_withdrawal_stops_collection_immediately(client, user, program, ig):
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["model_performance"]})
    run_jobs(client, 1)
    n = len(files(settings.research_dir))
    st = client.post("/api/research/withdraw").json()
    assert st["consent"]["status"] == "withdrawn" and st["consent"]["withdrawn_at"]
    run_jobs(client, 1)
    assert len(files(settings.research_dir)) == n
    assert client.post("/api/research/withdraw").json()["error"] == "not_participating"


def test_change_categories(client, user, program, ig):
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["detected_language"]})
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["model_performance"]})
    run_jobs(client, 1)
    assert [r["category"] for r in research.read_records(_uid())] == ["model_performance"]


# ------------------------------------------------------------------ storage properties

def test_records_isolated_encrypted_pseudonymous(client, user, program, ig):
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["detected_language"]})
    run_jobs(client, 1)
    f = files(settings.research_dir)[0]
    assert settings.data_dir not in f.parents and settings.research_dir in f.parents
    raw = f.read_bytes()
    uid = _uid()
    for secret in (b"user@example.com", uid.encode(), b"detected", b"language", b'"en"'):
        assert secret not in raw                                  # encrypted at rest
    assert f.parent.name == research.participant_id(uid) != uid   # pseudonymous folder
    with db() as conn:                                            # nothing research-y in the app DB
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not any("record" in t for t in tables)


def test_prohibited_fields_never_stored(client, user, program):
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["request_inputs"]})
    rid = research.record(_uid(), "request_inputs", {"model": "base", "cookie": "s=1", "password": "x",
                                                      "access_token": "t", "email": "a@b.c", "ip": "1.2.3.4"})
    assert rid
    assert research.read_records(_uid())[0]["data"] == {"model": "base"}


def test_duplicates_and_quota(client, user, program, monkeypatch):
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["detected_language"]})
    uid = _uid()
    assert research.record(uid, "detected_language", {"language": "en"})
    assert research.record(uid, "detected_language", {"language": "en"}) is None      # duplicate
    monkeypatch.setattr(settings, "research_max_records_per_participant", 1)
    assert research.record(uid, "detected_language", {"language": "fr"}) is None      # quota


def test_deletion_and_account_deletion(client, user, program, ig):
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["model_performance"]})
    run_jobs(client, 2)   # 1 or 2 records: identical timings are de-duplicated
    n = client.get("/api/research").json()["contributions"]
    assert n in (1, 2)
    r = client.post("/api/research/delete-contributions").json()
    assert r["deleted"] == n and r["contributions"] == 0 and files(settings.research_dir) == []
    run_jobs(client, 1)
    assert len(files(settings.research_dir)) == 1
    client.post("/api/account/delete", json={"confirm": "DELETE"})
    assert files(settings.research_dir) == []


def test_retention_purge(client, user, program, monkeypatch):
    import os
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["detected_language"]})
    research.record(_uid(), "detected_language", {"language": "en"})
    f = files(settings.research_dir)[0]
    os.utime(f, (0, 0))
    assert research.purge_expired() == 1 and files(settings.research_dir) == []


def test_collection_requires_encryption_key(monkeypatch):
    monkeypatch.setattr(settings, "research_collection_enabled", True)
    monkeypatch.setattr(settings, "research_encryption_key", "")
    with pytest.raises(RuntimeError):
        research.check_startup()


def test_feedback_endpoint_prepared_but_category_not_enabled(client, user, program, tmp_path):
    jid = upload(client, tmp_path)
    tid = job(client, jid)["transcripts"][0]["id"]
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["detected_language"]})
    r = client.post("/api/research/feedback", json={"transcript_id": tid, "rating": 5, "corrected_text": "x"})
    assert r.json() == {"stored": []}


def _uid():
    with db() as conn:
        return conn.execute("SELECT id FROM users").fetchone()["id"]
