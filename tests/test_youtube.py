"""YouTube: link rules, Free single videos, Premium channel batches (entitlement, interval, provider cool-down),
exports, notifications, research consent, owner access. YouTube itself is faked: these are LOGIC tests.
A live check against real public videos is in test_real_pipeline.py (LIVE_YOUTUBE=1)."""
import base64
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app import jobs, quota, research, youtube
from app.config import settings
from app.db import db, iso, utcnow
from app.errors import RetrievalError
from app.instagram import LinkError, MediaEntry
from app.main import create_app
from conftest import job, sign_in

VID = "dQw4w9WgXcQ"
CHANNEL = "https://www.youtube.com/@somechannel"


@pytest.fixture
def yt(monkeypatch):
    """YouTube enabled, retrieval faked, no waiting between batch steps unless a test asks for it."""
    monkeypatch.setattr(settings, "youtube_enabled", True)
    monkeypatch.setattr(settings, "youtube_batch_interval_s", 0)
    monkeypatch.setattr(settings, "youtube_min_gap_s", 0)
    st = {"duration": 120.0, "channel": [{"id": f"vid{i:08d}", "title": f"Video {i}", "duration": 100.0} for i in range(1, 13)],
          "fail": {}, "downloads": []}

    def video_info(url):
        return {"id": VID, "title": "Never Gonna", "duration": st["duration"]}

    def list_channel(url, n):
        return st["channel"][:n]

    def download_media(entry, dest, max_bytes, on_progress, should_cancel, **kw):
        vid = entry.url.rsplit("=", 1)[-1]
        st["downloads"].append(vid)
        if st["fail"].get(vid):
            code = st["fail"][vid]
            if code == "once":
                st["fail"][vid] = None
                raise RetrievalError("youtube_rate_limited", "slow down")
            raise RetrievalError(code, "failed")
        on_progress(100.0)
        entry.meta = {"title": "Never Gonna: Give/You Up?", "channel": "Some Channel", "channel_id": "UCabcdefghijklmnopqrstuv",
                      "uploader_id": "@somechannel", "channel_followers": 1234, "upload_date": "20261201", "views": 900,
                      "likes": 40, "comments": 3, "duration": 100.0, "video_id": vid,
                      "permalink": f"https://www.youtube.com/watch?v={vid}"}
        p = dest / "media.m4a"
        p.write_bytes(b"x")
        return p

    monkeypatch.setattr(youtube, "video_info", video_info)
    monkeypatch.setattr(youtube, "list_channel", list_channel)
    monkeypatch.setattr(youtube, "download_media", download_media)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 30.0)
    return st


def submit(client, url, n=1, rights=True, **extra):
    data = {"mode": "youtube", "url": url, "max_videos": str(n), "language": "auto", "model": "base"}
    if rights:
        data["channel_rights"] = "yes"
    return client.post("/api/jobs", data=data | extra)


def drain(limit=60):
    """Run worker steps until nothing is due (interval 0 in tests)."""
    for _ in range(limit):
        if not jobs.worker.run_once():
            return
    raise AssertionError("worker did not settle")


def uid(email="user@example.com"):
    with db() as conn:
        return conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()[0]


# ------------------------------------------------------------------ links

@pytest.mark.parametrize("url,kind,ref", [
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "video", "dQw4w9WgXcQ"),
    ("youtube.com/watch?v=dQw4w9WgXcQ&list=PL1&t=3", "video", "dQw4w9WgXcQ"),
    ("https://youtu.be/dQw4w9WgXcQ?si=abc", "video", "dQw4w9WgXcQ"),
    ("https://m.youtube.com/shorts/dQw4w9WgXcQ", "video", "dQw4w9WgXcQ"),
    ("https://www.youtube.com/live/dQw4w9WgXcQ", "video", "dQw4w9WgXcQ"),
    ("https://www.youtube.com/@somechannel", "channel", "@somechannel"),
    ("https://www.youtube.com/@some.channel/videos", "channel", "@some.channel"),
    ("https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv", "channel", "UCabcdefghijklmnopqrstuv"),
    ("https://www.youtube.com/c/SomeName", "channel", "SomeName"),
])
def test_classify_accepts(url, kind, ref):
    link = youtube.classify(url)
    assert (link.kind, link.ref) == (kind, ref)
    assert link.url.startswith("https://www.youtube.com/")


