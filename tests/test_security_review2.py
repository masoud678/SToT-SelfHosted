"""Regression tests for the second independent security review (2026-12-09)."""
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from app import instagram, jobs, quota
from app.config import settings
from app.db import db
from app.errors import RetrievalError
from app.security import RateLimiter, client_ip
from app.transcriber import transcriber
from conftest import ROOT, make_video, sign_in, submit_link, job


def test_decode_is_capped_by_samples_not_container_duration(tmp_path, monkeypatch):
    """HIGH: a file whose container lies about (or omits) its duration must not be
    decoded past the per-video limit."""
    video = make_video(tmp_path / "v.mp4", seconds=3)
    monkeypatch.setattr(settings, "max_video_minutes", 0)   # cap = 0 samples
    with pytest.raises(RetrievalError) as exc:
        transcriber.decode(video)
    assert exc.value.code == "video_too_long"


def test_decode_without_audio_stream_is_a_clean_error(tmp_path):
    silent = make_video(tmp_path / "s.mp4", seconds=1, audio=False)
    with pytest.raises(RetrievalError) as exc:
        transcriber.decode(silent)
    assert exc.value.code == "no_audio"


def test_job_with_lying_duration_fails_cleanly(client, user, tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ENGINE", transcriber)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: None)  # container gives no duration
    video = make_video(tmp_path / "v.mp4", seconds=2)
    with video.open("rb") as fh:
        jid = client.post("/api/jobs", data={"mode": "upload"}, files={"file": ("v.mp4", fh)}).json()["job"]["id"]
    monkeypatch.setattr(settings, "max_video_minutes", 0)
    jobs.worker.run_once()
    j = job(client, jid)
    assert j["status"] == "failed" and j["error_code"] == "video_too_long"
    assert client.get("/api/me").json()["quota"]["requests_remaining"] == 5


@pytest.mark.parametrize("path", ["/api/auth/email/verify", "/api/auth/email/start"])
def test_small_json_routes_reject_large_bodies(client, path):
    """MEDIUM: unauthenticated JSON routes must not accept upload-sized bodies."""
    body = json.dumps({"token": "x" * 20_000, "email": "a@b.co", "accept_terms": True})
    r = client.post(path, content=body, headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["error"] == "body_too_large"


def test_small_route_limit_applies_to_chunked_bodies(client):
    def gen():
        yield b'{"token": "'
        for _ in range(10):
            yield b"x" * 4096
        yield b'"}'
    r = client.post("/api/auth/email/verify", content=gen(), headers={"Content-Type": "application/json"})
    assert r.status_code in (400, 413)  # reading stops at the limit either way
    assert r.status_code != 200


def test_rate_limiter_prunes_idle_keys():
    """MEDIUM: memory must not grow forever with unique client keys."""
    rl = RateLimiter()
    for i in range(999):
        rl.hit(f"ip:{i}", 5, 3600)
    for q in rl._hits.values():
        q.clear()                       # simulate the windows expiring
    rl.hit("ip:last", 5, 3600)          # 1000th call triggers pruning
    assert len(rl._hits) <= 1


def test_ipv6_grouped_by_64(monkeypatch):
    mk = lambda ip: SimpleNamespace(headers={}, client=SimpleNamespace(host=ip))
    a = client_ip(mk("2001:db8:1:2::1"))
    b = client_ip(mk("2001:db8:1:2:ffff:ffff:ffff:fffe"))
    assert a == b == "2001:db8:1:2::/64"
    assert client_ip(mk("203.0.113.7")) == "203.0.113.7"


def test_quota_checked_before_upload_is_read(client, user):
    """LOW: a user who cannot start a job is refused before the upload is parsed."""
    submit_link(client)                  # active job now exists
    r = client.post("/api/jobs", data={"mode": "upload"}, files={"file": ("v.mp4", b"\0" * 1000)})
    assert r.status_code == 409 and r.json()["error"] == "active_job_exists"
    assert not any(p.name.startswith("staging-") for p in settings.tmp_dir.iterdir())


def test_restart_recovery_keeps_partial_results(client, user, monkeypatch):
    """LOW: interrupted jobs that delivered transcripts are 'completed', and stay charged."""
    j = submit_link(client).json()["job"]
    jobs._save_transcript({"id": j["id"], "user_id": _uid()}, 1, "x", "completed",
                          text="t", language="en", duration=1.0)
    with db() as conn:
        conn.execute("UPDATE jobs SET status='running'")
    jobs.recover_after_restart()
    jj = job(client, j["id"])
    assert jj["status"] == "completed" and jj["error_code"] == "server_restart"
    assert client.get("/api/me").json()["quota"]["requests_remaining"] == 4


def _uid():
    with db() as conn:
        return conn.execute("SELECT id FROM users").fetchone()["id"]


def test_profile_entries_are_revalidated(monkeypatch):
    """LOW (SSRF defence): only Instagram post/reel permalinks and Meta-CDN media URLs returned
    by the Graph API are used."""
    from app import meta_graph
    monkeypatch.setattr(meta_graph, "list_recent", lambda u, n: [
        {"media_type": "VIDEO", "permalink": "http://169.254.169.254/latest/", "media_url": None, "timestamp": ""},
        {"media_type": "VIDEO", "permalink": "https://evil.example/p/ABCDEF/", "media_url": None, "timestamp": ""},
        {"media_type": "VIDEO", "permalink": "https://www.instagram.com/accounts/login/", "media_url": None, "timestamp": ""},
        {"media_type": "VIDEO", "permalink": "https://www.instagram.com/p/GoodCode1/",
         "media_url": "http://169.254.169.254/x.mp4", "timestamp": ""},
        {"media_type": "VIDEO", "permalink": "https://www.instagram.com/reel/GoodCode2/",
         "media_url": "https://scontent-sea5-1.cdninstagram.com/v/x.mp4", "timestamp": ""},
    ])
    entries = instagram.list_media(instagram.classify("https://www.instagram.com/someone/"), 10)
    assert [e.url for e in entries] == ["https://www.instagram.com/p/GoodCode1/", "https://www.instagram.com/reel/GoodCode2/"]
    assert entries[0].media_url is None                     # non-CDN media_url dropped
    assert entries[1].media_url.startswith("https://scontent-sea5-1.cdninstagram.com/")


def test_https_base_url_refuses_development_mode(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app
    monkeypatch.setattr(settings, "base_url", "https://instatranscribe.example")
    monkeypatch.setattr(settings, "env", "development")
    with pytest.raises(RuntimeError):
        with TestClient(create_app(start_worker=False)):
            pass


def test_account_deletion_purges_dev_outbox(client):
    sign_in(client, "gone@example.com")
    assert list(settings.outbox_dir.glob("*.eml"))
    client.post("/api/account/delete", json={"confirm": "DELETE"})
    assert not [f for f in settings.outbox_dir.glob("*.eml") if "gone@example.com" in f.read_text()]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_legal_renderer_rejects_protocol_relative_links():
    js = (ROOT / "static/js/legal.js").read_text(encoding="utf-8")
    # Extract the inline() function and run it on hostile input.
    start = js.index("function esc(")
    end = js.index("function slug(")
    script = js[start:end] + """
      console.log(JSON.stringify([
        inline('[x](//evil.example/a)'),
        inline('[x](javascript:alert(1))'),
        inline('[x](https://ok.example/" onmouseover="alert(1))'),
        inline('[x](/legal)')
      ]));"""
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert "href" not in out[0] and "href" not in out[1]
    assert "onmouseover=\"" not in out[2]
    assert 'href="/legal"' in out[3]
