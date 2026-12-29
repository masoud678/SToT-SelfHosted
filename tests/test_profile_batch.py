"""Mission 03.1 — profile batch pipeline.

These are LOGIC tests: the Graph API listing and media downloads are replaced by local
fakes, so they prove the skip rules, ordering, quotas and TXT output, NOT a live Instagram
integration. The live check is `test_live_business_discovery` (needs owner credentials)."""
import os

import httpx
import pytest

from app import instagram, jobs, meta_graph
from app.config import settings
from app.errors import RetrievalError
from conftest import job, submit_link

PROFILE = "https://www.instagram.com/somecreator/"


def _post(code, media_type="VIDEO", ts="2026-12-01T10:00:00+0000", media_url=None):
    return {"media_type": media_type, "product_type": "REELS" if media_type == "VIDEO" else "FEED",
            "permalink": f"https://www.instagram.com/reel/{code}/", "timestamp": ts,
            "media_url": media_url, "shortcode": code}


@pytest.fixture
def graph(monkeypatch, engine):
    """Fake Graph listing + per-post media length; download writes a dummy file."""
    state = {"posts": [], "seconds": {}, "silent": set()}
    monkeypatch.setattr(meta_graph, "list_recent", lambda u, n: state["posts"][:n])

    def download(entry, dest, max_bytes, on_progress, should_cancel, **kw):
        on_progress(100.0)
        p = dest / "media.mp4"
        p.write_bytes(entry.url.encode())
        return p

    monkeypatch.setattr(instagram, "download_media", download)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: state["seconds"].get(_code(p.read_text()), 30.0))

    orig_decode, orig_tx = engine.decode, engine.transcribe
    current = {}

    def decode(media):
        current["code"] = _code(media.read_text())
        engine.seconds = state["seconds"].get(current["code"], 30.0)
        return orig_decode(media)

    def transcribe(audio, model, lang, on_progress, should_cancel):
        r = orig_tx(audio, model, lang, on_progress, should_cancel)
        if current["code"] in state["silent"]:
            r.text = ""
        else:
            r.text = f"speech from {current['code']}"
        return r

    monkeypatch.setattr(engine, "decode", decode)
    monkeypatch.setattr(engine, "transcribe", transcribe)
    return state


def _code(url: str) -> str:
    return url.rstrip("/").split("/")[-1]


def test_skip_rules_order_and_txt(client, user, graph, monkeypatch):
    graph["posts"] = [
        _post("Newest1", ts="2026-12-09T10:00:00+0000"),
        _post("Photo2", media_type="IMAGE", ts="2026-12-08T10:00:00+0000"),
        _post("Long3", ts="2026-12-07T10:00:00+0000"),
        _post("Album4", media_type="CAROUSEL_ALBUM", ts="2026-12-06T10:00:00+0000"),
        _post("Music5", ts="2026-12-05T10:00:00+0000"),
        _post("Older6", ts="2026-12-04T10:00:00+0000"),
    ]
    graph["seconds"] = {"Long3": 181.0, "Older6": 180.0}
    graph["silent"] = {"Music5"}
    monkeypatch.setattr(settings, "instagram_batch_free", 10)           # this test is about skipping rules, not plans
    r = submit_link(client, PROFILE, max_videos=6)
    jobs.worker.run_once()
    j = job(client, r.json()["job"]["id"])
    got = [(t["idx"], t["status"], t["error_code"]) for t in j["transcripts"]]
    assert got == [(1, "completed", None), (2, "skipped", "image_post"), (3, "skipped", "over_180s"),
                   (4, "skipped", "carousel_post"), (5, "skipped", "no_speech"), (6, "completed", None)]
    assert j["status"] == "completed" and j["message"].startswith("Completed 2 of 6 posts. 4 skipped")
    combined = client.get(f"/api/jobs/{j['id']}/txt").text
    assert combined.index("Newest1") < combined.index("Older6")       # newest first
    assert "Music5" not in combined and combined.count("===== Video") == 2
    q = client.get("/api/me").json()["quota"]
    assert q["requests_remaining"] == 4
    assert q["audio_seconds_remaining"] == pytest.approx(30 * 60 - 30 - 180)  # skipped audio not charged


def test_all_skipped_is_refunded(client, user, graph):
    graph["posts"] = [_post("Pic01", media_type="IMAGE"), _post("Pic02", media_type="IMAGE")]
    r = submit_link(client, PROFILE, max_videos=2)
    jobs.worker.run_once()
    j = job(client, r.json()["job"]["id"])
    assert j["status"] == "failed" and j["error_code"] == "no_eligible_videos"
    assert "not charged" in j["message"]
    assert client.get("/api/me").json()["quota"]["requests_remaining"] == 5


def test_user_selects_1_to_50(client, user, graph):
    graph["posts"] = [_post(f"Clip{i}x", ts=f"2026-12-0{9 - i}T10:00:00+0000") for i in range(9)]
    r = submit_link(client, PROFILE, max_videos=3)
    jobs.worker.run_once()
    assert job(client, r.json()["job"]["id"])["total_videos"] == 3
    assert submit_link(client, PROFILE, max_videos=51).json()["error"] == "invalid_max_videos"
    assert submit_link(client, PROFILE, max_videos=11).json()["error"] == "subscription_required"