@pytest.mark.parametrize("url,code", [
    ("", "empty_url"), ("https://vimeo.com/123", "unsupported_platform"), ("https://www.instagram.com/reel/abc/", "unsupported_platform"),
    ("https://www.youtube.com/playlist?list=PL123", "playlist_unsupported"), ("https://www.youtube.com/watch?v=short", "invalid_url"),
    ("https://www.youtube.com/", "invalid_url"), ("https://www.youtube.com/feed/trending", "unsupported_link"),
    ("https://evil.example/youtube.com/watch?v=dQw4w9WgXcQ", "unsupported_platform"),
])
def test_classify_rejects(url, code):
    with pytest.raises(LinkError) as exc:
        youtube.classify(url)
    assert exc.value.code == code


# ------------------------------------------------------------------ Free: single video

def test_disabled_by_default_and_flag_exposed(client, user):
    assert client.get("/api/config").json()["youtube"]["enabled"] is False
    r = submit(client, f"https://youtu.be/{VID}")
    assert r.status_code == 503 and r.json()["error"] == "youtube_disabled" and r.json()["message"] == "YouTube is temporarily unavailable."
    assert client.get("/api/me").json()["quota"]["requests_remaining"] == settings.max_requests_per_day   # nothing charged


def test_free_single_video_txt_and_copy_only(client, user, yt):
    r = submit(client, f"https://youtu.be/{VID}", rights=False, media_rights="yes")      # an MP3 request is ignored
    assert r.status_code == 200, r.text
    drain()
    j = job(client, r.json()["job"]["id"])
    assert j["status"] == "completed" and j["source_type"] == "yt_video" and len(j["transcripts"]) == 1
    tid = j["transcripts"][0]["id"]
    assert client.get(f"/api/transcripts/{tid}").json()["text"]                            # Copy Text
    txt = client.get(f"/api/transcripts/{tid}/txt")
    assert txt.status_code == 200 and f"- {VID}.txt" in txt.headers["content-disposition"] and "/" not in txt.headers["content-disposition"].split("filename=")[1]
    assert "Give" in txt.headers["content-disposition"]                                    # "title - id.txt"
    assert client.get(f"/api/transcripts/{tid}/video-link").status_code == 404            # no video download
    assert client.get(f"/api/transcripts/{tid}/video", follow_redirects=False).status_code == 404
    assert client.get(f"/api/transcripts/{tid}/media/mp3").status_code == 404             # no MP3
    with db() as conn:
        assert conn.execute("SELECT media_exports_requested FROM jobs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM media_exports").fetchone()[0] == 0


@pytest.mark.parametrize("seconds,ok", [(599.0, True), (600.0, False), (601.0, False), (45.0, True)])
def test_free_limit_is_strictly_under_ten_minutes(client, user, yt, seconds, ok):
    yt["duration"] = seconds
    r = submit(client, f"https://youtu.be/{VID}")
    drain()
    j = job(client, r.json()["job"]["id"])
    if ok:
        assert j["status"] == "completed"
    else:
        assert j["status"] == "failed" and j["error_code"] == "video_too_long" and "under 10 minutes" in j["message"]
        assert client.get("/api/me").json()["quota"]["requests_remaining"] == settings.max_requests_per_day   # refunded


@pytest.mark.parametrize("code", ["youtube_private", "youtube_members", "youtube_age", "youtube_live", "youtube_unavailable"])
def test_access_restrictions_are_respected_and_not_charged(client, user, yt, code):
    yt["fail"][VID] = code
    r = submit(client, f"https://youtu.be/{VID}")
    drain()
    j = job(client, r.json()["job"]["id"])
    assert j["status"] == "failed" and j["error_code"] == code
    assert client.get("/api/me").json()["quota"]["requests_remaining"] == settings.max_requests_per_day


def test_free_user_cannot_use_channel_links(client, user, yt):
    before = client.get("/api/me").json()["quota"]["requests_remaining"]
    r = submit(client, CHANNEL, n=10)
    assert r.status_code == 402 and r.json()["error"] == "subscription_required" and r.json()["redirect"] == "/#subscription"
    assert client.get("/api/me").json()["quota"]["requests_remaining"] == before
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


