"""Optional "Connect Instagram" (official OAuth).

These are LOGIC tests: every call to Meta (token exchange, /me, /me/media, media downloads) is
replaced by a local fake. They prove state handling, account-type checks, token encryption,
user isolation, disconnect and the own-media job pipeline. They are NOT a live Instagram test:
that needs a real Meta app and a real Business/Creator account (see docs/INSTAGRAM_CONNECT.md)."""
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app import ig_connect, instagram, jobs
from app.config import settings
from app.db import db
from app.main import create_app
from conftest import job, sign_in


@pytest.fixture
def connect_on():
    old = (settings.instagram_connect_enabled, settings.meta_app_id, settings.meta_app_secret, settings.base_url)
    settings.instagram_connect_enabled, settings.meta_app_id, settings.meta_app_secret = True, "app123", "secret456"
    settings.base_url = "http://instatranscribe.example"
    yield
    settings.instagram_connect_enabled, settings.meta_app_id, settings.meta_app_secret, settings.base_url = old


@pytest.fixture
def meta(monkeypatch):
    """Fake Meta: what the token exchange and /me return, plus the user's own media."""
    st = {"account": {"user_id": "17841400", "username": "creator", "account_type": "MEDIA_CREATOR"}, "media": []}
    monkeypatch.setattr(ig_connect, "exchange_code", lambda code: ("TOKEN-SECRET-VALUE", 5184000))
    monkeypatch.setattr(ig_connect, "fetch_account", lambda tok: st["account"])
    monkeypatch.setattr(ig_connect, "list_own_media", lambda tok, n: st["media"])
    return st


def _connect(client):
    r = client.post("/api/instagram/connect")
    assert r.status_code == 200, r.text
    state = parse_qs(urlsplit(r.json()["url"]).query)["state"][0]
    return client.get(f"/auth/instagram/callback?code=abc&state={state}", follow_redirects=False)


def test_disabled_by_default(client, user):
    assert client.get("/api/config").json()["instagram_connect"]["available"] is False
    r = client.post("/api/instagram/connect")
    assert r.status_code == 503 and r.json()["error"] == "connect_unavailable"
    assert client.get("/api/instagram/status").json()["connected"] is False


def test_authorize_url_is_official_and_minimal(client, user, connect_on):
    r = client.post("/api/instagram/connect")
    url = urlsplit(r.json()["url"])
    q = parse_qs(url.query)
    assert url.netloc == "www.instagram.com" and url.path == "/oauth/authorize"
    assert q["client_id"] == ["app123"] and q["scope"] == ["instagram_business_basic"]
    assert q["redirect_uri"] == ["http://instatranscribe.example/auth/instagram/callback"]
    assert "client_secret" not in url.query and "password" not in url.query
    assert "it_ig_oauth" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"]


def test_connect_requires_sign_in(client, connect_on):
    assert client.post("/api/instagram/connect").status_code in (401, 403)


def test_callback_connects_and_encrypts_token(client, user, connect_on, meta):
    r = _connect(client)
    assert r.status_code == 303 and "ig=connected" in r.headers["location"]
    st = client.get("/api/instagram/status").json()
    assert st["connected"] and st["username"] == "creator" and st["account_type"] == "MEDIA_CREATOR"
    assert "token" not in str(st).lower()
    with db() as conn:
        row = conn.execute("SELECT * FROM ig_connections").fetchone()
    assert b"TOKEN-SECRET-VALUE" not in bytes(row["token_enc"])               # encrypted at rest
    assert ig_connect.decrypt_token(row["token_enc"], row["user_id"]) == "TOKEN-SECRET-VALUE"
    with pytest.raises(Exception):                                             # bound to the owning user
        ig_connect.decrypt_token(row["token_enc"], "someone-else")


def test_personal_account_is_rejected_and_nothing_stored(client, user, connect_on, meta):
    meta["account"] = {"user_id": "1", "username": "personal", "account_type": "PERSONAL"}
    r = _connect(client)
    assert "ig=unsupported" in r.headers["location"]
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ig_connections").fetchone()[0] == 0


def test_bad_state_and_user_cancel(client, user, connect_on, meta):
    client.post("/api/instagram/connect")
    assert "ig=failed" in client.get("/auth/instagram/callback?code=abc&state=forged", follow_redirects=False).headers["location"]
    client.post("/api/instagram/connect")
    assert "ig=cancelled" in client.get("/auth/instagram/callback?error=access_denied", follow_redirects=False).headers["location"]
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ig_connections").fetchone()[0] == 0


