"""Single post/reel routing (mocked Meta API: logic tests, NOT provider evidence; live results are reported separately).
Order under test: own authorized media -> Business Discovery -> best-effort anonymous (429/cool-down aware) -> Upload Video."""
import pytest

from app import instagram, jobs
from app.db import db
from app.errors import RetrievalError
from conftest import job
from test_ig_unified import ACCOUNT, _count_post, meta, unified_on  # noqa: F401  (fixtures)
from test_instagram_batches import owner, pipeline, videos  # noqa: F401  (fixtures)


@pytest.fixture
def anon(monkeypatch):
    """Records anonymous attempts; behaviour is scripted per test."""
    st = {"calls": [], "error": None}

    def download(entry, dest, max_bytes, on_progress, should_cancel, *, prefer_video=False):
        st["calls"].append(entry.url)
        if st["error"]:
            raise st["error"]
        f = dest / "media.mp4"
        f.write_bytes(b"x")
        return f

    monkeypatch.setattr(instagram, "download_media", download)
    monkeypatch.setattr(instagram, "_anon_cooldown_until", 0.0)
    return st


def go(client, url):
    r = _count_post(client, url, 1)
    assert r.status_code == 200, r.text
    jid = r.json()["job"]["id"]
    jobs.worker.run_once()
    return jid, job(client, jid)


def refunded(jid):
    with db() as c:
        return bool(c.execute("SELECT request_refunded FROM jobs WHERE id=?", (jid,)).fetchone()["request_refunded"])


def own_item(code="OWN0001", url=True):
    m = {"id": "17900001", "media_type": "VIDEO", "media_product_type": "REELS", "shortcode": code,
         "permalink": f"https://www.instagram.com/reel/{code}/", "timestamp": "2026-12-01T10:00:00+0000", "caption": "mine"}
    if url:
        m["media_url"] = "https://scontent.cdninstagram.com/own.mp4"
    return m


def test_own_reel_uses_authorized_media_and_never_anonymous(owner, meta, pipeline, anon):
    meta.media = [own_item()]
    jid, j = go(owner, "https://www.instagram.com/reel/OWN0001/")
    assert j["status"] == "completed" and not refunded(jid)
    assert pipeline["downloads"] == ["https://scontent.cdninstagram.com/own.mp4"] and anon["calls"] == []


def test_third_party_reel_with_username_in_link_uses_business_discovery(owner, meta, pipeline, anon):
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": videos(8)}
    jid, j = go(owner, "https://www.instagram.com/ted_like/reel/PG0003/")
    assert j["status"] == "completed" and anon["calls"] == []
    assert pipeline["downloads"] == ["https://scontent.cdninstagram.com/pg3.mp4"]


def test_post_link_plus_profile_link_matches_through_authorized_data(owner, meta, pipeline, anon):
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": videos(8)}
    jid, j = go(owner, "https://www.instagram.com/reel/PG0005/ https://www.instagram.com/ted_like/")
    assert j["status"] == "completed" and anon["calls"] == []
    assert pipeline["downloads"] == ["https://scontent.cdninstagram.com/pg5.mp4"]


def test_unknown_owner_and_anonymous_429_explains_the_restriction_offers_upload_and_does_not_charge(owner, meta, pipeline, anon):
    meta.media = [own_item()]                                                     # the post is not among the user's own media
    anon["error"] = RetrievalError("rate_limited", instagram.RATE_LIMITED_MESSAGE)
    jid, j = go(owner, "https://www.instagram.com/reel/NOTMINE1/")
    assert j["status"] == "failed" and j["error_code"] == "post_owner_unknown"
    assert "Upload Video" in j["message"] and "username" not in j["message"].lower() and refunded(jid)


def test_anonymous_fallback_still_works_when_instagram_allows_it(owner, meta, pipeline, anon):
    meta.media = []
    jid, j = go(owner, "https://www.instagram.com/reel/PUBLIC01/")
    assert j["status"] == "completed" and anon["calls"] == ["https://www.instagram.com/reel/PUBLIC01/"]


def test_meta_lists_post_without_media_file_is_reported_as_media_unavailable(owner, meta, pipeline, anon):
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": [dict(m) for m in videos(5, with_url=False)]}
    anon["error"] = RetrievalError("instagram_restricted", instagram.RESTRICTED_MESSAGE)
    jid, j = go(owner, "https://www.instagram.com/ted_like/reel/PG0002/")
    assert j["status"] == "failed" and j["error_code"] == "post_media_unavailable" and "Upload Video" in j["message"] and refunded(jid)


def test_permission_problem_is_distinct_from_rate_limit(owner, meta, pipeline, anon):
    meta.discovery["private_one"] = ("error", 110)                                  # not a professional account
    anon["error"] = RetrievalError("instagram_restricted", instagram.RESTRICTED_MESSAGE)
    jid, j = go(owner, "https://www.instagram.com/private_one/reel/ABCDE1/")
    assert j["status"] == "failed" and j["error_code"] == "profile_not_professional" and refunded(jid)


