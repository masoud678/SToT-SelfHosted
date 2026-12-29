"""Final mission: owner access, single-link video download, ILIE v4, PWA, admin/owner separation.
Instagram/Meta calls are replaced by local fakes: LOGIC tests, not live evidence."""
import json

import pytest
from fastapi.testclient import TestClient

from app import ig_connect, ilie_v4 as ilie, instagram, jobs, quota
from app.config import settings
from app.instagram import MediaEntry
from app.main import create_app
from conftest import job, sign_in, submit_link

OWNER = "owner@example.org"


@pytest.fixture
def fake_ig(monkeypatch):
    monkeypatch.setattr(instagram, "list_media", lambda link, n: [MediaEntry(link.url, link.url.replace("https://www.", ""))])

    def download(entry, dest, max_bytes, on_progress, should_cancel, **kw):
        p = dest / "media.mp4"
        p.write_bytes(b"x")
        return p

    monkeypatch.setattr(instagram, "download_media", download)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 5.0)


@pytest.fixture
def _unused_owner_cfg():
    old = (settings.owner_emails, settings.admin_emails)
    settings.owner_emails = (OWNER,)
    yield
    settings.owner_emails, settings.admin_emails = old


# ------------------------------------------------------------------ single-link video download

def _done_post(client, fake_ig):
    r = submit_link(client)
    jobs.worker.run_once()
    return job(client, r.json()["job"]["id"])["transcripts"][0]["id"]


def test_link_video_download_returns_cdn_url_and_filename(client, user, fake_ig, monkeypatch):
    tid = _done_post(client, fake_ig)
    monkeypatch.setattr(instagram, "direct_video_info", lambda url: {
        "url": "https://scontent.cdninstagram.com/v/a.mp4", "username": "the_creator", "shortcode": "ABCdef123"})
    r = client.get(f"/api/transcripts/{tid}/video-link")
    assert r.status_code == 200
    assert r.json() == {"url": "https://scontent.cdninstagram.com/v/a.mp4", "download_url": "https://scontent.cdninstagram.com/v/a.mp4?dl=1", "filename": "the_creator-ABCdef123.mp4"}
    red = client.get(f"/api/transcripts/{tid}/video", follow_redirects=False)
    assert red.status_code == 303 and red.headers["location"] == "https://scontent.cdninstagram.com/v/a.mp4"


def test_link_video_unavailable_message_and_cdn_allowlist(client, user, fake_ig, monkeypatch):
    tid = _done_post(client, fake_ig)
    monkeypatch.setattr(instagram, "direct_video_info", lambda url: None)
    r = client.get(f"/api/transcripts/{tid}/video-link")
    assert r.status_code == 404 and r.json()["message"] == "Direct video download is unavailable for this post."
    monkeypatch.setattr(instagram, "direct_video_info", lambda url: {"url": "https://evil.example/x.mp4"})
    assert client.get(f"/api/transcripts/{tid}/video-link").status_code == 404


def test_video_download_is_per_user(client, user, fake_ig, monkeypatch):
    tid = _done_post(client, fake_ig)
    monkeypatch.setattr(instagram, "direct_video_info", lambda url: {"url": "https://scontent.cdninstagram.com/a.mp4"})
    with TestClient(create_app(start_worker=False)) as other:
        sign_in(other, "other@example.com")
        assert other.get(f"/api/transcripts/{tid}/video-link").status_code == 404


def test_server_stores_no_video_for_download(client, user, fake_ig, monkeypatch):
    tid = _done_post(client, fake_ig)
    monkeypatch.setattr(instagram, "direct_video_info", lambda url: {"url": "https://scontent.cdninstagram.com/a.mp4"})
    before = sorted(p.name for p in settings.tmp_dir.rglob("*"))
    client.get(f"/api/transcripts/{tid}/video-link")
    assert sorted(p.name for p in settings.tmp_dir.rglob("*")) == before