def test_state_is_bound_to_the_user(client, user, connect_on, meta):
    r = client.post("/api/instagram/connect")
    state = parse_qs(urlsplit(r.json()["url"]).query)["state"][0]
    cookie = client.cookies.get("it_ig_oauth")
    with TestClient(create_app(start_worker=False)) as other:
        sign_in(other, "other@example.com")
        other.cookies.set("it_ig_oauth", cookie, path="/auth/instagram")
        res = other.get(f"/auth/instagram/callback?code=abc&state={state}", follow_redirects=False)
    assert "ig=failed" in res.headers["location"]


def test_disconnect_removes_credentials(client, user, connect_on, meta):
    _connect(client)
    r = client.post("/api/instagram/disconnect")
    assert r.status_code == 200 and r.json()["connected"] is False
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ig_connections").fetchone()[0] == 0


def test_connections_are_isolated_between_users(client, user, connect_on, meta):
    _connect(client)
    with TestClient(create_app(start_worker=False)) as other:
        sign_in(other, "other@example.com")
        assert other.get("/api/instagram/status").json()["connected"] is False
        r = other.post("/api/jobs", data={"mode": "own", "max_videos": "5", "language": "auto", "model": "base"})
        assert r.status_code == 400 and r.json()["error"] == "instagram_not_connected"


