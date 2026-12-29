"""Jobs, real progress, cancel, quotas (incl. concurrency), uploads, TXT, isolation, deletion, cleanup."""
import threading

import pytest
from fastapi.testclient import TestClient

from app import instagram, jobs, quota
from app.config import settings
from app.db import db
from app.instagram import MediaEntry, RetrievalError
from conftest import make_video, sign_in, submit_link, job

PROFILE = "https://www.instagram.com/somecreator/"


@pytest.fixture
def fake_ig(monkeypatch):
    """Fake Instagram: profile lists N posts; downloads write a small file and report progress."""
    calls = {"profile_entries": 3, "progress": [], "dirs": []}

    def list_media(link, max_videos):
        if link.kind == "post":
            return [MediaEntry(link.url, link.url.replace("https://www.", ""))]
        n = min(calls["profile_entries"], max_videos)
        return [MediaEntry(f"https://www.instagram.com/p/POST{i}abc/", f"instagram.com/p/POST{i}abc/") for i in range(1, n + 1)]

    def download(entry, dest, max_bytes, on_progress, should_cancel, **kw):
        calls["dirs"].append(dest)
        on_progress(50.0)
        p = dest / "media.mp4"
        p.write_bytes(b"x" * 100)
        return p

    monkeypatch.setattr(instagram, "list_media", list_media)
    monkeypatch.setattr(instagram, "download_media", download)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: None)
    return calls


def remaining(client):
    return client.get("/api/me").json()["quota"]


# ------------------------------------------------------------------ happy path + progress

def test_profile_job_progress_and_txt(client, user, fake_ig, engine):
    stages = []
    orig = jobs._update

    def spy(job_id, **f):
        if "stage" in f:
            stages.append((f["stage"], f.get("percent")))
        orig(job_id, **f)

    jobs._update = spy
    try:
        r = submit_link(client, PROFILE, max_videos=2)
        assert r.status_code == 200
        j = r.json()["job"]
        assert j["status"] == "queued" and j["queue_position"] == 0
        jobs.worker.run_once()
    finally:
        jobs._update = orig
    j = job(client, j["id"])
    assert j["status"] == "completed" and j["total_videos"] == 2 and j["current_video"] == 2 and j["percent"] == 100
    assert j["message"] == "Completed 2 of 2 posts."
    names = [s for s, _ in stages]
    for s in ("Retrieving media", "Extracting audio", "Transcribing", "Preparing TXT", "Completed"):
        assert s in names
    # Indeterminate stages carry no fabricated percentage.
    assert all(p is None for s, p in stages if s in ("Retrieving media", "Extracting audio", "Preparing TXT"))
    assert engine.progress == [25.0, 50.0, 75.0, 100.0] * 2

    t = j["transcripts"]
    assert [x["status"] for x in t] == ["completed", "completed"]
    one = client.get(f"/api/transcripts/{t[0]['id']}/txt")
    assert one.status_code == 200 and one.headers["content-type"].startswith("text/plain")
    assert "attachment" in one.headers["content-disposition"] and one.headers["content-disposition"].endswith('.txt"')
    assert one.text == "سلام hello transcript (base)"          # original language preserved, unchanged
    allr = client.get(f"/api/jobs/{j['id']}/txt")
    assert allr.text.count("===== Video") == 2 and allr.text.count("سلام hello transcript") == 2
    assert remaining(client)["requests_remaining"] == 4
    assert remaining(client)["audio_seconds_remaining"] == pytest.approx(30 * 60 - 40)


def test_post_link_ignores_max_videos(client, user, fake_ig):
    r = submit_link(client, "https://www.instagram.com/reel/ABCdef123/", max_videos=10)
    jobs.worker.run_once()
    assert job(client, r.json()["job"]["id"])["total_videos"] == 1


def test_temp_files_cleaned(client, user, fake_ig):
    r = submit_link(client, PROFILE, max_videos=3)
    jobs.worker.run_once()
    assert fake_ig["dirs"] and not any(d.exists() for d in fake_ig["dirs"])
    assert not jobs.job_dir(r.json()["job"]["id"]).exists()


# ------------------------------------------------------------------ quotas

def test_daily_request_limit(client, user, fake_ig):
    for _ in range(5):
        assert submit_link(client).status_code == 200
        jobs.worker.run_once()
    r = submit_link(client)
    assert r.status_code == 429 and r.json()["error"] == "daily_request_limit"
    assert remaining(client)["requests_remaining"] == 0