# ------------------------------------------------------------------ Premium: channel batches

def test_channel_batch_needs_entitlement_permission_and_a_valid_size(client, user, yt):
    youtube.grant(uid(), "one_time", 20)
    assert submit(client, CHANNEL, n=10, rights=False).json()["error"] == "authorization_required"
    assert submit(client, CHANNEL, n=7).json()["error"] == "invalid_max_videos"
    assert submit(client, CHANNEL, n=50).json()["error"] == "not_enough_videos"
    youtube.grant(uid(), "monthly", 20, days=-1)                                           # expired
    assert submit(client, CHANNEL, n=10).status_code == 402


def test_channel_batch_runs_sequentially_with_individual_and_combined_exports(client, user, yt):
    youtube.grant(uid(), "one_time", 20)
    r = submit(client, CHANNEL, n=10)
    assert r.status_code == 200, r.text
    drain()
    j = job(client, r.json()["job"]["id"])
    assert j["status"] == "completed" and j["source_type"] == "yt_channel" and len(j["transcripts"]) == 10
    assert yt["downloads"] == [f"vid{i:08d}" for i in range(1, 11)]                        # newest first, one by one
    assert [t["idx"] for t in j["transcripts"]] == list(range(1, 11))
    assert youtube.entitlement(uid())["videos_remaining"] == 10                           # charged per delivered video
    one = client.get(f"/api/transcripts/{j['transcripts'][0]['id']}/txt")
    assert one.status_code == 200
    allt = client.get(f"/api/jobs/{j['id']}/txt")
    assert allt.status_code == 200 and allt.text.count("===== Video") == 10
    js = client.get(f"/api/jobs/{j['id']}/json")
    docs = json.loads(js.text)
    assert len(docs) == 10 and all(d["schema_version"] == "4.0" and d["platform"] == "youtube" for d in docs)
    d0 = docs[0]
    assert d0["source"]["shortcode"] == "vid00000001" and d0["account"]["display_name"] == "Some Channel"
    assert d0["engagement"]["views"] == 900 and d0["metadata"]["published_at"] == "2026-12-01"
    assert d0["analysis"]["summary"] is not None or d0["transcript"]["text"]
    assert "token" not in js.text.lower()
    with TestClient(create_app(start_worker=False)) as other:                              # isolation
        sign_in(other, "other@example.com")
        assert other.get(f"/api/jobs/{j['id']}/json").status_code == 404


def test_batch_waits_the_configured_interval_without_blocking_other_jobs(client, user, yt, monkeypatch):
    monkeypatch.setattr(settings, "youtube_batch_interval_s", 45)
    youtube.grant(uid(), "one_time", 10)
    r = submit(client, CHANNEL, n=10)
    jid = r.json()["job"]["id"]
    assert jobs.worker.run_once() is True                                                  # video 1
    j = job(client, jid)
    assert j["status"] == "queued" and j["stage"] == "Next video in 45 s" and len(j["transcripts"]) == 1
    due = j["next_at"]
    assert 40 <= (__import__("datetime").datetime.fromisoformat(due) - utcnow()).total_seconds() <= 46
    assert jobs.worker.run_once() is False                                                 # nothing due: the worker is free
    # another user's job runs while the batch waits
    with TestClient(create_app(start_worker=False)) as other:
        sign_in(other, "other@example.com")
        o = submit(other, f"https://youtu.be/{VID}")
        assert jobs.worker.run_once() is True
        assert job(other, o.json()["job"]["id"])["status"] == "completed"
    assert job(client, jid)["status"] == "queued" and len(job(client, jid)["transcripts"]) == 1
    with db() as conn:
        conn.execute("UPDATE jobs SET not_before=? WHERE id=?", (iso(utcnow() - timedelta(seconds=1)), jid))
    assert jobs.worker.run_once() is True
    assert len(job(client, jid)["transcripts"]) == 2