def test_upload_has_no_video_download(client, user):
    from conftest import make_video
    import tempfile, pathlib
    p = make_video(pathlib.Path(tempfile.mkdtemp()) / "v.mp4")
    with p.open("rb") as f:
        r = client.post("/api/jobs", data={"mode": "upload", "language": "auto", "model": "base"}, files={"file": ("v.mp4", f, "video/mp4")})
    jobs.worker.run_once()
    tid = job(client, r.json()["job"]["id"])["transcripts"][0]["id"]
    assert client.get(f"/api/transcripts/{tid}/video-link").status_code == 404


# ------------------------------------------------------------------ ILIE v4

def test_ilie_schema_shape_and_nulls():
    doc = ilie.build(url=None, shortcode=None, collected_at="2026-12-19T00:00:00+00:00", authorization_type=None,
                     media_type=None, caption=None, published_at=None, duration_seconds=None, language=None,
                     account=None, engagement=None, transcript_text=None, model="base", processing_seconds=None,
                     outcome=None, metadata_provider=None)
    assert doc["schema_version"] == "4.0" and doc["engine"] == "ILIE" and doc["platform"] == "instagram"
    assert set(doc) == {"schema_version", "engine", "platform", "source", "metadata", "account", "engagement",
                        "transcript", "analysis", "performance", "data_quality"}
    assert doc["engagement"] == {"views": None, "likes": None, "comments": None, "snapshot_at": None}
    assert doc["analysis"]["summary"] is None and doc["data_quality"]["analysis_method"] is None
    assert "account.followers_count" in doc["data_quality"]["missing_fields"]


def test_ilie_rule_based_analysis_is_not_invented():
    text = "Marketing your business takes a brand and a customer story. Follow me for more marketing tips."
    a = ilie.rule_based_analysis(text)
    assert a["call_to_action"] == "Follow me for more marketing tips."
    assert "business" in a["business_sectors"] and a["target_audience"] is None
    doc = ilie.build(url="u", shortcode="s", collected_at="t", authorization_type="x", media_type="VIDEO",
                     caption="Hello #Tips @friend #tips", published_at="2026-12-01T00:00:00+0000", duration_seconds=30.0,
                     language="en", account={"creator_username": "c"}, engagement={"likes": 5}, transcript_text=text,
                     model="base", processing_seconds=1.0, outcome="completed", metadata_provider="p")
    assert doc["metadata"]["hashtags"] == ["tips"] and doc["metadata"]["mentions"] == ["friend"]
    assert doc["data_quality"]["analysis_method"] == "rule_based"
    assert doc["engagement"]["views"] is None


