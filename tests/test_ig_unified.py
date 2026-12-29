"""Unified Login (Facebook Login for Business + Instagram API with Unified Login) for Connect Instagram.
LOGIC tests: every Meta HTTP call is answered by a local fake that follows the documented endpoints. They prove
the request shapes, token storage, account discovery, selection, isolation and the Meta callbacks with the new
identifiers. They are NOT live evidence: that needs the SToT app, a configuration ID and a real professional account."""
import base64
import hashlib
import hmac
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from app import ig_connect, jobs, meta_graph
from app.config import settings
from app.db import db
from app.errors import RetrievalError
from app.main import create_app
from conftest import job, sign_in

SECRET = "secret456"
IG1, IG2, SYSUSER, BIZ = "17841400000000001", "17841400000000002", "61500000000001", "99900000000001"


@pytest.fixture
def unified_on():
    old = (settings.instagram_connect_enabled, settings.meta_app_id, settings.meta_app_secret, settings.meta_config_id,
           settings.base_url)
    settings.instagram_connect_enabled, settings.meta_app_id, settings.meta_app_secret = True, "app123", SECRET
    settings.meta_config_id, settings.base_url = "cfg555", "http://instatranscribe.example"
    yield
    (settings.instagram_connect_enabled, settings.meta_app_id, settings.meta_app_secret, settings.meta_config_id,
     settings.base_url) = old


class FakeMeta:
    """Answers graph.facebook.com calls; records every request."""

    def __init__(self):
        self.calls = []
        self.accounts = [{"id": IG1, "username": "creator_one"}]
        self.token_response = {"access_token": "BISU-TOKEN-VALUE", "token_type": "bearer"}
        self.media = []
        self.media_error_100_once = False
        self.discovery = {}            # username -> {"account": {...}, "media": [...]} or ("error", code)
        self.bd_reject_full = False
        self.discovery_pages = {}      # username -> list of pages (each a list of media dicts); served by cursor
        self.fail_next = []            # injected failures, consumed one per Business Discovery request: ("status", 503) | ("transport",)
        self.own_pages = None          # list of pages for /media, served by the `after` parameter

    def get(self, url, params=None, headers=None, timeout=None):
        params = dict(params or {})
        self.calls.append((url, params, headers or {}))
        path = urlsplit(url).path
        j = lambda code, body: httpx.Response(code, json=body)
        if path.endswith("/oauth/access_token"):
            ok = params.get("client_id") == "app123" and params.get("client_secret") == SECRET and params.get("code") == "goodcode"
            return j(200, self.token_response) if ok else j(400, {"error": {"code": 100}})
        if (headers or {}).get("Authorization") != "Bearer BISU-TOKEN-VALUE":
            return j(401, {"error": {"code": 190}})
        if path.endswith("/me"):
            return j(200, {"client_business_id": BIZ, "id": SYSUSER})
        if path.endswith("/me/assigned_instagram_accounts"):
            return j(200, {"data": self.accounts})
        if path.endswith("/media") and self.own_pages is not None:
            idx = int(params.get("after") or 0)
            edge = {"data": self.own_pages[idx]}
            if idx + 1 < len(self.own_pages):
                edge["paging"] = {"cursors": {"after": str(idx + 1)}}   # real Business Discovery: cursor only, no `next`
            return j(200, edge)
        if path.endswith("/media"):
            if self.media_error_100_once and "caption" in params["fields"]:
                self.media_error_100_once = False
                return j(400, {"error": {"code": 100, "message": "caption"}})
            return j(200, {"data": self.media})
        tail = path.rsplit("/", 1)[-1]
        if "business_discovery" in params.get("fields", "") and self.fail_next:
            f = self.fail_next.pop(0)
            if f[0] == "transport":
                raise httpx.ConnectError("boom")
            return httpx.Response(f[1], json={"error": {"code": 2, "message": "temporary"}})
        if "business_discovery" in params.get("fields", "") and self.discovery_pages.get(
                __import__("re").search(r"username\(([^)]*)\)", params["fields"]).group(1)):
            import re as _re

            who = _re.search(r"username\(([^)]*)\)", params["fields"]).group(1)
            cur = _re.search(r"media\.after\((\w+)\)", params["fields"])
            idx = int(cur.group(1)) if cur else 0
            pages = self.discovery_pages[who]
            edge = {"data": pages[idx]}
            if idx + 1 < len(pages):
                edge["paging"] = {"cursors": {"after": str(idx + 1)}, "next": "https://graph.facebook.com/next"}
            return j(200, {"business_discovery": {**ACCOUNT, "media": edge}, "id": tail if False else "x"})
        if "business_discovery" in params.get("fields", ""):
            import re as _re

            who = _re.search(r"username\(([^)]*)\)", params["fields"]).group(1)
            d = self.discovery.get(who)
            if self.bd_reject_full and "like_count" in params["fields"]:
                return j(400, {"error": {"code": 100, "message": "field"}})
            if d is None or isinstance(d, tuple):
                return j(400, {"error": {"code": d[1] if d else 110, "message": "x"}})
            return j(200, {"business_discovery": {**d["account"], "media": {"data": d["media"]}}, "id": tail})
        if tail in (IG1, IG2):
            return j(200, {"username": "creator_one", "name": "Creator One", "followers_count": 10, "follows_count": 2, "media_count": 7})
        if tail.isdigit():
            return j(200, {"media_url": "https://scontent.cdninstagram.com/fresh.mp4", "shortcode": "AAA111"})
        return j(404, {"error": {"code": 803}})


@pytest.fixture
def meta(monkeypatch, unified_on):
    from app import ig_discovery as _d

    _d._cache.clear()                              # the lookup cache must not leak between tests
    monkeypatch.setattr(_d, "_cooldown_until", 0.0)
    fm = FakeMeta()
    monkeypatch.setattr(httpx, "get", fm.get)
    return fm


def _connect(client, code="goodcode"):
    r = client.post("/api/instagram/connect")
    assert r.status_code == 200, r.text
    state = parse_qs(urlsplit(r.json()["url"]).query)["state"][0]
    return client.get(f"/auth/instagram/callback?code={code}&state={state}", follow_redirects=False)


def _signed(payload, secret=SECRET):
    enc = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode(), enc.encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    return f"{sig}.{enc}"


def test_mode_is_selected_by_configuration_id(unified_on):
    assert settings.instagram_login_mode == "unified"
    settings.meta_config_id = ""
    assert settings.instagram_login_mode == "instagram_login"