def test_one_failed_video_does_not_stop_the_batch_and_doubles_the_wait(client, user, yt, monkeypatch):
    monkeypatch.setattr(settings, "youtube_batch_interval_s", 45)
    youtube.grant(uid(), "one_time", 10)
    yt["fail"]["vid00000001"] = "youtube_unavailable"
    jid = submit(client, CHANNEL, n=10).json()["job"]["id"]
    jobs.worker.run_once()
    j = job(client, jid)
    assert j["stage"] == "Next video in 90 s"                                              # twice the interval after an error
    monkeypatch.setattr(settings, "youtube_batch_interval_s", 0)
    with db() as conn:
        conn.execute("UPDATE jobs SET not_before=NULL WHERE id=?", (jid,))
    drain()
    j = job(client, jid)
    assert j["status"] == "completed" and sum(t["status"] == "completed" for t in j["transcripts"]) == 9
    assert youtube.entitlement(uid())["videos_remaining"] == 1                             # only delivered videos are charged


def test_provider_rate_limit_pauses_all_youtube_work_then_resumes(client, user, yt):
    youtube.grant(uid(), "one_time", 10)
    yt["fail"]["vid00000002"] = "once"
    jid = submit(client, CHANNEL, n=10).json()["job"]["id"]
    jobs.worker.run_once()                                                                 # video 1 ok
    jobs.worker.run_once()                                                                 # video 2: YouTube pushes back
    j = job(client, jid)
    assert j["status"] == "queued" and j["stage"] == "Waiting for YouTube" and len(j["transcripts"]) == 1
    assert youtube.cooldown_until() is not None
    with TestClient(create_app(start_worker=False)) as other:                              # a free user's video waits too
        sign_in(other, "other@example.com")
        o = submit(other, f"https://youtu.be/{VID}")
        jobs.worker.run_once()
        oj = job(other, o.json()["job"]["id"])
        assert oj["status"] == "queued" and oj["stage"] == "Waiting for YouTube" and yt["downloads"].count(VID) == 0
        with db() as conn:                                                                 # cool-down over
            conn.execute("UPDATE provider_state SET cooldown_until=?", (iso(utcnow() - timedelta(seconds=1)),))
            conn.execute("UPDATE jobs SET not_before=NULL")
        drain()
        assert job(other, o.json()["job"]["id"])["status"] == "completed"
    j = job(client, jid)
    assert j["status"] == "completed" and [t["idx"] for t in j["transcripts"]] == list(range(1, 11))   # video 2 delivered once


def test_repeated_rate_limiting_eventually_gives_up_on_that_video(client, user, yt, monkeypatch):
    youtube.grant(uid(), "one_time", 10)
    monkeypatch.setattr(settings, "youtube_cooldown_base_s", 0)
    jid = submit(client, CHANNEL, n=10).json()["job"]["id"]
    def always(entry, dest, *a, **k):
        raise RetrievalError("youtube_rate_limited", "slow down")
    monkeypatch.setattr(youtube, "download_media", always)
    for _ in range(40):
        with db() as conn:
            conn.execute("UPDATE jobs SET not_before=NULL WHERE id=?", (jid,))
            conn.execute("UPDATE provider_state SET cooldown_until=NULL")
        if not jobs.worker.run_once():
            break
        if job(client, jid)["status"] in ("completed", "failed"):
            break
    j = job(client, jid)
    assert j["status"] == "failed" and j["error_code"] == "youtube_rate_limited"
    assert client.get("/api/me").json()["quota"]["requests_remaining"] == settings.max_requests_per_day


def test_cancelling_a_waiting_batch_keeps_delivered_videos_and_the_charge(client, user, yt, monkeypatch):
    monkeypatch.setattr(settings, "youtube_batch_interval_s", 45)
    youtube.grant(uid(), "one_time", 10)
    jid = submit(client, CHANNEL, n=10).json()["job"]["id"]
    jobs.worker.run_once()
    before = client.get("/api/me").json()["quota"]["requests_remaining"]
    assert client.post(f"/api/jobs/{jid}/cancel").status_code == 200
    j = job(client, jid)
    assert j["status"] == "cancelled" and "1 videos completed" in j["message"] and len(j["transcripts"]) == 1
    assert client.get("/api/me").json()["quota"]["requests_remaining"] == before          # not refunded: a video was delivered