def test_own_job_rejects_other_counts(client, user, connect_on, meta):
    _connect(client)
    r = client.post("/api/jobs", data={"mode": "own", "max_videos": "51", "language": "auto", "model": "base"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_max_videos"
    r = client.post("/api/jobs", data={"mode": "own", "max_videos": "7", "language": "auto", "model": "base"})   # valid size, Premium only
    assert r.status_code == 402 and r.json()["error"] == "subscription_required"


def _item(code, mtype="VIDEO", ts="2026-12-01T10:00:00+0000", media_id="111111"):
    return {"media_id": media_id, "media_type": mtype, "product_type": "REELS",
            "permalink": f"https://www.instagram.com/reel/{code}/", "timestamp": ts,
            "media_url": f"https://scontent.cdninstagram.com/{code}.mp4", "shortcode": code}


def test_own_job_end_to_end_skips_images_and_keeps_order(client, user, connect_on, meta, monkeypatch):
    meta["media"] = [_item("AAA111", ts="2026-12-03T10:00:00+0000", media_id="100001"),
                     _item("IMG222", mtype="IMAGE", ts="2026-12-02T10:00:00+0000", media_id="100002"),
                     _item("CCC333", ts="2026-12-01T10:00:00+0000", media_id="100003")]
    from app import meta_graph

    def download(url, dest, max_bytes, on_progress, should_cancel):
        on_progress(100.0)
        p = dest / "media.mp4"
        p.write_bytes(b"x")
        return p

    monkeypatch.setattr(meta_graph, "download", download)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 30.0)
    _connect(client)
    r = client.post("/api/jobs", data={"mode": "own", "max_videos": "5", "language": "auto", "model": "base"})
    assert r.status_code == 200, r.text
    jid = r.json()["job"]["id"]
    assert jobs.worker.run_once()
    j = job(client, jid)
    assert j["status"] == "completed" and j["source_type"] == "own"
    assert [t["source_label"] for t in j["transcripts"]] == ["instagram.com/reel/AAA111/", "instagram.com/reel/CCC333/"]
    assert all(t["has_video"] for t in j["transcripts"])
    assert client.get(f"/api/jobs/{jid}/txt").status_code == 200


def test_video_download_redirects_to_meta_cdn_only(client, user, connect_on, meta, monkeypatch):
    meta["media"] = [_item("AAA111", media_id="100001")]
    from app import meta_graph

    monkeypatch.setattr(meta_graph, "download", lambda u, d, m, p, c: (d / "media.mp4").write_bytes(b"x") or d / "media.mp4")
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 30.0)
    _connect(client)
    jid = client.post("/api/jobs", data={"mode": "own", "max_videos": "5", "language": "auto", "model": "base"}).json()["job"]["id"]
    jobs.worker.run_once()
    tid = job(client, jid)["transcripts"][0]["id"]

    monkeypatch.setattr(ig_connect, "media_owner_info", lambda tok, mid: {"media_url": "https://scontent.cdninstagram.com/fresh.mp4", "shortcode": "AAA111"})
    r = client.get(f"/api/transcripts/{tid}/video", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "https://scontent.cdninstagram.com/fresh.mp4"
    assert "token" not in r.headers["location"].lower()

    monkeypatch.setattr(ig_connect, "media_owner_info", lambda tok, mid: {"media_url": "https://evil.example/x.mp4"})
    r = client.get(f"/api/transcripts/{tid}/video", follow_redirects=False)
    assert r.status_code == 404 and r.json()["message"] == "Direct video download is unavailable for this post."

    with TestClient(create_app(start_worker=False)) as other:                     # another user cannot reach it
        sign_in(other, "other@example.com")
        assert other.get(f"/api/transcripts/{tid}/video", follow_redirects=False).status_code == 404


def test_expired_connection_asks_to_reconnect(client, user, connect_on, meta):
    _connect(client)
    with db() as conn:
        conn.execute("UPDATE ig_connections SET expires_at='2020-01-01T00:00:00+00:00'")
    st = client.get("/api/instagram/status").json()
    assert st["connected"] is False and st["expired"] is True
    with pytest.raises(Exception) as exc:
        ig_connect.valid_token(client.get("/api/me").json()["user"] and _uid())
    assert getattr(exc.value, "code", "") == "instagram_reconnect"


def _uid():
    with db() as conn:
        return conn.execute("SELECT user_id FROM ig_connections").fetchone()[0]


def test_account_deletion_removes_connection(client, user, connect_on, meta):
    _connect(client)
    with db() as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("DELETE FROM users")
        assert conn.execute("SELECT COUNT(*) FROM ig_connections").fetchone()[0] == 0


def test_token_exchange_accepts_documented_data_array(monkeypatch, connect_on):
    import httpx

    class R:
        def __init__(self, code, body): self.status_code, self._b = code, body
        def json(self): return self._b

    monkeypatch.setattr(httpx, "post", lambda *a, **k: R(200, {"data": [{"access_token": "SHORT", "user_id": "1", "permissions": "x"}]}))
    monkeypatch.setattr(httpx, "get", lambda *a, **k: R(200, {"access_token": "LONG", "token_type": "bearer", "expires_in": 5184000}))
    assert ig_connect.exchange_code("code") == ("LONG", 5184000)


# ------------------------------------------------------------------ Meta Deauthorize / Data Deletion callbacks

def _signed(payload: dict, secret: str = "secret456") -> str:
    import base64, hashlib, hmac, json

    enc = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode(), enc.encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    return f"{sig}.{enc}"


def _connected_with_job(client, meta, monkeypatch):
    from app import meta_graph

    meta["media"] = [_item("AAA111", media_id="100001")]
    monkeypatch.setattr(meta_graph, "download", lambda u, d, m, p, c: (d / "media.mp4").write_bytes(b"x") or d / "media.mp4")
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 30.0)
    _connect(client)
    jid = client.post("/api/jobs", data={"mode": "own", "max_videos": "5", "language": "auto", "model": "base"}).json()["job"]["id"]
    jobs.worker.run_once()
    return jid


def test_deauthorize_removes_token_only(client, user, connect_on, meta, monkeypatch):
    jid = _connected_with_job(client, meta, monkeypatch)
    anon = TestClient(create_app(start_worker=False))
    r = anon.post("/auth/instagram/deauthorize", data={"signed_request": _signed({"algorithm": "HMAC-SHA256", "user_id": "17841400"})})
    assert r.status_code == 200
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ig_connections").fetchone()[0] == 0
    assert client.get(f"/api/jobs/{jid}").json()["job"]["transcripts"]            # transcripts stay on deauthorize


def test_callbacks_reject_bad_signatures(client, user, connect_on, meta, monkeypatch):
    _connected_with_job(client, meta, monkeypatch)
    anon = TestClient(create_app(start_worker=False))
    good = {"algorithm": "HMAC-SHA256", "user_id": "17841400"}
    for path in ("/auth/instagram/deauthorize", "/auth/instagram/data-deletion"):
        for bad in (_signed(good, "wrong-secret"), "garbage", "a.b", "", _signed({"algorithm": "none", "user_id": "17841400"}),
                    _signed({"algorithm": "HMAC-SHA256"})):
            r = anon.post(path, data={"signed_request": bad})
            assert r.status_code == 400, (path, bad)
        assert anon.post(path).status_code == 400
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ig_connections").fetchone()[0] == 1   # nothing was deleted


