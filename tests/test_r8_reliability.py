"""r8 regression suite: the owner's recurring Instagram extraction defects (share-link resolution, the username prompt,
batches that lose posts) must never come back. Real-provider behaviour is covered by the production acceptance run
documented in docs/R8_*.md; everything here is deterministic and offline."""
from __future__ import annotations

import io
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from app import build, instagram, jobs
from app.instagram import LinkError, classify, resolve_share

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"


# ------------------------------------------------------------------ share / post URL resolution

class _Redirect:
    """A urllib opener that answers like Instagram's share endpoint: a 3xx with a Location header (or another status)."""

    def __init__(self, status=302, location="", retry_after=None):
        self.status, self.location, self.retry_after = status, location, retry_after
        self.requests: list[str] = []

    def open(self, request, timeout=None):
        self.requests.append(request.full_url)
        headers = {}
        if self.location:
            headers["Location"] = self.location
        if self.retry_after:
            headers["Retry-After"] = self.retry_after
        raise urllib.error.HTTPError(request.full_url, self.status, "x", headers, io.BytesIO(b""))


def _use(monkeypatch, opener):
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a, **k: opener)
    monkeypatch.setattr(instagram, "_share_cooldown_until", 0.0)
    monkeypatch.setattr(instagram, "_anon_cooldown_until", 0.0)


@pytest.mark.parametrize("url,location,code,user", [
    ("https://www.instagram.com/share/RUe6tIAqv", "https://www.instagram.com/reel/DgJkcdYg-hg/?jplx=bHczcmQ3NDBnNHBo", "DgJkcdYg-hg", None),
    ("https://www.instagram.com/share/RUe6tIAqv/?utm_source=ig_web_copy_link", "/reel/DgJkcdYg-hg/", "DgJkcdYg-hg", None),
    ("https://www.instagram.com/share/reel/BAhShare01/", "https://www.instagram.com/reel/AbCdEf12345/", "AbCdEf12345", None),
    ("https://www.instagram.com/share/p/BAhShare01/", "https://www.instagram.com/p/AbCdEf12345/", "AbCdEf12345", None),
    ("https://www.instagram.com/share/RUe6tIAqv/", "https://www.instagram.com/some.creator/reel/AbCdEf12345/", "AbCdEf12345", "some.creator"),
    ("https://www.instagram.com/share/RUe6tIAqv/", "https://www.instagram.com/accounts/login/?next=%2Freel%2FAbCdEf12345%2F", "AbCdEf12345", None),
])
def test_share_links_resolve_to_the_canonical_post(monkeypatch, url, location, code, user):
    _use(monkeypatch, _Redirect(302, location))
    out = resolve_share(classify(url))
    assert out.kind == "post" and out.shortcode == code and out.username == user
    assert out.url == f"https://www.instagram.com/{'p' if '/p/' in location else 'reel'}/{code}/"


def test_the_previously_failing_share_link_resolves_even_while_downloads_are_rate_limited(monkeypatch):
    """r8 root cause: the 429 cool-down of anonymous DOWNLOADS blocked the (different, working) share redirect, so the
    owner's share links failed with share_unavailable right after a rate-limited download."""
    _use(monkeypatch, _Redirect(302, "https://www.instagram.com/reel/DgJkcdYg-hg/?jplx=x"))
    instagram.note_rate_limit("HTTP Error 429: Too Many Requests")
    assert instagram.anonymous_cooldown_s() > 0
    out = resolve_share(classify("https://www.instagram.com/share/RUe6tIAqv"))
    assert out.shortcode == "DgJkcdYg-hg"
    monkeypatch.setattr(instagram, "_anon_cooldown_until", 0.0)


def test_a_429_on_the_share_request_itself_pauses_only_share_lookups(monkeypatch):
    op = _Redirect(429, "", retry_after="90")
    _use(monkeypatch, op)
    with pytest.raises(LinkError) as e:
        resolve_share(classify("https://www.instagram.com/share/RUe6tIAqv/"))
    assert e.value.code == "share_unavailable" and "Upload Video" in e.value.message and "original" not in e.value.message
    n = len(op.requests)
    with pytest.raises(LinkError):
        resolve_share(classify("https://www.instagram.com/share/RUe6tIAqv/"))
    assert len(op.requests) == n                                                  # cooling down: no further request
    assert instagram.anonymous_cooldown_s() == 0                                  # downloads are unaffected
    monkeypatch.setattr(instagram, "_share_cooldown_until", 0.0)


@pytest.mark.parametrize("location", ["https://evil.example/reel/AbCdEf12345/", "https://www.instagram.com/explore/",
                                      "https://www.instagram.com/accounts/login/", "http://www.instagram.com/reel/AbCdEf12345/"])
def test_untrusted_or_unrelated_redirects_are_refused(monkeypatch, location):
    _use(monkeypatch, _Redirect(302, location))
    with pytest.raises(LinkError):
        resolve_share(classify("https://www.instagram.com/share/RUe6tIAqv/"))


@pytest.mark.parametrize("url,kind,code", [
    ("https://www.instagram.com/reel/DgJkcdYg-hg/", "post", "DgJkcdYg-hg"),
    ("https://www.instagram.com/p/DgJkcdYg-hg/?igsh=abc", "post", "DgJkcdYg-hg"),
    ("instagram.com/reels/DgJkcdYg-hg", "post", "DgJkcdYg-hg"),
    ("https://www.instagram.com/someone/reel/DgJkcdYg-hg/", "post", "DgJkcdYg-hg"),
    ("https://www.instagram.com/share/RUe6tIAqv", "post", None),
    ("https://www.instagram.com/share/reel/RUe6tIAqv/", "post", None),
])
def test_all_supported_post_url_shapes_classify(url, kind, code):
    link = classify(url)
    assert link.kind == kind and link.shortcode == code