def test_authorize_url_uses_config_id_and_no_scope(client, user, meta):
    r = client.post("/api/instagram/connect")
    u = urlsplit(r.json()["url"])
    q = parse_qs(u.query)
    assert (u.netloc, u.path) == ("www.facebook.com", "/dialog/oauth")
    assert q["config_id"] == ["cfg555"] and q["client_id"] == ["app123"] and q["response_type"] == ["code"]
    assert "scope" not in q and "client_secret" not in u.query and q["state"][0]
    assert q["redirect_uri"] == ["http://instatranscribe.example/auth/instagram/callback"]


def test_read_only_permission_set():
    """The configuration must not request messaging, publishing, comment, insights or ads permissions."""
    assert ig_connect.UNIFIED_PERMISSIONS == ("instagram_basic",)
    forbidden = ("manage_messages", "content_publish", "manage_comments", "manage_insights", "ads_", "manage_events", "shopping")
    assert not any(f in p for p in ig_connect.UNIFIED_PERMISSIONS for f in forbidden)
    src = open(ig_connect.__file__, encoding="utf-8").read()
    assert '"scope"' not in src.split("def api_connect")[1].split("else:")[0]        # unified branch sends no scope


def test_callback_exchanges_code_discovers_account_and_stores_encrypted(client, user, meta):
    r = _connect(client)
    assert "ig=connected" in r.headers["location"]
    exch = [c for c in meta.calls if c[0].endswith("/oauth/access_token")][0]
    assert exch[0].startswith("https://graph.facebook.com/v") and exch[1]["redirect_uri"].endswith("/auth/instagram/callback")
    me = [c for c in meta.calls if c[0].endswith("/me")][0]
    assert me[1]["fields"] == "client_business_id" and me[2]["Authorization"] == "Bearer BISU-TOKEN-VALUE"   # token in header, never URL
    assert not any("BISU-TOKEN-VALUE" in c[0] or "BISU-TOKEN-VALUE" in json.dumps(c[1]) for c in meta.calls)
    with db() as conn:
        row = conn.execute("SELECT * FROM ig_connections").fetchone()
    assert row["provider"] == "unified" and row["ig_user_id"] == IG1 and row["username"] == "creator_one"
    assert row["meta_user_id"] == SYSUSER and row["client_business_id"] == BIZ
    assert b"BISU-TOKEN-VALUE" not in bytes(row["token_enc"])
    assert ig_connect.decrypt_token(row["token_enc"], row["user_id"]) == "BISU-TOKEN-VALUE"
    st = client.get("/api/instagram/status").json()
    assert st["connected"] and st["mode"] == "unified" and "token" not in json.dumps(st).lower()


def test_token_without_expiry_is_stored_with_far_date_and_with_expiry_is_honoured(client, user, meta):
    _connect(client)
    with db() as conn:
        assert conn.execute("SELECT expires_at FROM ig_connections").fetchone()[0] > "2030"
    meta.token_response = {"access_token": "BISU-TOKEN-VALUE", "expires_in": 5184000}
    _connect(client)
    with db() as conn:
        assert conn.execute("SELECT expires_at FROM ig_connections").fetchone()[0] < "2027-03"
    with db() as conn:
        conn.execute("UPDATE ig_connections SET expires_at='2020-01-01T00:00:00+00:00'")
    assert client.get("/api/instagram/status").json()["expired"] is True


def test_no_professional_account_shared_is_unsupported_and_nothing_stored(client, user, meta):
    meta.accounts = []
    assert "ig=unsupported" in _connect(client).headers["location"]
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ig_connections").fetchone()[0] == 0


def test_bad_code_fails_cleanly(client, user, meta):
    assert "ig=failed" in _connect(client, code="wrong").headers["location"]
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ig_connections").fetchone()[0] == 0


def test_multiple_accounts_can_be_selected_only_from_discovered_ones(client, user, meta):
    meta.accounts = [{"id": IG1, "username": "creator_one"}, {"id": IG2, "username": "creator_two"}]
    _connect(client)
    st = client.get("/api/instagram/status").json()
    assert [a["id"] for a in st["accounts"]] == [IG1, IG2] and st["selected_account"] == IG1
    assert client.post("/api/instagram/account", json={"id": "123456789012345"}).status_code == 400   # not shared by Meta
    r = client.post("/api/instagram/account", json={"id": IG2})
    assert r.status_code == 200 and r.json()["username"] == "creator_two" and r.json()["selected_account"] == IG2
    with TestClient(create_app(start_worker=False)) as other:
        sign_in(other, "other@example.com")
        assert other.post("/api/instagram/account", json={"id": IG2}).status_code == 400            # cannot touch another user's data


def test_own_media_job_uses_the_selected_account_and_read_only_fields(client, user, meta, monkeypatch):
    meta.media = [{"id": "100001", "media_type": "VIDEO", "permalink": "https://www.instagram.com/reel/AAA111/",
                   "timestamp": "2026-12-03T10:00:00+0000", "media_url": "https://scontent.cdninstagram.com/a.mp4",
                   "shortcode": "AAA111", "caption": "Hi #tag", "like_count": 4, "comments_count": 1},
                  {"id": "100002", "media_type": "IMAGE", "permalink": "https://www.instagram.com/p/IMG222/",
                   "timestamp": "2026-12-02T10:00:00+0000", "media_url": "https://scontent.cdninstagram.com/i.jpg", "shortcode": "IMG222"}]
    def download(url, dest, max_bytes, on_progress, should_cancel):
        f = dest / "media.mp4"
        f.write_bytes(b"x")
        return f

    monkeypatch.setattr(meta_graph, "download", download)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 30.0)
    _connect(client)
    jid = client.post("/api/jobs", data={"mode": "own", "max_videos": "5", "language": "auto", "model": "base"}).json()["job"]["id"]
    jobs.worker.run_once()
    j = job(client, jid)
    assert j["status"] == "completed" and [t["source_label"] for t in j["transcripts"]] == ["instagram.com/reel/AAA111/"]
    media_call = [c for c in meta.calls if c[0].endswith(f"/{IG1}/media")][0]
    assert set(media_call[1]["fields"].split(",")) <= set(ig_connect.MEDIA_FIELDS_FULL.split(","))   # read-only fields only
    ilie = client.get(f"/api/jobs/{jid}/ilie")
    doc = json.loads(ilie.text)[0]
    assert doc["account"]["followers_count"] == 10 and doc["engagement"]["likes"] == 4 and doc["engagement"]["views"] is None
    tid = j["transcripts"][0]["id"]
    link = client.get(f"/api/transcripts/{tid}/video-link").json()
    assert link["url"] == "https://scontent.cdninstagram.com/fresh.mp4" and link["filename"].endswith("-AAA111.mp4")