def test_anonymous_429_starts_a_cooldown_and_stops_further_attempts(monkeypatch):
    monkeypatch.setattr(instagram, "_anon_cooldown_until", 0.0)
    err = instagram.classify_error("ERROR: HTTP Error 429: Too Many Requests")
    assert err.code == "rate_limited" and err.message == instagram.RATE_LIMITED_MESSAGE
    assert instagram.anonymous_cooldown_s() > 0
    with pytest.raises(RetrievalError) as e:                                        # no network call: the guard fires first
        instagram.download_media(instagram.MediaEntry("https://www.instagram.com/reel/X1234/", "x"), __import__("pathlib").Path("."),
                                 1, lambda p: None, lambda: False)
    assert e.value.code == "rate_limited"


def test_retry_after_is_honoured(monkeypatch):
    monkeypatch.setattr(instagram, "_anon_cooldown_until", 0.0)
    assert instagram.note_rate_limit("HTTP 429 Retry-After: 900") == 900
    assert 890 <= instagram.anonymous_cooldown_s() <= 900


def test_login_wall_stays_distinct_from_rate_limit():
    assert instagram.classify_error("login required").code == "instagram_restricted"
    assert instagram.classify_error("There's no video in this post").code == "not_a_video"


# ---------------------------------------------------------------- owner resolution from a single link (mocked Meta API)
from app import post_owner  # noqa: E402
from test_instagram_batches import run as run_batch  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_owner_caches(monkeypatch):
    post_owner._oembed_cache.clear()
    monkeypatch.setattr(post_owner, "_oembed_block_until", 0.0)


def test_single_link_owner_resolved_by_oembed_then_matched_by_business_discovery(owner, meta, pipeline, anon, monkeypatch):
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": videos(8)}
    monkeypatch.setattr(post_owner, "oembed_owner", lambda token, url: ("ted_like", ""))
    jid, j = go(owner, "https://www.instagram.com/reel/PG0004/")
    assert j["status"] == "completed" and anon["calls"] == []
    assert pipeline["downloads"] == ["https://scontent.cdninstagram.com/pg4.mp4"]
    with db() as c:                                                                  # the mapping is remembered for next time
        assert c.execute("SELECT source_ref FROM jobs WHERE id=?", (jid,)).fetchone()[0].endswith("#u=ted_like")
    assert post_owner.cached_owner("PG0004") == "ted_like"


def test_previously_discovered_post_needs_no_username_and_no_oembed(owner, meta, pipeline, anon, monkeypatch):
    run_batch(owner, meta, 5, media=videos(8))                                       # profile batch: records shortcode -> account
    monkeypatch.setattr(post_owner, "oembed_owner", lambda *a: pytest.fail("oEmbed must not be called for a known post"))
    pipeline["downloads"].clear()
    jid, j = go(owner, "https://www.instagram.com/share-free/reel/PG0006/".replace("share-free/", ""))
    assert j["status"] == "completed" and pipeline["downloads"] == ["https://scontent.cdninstagram.com/pg6.mp4"]
    assert len(j["transcripts"]) == 1                                                # only the requested post is transcribed


def test_oembed_not_permitted_and_no_known_account_gives_a_short_restriction_message_and_does_not_charge(owner, meta, pipeline, anon):
    anon["error"] = RetrievalError("rate_limited", instagram.RATE_LIMITED_MESSAGE)
    jid, j = go(owner, "https://www.instagram.com/reel/NOBODY01/")                    # FakeMeta answers oEmbed with 404
    assert j["status"] == "failed" and j["error_code"] == "post_owner_unknown" and refunded(jid)
    assert len(j["message"]) < 260 and "Upload Video" in j["message"]


def test_a_manual_username_is_never_used_even_if_an_old_page_sends_one(owner, meta, pipeline, anon):
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": videos(8)}
    anon["error"] = RetrievalError("rate_limited", instagram.RATE_LIMITED_MESSAGE)
    r = owner.post("/api/jobs", data={"mode": "link", "url": "https://www.instagram.com/reel/PG0002/", "account": "@Ted_Like",
                                      "max_videos": "1", "language": "auto", "model": "base"})
    assert r.status_code == 200, r.text
    jobs.worker.run_once()
    j = job(owner, r.json()["job"]["id"])
    assert j["status"] == "failed" and j["error_code"] == "post_owner_unknown"        # the typed name had no effect