# ------------------------------------------------------------------ the username prompt is gone everywhere

def test_customer_ui_has_no_username_field_or_prompt():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "js" / "app.js").read_text(encoding="utf-8")
    for needle in ("acctRow", "acctInput", 'placeholder="@username"', "Instagram account username"):
        assert needle not in html, needle
    for needle in ("acctRow", "acctInput", "username_needed", "Enter the account", 'fd.append("account"'):
        assert needle not in js, needle


def test_backend_never_asks_for_a_username():
    for p in (ROOT / "app").glob("*.py"):
        src = p.read_text(encoding="utf-8")
        assert "username_needed" not in src, p.name
        assert "Enter the account" not in src, p.name
    assert "post_owner_unknown" in (ROOT / "app" / "jobs.py").read_text(encoding="utf-8")


def test_a_legacy_account_field_from_an_old_cached_page_is_ignored(client, user, monkeypatch):
    from app.config import settings
    from app.db import db

    monkeypatch.setattr(settings, "instagram_links_enabled", True)
    monkeypatch.setattr("app.api.resolve_share", lambda link: link)
    r = client.post("/api/jobs", data={"mode": "link", "url": "https://www.instagram.com/reel/AbCdEf12345/", "account": "somebody",
                                       "max_videos": "1", "language": "auto", "model": "base"})
    assert r.status_code == 200, r.text
    with db() as conn:
        ref = conn.execute("SELECT source_ref FROM jobs WHERE id=?", (r.json()["job"]["id"],)).fetchone()[0]
    assert "#u=" not in ref and "somebody" not in ref


# ------------------------------------------------------------------ frontend <-> backend contract

def _js():
    return (STATIC / "js" / "app.js").read_text(encoding="utf-8")


def test_every_per_post_reason_the_backend_can_store_has_a_user_text():
    js = _js()
    block = js[js.index("function failText"):]
    block = block[:block.index("})[code]")]
    for code in jobs.SKIP_REASONS:
        assert re.search(rf"\b{code}:", block), f"failText has no text for skip reason {code}"
    assert 'status === "deferred"' in block


def test_job_view_carries_everything_the_ui_renders(client, user):
    from app.db import db, iso, utcnow

    jid = jobs.new_id()

    with db() as conn:
        uid = conn.execute("SELECT id FROM users LIMIT 1").fetchone()[0]
        conn.execute("INSERT INTO jobs(id, user_id, quota_key, quota_day, source_type, source_label, source_ref, max_videos, language, model, "
                     "status, total_videos, created_at, attempts, not_before) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (jid, uid, "k", "2026-12-29", "discover", "instagram.com/x", "x", 3, "auto", "base", "queued", 3, iso(utcnow()), 1, iso(utcnow())))
        for i, st in enumerate(("completed", "deferred", "skipped"), start=1):
            conn.execute("INSERT INTO transcripts(id, job_id, user_id, idx, source_label, status, error_code, created_at) VALUES(?,?,?,?,?,?,?,?)",
                         (f"t{i}", jid, uid, i, f"p{i}", st, None if st == "completed" else "rate_limited", iso(utcnow())))
        view = jobs.job_view(conn, conn.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())
    assert view["retry"] == {"round": 1, "of": len(jobs.DEFER_BACKOFF_S)} and view["next_at"]
    assert view["summary"] == {"requested": 3, "completed": 1, "deferred": 1, "failed": 0, "skipped": 1,
                               "reasons": {"rate_limited": 2}, "pending": 0}
    js = _js()
    for field in ("job.summary", "job.retry", "job.next_at", "t.status", "t.error_code"):
        assert field in js, field


def test_job_form_fields_sent_by_the_page_are_the_ones_the_api_reads():
    js = _js()
    sent = set(re.findall(r'fd\.append\("(\w+)"', js))
    api_src = (ROOT / "app" / "api.py").read_text(encoding="utf-8")
    read = set(re.findall(r'form\.get\("(\w+)"\)', api_src))
    assert "account" not in sent and sent - {"file"} <= read, (sent, read)


# ------------------------------------------------------------------ frontend cache invalidation after a deployment

def test_pages_and_assets_are_revalidated_and_versioned_by_build(client):
    r = client.get("/")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-cache"
    bid = r.headers["X-Build"]
    assert bid == build.build_id() and re.fullmatch(r"[0-9a-f]{10}", bid)
    refs = re.findall(r'/static/[\w./-]+\.(?:js|css)\?v=([\w.-]+)', r.text)
    assert refs and set(refs) == {bid}, "every script and stylesheet must carry the current build id"
    sw = client.get("/sw.js")
    assert f"it-static-{bid}" in sw.text and sw.headers["Cache-Control"] == "no-cache"
    asset = client.get(f"/static/js/app.js?v={bid}")
    assert "immutable" in asset.headers["Cache-Control"]
    assert client.get("/static/js/app.js").headers["Cache-Control"] == "no-cache"


def test_build_id_changes_when_any_shipped_file_changes(tmp_path, monkeypatch):
    stat = tmp_path / "static"
    (stat / "js").mkdir(parents=True)
    (stat / "css").mkdir()
    for n in ("index.html", "sw.js", "manifest.webmanifest"):
        (stat / n).write_text("a")
    (stat / "js" / "app.js").write_text("1")
    (stat / "css" / "app.css").write_text("1")
    monkeypatch.setattr(build, "STATIC", stat)
    build.build_id.cache_clear()
    first = build.build_id()
    (stat / "js" / "app.js").write_text("2")
    build.build_id.cache_clear()
    assert build.build_id() != first
    build.build_id.cache_clear()