def test_unavailable_field_falls_back_without_caption(client, user, meta):
    _connect(client)
    meta.media_error_100_once = True
    meta.media = [{"id": "100001", "media_type": "VIDEO", "permalink": "https://www.instagram.com/reel/AAA111/",
                   "timestamp": "2026-12-03T10:00:00+0000", "media_url": "https://scontent.cdninstagram.com/a.mp4", "shortcode": "AAA111"}]
    token = ig_connect.valid_token(_uid())
    items = ig_connect.list_own_media(token, 5)
    assert items[0]["caption"] is None and items[0]["shortcode"] == "AAA111"
    media_calls = [c for c in meta.calls if c[0].endswith("/media")]
    assert "caption" in media_calls[0][1]["fields"] and "caption" not in media_calls[1][1]["fields"]


def _uid():
    with db() as conn:
        return conn.execute("SELECT user_id FROM ig_connections").fetchone()[0]


def test_expired_token_asks_to_reconnect_and_401_is_reconnect(client, user, meta, monkeypatch):
    _connect(client)
    uid = _uid()
    tok = ig_connect.valid_token(uid)
    assert tok.provider == "unified" and tok.ig_user_id == IG1
    meta.get = lambda *a, **k: httpx.Response(401, json={"error": {"code": 190}})
    monkeypatch.setattr(httpx, "get", meta.get)
    with pytest.raises(Exception) as exc:
        ig_connect.list_own_media(tok, 5)
    assert getattr(exc.value, "code", "") == "instagram_reconnect"


# ------------------------------------------------------------------ deauthorization and data deletion with the new identifiers

@pytest.mark.parametrize("ident", [IG1, SYSUSER, BIZ], ids=["instagram_account_id", "app_scoped_system_user_id", "client_business_id"])
def test_deauthorize_accepts_every_unified_identifier(client, user, meta, ident):
    _connect(client)
    anon = TestClient(create_app(start_worker=False))
    assert anon.post("/auth/instagram/deauthorize", data={"signed_request": _signed({"algorithm": "HMAC-SHA256", "user_id": ident})}).status_code == 200
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ig_connections").fetchone()[0] == 0


def test_data_deletion_with_any_shared_account_id_and_unknown_ids(client, user, meta, monkeypatch):
    meta.accounts = [{"id": IG1, "username": "creator_one"}, {"id": IG2, "username": "creator_two"}]
    _connect(client)
    anon = TestClient(create_app(start_worker=False))
    unknown = anon.post("/auth/instagram/data-deletion", data={"signed_request": _signed({"algorithm": "HMAC-SHA256", "user_id": "555555555555"})}).json()
    assert "nothing to delete" in anon.get(unknown["url"].replace("http://instatranscribe.example", "")).text
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ig_connections").fetchone()[0] == 1       # an unrelated ID deletes nothing
    ok = anon.post("/auth/instagram/data-deletion", data={"signed_request": _signed({"algorithm": "HMAC-SHA256", "user_id": IG2})})
    assert ok.status_code == 200 and set(ok.json()) == {"url", "confirmation_code"}          # the second shared account matches too
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ig_connections").fetchone()[0] == 0


def test_callbacks_need_the_meta_app_secret_not_the_config_id(client, user, meta):
    _connect(client)
    anon = TestClient(create_app(start_worker=False))
    bad = _signed({"algorithm": "HMAC-SHA256", "user_id": IG1}, secret="cfg555")
    assert anon.post("/auth/instagram/data-deletion", data={"signed_request": bad}).status_code == 400
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ig_connections").fetchone()[0] == 1


def test_legacy_connection_rows_keep_working_after_migration(client, user):
    """A row created by the Instagram-Login flow (no provider data) still reads as instagram_login."""
    with db() as conn:
        u = conn.execute("SELECT id FROM users").fetchone()[0]
        conn.execute("INSERT INTO ig_connections(user_id, ig_user_id, username, account_type, token_enc, expires_at, connected_at) "
                     "VALUES(?,?,?,?,?,?,?)", (u, "1784", "legacy", "BUSINESS", ig_connect.encrypt_token("t", u), "2999-01-01T00:00:00+00:00", "2026-12-19T00:00:00+00:00"))
        assert conn.execute("SELECT provider FROM ig_connections").fetchone()[0] == "instagram_login"
    old = (settings.instagram_connect_enabled, settings.meta_app_id, settings.meta_app_secret)
    settings.instagram_connect_enabled, settings.meta_app_id, settings.meta_app_secret = True, "a", "b"
    try:
        tok = ig_connect.valid_token(u)
        assert str(tok) == "t" and getattr(tok, "provider", "instagram_login") == "instagram_login"
    finally:
        settings.instagram_connect_enabled, settings.meta_app_id, settings.meta_app_secret = old


# ------------------------------------------------------------------ authorized owner testing + own-profile URL

@pytest.fixture
def owner_only(monkeypatch):
    monkeypatch.setattr(settings, "instagram_connect_owner_only", True)
    monkeypatch.setenv("OWNER_TRANSCRIPTION_EMAIL", "owner@example.com")


def test_owner_only_phase_public_config_and_non_owner(client, user, meta, owner_only):
    assert client.get("/api/config").json()["instagram_connect"]["available"] is False       # signed-out visitors: "unavailable"
    st = client.get("/api/instagram/status").json()
    assert st["available"] is False
    r = client.post("/api/instagram/connect")
    assert r.status_code == 503 and r.json()["error"] == "connect_unavailable"
    r = client.post("/api/jobs", data={"mode": "own", "max_videos": "5", "language": "auto", "model": "base"})
    assert r.status_code == 503


def test_owner_can_connect_in_the_owner_only_phase(meta, owner_only):
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")
        assert owner.get("/api/instagram/status").json()["available"] is True
        assert "ig=connected" in _connect(owner).headers["location"]
        assert owner.get("/api/instagram/status").json()["connected"] is True