def test_link_without_username_is_matched_on_the_accounts_the_user_already_looked_up(owner, meta, pipeline, anon):
    """r8: no username prompt. A post of an account the user already used in a profile batch is found automatically,
    even when it is older than the batch window."""
    run_batch(owner, meta, 5, media=videos(8))                                       # remembers account ted_like (latest 5 only)
    pipeline["downloads"].clear()
    assert post_owner.cached_owner("PG0002") is None                                  # not part of the batch, so no direct mapping
    jid, j = go(owner, "https://www.instagram.com/reel/PG0002/")
    assert j["status"] == "completed" and anon["calls"] == []
    assert pipeline["downloads"] == ["https://scontent.cdninstagram.com/pg2.mp4"]
    assert post_owner.cached_owner("PG0002") == "ted_like"                           # remembered for the Download button and next time


def test_known_account_scan_is_bounded_and_stops_on_a_rate_limit(monkeypatch):
    seen = []

    def find(uid, name, code, token=None):
        seen.append(name)
        raise RetrievalError("rate_limited", "x")

    monkeypatch.setattr(post_owner, "known_accounts", lambda uid, exclude="": ["a1", "a2", "a3", "a4"])
    monkeypatch.setattr(ig_discovery, "find_post", find)
    assert post_owner.scan_known_accounts("u", "t", "CODE1") == (None, "rate_limited") and seen == ["a1"]


def test_post_older_than_the_scanned_window_gets_its_own_message(owner, meta, pipeline, anon):
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": videos(8)}
    anon["error"] = RetrievalError("instagram_restricted", instagram.RESTRICTED_MESSAGE)
    jid, j = go(owner, "https://www.instagram.com/ted_like/reel/OLDPOST01/")
    assert j["error_code"] == "post_not_on_account" and "Upload Video" in j["message"] and refunded(jid)


def test_share_link_resolves_to_the_canonical_post_then_follows_the_same_route(owner, meta, pipeline, anon, monkeypatch):
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": videos(8)}
    monkeypatch.setattr("app.api.resolve_share", lambda link: instagram.classify("https://www.instagram.com/reel/PG0003/"))
    monkeypatch.setattr(post_owner, "oembed_owner", lambda token, url: ("ted_like", ""))
    jid, j = go(owner, "https://www.instagram.com/share/reel/BAhShare01/")
    assert j["status"] == "completed" and pipeline["downloads"][-1] == "https://scontent.cdninstagram.com/pg3.mp4"


def test_backend_version_is_tracked(owner):
    from app.config import BACKEND_VERSION

    r = owner.get("/healthz")
    assert r.json()["backend"] == BACKEND_VERSION and r.headers["X-Backend"] == BACKEND_VERSION
    assert owner.get("/api/config").json()["backend"] == BACKEND_VERSION


def test_oembed_permission_error_is_cached_so_the_api_is_not_hammered(monkeypatch):
    import httpx

    calls = []
    monkeypatch.setattr(httpx, "get", lambda *a, **k: calls.append(1) or httpx.Response(400, json={"error": {"code": 10}}))
    assert post_owner.oembed_owner("t", "https://www.instagram.com/reel/AAAAA/") == (None, "oembed_not_permitted")
    assert post_owner.oembed_owner("t", "https://www.instagram.com/reel/BBBBB/") == (None, "oembed_not_permitted")
    assert len(calls) == 1


# ---------------------------------------------------------------- deep matching with the Business Discovery engine (mocked)
from app import ig_discovery  # noqa: E402


def pages_of(n_videos, per_page=100):
    allv = [_pg_v(i) for i in range(1, n_videos + 1)]
    return [allv[i:i + per_page] for i in range(0, len(allv), per_page)]


def _pg_v(i):
    from test_ig_unified import _pg
    return _pg(i, "VIDEO", day=(i % 27) + 1, with_url=True)


def test_post_beyond_the_first_50_videos_is_found_by_paging(owner, meta, pipeline, anon, monkeypatch):
    monkeypatch.setattr(post_owner, "oembed_owner", lambda *a: (None, "oembed_not_permitted"))
    meta.discovery_pages["deep_acct"] = pages_of(260)                                # 3 pages; PG0230 sits on page 3
    r = owner.post("/api/jobs", data={"mode": "link", "url": "https://www.instagram.com/deep_acct/reel/PG0230/",
                                      "max_videos": "1", "language": "auto", "model": "base"})
    assert r.status_code == 200, r.text
    jobs.worker.run_once()
    j = job(owner, r.json()["job"]["id"])
    assert j["status"] == "completed" and len(j["transcripts"]) == 1 and anon["calls"] == []     # only the requested post
    assert pipeline["downloads"] == ["https://scontent.cdninstagram.com/pg230.mp4"]
    pages = [c for c in meta.calls if "business_discovery" in c[1].get("fields", "")]
    assert len(pages) == 3                                                                        # paged, not the whole archive