def test_owner_unlimited_without_entitlement_and_never_charged(client, yt, monkeypatch):
    monkeypatch.setenv("OWNER_TRANSCRIPTION_EMAIL", "owner@example.com")
    sign_in(client, "owner@example.com")
    st = client.get("/api/youtube/status").json()
    assert st["owner_unlimited"] and st["entitled"] and st["videos_remaining"] is None
    r = submit(client, CHANNEL, n=100)
    assert r.status_code == 200
    drain()
    assert job(client, r.json()["job"]["id"])["status"] == "completed"
    assert youtube.entitlement(uid("owner@example.com"))["videos_remaining"] == 0         # nothing consumed, nothing needed
    assert client.get("/api/me").json()["quota"]["owner_unlimited"] is True


def test_server_protection_still_applies_to_youtube(client, user, yt):
    settings.emergency_stop = True
    r = submit(client, f"https://youtu.be/{VID}")
    assert r.status_code == 503 and r.json()["error"] == "server_busy"
    settings.emergency_stop = False
    settings.global_max_requests_per_day = 0
    assert submit(client, f"https://youtu.be/{VID}").json()["error"] == "global_daily_limit"


def test_daily_audio_budget_applies_to_youtube(client, user, yt, monkeypatch):
    monkeypatch.setattr(settings, "max_audio_minutes_per_day", 0)
    r = submit(client, f"https://youtu.be/{VID}")
    assert r.status_code == 429 or job(client, r.json()["job"]["id"])["status"] in ("failed", "queued")


# ------------------------------------------------------------------ notifications

def test_completion_notification_for_batches(client, user, yt):
    youtube.grant(uid(), "one_time", 10)
    jid = submit(client, CHANNEL, n=10).json()["job"]["id"]
    assert client.get("/api/notifications").json()["items"] == []
    drain()
    items = client.get("/api/notifications").json()["items"]
    assert len(items) == 1 and items[0]["kind"] == "job_completed" and items[0]["job_id"] == jid and "10 of 10" in items[0]["message"]
    client.post("/api/notifications/read")
    assert client.get("/api/notifications").json()["items"] == []
    with TestClient(create_app(start_worker=False)) as other:
        sign_in(other, "other@example.com")
        assert other.get("/api/notifications").json()["items"] == []


def test_single_video_does_not_notify(client, user, yt):
    submit(client, f"https://youtu.be/{VID}")
    drain()
    assert client.get("/api/notifications").json()["items"] == []


# ------------------------------------------------------------------ research (consent-based learning)

@pytest.fixture
def research_on(client, user, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "research_program_enabled", True)
    monkeypatch.setattr(settings, "research_collection_enabled", True)
    monkeypatch.setattr(settings, "research_encryption_key", base64.urlsafe_b64encode(b"k" * 32).decode())
    monkeypatch.setattr(settings, "research_dir", tmp_path / "research")
    monkeypatch.setattr(settings, "research_enabled_categories", ("ilie_education_insights",))


def test_youtube_feeds_only_the_consented_non_identifying_insights_category(client, user, yt, research_on):
    submit(client, f"https://youtu.be/{VID}")
    drain()
    assert research.count_records(uid()) == 0                                              # no consent: nothing collected
    assert client.post("/api/research/consent", json={"decision": "granted", "categories": ["ilie_education_insights"]}).status_code == 200
    submit(client, f"https://youtu.be/{VID}")
    drain()
    recs = research.read_records(uid())
    assert len(recs) == 1 and recs[0]["category"] == "ilie_education_insights"
    body = recs[0]["data"]["record"]
    assert body["platform"] == "youtube"
    raw = json.dumps(recs[0])
    assert VID not in raw and "Never Gonna" not in raw and "Some Channel" not in raw and "somechannel" not in raw   # no link/title/channel


def test_research_withdrawal_stops_youtube_collection(client, user, yt, research_on):
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["ilie_education_insights"]})
    client.post("/api/research/withdraw")
    submit(client, f"https://youtu.be/{VID}")
    drain()
    assert research.count_records(uid()) == 0


# ------------------------------------------------------------------ history