def test_profile_url_of_the_connected_account_runs_the_latest_five(meta, owner_only, monkeypatch):
    monkeypatch.setattr(settings, "instagram_profiles_enabled", False)      # production default: no general profile listing
    meta.media = [{"id": f"10000{i}", "media_type": "VIDEO", "permalink": f"https://www.instagram.com/reel/AAA11{i}/",
                   "timestamp": f"2026-12-0{i}T10:00:00+0000", "media_url": f"https://scontent.cdninstagram.com/{i}.mp4", "shortcode": f"AAA11{i}"}
                  for i in range(1, 7)]

    def download(url, dest, max_bytes, on_progress, should_cancel):
        f = dest / "media.mp4"
        f.write_bytes(b"x")
        return f

    monkeypatch.setattr(meta_graph, "download", download)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 30.0)
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")
        # not connected yet: the profile URL is refused with the standard message and nothing is charged
        r = owner.post("/api/jobs", data={"mode": "link", "url": "https://www.instagram.com/creator_one/", "max_videos": "5", "language": "auto", "model": "base"})
        assert r.status_code == 400 and r.json()["error"] == "profiles_unavailable"
        _connect(owner)
        r = owner.post("/api/jobs", data={"mode": "link", "url": "https://www.instagram.com/Creator_One/", "max_videos": "5", "language": "auto", "model": "base"})
        assert r.status_code == 200, r.text
        jid = r.json()["job"]["id"]
        assert r.json()["job"]["source_type"] == "own"
        jobs.worker.run_once()
        j = job(owner, jid)
        assert j["status"] == "completed" and len(j["transcripts"]) == 5                       # latest five only, newest first
        assert j["transcripts"][0]["source_label"].endswith("AAA116/")
        # somebody else's profile goes through Business Discovery (the fake knows no such professional account)
        r = owner.post("/api/jobs", data={"mode": "link", "url": "https://www.instagram.com/someone_else/", "max_videos": "5", "language": "auto", "model": "base"})
        assert r.status_code == 400 and r.json()["error"] == "profile_not_professional"
        # a post link still goes the normal way
        assert owner.post("/api/jobs", data={"mode": "link", "url": "https://www.instagram.com/reel/ABCdef123/", "max_videos": "1", "language": "auto", "model": "base"}).status_code == 200


# ------------------------------------------------------------------ Business Discovery (other public professional profiles)

def _bd_media(n=7, with_url=False, images=2):
    out = []
    for i in range(1, n + 1):
        m = {"id": f"2000{i}", "media_type": "IMAGE" if i <= images else "VIDEO", "media_product_type": "REELS" if i > images else "FEED",
             "permalink": f"https://www.instagram.com/reel/BBB22{i}/", "timestamp": f"2026-12-0{i}T10:00:00+0000",
             "caption": f"caption {i} #tag", "like_count": 10 * i, "comments_count": i, "view_count": 100 * i}
        if with_url and m["media_type"] == "VIDEO":
            m["media_url"] = f"https://scontent.cdninstagram.com/v{i}.mp4"
        out.append(m)
    return out


ACCOUNT = {"username": "ted_like", "name": "Ted Like", "biography": "bio", "website": "https://x.example", "followers_count": 8000000,
           "follows_count": 342, "media_count": 2803, "profile_picture_url": "https://scontent.cdninstagram.com/p.jpg"}


def _owner(meta, monkeypatch):
    monkeypatch.setattr(settings, "instagram_profiles_enabled", False)            # production default: no anonymous profile listing
    monkeypatch.setattr(settings, "instagram_connect_owner_only", True)
    monkeypatch.setenv("OWNER_TRANSCRIPTION_EMAIL", "owner@example.com")


def _post(owner, url):
    return owner.post("/api/jobs", data={"mode": "link", "url": url, "max_videos": "5", "language": "auto", "model": "base"})


def test_discovery_without_media_access_returns_only_links(meta, monkeypatch):
    _owner(meta, monkeypatch)
    monkeypatch.setattr(settings, "instagram_links_enabled", False)               # no per-post fallback: links only
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": _bd_media()}
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")
        _connect(owner)
        before = owner.get("/api/me").json()["quota"]
        r = _post(owner, "https://www.instagram.com/ted_like/")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["links_only"] is True and "job" not in body
        assert [i["permalink"] for i in body["items"]] == [f"https://www.instagram.com/reel/BBB22{i}/" for i in (7, 6, 5, 4, 3)]
        assert all(i["media_type"] == "VIDEO" and i["media_available"] is False for i in body["items"])
        assert body["items"][0]["timestamp"].startswith("2026-12-07") and body["items"][0]["view_count"] == 700
        assert body["account"]["followers_count"] == 8000000 and body["account"]["name"] == "Ted Like"
        assert "profile_picture_url" not in body["account"] and "media_url" not in json.dumps(body["items"])
        assert "ilie" not in body and "json" not in json.dumps(body).lower()          # customer-facing responses carry no JSON/research payload
        from app import api as _api

        docs = _api._discovery_ilie(list(ig_discovery._cache.values())[0][1])         # the internal builder still produces the records
        assert len(docs) == 5 and docs[0]["source"]["authorization_type"] == "instagram_business_discovery"
        assert docs[0]["metadata"]["published_at"].startswith("2026-12-07") and docs[0]["metadata"]["hashtags"] == ["tag"]
        assert docs[0]["account"]["creator_username"] == "ted_like" and docs[0]["engagement"]["views"] == 700
        assert docs[0]["transcript"]["text"] is None and docs[0]["performance"]["outcome"] == "not_transcribed"
        assert owner.get("/api/me").json()["quota"] == before                  # nothing charged, no job
        assert owner.get("/api/jobs/active").json()["job"] is None
        bd = [c for c in meta.calls if "business_discovery" in c[1].get("fields", "")]
        assert bd and all("access_token" not in c[1] for c in bd)               # token only in the Authorization header


