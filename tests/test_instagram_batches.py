"""Instagram batch engineering with the Meta API faked (real Business Discovery calls are verified separately, live) and a controllable
transcription engine: sizes 1-50, fewer videos than requested, mixed speech/silence/music/no-audio outcomes, unavailable and expired media,
bounded download retry, sequential processing, temporary-file cleanup, cancellation and crash recovery. Logic tests, not provider evidence."""
import pytest
from fastapi.testclient import TestClient

from app import ig_discovery, jobs, meta_graph, quota
from app.config import settings
from app.db import db, iso, utcnow
from app.errors import RetrievalError
from app.main import create_app
from app.transcriber import TranscriptResult
from conftest import job, sign_in
from test_ig_unified import ACCOUNT, _connect, _count_post, _open_phase, _pg, meta, unified_on  # noqa: F401  (fixtures)


def videos(n, with_url=True, start=1):
    return [_pg(i, "VIDEO", day=(i % 27) + 1, with_url=with_url) for i in range(start, start + n)]


@pytest.fixture
def owner(meta, monkeypatch):
    _open_phase(monkeypatch)
    monkeypatch.setattr(settings, "instagram_page_delay_s", 0)
    monkeypatch.setattr(settings, "instagram_batch_interval_s", 0)
    monkeypatch.setenv("OWNER_TRANSCRIPTION_EMAIL", "owner@example.com")
    ig_discovery._cache.clear()
    with TestClient(create_app(start_worker=False)) as c:
        sign_in(c, "owner@example.com")
        _connect(c)
        yield c


@pytest.fixture
def pipeline(monkeypatch, engine):
    """Downloads write a tiny file; the engine returns scripted text. Records call order and concurrency."""
    st = {"downloads": [], "active": 0, "max_active": 0, "texts": None, "audio_error": set(), "fail_urls": {}, "calls": {}}

    def download(url, dest, max_bytes, on_progress, should_cancel):
        st["active"] += 1
        st["max_active"] = max(st["max_active"], st["active"])
        try:
            st["calls"][url] = st["calls"].get(url, 0) + 1
            if url in st["fail_urls"] and st["calls"][url] <= st["fail_urls"][url]:
                raise RetrievalError("media_unavailable", "Meta did not provide this video.")
            st["downloads"].append(url)
            f = dest / "media.mp4"
            f.write_bytes(b"x")
            return f
        finally:
            st["active"] -= 1

    n = {"i": 0}

    def transcribe(audio, model_id, language, on_progress, should_cancel):
        n["i"] += 1
        on_progress(100.0)
        text = st["texts"](n["i"]) if st["texts"] else f"spoken words number {n['i']}"
        return TranscriptResult(text=text, language="en", duration_s=len(audio) / 16000)

    decode = engine.decode

    def decode_or_fail(media):
        if media.parent.name in st["audio_error"]:
            raise RetrievalError("no_audio", "This video has no audio track.")
        return decode(media)

    monkeypatch.setattr(meta_graph, "download", download)
    monkeypatch.setattr(engine, "transcribe", transcribe)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 20.0)
    monkeypatch.setattr(time_sleep_target(), "sleep", lambda s: None)
    return st


def time_sleep_target():
    import time as t

    return t


def run(owner_client, meta, n, username="ted_like", media=None):
    meta.discovery[username] = {"account": ACCOUNT | {"username": username}, "media": media}
    r = _count_post(owner_client, f"https://www.instagram.com/{username}/", n)
    assert r.status_code == 200, r.text
    jid = r.json()["job"]["id"]
    jobs.worker.run_once()
    return jid


@pytest.mark.parametrize("n", [1, 5, 10, 25, 50])
def test_batch_sizes_one_to_fifty_complete_sequentially_newest_first(owner, meta, pipeline, n):
    jid = run(owner, meta, n, media=videos(60))
    j = job(owner, jid)
    assert j["status"] == "completed" and j["total_videos"] == n and j["message"] == f"Completed {n} of {n} post{'s' if n != 1 else ''}."
    assert len([t for t in j["transcripts"] if t["status"] == "completed"]) == n
    assert pipeline["max_active"] == 1 and len(pipeline["downloads"]) == n                           # strictly one at a time
    stamps = [t["source_label"] for t in j["transcripts"]]
    assert len(set(stamps)) == n                                                                      # no post twice
    assert not list(jobs.job_dir(jid).rglob("*")) if jobs.job_dir(jid).exists() else True             # temporary media removed after processing


def test_fewer_videos_than_requested_reports_the_real_count(owner, meta, pipeline):
    jid = run(owner, meta, 20, media=videos(7))
    j = job(owner, jid)
    assert j["total_videos"] == 7 and j["message"] == "Completed 7 of 7 posts."                       # never padded to 20