def test_shortcode_match_is_exact_and_case_sensitive(meta, monkeypatch, owner):
    meta.discovery_pages["ted_like"] = [[_pg_v(1), _pg_v(2)]]
    ok = ig_discovery.find_post(owner.app.state.__dict__.get("x", "x") if False else _uid(), "Ted_Like", "PG0002")
    assert ok["status"] == "found" and ok["item"]["media_url"].endswith("pg2.mp4")
    assert ig_discovery.find_post(_uid(), "ted_like", "pg0002")["status"] == "not_on_account"      # shortcodes are case-sensitive


def _uid():
    with db() as c:
        return c.execute("SELECT user_id FROM ig_connections LIMIT 1").fetchone()[0]


def test_missing_post_is_a_matching_failure_not_unavailable_media(owner, meta, pipeline, anon):
    meta.discovery_pages["deep_acct"] = pages_of(30)
    anon["error"] = RetrievalError("instagram_restricted", instagram.RESTRICTED_MESSAGE)
    jid, j = go(owner, "https://www.instagram.com/deep_acct/reel/NOTTHERE1/")
    assert j["error_code"] == "post_not_on_account" and refunded(jid)


def test_scan_limit_is_reported_separately(owner, meta, pipeline, anon, monkeypatch):
    monkeypatch.setattr(ig_discovery, "POST_SCAN_PAGES", 2)
    meta.discovery_pages["deep_acct"] = pages_of(500)
    anon["error"] = RetrievalError("instagram_restricted", instagram.RESTRICTED_MESSAGE)
    jid, j = go(owner, "https://www.instagram.com/deep_acct/reel/PG0450/")
    assert j["error_code"] == "post_not_recent" and refunded(jid)


def test_found_without_media_url_is_unavailable_media(owner, meta, pipeline, anon):
    from test_ig_unified import _pg
    meta.discovery_pages["deep_acct"] = [[_pg(5, "VIDEO", with_url=False)]]
    anon["error"] = RetrievalError("instagram_restricted", instagram.RESTRICTED_MESSAGE)
    jid, j = go(owner, "https://www.instagram.com/deep_acct/reel/PG0005/")
    assert j["error_code"] == "post_media_unavailable" and refunded(jid)


def test_carousel_and_image_posts_are_refused_clearly(owner, meta, pipeline, anon):
    from test_ig_unified import _pg
    meta.discovery_pages["deep_acct"] = [[_pg(7, "CAROUSEL_ALBUM"), _pg(8, "IMAGE")]]
    _, j1 = go(owner, "https://www.instagram.com/deep_acct/reel/PG0007/")
    _, j2 = go(owner, "https://www.instagram.com/deep_acct/reel/PG0008/")
    assert j1["error_code"] == "carousel_post" and j2["error_code"] == "not_a_video"


# ---------------------------------------------------------------- isolation between single-post lookups and profile batches
@pytest.fixture(autouse=True)
def _reset_post_state(monkeypatch):
    monkeypatch.setattr(ig_discovery, "_post_cooldown_until", 0.0)
    ig_discovery._post_pages_used.clear()


def test_rate_limit_during_a_single_post_scan_never_blocks_profile_batches(owner, meta, pipeline, anon):
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": videos(8)}
    meta.fail_next.append(("status", 429))                                          # Meta rate-limits the single-post lookup
    anon["error"] = RetrievalError("instagram_restricted", instagram.RESTRICTED_MESSAGE)
    jid, j = go(owner, "https://www.instagram.com/ted_like/reel/PG0003/")
    assert j["error_code"] == "rate_limited" and refunded(jid)
    assert ig_discovery._post_cooldown_until > 0 and ig_discovery._cooldown_until == 0.0      # isolated cool-down
    jid2 = run_batch(owner, meta, 5, media=videos(8))                                        # the batch engine is unaffected
    assert job(owner, jid2)["status"] == "completed" and job(owner, jid2)["total_videos"] == 5


def test_username_field_is_ignored_for_profile_links(owner, meta, pipeline, anon):
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": videos(8)}
    r = owner.post("/api/jobs", data={"mode": "link", "url": "https://www.instagram.com/ted_like/", "account": "!! junk !!",
                                      "max_videos": "5", "language": "auto", "model": "base"})
    assert r.status_code == 200, r.text


def test_single_post_scans_have_an_hourly_page_budget(owner, meta, monkeypatch):
    monkeypatch.setattr(ig_discovery, "POST_SCAN_PAGES_PER_HOUR", 1)
    meta.discovery_pages["deep_acct"] = pages_of(30)
    ig_discovery.find_post(_uid(), "deep_acct", "PG0001")
    ig_discovery._cache.clear()
    with pytest.raises(RetrievalError) as e:
        ig_discovery.find_post(_uid(), "deep_acct", "PG0002")
    assert e.value.code == "rate_limited"