def test_discovery_with_media_access_transcribes_and_skips_unavailable(meta, monkeypatch):
    _owner(meta, monkeypatch)
    monkeypatch.setattr(settings, "instagram_links_enabled", False)               # no anonymous per-post fallback in this test
    media = _bd_media(with_url=True)
    del media[-1]["media_url"]                                                    # the newest video has no authorised file
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": media}
    downloaded = []

    def download(url, dest, max_bytes, on_progress, should_cancel):
        downloaded.append(url)
        f = dest / "media.mp4"
        f.write_bytes(b"x")
        return f

    monkeypatch.setattr(meta_graph, "download", download)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 30.0)
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")
        _connect(owner)
        r = _post(owner, "https://www.instagram.com/Ted_Like/")
        assert r.status_code == 200, r.text
        jid = r.json()["job"]["id"]
        assert r.json()["job"]["source_type"] == "discover"
        jobs.worker.run_once()
        j = job(owner, jid)
        assert j["status"] == "completed"
        done = [t for t in j["transcripts"] if t["status"] == "completed"]
        skipped = [t for t in j["transcripts"] if t["status"] == "skipped"]
        assert len(done) == 4 and len(skipped) == 1 and skipped[0]["error_code"] == "media_unavailable"
        assert len(downloaded) == 4 and all(u.startswith("https://scontent.cdninstagram.com/") for u in downloaded)
        # video availability is independent of transcription: completed posts can be saved, the one without an authorised file cannot
        assert all(t["can_video"] is True for t in done) and skipped[0]["can_video"] is False
        ilie = owner.get(f"/api/jobs/{jid}/ilie").json()
        assert len(ilie) == 4 and ilie[0]["source"]["authorization_type"] == "instagram_business_discovery"
        assert ilie[0]["account"]["followers_count"] == 8000000 and ilie[0]["metadata"]["published_at"]
        assert ilie[0]["data_quality"]["metadata_provider"] == "instagram_business_discovery"


def _expire_wait(jid):
    from app.db import iso, utcnow
    from datetime import timedelta
    with db() as conn:
        conn.execute("UPDATE jobs SET not_before=? WHERE id=?", (iso(utcnow() - timedelta(seconds=1)), jid))


def _accounting(j):
    """Every requested post is in exactly one visible state."""
    s = j["summary"]
    assert s["requested"] == j["total_videos"]
    assert s["completed"] + s["deferred"] + s["failed"] + s["skipped"] + s["pending"] == s["requested"], s
    idxs = [t["idx"] for t in j["transcripts"]]
    assert len(idxs) == len(set(idxs))                                              # no post is listed twice
    return s


def _fake_anon(monkeypatch, behaviour, calls):
    def anon(entry, vdir, max_bytes, on_progress, should_cancel, prefer_video=False):
        calls.append(entry.url)
        outcome = behaviour(len(calls), entry)
        if outcome:
            raise RetrievalError(outcome, outcome)
        f = vdir / "media.mp4"
        f.write_bytes(b"x")
        return f

    monkeypatch.setattr(jobs.instagram, "download_media", anon)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 30.0)
    monkeypatch.setattr(jobs, "_ANON_GAP_S", 0.0)
    monkeypatch.setattr(jobs.instagram, "_anon_cooldown_until", 0.0)


def test_rate_limit_defers_the_remaining_posts_and_resumes_them(meta, monkeypatch):
    """r8: a 429 on the anonymous path used to mark every remaining post 'video not available' for good."""
    _owner(meta, monkeypatch)
    monkeypatch.setattr(settings, "instagram_links_enabled", True)
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": _bd_media()}        # Meta lists 5 videos, no file URLs
    calls = []
    _fake_anon(monkeypatch, lambda n, e: "rate_limited" if n == 3 else None, calls)
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")
        _connect(owner)
        r = _post(owner, "https://www.instagram.com/ted_like/?jplx=Zm5ycnZjbzJsamJr")
        assert r.status_code == 200 and "links_only" not in r.json(), r.text
        jid = r.json()["job"]["id"]
        jobs.worker.run_once()
        j = job(owner, jid)
        assert j["status"] == "queued" and j["retry"] == {"round": 1, "of": 3} and j["next_at"]
        s = _accounting(j)
        assert (s["completed"], s["deferred"], s["skipped"]) == (2, 3, 0)
        assert len(calls) == 3                                                      # nothing more is requested once Instagram says wait
        assert [t["status"] for t in j["transcripts"]] == ["completed", "completed", "deferred", "deferred", "deferred"]
        assert not any(t["error_code"] == "no_speech" for t in j["transcripts"])
        again = owner.post("/api/jobs", data={"mode": "link", "url": "https://www.instagram.com/ted_like/", "max_videos": "5",
                                              "language": "auto", "model": "base"})
        assert again.status_code == 409                                             # one active job per user
        jobs.worker.run_once()                                                      # not yet due: nothing happens
        assert job(owner, jid)["status"] == "queued" and len(calls) == 3
        _expire_wait(jid)
        _fake_anon(monkeypatch, lambda n, e: None, calls)                           # Instagram recovered
        jobs.worker.run_once()
        j = job(owner, jid)
        s = _accounting(j)
        assert j["status"] == "completed" and (s["completed"], s["deferred"]) == (5, 0), j
        assert [t["idx"] for t in j["transcripts"]] == [1, 2, 3, 4, 5] and j["message"] == "Completed 5 of 5 posts."


def test_rate_limit_retries_are_bounded_and_the_reason_is_reported(meta, monkeypatch):
    _owner(meta, monkeypatch)
    monkeypatch.setattr(settings, "instagram_links_enabled", True)
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": _bd_media()}
    calls = []
    _fake_anon(monkeypatch, lambda n, e: None if n <= 1 else "rate_limited", calls)
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")
        _connect(owner)
        jid = _post(owner, "https://www.instagram.com/ted_like/").json()["job"]["id"]
        for _ in range(len(jobs.DEFER_BACKOFF_S) + 1):
            jobs.worker.run_once()
            if job(owner, jid)["status"] not in ("queued", "running"):
                break
            _expire_wait(jid)
        j = job(owner, jid)
        s = _accounting(j)
        assert j["status"] == "completed" and s["completed"] == 1 and s["deferred"] == 0 and s["skipped"] == 4
        assert {t["error_code"] for t in j["transcripts"] if t["status"] == "skipped"} == {"rate_limit_skipped"}
        assert "4 Instagram rate limit" in j["message"]
        assert len(calls) <= 1 + len(jobs.DEFER_BACKOFF_S) + 1                      # one probe per round, never a hammering loop