def test_history_lists_youtube_transcripts_with_text_for_copy(client, user, yt):
    submit(client, f"https://youtu.be/{VID}")
    drain()
    items = client.get("/api/history").json()["items"]
    assert len(items) == 1 and items[0]["status"] == "completed" and items[0]["preview"]
    assert client.get(f"/api/transcripts/{items[0]['id']}").json()["text"]


def test_instagram_flow_is_unchanged_next_to_youtube(client, user, yt, monkeypatch):
    from app import instagram

    monkeypatch.setattr(instagram, "list_media", lambda link, n: [MediaEntry(link.url, link.url.replace("https://www.", ""))])
    monkeypatch.setattr(instagram, "download_media", lambda e, d, m, p, c, **k: (d / "media.mp4").write_bytes(b"x") and (d / "media.mp4"))
    r = client.post("/api/jobs", data={"mode": "link", "url": "https://www.instagram.com/reel/ABCdef123/", "max_videos": "1", "language": "auto", "model": "base"})
    assert r.status_code == 200
    jobs.worker.run_once()
    assert job(client, r.json()["job"]["id"])["source_type"] == "post"


def test_owner_only_phase(client, yt, monkeypatch):
    monkeypatch.setattr(settings, "youtube_owner_only", True)
    monkeypatch.setenv("OWNER_TRANSCRIPTION_EMAIL", "owner@example.com")
    sign_in(client, "someone@example.com")
    r = submit(client, f"https://youtu.be/{VID}")
    assert r.status_code == 503 and r.json()["error"] == "youtube_disabled"
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")
        assert submit(owner, f"https://youtu.be/{VID}").status_code == 200


# ------------------------------------------------------------------ IP-level block (datacenter address), proxy option

def test_bot_check_is_an_ip_block_fails_fast_and_refuses_new_requests(client, user, yt, monkeypatch):
    def blocked(entry, dest, *a, **k):
        raise youtube.classify_error("ERROR: [youtube] x: Sign in to confirm you’re not a bot. Use --cookies-from-browser")
    monkeypatch.setattr(youtube, "download_media", blocked)
    r = submit(client, f"https://youtu.be/{VID}")
    drain()
    j = job(client, r.json()["job"]["id"])
    assert j["status"] == "failed" and j["error_code"] == "youtube_blocked" and "not accepting requests" in j["message"]
    assert j["transcripts"] == []                                                          # no failed row, no retries
    assert client.get("/api/me").json()["quota"]["requests_remaining"] == settings.max_requests_per_day   # refunded
    r2 = submit(client, f"https://youtu.be/{VID}")                                         # refused at once, nothing queued
    assert r2.status_code == 503 and r2.json()["error"] == "youtube_disabled"
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs WHERE status='queued'").fetchone()[0] == 0
        conn.execute("UPDATE provider_state SET cooldown_until=?", (iso(utcnow() - timedelta(seconds=1)),))
    assert submit(client, f"https://youtu.be/{VID}").status_code != 503                    # the block expires


def test_blocked_batch_keeps_what_was_already_delivered(client, user, yt, monkeypatch):
    youtube.grant(uid(), "one_time", 10)
    jid = submit(client, CHANNEL, n=10).json()["job"]["id"]
    jobs.worker.run_once()                                                                 # video 1 delivered
    def blocked(entry, dest, *a, **k):
        raise RetrievalError("youtube_blocked", youtube.BLOCKED_MESSAGE)
    monkeypatch.setattr(youtube, "download_media", blocked)
    drain()
    j = job(client, jid)
    assert j["status"] == "completed" and len(j["transcripts"]) == 1 and j["error_code"] == "youtube_blocked"
    assert youtube.entitlement(uid())["videos_remaining"] == 9                             # only the delivered video was charged


def test_proxy_and_no_cookies_are_the_only_egress_options(monkeypatch):
    monkeypatch.setattr(settings, "youtube_proxy", "http://proxy.example:3128")
    o = youtube._opts()
    assert o["proxy"] == "http://proxy.example:3128" and o["cookiefile"] is None and "cookiesfrombrowser" not in o
    monkeypatch.setattr(settings, "youtube_proxy", "")
    assert "proxy" not in youtube._opts()