def test_invalid_url_not_charged(client, user):
    for url in ("https://youtube.com/watch?v=x", "https://www.instagram.com/stories/a/1/", "nonsense"):
        r = submit_link(client, url)
        assert r.status_code == 400
    assert remaining(client)["requests_remaining"] == 5


def test_premium_model_rejected(client, user):
    for m in ("large-v3", "large-v3-turbo", "tiny"):
        r = client.post("/api/jobs", data={"mode": "link", "url": PROFILE, "model": m, "max_videos": "1"})
        assert r.status_code == 400 and r.json()["error"] == "model_unavailable"
    models = {m["id"]: m for m in client.get("/api/config").json()["models"]}
    assert models["base"]["enabled"] and models["base"]["default"]
    assert not models["large-v3"]["enabled"] and models["large-v3"]["badge"] == "Coming Soon"
    assert not models["large-v3-turbo"]["enabled"]


def test_premium_cannot_be_enabled_by_env(monkeypatch):
    from app import transcriber
    monkeypatch.setattr(settings, "enabled_models", ("base", "large-v3"))
    assert transcriber.model_enabled("large-v3") is False


def test_max_videos_bounds(client, user):
    assert submit_link(client, PROFILE, max_videos=51).json()["error"] == "invalid_max_videos"     # hard cap is 50
    assert submit_link(client, PROFILE, max_videos=0).json()["error"] == "invalid_max_videos"
    r = submit_link(client, PROFILE, max_videos=11)                                                 # valid size, but Premium
    assert r.status_code == 402 and r.json()["error"] == "subscription_required" and r.json()["redirect"] == "/#subscription"
    assert remaining(client)["requests_remaining"] == 5


@pytest.mark.parametrize("err", [
    RetrievalError("private_account", instagram.PRIVATE_MESSAGE),
    RetrievalError("instagram_restricted", instagram.RESTRICTED_MESSAGE),
    RetrievalError("not_found", "nf"),
])
def test_retrieval_failures_refunded(client, user, monkeypatch, err):
    def boom(link, n):
        raise err
    monkeypatch.setattr(instagram, "list_media", boom)
    r = submit_link(client, PROFILE)
    jobs.worker.run_once()
    j = job(client, r.json()["job"]["id"])
    assert j["status"] == "failed" and j["error_code"] == err.code
    if err.code == "private_account":
        assert j["message"] == "This Instagram account is private. We cannot retrieve its content."
    assert remaining(client)["requests_remaining"] == 5


def test_one_active_job_per_user(client, user, fake_ig):
    assert submit_link(client).status_code == 200
    r = submit_link(client)
    assert r.status_code == 409 and r.json()["error"] == "active_job_exists"
    assert remaining(client)["requests_remaining"] == 4