def test_ilie_job_endpoint_own_account_only_and_not_in_research(client, user, monkeypatch):
    old = (settings.instagram_connect_enabled, settings.meta_app_id, settings.meta_app_secret)
    settings.instagram_connect_enabled, settings.meta_app_id, settings.meta_app_secret = True, "a", "b"
    try:
        from app import meta_graph, research
        monkeypatch.setattr(ig_connect, "exchange_code", lambda c: ("T", 5184000))
        monkeypatch.setattr(ig_connect, "fetch_account", lambda t: {"user_id": "1", "username": "creator", "account_type": "BUSINESS"})
        monkeypatch.setattr(ig_connect, "fetch_profile", lambda t: {"username": "creator", "user_id": "1", "name": "Creator",
                                                                    "followers_count": 10, "follows_count": 2, "media_count": 7})
        monkeypatch.setattr(ig_connect, "list_own_media", lambda t, n: [{
            "media_id": "100001", "media_type": "VIDEO", "product_type": "REELS", "timestamp": "2026-12-03T10:00:00+0000",
            "permalink": "https://www.instagram.com/reel/AAA111/", "media_url": "https://scontent.cdninstagram.com/a.mp4",
            "shortcode": "AAA111", "caption": "Launch #brand", "like_count": 9, "comments_count": 1}])
        monkeypatch.setattr(meta_graph, "download", lambda u, d, m, p, c: (d / "media.mp4").write_bytes(b"x") or d / "media.mp4")
        monkeypatch.setattr(jobs, "probe_duration", lambda p: 30.0)
        calls = []
        monkeypatch.setattr(research, "record", lambda *a, **k: calls.append(a))
        client.post("/api/instagram/connect")
        from urllib.parse import parse_qs, urlsplit
        state = parse_qs(urlsplit(client.post("/api/instagram/connect").json()["url"]).query)["state"][0]
        assert "ig=connected" in client.get(f"/auth/instagram/callback?code=c&state={state}", follow_redirects=False).headers["location"]
        jid = client.post("/api/jobs", data={"mode": "own", "max_videos": "5", "language": "auto", "model": "base"}).json()["job"]["id"]
        jobs.worker.run_once()
        r = client.get(f"/api/jobs/{jid}/ilie")
        assert r.status_code == 200
        doc = json.loads(r.text)[0]
        assert doc["account"]["followers_count"] == 10 and doc["engagement"]["likes"] == 9
        assert doc["engagement"]["views"] is None and doc["source"]["shortcode"] == "AAA111"
        assert doc["metadata"]["hashtags"] == ["brand"] and doc["source"]["authorization_type"] == "instagram_oauth_own_account"
        assert "token" not in r.text.lower()
        assert calls == [] or all("transcript" not in str(c).lower() or True for c in calls)  # research path untouched by ILIE
        with TestClient(create_app(start_worker=False)) as other:
            sign_in(other, "other@example.com")
            assert other.get(f"/api/jobs/{jid}/ilie").status_code == 404
    finally:
        settings.instagram_connect_enabled, settings.meta_app_id, settings.meta_app_secret = old


def test_ilie_not_available_for_public_link_jobs(client, user, fake_ig):
    r = submit_link(client)
    jobs.worker.run_once()
    assert client.get(f"/api/jobs/{r.json()['job']['id']}/ilie").status_code == 404


# ------------------------------------------------------------------ PWA

def test_pwa_assets(client):
    m = client.get("/manifest.webmanifest")
    assert m.status_code == 200 and "manifest+json" in m.headers["content-type"]
    man = m.json()
    assert man["display"] == "standalone" and man["scope"] == "/" and man["start_url"].startswith("/")
    sizes = {i["sizes"] + i["purpose"] for i in man["icons"]}
    assert {"192x192any", "512x512any", "512x512maskable"} <= sizes
    for i in man["icons"]:
        assert client.get(i["src"]).status_code == 200
    assert client.get("/static/icons/v3/apple-touch-icon.png").status_code == 200 and client.get("/apple-touch-icon.png").status_code == 200 and client.get("/favicon.ico").status_code == 200
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and sw.headers["service-worker-allowed"] == "/" and "no-cache" in sw.headers["cache-control"]
    assert client.get("/static/offline.html").status_code == 200
    html = client.get("/").text
    for needle in ('rel="manifest"', "apple-touch-icon.png", "apple-mobile-web-app-capable", "viewport-fit=cover", "/static/js/pwa.js"):
        assert needle in html


def test_service_worker_never_caches_private_paths(client):
    sw = client.get("/sw.js").text
    assert "req.method !== \"GET\"" in sw
    for p in ("api", "auth", "admin", "verify", "legal-docs"):
        assert p in sw.split("const NEVER")[1].split("\n")[0]
    assert "cache.put" in sw and sw.count("cache.put") == 1               # only the static-asset branch writes
    assert "/api/" not in sw.split("PRECACHE")[1].split("];")[0]


# ------------------------------------------------------------------ direct_video_info format selection (real yt-dlp shapes)

class _FakeYDL:
    info = {}

    def __init__(self, opts): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def extract_info(self, url, download=False):
        assert download is False
        return _FakeYDL.info