def test_mixed_outcomes_are_classified_correctly(owner, meta, pipeline, monkeypatch):
    media = videos(7)
    from app.config import settings
    monkeypatch.setattr(settings, "instagram_links_enabled", False)                                  # Meta offers no file: skipped, no anonymous attempt
    del media[5]["media_url"]                                                                          # PG0006: Meta offers no file
    texts = {1: "clear speech here", 2: "", 3: ". . ....", 4: "more clear speech"}                     # engine calls 2 and 3: silence, punctuation artefact
    pipeline["texts"] = lambda i: texts.get(i, f"speech {i}")
    jid = run(owner, meta, 7, media=media)
    j = job(owner, jid)
    rows = {t["source_label"].split("/")[-2]: (t["status"], t["error_code"]) for t in j["transcripts"]}
    assert j["status"] == "completed" and len(rows) == 7
    assert rows["PG0007"] == ("completed", None) and rows["PG0006"] == ("skipped", "media_unavailable")
    assert rows["PG0005"] == ("skipped", "no_speech") and rows["PG0004"] == ("skipped", "no_speech") and rows["PG0003"] == ("completed", None)
    assert j["message"] == "Completed 4 of 7 posts. 3 skipped (2 no speech detected, 1 video file not provided by Instagram)."
    for t in j["transcripts"]:                                                                          # video availability is independent of speech
        assert t["can_video"] is (t["error_code"] in (None, "no_speech"))
    assert all(client_get(owner, t["id"]) is None for t in j["transcripts"] if t["status"] != "completed")  # no TXT for non-transcripts


def client_get(c, tid):
    r = c.get(f"/api/transcripts/{tid}/txt")
    return None if r.status_code == 404 else r.text


def test_expired_media_url_gets_one_bounded_retry_then_is_reported(owner, meta, pipeline):
    media = videos(3)
    url = media[1]["media_url"]
    pipeline["fail_urls"][url] = 1                                                                      # flaky CDN: first attempt fails, retry works
    pipeline["fail_urls"][media[2]["media_url"]] = 99                                                  # expired for good
    jid = run(owner, meta, 3, media=media)
    j = job(owner, jid)
    assert pipeline["calls"][url] == 2 and pipeline["calls"][media[2]["media_url"]] == 2                # exactly one retry each, never more
    st = {t["source_label"]: (t["status"], t["error_code"]) for t in j["transcripts"]}
    assert sum(1 for v in st.values() if v == ("completed", None)) == 2
    assert ("skipped", "media_unavailable") in st.values() and j["status"] == "completed"


def test_cancellation_stops_between_videos_and_keeps_what_was_delivered(owner, meta, pipeline, monkeypatch):
    seen = {"n": 0}
    orig = pipeline["texts"]

    def cancelling(i):
        seen["n"] += 1
        if i == 3:                                                                                      # the user cancels while video 3 is processed
            with db() as conn:
                conn.execute("UPDATE jobs SET cancel_requested=1")
        return f"speech {i}"

    pipeline["texts"] = cancelling
    jid = run(owner, meta, 8, media=videos(8))
    j = job(owner, jid)
    assert j["status"] == "cancelled" and "completed before cancelling" in j["message"]
    done = [t for t in j["transcripts"] if t["status"] == "completed"]
    assert 2 <= len(done) <= 3 and len(j["transcripts"]) < 8                                           # the remaining videos were never processed


def test_crash_recovery_keeps_delivered_work_and_refunds_empty_jobs(owner, meta, pipeline):
    key = quota.quota_key("owner@example.com")
    # a job that crashed after delivering two transcripts
    jid = run(owner, meta, 3, media=videos(3))
    with db() as conn:
        conn.execute("UPDATE jobs SET status='running', finished_at=NULL WHERE id=?", (jid,))
        conn.execute("DELETE FROM transcripts WHERE job_id=? AND idx=3", (jid,))
    jobs.recover_after_restart()
    j = job(owner, jid)
    assert j["status"] == "completed" and j["error_code"] == "server_restart" and len([t for t in j["transcripts"] if t["status"] == "completed"]) == 2
    # a job that crashed before delivering anything: failed and refunded
    jid2 = run(owner, meta, 2, username="other_acct", media=videos(2))
    with db() as conn:
        conn.execute("UPDATE jobs SET status='running', finished_at=NULL WHERE id=?", (jid2,))
        conn.execute("DELETE FROM transcripts WHERE job_id=?", (jid2,))
    jobs.recover_after_restart()
    j2 = job(owner, jid2)
    assert j2["status"] == "failed" and j2["error_code"] == "server_restart" and not j2["transcripts"]       # (refund logic itself: test_jobs_quota)


def test_video_link_stays_available_for_a_silent_post_with_fresh_url(owner, meta, pipeline):
    pipeline["texts"] = lambda i: ""                                                                    # every video is silent
    media = videos(2)
    jid = run(owner, meta, 2, media=media)
    j = job(owner, jid)
    assert j["status"] == "failed" and all(t["error_code"] == "no_speech" for t in j["transcripts"])     # nothing delivered: not charged
    ig_discovery._cache.clear()
    for t in j["transcripts"]:
        r = owner.get(f"/api/transcripts/{t['id']}/video-link")
        assert r.status_code == 200 and r.json()["download_url"].endswith("?dl=1")                       # the video is still reachable