def test_all_posts_rate_limited_ends_failed_and_refunded(meta, monkeypatch):
    _owner(meta, monkeypatch)
    monkeypatch.setattr(settings, "instagram_links_enabled", True)
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": _bd_media()}
    _fake_anon(monkeypatch, lambda n, e: "rate_limited", [])
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")
        _connect(owner)
        jid = _post(owner, "https://www.instagram.com/ted_like/").json()["job"]["id"]
        for _ in range(len(jobs.DEFER_BACKOFF_S) + 1):
            jobs.worker.run_once()
            _expire_wait(jid)
        j = job(owner, jid)
        s = _accounting(j)
        assert j["status"] == "failed" and j["error_code"] == "no_eligible_videos" and s["skipped"] == 5
        with db() as conn:
            assert conn.execute("SELECT request_refunded FROM jobs WHERE id=?", (jid,)).fetchone()[0] == 1


def test_individual_failures_do_not_poison_the_other_posts(meta, monkeypatch):
    """Mixed batch: restricted, not found, a no-audio video and good posts: each gets its own reason; none is no speech."""
    _owner(meta, monkeypatch)
    monkeypatch.setattr(settings, "instagram_links_enabled", True)
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": _bd_media()}
    plan = {1: None, 2: "instagram_restricted", 3: None, 4: "not_found", 5: "no_audio_track"}
    _fake_anon(monkeypatch, lambda n, e: plan[n], [])
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")
        _connect(owner)
        jid = _post(owner, "https://www.instagram.com/ted_like/").json()["job"]["id"]
        jobs.worker.run_once()
        j = job(owner, jid)
        s = _accounting(j)
        assert j["status"] == "completed" and s["completed"] == 2 and s["skipped"] == 3
        assert [t["error_code"] for t in j["transcripts"]] == [None, "provider_restricted", None, "media_unavailable", "no_audio_track"]


def test_repeated_restrictions_stop_further_requests_but_every_post_is_listed(meta, monkeypatch):
    _owner(meta, monkeypatch)
    monkeypatch.setattr(settings, "instagram_links_enabled", True)
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": _bd_media(n=9, images=0)}
    calls = []
    _fake_anon(monkeypatch, lambda n, e: "instagram_restricted", calls)
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")
        _connect(owner)
        jid = _post(owner, "https://www.instagram.com/ted_like/").json()["job"]["id"]
        jobs.worker.run_once()
        j = job(owner, jid)
        s = _accounting(j)
        assert len(calls) == 3 and s["skipped"] == 5 and j["status"] == "failed"
        assert {t["error_code"] for t in j["transcripts"]} == {"provider_restricted"}


def test_discovery_errors_and_field_fallback(meta, monkeypatch):
    _owner(meta, monkeypatch)
    monkeypatch.setattr(settings, "instagram_links_enabled", False)               # no per-post fallback: links only
    meta.discovery["private_one"] = ("error", 110)
    meta.discovery["blocked"] = ("error", 10)
    meta.discovery["ted_like"] = {"account": {"username": "ted_like", "followers_count": 5, "media_count": 9}, "media": _bd_media()}
    meta.bd_reject_full = True                                                    # richer fields refused: the basic query still works
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")
        _connect(owner)
        r = _post(owner, "https://www.instagram.com/private_one/")
        assert r.status_code == 400 and r.json()["error"] == "profile_not_professional"
        r = _post(owner, "https://www.instagram.com/blocked/")
        assert r.status_code == 400 and r.json()["error"] == "discovery_not_permitted"
        r = _post(owner, "https://www.instagram.com/ted_like/")
        assert r.status_code == 200 and r.json()["links_only"] is True and len(r.json()["items"]) == 5


def test_discovery_needs_an_authorised_owner_connection(meta, monkeypatch):
    _owner(meta, monkeypatch)
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": _bd_media()}
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")                                       # owner, but not connected yet
        r = _post(owner, "https://www.instagram.com/ted_like/")
        assert r.status_code == 400 and r.json()["error"] == "profiles_unavailable"
    with TestClient(create_app(start_worker=False)) as other:
        sign_in(other, "someone@example.com")                                     # not the owner: Connect is closed to them
        r = _post(other, "https://www.instagram.com/ted_like/")
        assert r.status_code == 400 and r.json()["error"] == "profiles_unavailable"
    assert not [c for c in meta.calls if "business_discovery" in c[1].get("fields", "")]


# ------------------------------------------------------------------ Instagram batch size: 1..50, free up to 5, Premium above

from app import ig_discovery, youtube as yt


def _open_phase(monkeypatch):
    """Normal (not owner-only) phase so an ordinary user can connect; profile listing off like production."""
    monkeypatch.setattr(settings, "instagram_profiles_enabled", False)
    monkeypatch.setattr(settings, "instagram_connect_owner_only", False)
    monkeypatch.setattr(settings, "instagram_batch_interval_s", 0)


def _count_post(c, url, n):
    return c.post("/api/jobs", data={"mode": "link", "url": url, "max_videos": str(n), "language": "auto", "model": "base"})


def test_batch_size_rules_free_premium_owner(meta, monkeypatch):
    _open_phase(monkeypatch)
    monkeypatch.setattr(settings, "instagram_links_enabled", False)               # counts listed items, no per-post fallback
    monkeypatch.setenv("OWNER_TRANSCRIPTION_EMAIL", "owner@example.com")
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": _bd_media(n=60, images=0)}
    with TestClient(create_app(start_worker=False)) as free:
        sign_in(free, "free@example.com")
        _connect(free)
        for n in (1, 5):                                                       # free: 1..5
            r = _count_post(free, "https://www.instagram.com/ted_like/", n)
            assert r.status_code == 200 and len(r.json()["items"]) == n, (n, r.text)
        for n in (6, 50):                                                      # valid sizes, Premium only
            r = _count_post(free, "https://www.instagram.com/ted_like/", n)
            assert r.status_code == 402 and r.json()["error"] == "subscription_required" and r.json()["redirect"] == "/#subscription"
        for n in (0, 51, 500, -3):                                             # outside 1..50 for everybody
            r = _count_post(free, "https://www.instagram.com/ted_like/", n)
            assert r.status_code == 400 and r.json()["error"] == "invalid_max_videos", n
        assert [c for c in meta.calls if "business_discovery" in c[1].get("fields", "")]
    with TestClient(create_app(start_worker=False)) as prem:
        sign_in(prem, "premium@example.com")
        _connect(prem)
        with db() as conn:
            uid = conn.execute("SELECT id FROM users WHERE email=?", ("premium@example.com",)).fetchone()["id"]
        yt.grant(uid, "monthly", 100, days=30)
        r = _count_post(prem, "https://www.instagram.com/ted_like/", 50)
        assert r.status_code == 200 and len(r.json()["items"]) == 50
        assert _count_post(prem, "https://www.instagram.com/ted_like/", 51).status_code == 400
        # scan size: one request carries ~3x the wanted videos, capped at 100 items
        assert any("media.limit(100)" in c[1].get("fields", "") for c in meta.calls)
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")                                    # owner: Premium sizes without any plan
        _connect(owner)
        r = _count_post(owner, "https://www.instagram.com/ted_like/", 50)
        assert r.status_code == 200 and len(r.json()["items"]) == 50
        assert _count_post(owner, "https://www.instagram.com/ted_like/", 51).status_code == 400    # the cap applies to the owner too