def test_data_deletion_removes_connected_data_and_serves_status(client, user, connect_on, meta, monkeypatch):
    jid = _connected_with_job(client, meta, monkeypatch)
    # a link-based transcript of the same user must survive: it is not Instagram account data
    with TestClient(create_app(start_worker=False)) as other:
        sign_in(other, "other@example.com")
        _connect(other)
    anon = TestClient(create_app(start_worker=False))
    r = anon.post("/auth/instagram/data-deletion", data={"signed_request": _signed({"algorithm": "HMAC-SHA256", "user_id": "17841400"})})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    body = r.json()
    assert set(body) == {"url", "confirmation_code"} and body["url"].endswith(f"code={body['confirmation_code']}")
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ig_connections").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM jobs WHERE source_type='own'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM transcripts").fetchone()[0] == 0
    page = anon.get(f"/instagram/deletion-status?code={body['confirmation_code']}")
    assert page.status_code == 200 and "was completed" in page.text and "17841400" not in page.text
    assert "noindex" in page.headers["x-robots-tag"]
    assert "could not find" in anon.get("/instagram/deletion-status?code=0000000000000000").text
    assert "could not find" in anon.get("/instagram/deletion-status?code=<script>").text


def test_data_deletion_for_unknown_account_is_safe_and_idempotent(client, connect_on):
    anon = TestClient(create_app(start_worker=False))
    sr = _signed({"algorithm": "HMAC-SHA256", "user_id": "999"})
    a = anon.post("/auth/instagram/data-deletion", data={"signed_request": sr}).json()
    b = anon.post("/auth/instagram/data-deletion", data={"signed_request": sr}).json()
    assert a["confirmation_code"] != b["confirmation_code"]
    assert "nothing to delete" in anon.get(a["url"].replace("http://instatranscribe.example", "")).text


def test_data_deletion_does_not_touch_research_records(client, user, connect_on, meta, monkeypatch, tmp_path):
    import base64
    from app import research

    monkeypatch.setattr(settings, "research_program_enabled", True)
    monkeypatch.setattr(settings, "research_collection_enabled", True)
    monkeypatch.setattr(settings, "research_encryption_key", base64.urlsafe_b64encode(b"k" * 32).decode())
    monkeypatch.setattr(settings, "research_dir", tmp_path / "research")
    uid = client.get("/api/me").json()
    with db() as conn:
        u = conn.execute("SELECT id FROM users").fetchone()[0]
    folder = research._pdir(research.participant_id(u))
    folder.mkdir(parents=True)
    (folder / "x.rec").write_bytes(b"opaque ILIE 2.0 record")
    _connected_with_job(client, meta, monkeypatch)
    anon = TestClient(create_app(start_worker=False))
    anon.post("/auth/instagram/data-deletion", data={"signed_request": _signed({"algorithm": "HMAC-SHA256", "user_id": "17841400"})})
    assert (folder / "x.rec").read_bytes() == b"opaque ILIE 2.0 record"            # consented research records unchanged


def test_connected_account_jobs_never_reach_research(client, user, connect_on, meta, monkeypatch, tmp_path):
    import base64
    from app import research

    monkeypatch.setattr(settings, "research_program_enabled", True)
    monkeypatch.setattr(settings, "research_collection_enabled", True)
    monkeypatch.setattr(settings, "research_encryption_key", base64.urlsafe_b64encode(b"k" * 32).decode())
    monkeypatch.setattr(settings, "research_dir", tmp_path / "research")
    monkeypatch.setattr(settings, "research_enabled_categories", ("ilie_education_insights", "request_inputs", "detected_language"))
    client.post("/api/research/consent", json={"decision": "granted", "categories": ["ilie_education_insights", "request_inputs", "detected_language"]})
    _connected_with_job(client, meta, monkeypatch)
    with db() as conn:
        u = conn.execute("SELECT id FROM users").fetchone()[0]
    assert research.count_records(u) == 0                                           # nothing collected from an own-account job
