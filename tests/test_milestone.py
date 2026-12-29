"""Owner notification for every 100 eligible ILIE research records (existing ilie_milestone mechanism),
now evaluated automatically after jobs. SMTP is faked; nothing is sent."""
import base64
import smtplib

import pytest

from app import ilie_milestone, jobs, research
from app.config import settings
from app.db import db
from conftest import sign_in

OWNER = "owner@example.org"


class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def starttls(self, context=None): pass
    def login(self, u, p): pass
    def send_message(self, msg): FakeSMTP.sent.append(msg)


@pytest.fixture
def program(client, monkeypatch, tmp_path):
    FakeSMTP.sent = []
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(settings, "research_program_enabled", True)
    monkeypatch.setattr(settings, "research_collection_enabled", True)
    monkeypatch.setattr(settings, "research_encryption_key", base64.urlsafe_b64encode(b"k" * 32).decode())
    monkeypatch.setattr(settings, "research_dir", tmp_path / "research")
    monkeypatch.setattr(settings, "research_enabled_categories", ("ilie_education_insights",))
    monkeypatch.setattr(settings, "research_max_records_per_participant", 1000)
    sign_in(client, "participant@example.com")        # dev outbox (before SMTP is configured)
    assert client.post("/api/research/consent", json={"decision": "granted", "categories": ["ilie_education_insights"]}).status_code == 200
    monkeypatch.setattr(settings, "smtp_host", "smtp.test")
    monkeypatch.setattr(settings, "smtp_starttls", True)
    monkeypatch.setenv("OWNER_TRANSCRIPTION_EMAIL", OWNER)
    with db() as c:
        return c.execute("SELECT id FROM users").fetchone()[0]


def add(uid, start, n):
    for i in range(start, start + n):
        rid = research.record(uid, "ilie_education_insights", {"record": {"schema_version": "3.0", "engine": "ILIE", "platform": "upload"}},
                              job_created_at="2999-01-01T00:00:00+00:00", event_key=f"job{i}:1")
        assert rid, i


def test_notification_every_100_records_once_per_milestone(program):
    uid = program
    add(uid, 0, 99)
    assert ilie_milestone.status()["eligible_records"] == 99 and ilie_milestone.notify() == "NO_MILESTONE"
    add(uid, 99, 1)
    assert ilie_milestone.status()["ready"] is True
    assert ilie_milestone.notify() == "MILESTONE_SENT" and len(FakeSMTP.sent) == 1
    msg = FakeSMTP.sent[0]
    assert msg["To"] == OWNER and "100 eligible ILIE records" in msg.get_content()
    assert "ilie" not in msg.get_content().lower().replace("ilie records", "").replace("ilie archive", "")   # counts only
    assert ilie_milestone.notify() == "ALREADY_NOTIFIED" and len(FakeSMTP.sent) == 1            # not repeated
    add(uid, 100, 100)
    assert ilie_milestone.status()["milestone"] == 2
    assert ilie_milestone.notify() == "MILESTONE_SENT" and len(FakeSMTP.sent) == 2             # next 100
    assert "200 eligible" in FakeSMTP.sent[1].get_content()


def test_jobs_trigger_the_check_automatically(program):
    uid = program
    add(uid, 0, 100)
    assert jobs.milestone_check() == "MILESTONE_SENT" and len(FakeSMTP.sent) == 1
    assert jobs.milestone_check() == "NO_MILESTONE"        # already sent for this 100: not even re-read


def test_worker_runs_the_check_after_each_job(client, program, monkeypatch):
    import threading
    from conftest import submit_link
    from app import instagram
    called = threading.Event()
    monkeypatch.setattr(jobs, "milestone_check", lambda: called.set())

    def download(entry, dest, max_bytes, on_progress, should_cancel, **kw):
        p = dest / "media.mp4"; p.write_bytes(b"x"); return p
    monkeypatch.setattr(instagram, "download_media", download)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 5.0)
    assert submit_link(client).status_code == 200            # the participant is still signed in
    jobs.worker.run_once()
    assert called.wait(5)


def test_no_notification_without_smtp_or_owner_email(program, monkeypatch):
    add(program, 0, 100)
    monkeypatch.setattr(settings, "smtp_host", "")
    assert ilie_milestone.notify() == "SMTP_NOT_CONFIGURED"
    monkeypatch.setattr(settings, "smtp_host", "smtp.test")
    monkeypatch.delenv("OWNER_TRANSCRIPTION_EMAIL")
    assert ilie_milestone.notify() == "OWNER_EMAIL_NOT_CONFIGURED"
    assert FakeSMTP.sent == []


def test_check_reads_nothing_below_the_threshold(program, monkeypatch):
    add(program, 0, 5)
    called = []
    monkeypatch.setattr(ilie_milestone, "notify", lambda: called.append(1) or "X")
    assert jobs.milestone_check() == "NO_MILESTONE" and called == []         # 5 files: no decryption, no notify
    add(program, 5, 95)
    assert jobs.milestone_check() == "X" and called == [1]                    # 100 files: the real check runs