def test_own_account_batch_uses_the_same_rule(meta, monkeypatch):
    _open_phase(monkeypatch)
    with TestClient(create_app(start_worker=False)) as free:
        sign_in(free, "free2@example.com")
        _connect(free)
        assert free.post("/api/jobs", data={"mode": "own", "max_videos": "10", "language": "auto", "model": "base"}).status_code == 402
        assert free.post("/api/jobs", data={"mode": "own", "max_videos": "5", "language": "auto", "model": "base"}).status_code == 200


def test_public_config_exposes_the_batch_limits(client):
    b = client.get("/api/config").json()["instagram_batch"]
    assert b == {"min": 1, "max": 50, "free_max": 5, "default": 5, "quick": [5, 10, 20, 50]}


def test_discovery_cache_and_retry_after(meta, monkeypatch):
    _open_phase(monkeypatch)
    monkeypatch.setattr(settings, "instagram_links_enabled", False)               # counts listed items, no per-post fallback
    ig_discovery._cache.clear()
    monkeypatch.setattr(ig_discovery, "_cooldown_until", 0.0)
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": _bd_media(n=10, images=0)}
    with TestClient(create_app(start_worker=False)) as c:
        sign_in(c, "cache@example.com")
        _connect(c)
        _count_post(c, "https://www.instagram.com/ted_like/", 5)
        n1 = len([x for x in meta.calls if "business_discovery" in x[1].get("fields", "")])
        _count_post(c, "https://www.instagram.com/ted_like/", 5)                # identical request: served from the cache
        assert len([x for x in meta.calls if "business_discovery" in x[1].get("fields", "")]) == n1
        # Meta asks us to slow down: Retry-After is honoured and later calls do not hit the API
        ig_discovery._cache.clear()
        orig = meta.get

        def limited(url, params=None, headers=None, timeout=None):
            if "business_discovery" in (params or {}).get("fields", ""):
                meta.calls.append((url, dict(params), headers or {}))
                return httpx.Response(429, json={"error": {"code": 4, "message": "limit"}}, headers={"Retry-After": "120"})
            return orig(url, params=params, headers=headers, timeout=timeout)

        monkeypatch.setattr(httpx, "get", limited)
        r = _count_post(c, "https://www.instagram.com/ted_like/", 4)
        assert r.status_code == 400 and r.json()["error"] == "rate_limited" and "2 min" in r.json()["message"]
        before = len(meta.calls)
        r = _count_post(c, "https://www.instagram.com/ted_like/", 3)            # inside the cool-down: no new API call
        assert r.status_code == 400 and r.json()["error"] == "rate_limited" and len(meta.calls) == before


def test_sequential_items_are_paced_by_the_configured_interval(meta, monkeypatch):
    import time

    _open_phase(monkeypatch)
    ig_discovery._cache.clear()
    monkeypatch.setattr(ig_discovery, "_cooldown_until", 0.0)
    monkeypatch.setattr(settings, "instagram_batch_interval_s", 0.3)
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": _bd_media(n=4, with_url=True, images=0)}

    def download(url, dest, max_bytes, on_progress, should_cancel):
        f = dest / "media.mp4"
        f.write_bytes(b"x")
        return f

    monkeypatch.setattr(meta_graph, "download", download)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 30.0)
    with TestClient(create_app(start_worker=False)) as c:
        sign_in(c, "pace@example.com")
        _connect(c)
        r = _count_post(c, "https://www.instagram.com/ted_like/", 4)
        assert r.status_code == 200, r.text
        t0 = time.monotonic()
        jobs.worker.run_once()
        assert time.monotonic() - t0 >= 0.85                                    # 3 gaps of 0.3 s between the 4 items
        assert job(c, r.json()["job"]["id"])["status"] == "completed"


def test_fewer_videos_than_requested_is_stated(meta, monkeypatch):
    _owner(meta, monkeypatch)
    monkeypatch.setattr(settings, "instagram_links_enabled", False)               # counts listed items, no per-post fallback
    monkeypatch.setattr(settings, "instagram_batch_interval_s", 0)
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": _bd_media(n=7, images=2)}      # 5 videos among 7 posts
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")
        _connect(owner)
        r = _count_post(owner, "https://www.instagram.com/ted_like/", 20)
        body = r.json()
        assert r.status_code == 200 and body["requested"] == 20 and body["found"] == 5 and len(body["items"]) == 5
        assert "Found 5 of the 20 videos requested" in body["message"]


def test_discovered_post_video_link_is_resolved_fresh_and_independent_of_transcription(meta, monkeypatch):
    _owner(meta, monkeypatch)
    monkeypatch.setattr(settings, "instagram_links_enabled", False)               # no anonymous per-post fallback in this test
    monkeypatch.setattr(settings, "instagram_batch_interval_s", 0)
    media = _bd_media(with_url=True, images=0, n=5)
    del media[-1]["media_url"]                                                   # newest post: no authorised file
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": media}

    def download(url, dest, max_bytes, on_progress, should_cancel):
        f = dest / "media.mp4"
        f.write_bytes(b"x")
        return f

    monkeypatch.setattr(meta_graph, "download", download)
    monkeypatch.setattr(jobs, "probe_duration", lambda p: 30.0)
    with TestClient(create_app(start_worker=False)) as owner:
        sign_in(owner, "owner@example.com")
        _connect(owner)
        r = _count_post(owner, "https://www.instagram.com/ted_like/", 5)
        jid = r.json()["job"]["id"]
        jobs.worker.run_once()
        rows = job(owner, jid)["transcripts"]
        done = [t for t in rows if t["status"] == "completed"][0]
        gone = [t for t in rows if t["error_code"] == "media_unavailable"][0]
        ig_discovery._cache.clear()                                               # a later request: the URL is looked up again
        calls = len([c for c in meta.calls if "business_discovery" in c[1].get("fields", "")])
        v = owner.get(f"/api/transcripts/{done['id']}/video-link")
        assert v.status_code == 200 and v.json()["download_url"].endswith("?dl=1") and v.json()["url"].startswith("https://scontent.cdninstagram.com/")
        assert len([c for c in meta.calls if "business_discovery" in c[1].get("fields", "")]) == calls + 1     # fresh lookup, not a stored link
        assert owner.get(f"/api/transcripts/{gone['id']}/video-link").status_code == 404                     # no authorised file: no download
        # the link has expired / Meta stopped offering the file: the request is refused instead of returning a dead URL
        ig_discovery._cache.clear()
        for m in meta.discovery["ted_like"]["media"]:
            m.pop("media_url", None)
        assert owner.get(f"/api/transcripts/{done['id']}/video-link").status_code == 404