def test_concurrent_submissions_are_atomic(client, user, fake_ig):
    """20 simultaneous submissions from one user: exactly one is accepted and charged."""
    cookies, headers = dict(client.cookies), dict(client.headers)
    results = []
    barrier = threading.Barrier(20)

    def go():
        with TestClient(client.app) as c:
            c.cookies.update(cookies)
            c.headers.update(headers)
            barrier.wait()
            results.append(submit_link(c).status_code)

    threads = [threading.Thread(target=go) for _ in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(200) == 1 and results.count(409) == 19
    assert remaining(client)["requests_remaining"] == 4
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


def test_concurrent_users_respect_daily_limit(client, fake_ig):
    """With 4 requests already used, 10 parallel submissions (after the active job finishes)
    can never push usage past 5."""
    sign_in(client)
    for _ in range(4):
        submit_link(client)
        jobs.worker.run_once()
    cookies, headers = dict(client.cookies), dict(client.headers)
    results = []

    def go():
        with TestClient(client.app) as c:
            c.cookies.update(cookies)
            c.headers.update(headers)
            results.append(submit_link(c).status_code)

    threads = [threading.Thread(target=go) for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(200) == 1
    assert remaining(client)["requests_remaining"] == 0


def test_queue_and_single_worker(client, fake_ig):
    c2 = TestClient(client.app)
    sign_in(client, "a@example.com")
    sign_in(c2, "b@example.com")
    j1 = submit_link(client).json()["job"]
    j2 = submit_link(c2).json()["job"]
    assert j1["queue_position"] == 0 and j2["queue_position"] == 1
    jobs.worker.run_once()
    assert job(client, j1["id"])["status"] == "completed"
    assert job(c2, j2["id"])["status"] == "queued" and job(c2, j2["id"])["queue_position"] == 0
    jobs.worker.run_once()
    assert job(c2, j2["id"])["status"] == "completed"


def test_video_too_long_skipped_not_charged(client, user, fake_ig, engine):
    engine.seconds = 11 * 60
    r = submit_link(client)
    jobs.worker.run_once()
    j = job(client, r.json()["job"]["id"])
    assert j["status"] == "failed" and j["error_code"] == "video_too_long"
    q = remaining(client)
    assert q["requests_remaining"] == 5 and q["audio_seconds_remaining"] == 30 * 60


def test_daily_audio_limit(client, user, fake_ig, engine):
    settings.profile_max_video_seconds = 600  # isolate the daily audio limit from the 180 s profile rule
    engine.seconds = 9 * 60  # 3 videos = 27 min, 4th would exceed 30
    fake_ig["profile_entries"] = 4
    r = submit_link(client, PROFILE, max_videos=4)
    jobs.worker.run_once()
    j = job(client, r.json()["job"]["id"])
    assert [t["status"] for t in j["transcripts"]] == ["completed"] * 3 + ["failed"]
    assert j["transcripts"][3]["error_code"] == "daily_audio_limit"
    assert remaining(client)["audio_seconds_remaining"] == pytest.approx(3 * 60)


def test_global_daily_limit(client, user, fake_ig):
    settings.global_max_requests_per_day = 0
    r = submit_link(client)
    assert r.status_code == 503 and r.json()["error"] == "global_daily_limit"


def test_emergency_stop(client, user, fake_ig):
    (settings.data_dir / "EMERGENCY_STOP").write_text("1")
    r = submit_link(client)
    assert r.status_code == 503 and r.json()["reason"] == "emergency_stop"
    assert remaining(client)["requests_remaining"] == 5


def test_worker_pauses_when_resources_low(client, user, fake_ig):
    r = submit_link(client)
    settings.min_free_disk_mb = 10 ** 9
    assert jobs.worker.run_once() is False
    assert job(client, r.json()["job"]["id"])["status"] == "queued"
    settings.min_free_disk_mb = 0
    assert jobs.worker.run_once() is True


def test_reset_schedule(monkeypatch):
    from datetime import datetime, timezone
    t = datetime(2026, 12, 9, 23, 30, tzinfo=timezone.utc)
    assert quota.current_day(t) == "2026-12-09"
    assert quota.next_reset(t).isoformat() == "2026-12-10T00:00:00+00:00"
    monkeypatch.setattr(settings, "reset_timezone", "America/Vancouver")
    monkeypatch.setattr(settings, "reset_hour", 3)
    assert quota.current_day(t) == "2026-12-09"  # 15:30 Vancouver
    nr = quota.next_reset(t)  # offset comes from tzdata (BC may observe permanent UTC-7)
    assert (nr.date().isoformat(), nr.hour, nr.minute) == ("2026-12-10", 3, 0)
    assert str(nr.tzinfo) == "America/Vancouver"


# ------------------------------------------------------------------ cancel

def test_cancel_queued_refunds(client, user, fake_ig):
    j = submit_link(client).json()["job"]
    assert client.post(f"/api/jobs/{j['id']}/cancel").status_code == 200
    assert job(client, j["id"])["status"] == "cancelled"
    assert remaining(client)["requests_remaining"] == 5
    assert jobs.worker.run_once() is False


def test_cancel_running(client, user, fake_ig, engine):
    j = submit_link(client, PROFILE, max_videos=3).json()["job"]

    def on_segment(i):
        if i == 2:
            with db() as conn:
                conn.execute("UPDATE jobs SET cancel_requested=1")

    engine.on_segment = on_segment
    jobs.worker.run_once()
    j = job(client, j["id"])
    assert j["status"] == "cancelled" and j["transcripts"] == []
    q = remaining(client)
    assert q["requests_remaining"] == 4                      # mid-run cancel keeps the request
    assert q["audio_seconds_remaining"] == 30 * 60           # unfinished audio released
    assert not jobs.job_dir(j["id"]).exists()


def test_cannot_cancel_others_job(client, fake_ig):
    sign_in(client, "a@example.com")
    j = submit_link(client).json()["job"]
    other = TestClient(client.app)
    sign_in(other, "b@example.com")
    assert other.post(f"/api/jobs/{j['id']}/cancel").status_code == 404
    assert job(client, j["id"])["status"] == "queued"


# ------------------------------------------------------------------ uploads

def test_upload_flow(client, user, tmp_path):
    video = make_video(tmp_path / "clip.mp4", seconds=2)
    with video.open("rb") as fh:
        r = client.post("/api/jobs", data={"mode": "upload", "language": "en", "model": "base"},
                        files={"file": ("clip.mp4", fh, "video/mp4")})
    assert r.status_code == 200, r.text
    jid = r.json()["job"]["id"]
    assert (jobs.job_dir(jid)).exists()
    jobs.worker.run_once()
    j = job(client, jid)
    assert j["status"] == "completed" and j["source_label"] == "clip.mp4"
    assert not jobs.job_dir(jid).exists()                    # upload deleted after processing


def test_upload_size_limit_not_charged(client, user, tmp_path):
    settings.max_upload_mb = 1
    big = tmp_path / "big.mp4"
    big.write_bytes(b"\0" * (int(1.5 * 1_048_576)))
    with big.open("rb") as fh:
        r = client.post("/api/jobs", data={"mode": "upload", "model": "base"}, files={"file": ("big.mp4", fh, "video/mp4")})
    assert r.status_code == 413 and r.json()["error"] == "file_too_large"
    assert remaining(client)["requests_remaining"] == 5
    assert not any(settings.tmp_dir.iterdir())


def test_upload_rejections_not_charged(client, user, tmp_path):
    bad = tmp_path / "notes.txt"
    bad.write_text("hello")
    with bad.open("rb") as fh:
        assert client.post("/api/jobs", data={"mode": "upload"}, files={"file": ("notes.txt", fh)}).json()["error"] == "unsupported_file"
    fake = tmp_path / "fake.mp4"
    fake.write_bytes(b"not a video")
    with fake.open("rb") as fh:
        assert client.post("/api/jobs", data={"mode": "upload"}, files={"file": ("fake.mp4", fh)}).json()["error"] == "no_audio"
    silent = make_video(tmp_path / "silent.mp4", seconds=1, audio=False)
    with silent.open("rb") as fh:
        assert client.post("/api/jobs", data={"mode": "upload"}, files={"file": ("silent.mp4", fh)}).json()["error"] == "no_audio"
    settings.max_video_minutes = 0
    long = make_video(tmp_path / "long.mp4", seconds=2)
    with long.open("rb") as fh:
        assert client.post("/api/jobs", data={"mode": "upload"}, files={"file": ("long.mp4", fh)}).json()["error"] == "video_too_long"
    assert remaining(client)["requests_remaining"] == 5
    assert not any(settings.tmp_dir.iterdir())


# ------------------------------------------------------------------ isolation & deletion

def test_user_data_isolation(client, fake_ig):
    sign_in(client, "a@example.com")
    j = submit_link(client).json()["job"]
    jobs.worker.run_once()
    tid = job(client, j["id"])["transcripts"][0]["id"]
    other = TestClient(client.app)
    sign_in(other, "b@example.com")
    for path in (f"/api/jobs/{j['id']}", f"/api/jobs/{j['id']}/txt", f"/api/transcripts/{tid}", f"/api/transcripts/{tid}/txt"):
        assert other.get(path).status_code == 404, path
    assert other.delete(f"/api/transcripts/{tid}").status_code == 404
    assert other.get("/api/history").json()["items"] == []
    assert len(client.get("/api/history").json()["items"]) == 1


def test_history_search_and_delete(client, user, fake_ig):
    submit_link(client, "https://www.instagram.com/reel/FINDme123/")
    jobs.worker.run_once()
    assert len(client.get("/api/history?q=FINDme").json()["items"]) == 1
    assert client.get("/api/history?q=zzz").json()["items"] == []
    tid = client.get("/api/history").json()["items"][0]["id"]
    assert client.delete(f"/api/transcripts/{tid}").status_code == 200
    assert client.get("/api/history").json()["items"] == []


def test_account_deletion(client, fake_ig):
    sign_in(client, "a@example.com", telemetry=True)
    submit_link(client)
    jobs.worker.run_once()
    j2 = submit_link(client).json()["job"]                   # a queued job is cancelled by deletion
    assert client.post("/api/account/delete", json={"confirm": "nope"}).status_code == 400
    assert client.post("/api/account/delete", json={"confirm": "DELETE"}).json() == {"deleted": True}
    assert client.get("/api/me").json()["signed_in"] is False
    with db() as conn:
        for table in ("users", "sessions", "jobs", "transcripts", "consent_events", "email_tokens"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
    assert not jobs.job_dir(j2["id"]).exists()
    # Same-day re-registration does not reset the quota (2 used: 1 completed, 1 refunded on cancel).
    sign_in(client, "a@example.com")
    assert remaining(client)["requests_remaining"] == 4


def test_recovery_after_restart(client, user, fake_ig):
    j = submit_link(client).json()["job"]
    with db() as conn:
        conn.execute("UPDATE jobs SET status='running'")
    stray = settings.tmp_dir / "orphan"
    stray.mkdir(parents=True)
    jobs.recover_after_restart()
    jj = job(client, j["id"])
    assert jj["status"] == "failed" and jj["error_code"] == "server_restart"
    assert remaining(client)["requests_remaining"] == 5 and not stray.exists()


def test_retention_cleanup(client, user, fake_ig):
    submit_link(client)
    jobs.worker.run_once()
    with db() as conn:
        conn.execute("UPDATE jobs SET created_at='2000-01-01T00:00:00+00:00'")
    jobs.maintenance()
    assert client.get("/api/history").json()["items"] == []


@pytest.mark.parametrize("field,value,reason", [
    ("min_free_disk_mb", 10 ** 9, "low_disk"),
    ("min_free_ram_mb", 10 ** 9, "low_memory"),
    ("max_cpu_percent", -1, "high_cpu"),
])
def test_resource_guard_rejects_new_jobs(client, user, field, value, reason):
    setattr(settings, field, value)
    r = submit_link(client)
    assert r.status_code == 503 and r.json()["reason"] == reason
    assert remaining(client)["requests_remaining"] == 5


def test_upload_rejected_before_body_when_signed_out(client, tmp_path):
    video = make_video(tmp_path / "clip.mp4", seconds=1)
    with video.open("rb") as fh:
        r = client.post("/api/jobs", data={"mode": "upload"}, files={"file": ("clip.mp4", fh, "video/mp4")})
    assert r.status_code == 401
    assert not settings.tmp_dir.exists() or not any(settings.tmp_dir.iterdir())


def test_chunked_upload_without_content_length_is_capped(client, user):
    settings.max_upload_mb = 1
    boundary = "XyZ"

    def body():
        yield (f"--{boundary}\r\nContent-Disposition: form-data; name=\"mode\"\r\n\r\nupload\r\n"
               f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"big.mp4\"\r\n"
               "Content-Type: video/mp4\r\n\r\n").encode()
        for _ in range(4):
            yield b"\0" * 1_048_576
        yield f"\r\n--{boundary}--\r\n".encode()

    r = client.post("/api/jobs", content=body(), headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    assert r.status_code == 413 and r.json()["error"] == "file_too_large"
    assert remaining(client)["requests_remaining"] == 5


def test_private_midway_keeps_completed_videos(client, user, fake_ig, monkeypatch):
    fake_ig["profile_entries"] = 3
    orig = instagram.download_media

    def download(entry, dest, max_bytes, on_progress, should_cancel, **kw):
        if "POST2" in entry.url:
            raise RetrievalError("private_account", instagram.PRIVATE_MESSAGE)
        return orig(entry, dest, max_bytes, on_progress, should_cancel)

    monkeypatch.setattr(instagram, "download_media", download)
    j = submit_link(client, PROFILE, max_videos=3).json()["job"]
    jobs.worker.run_once()
    j = job(client, j["id"])
    assert j["status"] == "completed" and j["error_code"] == "private_account"
    assert [t["status"] for t in j["transcripts"]] == ["completed", "failed"]
    assert remaining(client)["requests_remaining"] == 4


def test_worker_never_leaves_job_running(client, user, fake_ig, monkeypatch):
    def explode(job_id):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(jobs, "process_job", explode)
    j = submit_link(client).json()["job"]
    assert jobs.worker.run_once() is True
    jj = job(client, j["id"])
    assert jj["status"] == "failed" and jj["error_code"] == "internal_error"
    assert remaining(client)["requests_remaining"] == 5
    assert submit_link(client).status_code == 200            # user is not locked out


def test_temp_dir_threshold_independent_of_data_dir(monkeypatch):
    """A small temp filesystem (Docker tmpfs) must not block jobs if it can hold one upload."""
    import shutil as sh
    from collections import namedtuple
    import tempfile
    Usage = namedtuple("Usage", "total used free")
    tmp = tempfile.gettempdir()
    monkeypatch.setattr(settings, "min_free_disk_mb", 1024)
    monkeypatch.setattr(sh, "disk_usage", lambda p: Usage(1, 0, (600 if str(p) == tmp else 50_000) * 1_048_576))
    assert quota.resource_problem() is None
    monkeypatch.setattr(sh, "disk_usage", lambda p: Usage(1, 0, (60 if str(p) == tmp else 50_000) * 1_048_576))
    assert quota.resource_problem() == "low_disk"