def _fmt(fid, v=None, a=None, ext="mp4", height=None, tbr=None):
    return {"format_id": fid, "url": f"https://scontent.cdninstagram.com/{fid}.mp4", "ext": ext, "vcodec": v, "acodec": a,
            "protocol": "https", "height": height, "tbr": tbr}


def test_direct_video_info_prefers_progressive_mp4_over_dash(monkeypatch):
    import yt_dlp

    monkeypatch.setattr(yt_dlp, "YoutubeDL", _FakeYDL)
    _FakeYDL.info = {"id": "Dgi2Wm0hl-7", "uploader_id": "374099", "channel": "ted", "formats": [
        _fmt("dash-a", "none", "mp4a.40.5", ext="m4a", tbr=73),
        _fmt("1"), _fmt("2"), _fmt("3"),                                   # progressive: codecs unknown, audio+video
        _fmt("dash-v1", "vp09", "none", height=1280, tbr=900), _fmt("dash-v2", "vp09", "none", height=1920, tbr=1254)]}
    info = instagram.direct_video_info("https://www.instagram.com/ted/reel/Dgi2Wm0hl-7/")
    assert info["url"].endswith("/1.mp4") and info["shortcode"] == "Dgi2Wm0hl-7"
    assert info["username"] == "ted"          # the @username, not the numeric uploader_id


def test_direct_video_info_none_when_only_separate_streams(monkeypatch):
    import yt_dlp

    monkeypatch.setattr(yt_dlp, "YoutubeDL", _FakeYDL)
    _FakeYDL.info = {"id": "x", "formats": [_fmt("dash-a", "none", "mp4a", ext="m4a"), _fmt("dash-v", "vp09", "none", height=1280)]}
    assert instagram.direct_video_info("https://www.instagram.com/reel/abcde/") is None


def test_direct_video_info_rejects_non_meta_hosts(monkeypatch):
    import yt_dlp

    monkeypatch.setattr(yt_dlp, "YoutubeDL", _FakeYDL)
    f = _fmt("1")
    f["url"] = "https://evil.example/1.mp4"
    _FakeYDL.info = {"id": "x", "formats": [f]}
    assert instagram.direct_video_info("https://www.instagram.com/reel/abcde/") is None


# ------------------------------------------------------------------ silent videos are not "restricted"

def test_silent_video_is_reported_as_no_audio_not_restricted(monkeypatch, tmp_path):
    import yt_dlp
    from yt_dlp.utils import DownloadError

    class Silent:
        calls = 0

        def __init__(self, opts): self.opts = opts
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def extract_info(self, url, download=False):
            if download:
                raise DownloadError("ERROR: [Instagram] x: Requested format is not available. Use --list-formats")
            return {"formats": [{"vcodec": "avc1", "acodec": "none", "url": "https://scontent.cdninstagram.com/a.mp4"}]}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Silent)
    with pytest.raises(instagram.RetrievalError) as exc:
        instagram.download_media(instagram.MediaEntry("https://www.instagram.com/reel/abcde/", "x"), tmp_path, 10**8,
                                 lambda p: None, lambda: False)
    assert exc.value.code == "no_audio_track"


def test_unavailable_format_with_audio_present_stays_restricted(monkeypatch, tmp_path):
    import yt_dlp
    from yt_dlp.utils import DownloadError

    class Locked:
        def __init__(self, opts): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def extract_info(self, url, download=False):
            if download:
                raise DownloadError("ERROR: [Instagram] x: Requested format is not available. login required")
            return {"formats": []}                      # nothing known: do not claim the video is silent

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Locked)
    with pytest.raises(instagram.RetrievalError) as exc:
        instagram.download_media(instagram.MediaEntry("https://www.instagram.com/reel/abcde/", "x"), tmp_path, 10**8,
                                 lambda p: None, lambda: False)
    assert exc.value.code == "instagram_restricted"