def test_graph_media_url_used_when_provided(client, user, graph, monkeypatch):
    graph["posts"] = [_post("Direct1", media_url="https://scontent.cdninstagram.com/v/a.mp4")]
    used = []

    def graph_download(url, dest, max_bytes, on_progress, should_cancel):
        used.append(url)
        p = dest / "media.mp4"
        p.write_text("https://www.instagram.com/reel/Direct1/")
        return p

    monkeypatch.setattr(meta_graph, "download", graph_download)
    settings.instagram_links_enabled = False                         # no anonymous fallback needed
    r = submit_link(client, PROFILE, max_videos=1)
    jobs.worker.run_once()
    assert job(client, r.json()["job"]["id"])["status"] == "completed"
    assert used == ["https://scontent.cdninstagram.com/v/a.mp4"]


def test_without_media_url_and_links_disabled_post_is_skipped(client, user, graph):
    graph["posts"] = [_post("NoUrl1")]
    settings.instagram_links_enabled = False
    r = submit_link(client, PROFILE, max_videos=1)
    jobs.worker.run_once()
    t = job(client, r.json()["job"]["id"])["transcripts"][0]
    assert (t["status"], t["error_code"]) == ("skipped", "media_unavailable")


def test_profiles_need_official_credentials(client, user):
    settings.meta_graph_token = ""
    r = submit_link(client, PROFILE, max_videos=2)
    assert r.status_code == 400 and r.json()["error"] == "profiles_unavailable"
    assert client.get("/api/config").json()["instagram"]["profiles_enabled"] is False


# ------------------------------------------------------------------ Graph client (HTTP faked)

def _fake_graph(monkeypatch, status, payload, seen):
    def get(url, params=None, headers=None, timeout=None):
        seen.update(url=url, params=params, headers=headers)
        return httpx.Response(status, json=payload)
    monkeypatch.setattr(meta_graph.httpx, "get", get)


def test_graph_listing_sorted_newest_first_and_token_not_in_url(monkeypatch):
    seen = {}
    _fake_graph(monkeypatch, 200, {"business_discovery": {"media": {"data": [
        {"media_type": "VIDEO", "permalink": "https://www.instagram.com/reel/Old/", "timestamp": "2026-01-01T00:00:00+0000"},
        {"media_type": "IMAGE", "permalink": "https://www.instagram.com/p/Img/", "timestamp": "2026-12-02T00:00:00+0000"},
        {"media_type": "VIDEO", "permalink": "https://www.instagram.com/reel/New/", "timestamp": "2026-12-01T00:00:00+0000"},
    ]}}}, seen)
    items = meta_graph.list_recent("somecreator", 5)
    assert [i["permalink"].split("/")[-2] for i in items] == ["New", "Old"]      # images dropped, newest first
    assert "test-token" not in seen["url"] and "access_token" not in seen["params"]
    assert seen["headers"]["Authorization"] == "OAuth test-token"
    assert seen["params"]["fields"].startswith("business_discovery.username(somecreator){username,media.limit(50)")


@pytest.mark.parametrize("err,code", [
    ({"code": 4}, "rate_limited"), ({"code": 17}, "rate_limited"), ({"code": 613}, "rate_limited"),
    ({"code": 110, "error_subcode": 2207013}, "profile_not_supported"),
    ({"code": 190}, "profile_service_error"),
])
def test_graph_errors_mapped(monkeypatch, err, code):
    _fake_graph(monkeypatch, 400, {"error": err}, {})
    with pytest.raises(RetrievalError) as exc:
        meta_graph.list_recent("somecreator", 3)
    assert exc.value.code == code


def test_graph_rejects_bad_usernames():
    with pytest.raises(RetrievalError):
        meta_graph.list_recent("bad)name{x}", 3)          # no field-expansion injection


@pytest.mark.parametrize("url,ok", [
    ("https://scontent-sea5-1.cdninstagram.com/v/a.mp4", True),
    ("https://video.xx.fbcdn.net/v/a.mp4", True),
    ("http://scontent.cdninstagram.com/a.mp4", False),
    ("https://cdninstagram.com.evil.example/a.mp4", False),
    ("https://169.254.169.254/a.mp4", False),
])
def test_media_url_allow_list(url, ok):
    assert (meta_graph.safe_media_url(url) is not None) is ok


# ------------------------------------------------------------------ live (owner credentials)

@pytest.mark.skipif(not (os.environ.get("META_GRAPH_TOKEN") and os.environ.get("META_IG_USER_ID")
                         and os.environ.get("LIVE_PROFILE")),
                    reason="needs META_GRAPH_TOKEN, META_IG_USER_ID and LIVE_PROFILE (a Business/Creator username)")
def test_live_business_discovery():
    settings.meta_graph_token = os.environ["META_GRAPH_TOKEN"]
    settings.meta_ig_user_id = os.environ["META_IG_USER_ID"]
    items = meta_graph.list_recent(os.environ["LIVE_PROFILE"], 5)
    print("\nLIVE BUSINESS DISCOVERY:", [(i["media_type"], i["timestamp"], bool(i["media_url"])) for i in items])
    assert items and all(i["permalink"].startswith("https://www.instagram.com/") for i in items)