# ------------------------------------------------------------------ pagination, dedupe, bounds and retry

def _pg(i, kind="VIDEO", day=None, with_url=False):
    m = {"id": f"9{i:04d}", "media_type": kind, "media_product_type": "REELS" if kind == "VIDEO" else "FEED",
         "permalink": f"https://www.instagram.com/reel/PG{i:04d}/", "timestamp": f"2026-11-{(day or (i % 27) + 1):02d}T10:00:00+0000",
         "caption": f"c{i}", "like_count": i, "comments_count": 1, "view_count": 10 * i}
    if with_url and kind == "VIDEO":
        m["media_url"] = f"https://scontent.cdninstagram.com/pg{i}.mp4"
    return m


def test_discovery_paginates_until_enough_videos_and_dedupes(meta, monkeypatch):
    _open_phase(monkeypatch)
    monkeypatch.setattr(settings, "instagram_page_delay_s", 0)
    page1 = [_pg(i, "IMAGE") for i in range(1, 6)] + [_pg(6), _pg(7)]
    page2 = [_pg(7)] + [_pg(i) for i in range(8, 13)]                       # post 7 repeats across pages
    meta.discovery_pages["ted_like"] = [page1, page2]
    with TestClient(create_app(start_worker=False)) as c:
        sign_in(c, "pg@example.com")
        _connect(c)
        with db() as conn:
            uid = conn.execute("SELECT id FROM users WHERE email=?", ("pg@example.com",)).fetchone()["id"]
        disc = ig_discovery.discover(uid, "ted_like", 10)
        links = [i["permalink"] for i in disc["items"]]
        assert disc["pages"] == 2 and len(links) == 7 and len(set(links)) == 7                    # 7 distinct videos; post 7 counted once
        assert links.count("https://www.instagram.com/reel/PG0007/") == 1
        calls = [x for x in meta.calls if "business_discovery" in x[1].get("fields", "")]
        assert len(calls) == 2 and "media.after(1)" in calls[1][1]["fields"]                      # the second page used the cursor
        assert all("access_token" not in x[1] for x in calls)
        # enough videos on page one: no second request
        ig_discovery._cache.clear(); meta.calls.clear()
        small = ig_discovery.discover(uid, "ted_like", 2)
        assert len(small["items"]) == 2 and small["pages"] == 1 and len([x for x in meta.calls if "business_discovery" in x[1].get("fields", "")]) == 1


def test_discovery_pagination_is_bounded(meta, monkeypatch):
    _open_phase(monkeypatch)
    monkeypatch.setattr(settings, "instagram_page_delay_s", 0)
    monkeypatch.setattr(settings, "instagram_scan_pages", 3)
    meta.discovery_pages["ted_like"] = [[_pg(i + 10 * p, "IMAGE") for i in range(1, 6)] for p in range(10)]   # endless photos
    with TestClient(create_app(start_worker=False)) as c:
        sign_in(c, "bound@example.com")
        _connect(c)
        r = _count_post(c, "https://www.instagram.com/ted_like/", 5)
        assert r.status_code == 404 and r.json()["error"] == "no_videos"                                  # nothing invented to reach 5
        assert len([x for x in meta.calls if "business_discovery" in x[1].get("fields", "")]) == 3        # stopped at the page bound


def test_only_transient_failures_are_retried(meta, monkeypatch):
    _open_phase(monkeypatch)
    monkeypatch.setattr(settings, "instagram_links_enabled", False)               # counts listed items, no per-post fallback
    monkeypatch.setattr("time.sleep", lambda s: None)
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": _bd_media(n=6, images=0)}
    meta.fail_next = [("transport",), ("status", 503)]                         # two transient failures, then success
    with TestClient(create_app(start_worker=False)) as c:
        sign_in(c, "retry@example.com")
        _connect(c)
        r = _count_post(c, "https://www.instagram.com/ted_like/", 5)
        assert r.status_code == 200 and len(r.json()["items"]) == 5
        assert len([x for x in meta.calls if "business_discovery" in x[1].get("fields", "")]) == 3
        # a permission/client error is NOT retried
        ig_discovery._cache.clear()
        meta.discovery["blocked"] = ("error", 10)
        before = len([x for x in meta.calls if "business_discovery" in x[1].get("fields", "")])
        r = _count_post(c, "https://www.instagram.com/blocked/", 5)
        assert r.status_code == 400 and len([x for x in meta.calls if "business_discovery" in x[1].get("fields", "")]) == before + 1
        # persistent outage: bounded number of attempts, then a clean error
        ig_discovery._cache.clear()
        meta.fail_next = [("status", 503)] * 5
        r = _count_post(c, "https://www.instagram.com/ted_like/", 4)
        assert r.status_code == 400 and r.json()["error"] == "instagram_service_error"


def test_own_account_media_is_paginated_and_deduped(meta, monkeypatch):
    _open_phase(monkeypatch)
    monkeypatch.setattr(settings, "instagram_page_delay_s", 0)
    p1 = [dict(_pg(i, "IMAGE"), shortcode=f"s{i}") for i in range(1, 5)] + [dict(_pg(5), shortcode="s5")]
    p2 = [dict(_pg(5), shortcode="s5")] + [dict(_pg(i), shortcode=f"s{i}") for i in range(6, 10)]
    meta.own_pages = [p1, p2]
    token = ig_connect.Token("BISU-TOKEN-VALUE")
    token.provider, token.ig_user_id = "unified", IG1
    got = ig_connect.list_own_media(token, 5)
    vids = [m for m in got if m["media_type"] == "VIDEO"]
    assert len(vids) == 5 and len({m["permalink"] for m in got}) == len(got)
