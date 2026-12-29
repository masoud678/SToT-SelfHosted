"""ILIE admin JSON export (schema 5.0), analytics learning and the r5 extraction freeze."""
import hashlib
import json
import re
from pathlib import Path

import pytest

from app import ilie_analytics, ilie_export
from app.db import db
from conftest import sign_in
from test_admin import owner_env, owner_login  # noqa: F401  (autouse fixture + helper)

ROOT = Path(__file__).resolve().parent.parent
TECH = "software app tech code startup data cloud device technology"
FOOD = "recipe cooking food restaurant chef meal kitchen"


def _seed(client, n=50, followers=50000, bare=0):
    """n synthetic authorized transcripts: tech posts go viral, food posts do not; `bare` rows lack likes."""
    sign_in(client, "seed@example.com")
    with db() as conn:
        uid = conn.execute("SELECT id FROM users WHERE email='seed@example.com'").fetchone()["id"]
        conn.execute("INSERT INTO jobs(id,user_id,quota_key,quota_day,source_type,source_label,source_ref,max_videos,language,model,status,created_at) "
                     "VALUES('jobx',?,'k','2026-12-20','discover','instagram.com/acct','acct',50,'auto','base','completed','2026-12-20T10:00:00+00:00')", (uid,))
        for i in range(n):
            tech = i % 2 == 0
            ratio = (0.9 + (i % 7) * 0.05) if tech else (0.05 + (i % 5) * 0.01)
            meta = {"caption": "SECRET CAPTION", "view_count": int(followers * ratio), "like_count": None if i < bare else 100 + i,
                    "comments_count": 5, "timestamp": f"2026-11-{1 + i % 28:02d}T{8 + i % 10:02d}:00:00+0000", "shortcode": f"SC{i:04d}",
                    "media_type": "VIDEO", "account": {"username": "Acct", "followers_count": followers, "media_count": 300}}
            conn.execute("INSERT INTO transcripts(id,job_id,user_id,idx,source_label,language,duration_s,status,text,created_at,meta_json) "
                         "VALUES(?,?,?,?,?,?,?,'completed',?,?,?)",
                         (f"t{i}", "jobx", uid, i, f"instagram.com/reel/SC{i:04d}/", "en", 20 + i, TECH if tech else FOOD,
                          f"2026-12-20T10:{i % 60:02d}:00+00:00", json.dumps(meta)))


def _admin(client):
    return owner_login(client.app)


# ------------------------------------------------------------------ access

ROUTES = [("get", "/api/admin/ilie/export/schema"), ("post", "/api/admin/ilie/export/preview"), ("post", "/api/admin/ilie/export/download"),
          ("get", "/api/admin/ilie/analytics"), ("post", "/api/admin/ilie/analytics/analyze"), ("post", "/api/admin/ilie/analytics/evaluate"),
          ("post", "/api/admin/ilie/analytics/promote"), ("post", "/api/admin/ilie/analytics/rollback")]


@pytest.mark.parametrize("method,path", ROUTES)
def test_product_sessions_never_reach_export(client, monkeypatch, method, path):
    monkeypatch.setenv("OWNER_TRANSCRIPTION_EMAIL", "owner@example.com")
    for email in (None, "free@example.com", "owner@example.com"):
        if email:
            sign_in(client, email)
        r = getattr(client, method)(path, **({"json": {}} if method == "post" else {}))
        assert r.status_code == 404, (email, r.status_code)


def test_admin_writes_need_csrf_and_confirmation(client):
    c = _admin(client)
    token = c.headers.pop("X-CSRF-Token", None)
    assert c.post("/api/admin/ilie/export/preview", json={}).status_code == 403
    if token:
        c.headers["X-CSRF-Token"] = token
    assert c.post("/api/admin/ilie/export/download", json={}).json()["error"] == "confirm_required"


# ------------------------------------------------------------------ schema and records

def test_validator_rejects_bad_documents():
    schema = ilie_export.load_schema()
    doc, errors = ilie_export.build_validated(ilie_export.parse_filters(type("B", (), dict(stream="both", date_from="", date_to="", category="", performance=None,
                                                                                         min_views_to_followers=None, language=""))()))
    assert errors == [] and doc["schema_version"] == "5.0"
    doc["counts"]["total"] = -1
    doc["status"] = "maybe"
    doc["extra"] = 1
    errs = ilie_export.validate(doc, schema)
    assert any("total" in e for e in errs) and any("status" in e for e in errs) and any("unexpected field 'extra'" in e for e in errs)


def test_export_records_streams_ranking_and_missing_fields(client):
    _seed(client, n=50, bare=3)
    c = _admin(client)
    r = c.post("/api/admin/ilie/export/preview", json={})
    assert r.status_code == 200 and r.json()["status"] == "valid" and r.json()["counts"]["authorized_account_analytics"] == 50
    r = c.post("/api/admin/ilie/export/download", json={"confirm": "EXPORT"})
    assert r.status_code == 200 and r.headers["x-export-status"] == "valid" and r.headers["x-record-count"] == "50"
    assert "attachment" in r.headers["content-disposition"] and r.headers["cache-control"] == "no-store"
    doc = r.json()
    assert ilie_export.validate(doc, ilie_export.load_schema()) == []
    assert doc["counts"] == {"authorized_account_analytics": 50, "research_consent_records": 0, "total": 50}
    text = json.dumps(doc)
    assert "SECRET CAPTION" not in text and "seed@example.com" not in text and TECH not in text      # no caption, e-mail or transcript text
    rec = next(x for x in doc["authorized_account_analytics"] if x["post"]["shortcode"] == "SC0000")
    assert rec["account"]["followers_count"] == 50000 and rec["account"]["category"] is None
    assert "account.category" in rec["missing_fields"] and "engagement.likes" in rec["missing_fields"]
    assert rec["engagement"]["likes"] is None and rec["metrics"]["engagement_rate"] is None            # never fabricated from a missing like count
    ok = next(x for x in doc["authorized_account_analytics"] if x["post"]["shortcode"] == "SC0010")
    assert ok["metrics"]["engagement_rate"] == round((110 + 5) / 50000, 6)
    assert ok["metrics"]["views_to_followers_ratio"] == round(ok["engagement"]["views"] / 50000, 6)
    tiers = {x["ranking"]["performance_tier"] for x in doc["authorized_account_analytics"]}
    assert tiers == {"top", "middle", "low"}
    assert next(x for x in doc["authorized_account_analytics"] if x["content"]["derived_category"] == "technology")["ranking"]["performance_tier"] in ("top", "middle")
    assert doc["analysis"]["authorized"]["topic_frequency"] and doc["analysis"]["learning"]["validated"] is False


def test_small_groups_are_not_ranked(client):
    _seed(client, n=4)
    doc, errors = ilie_export.build_validated(ilie_export.parse_filters(type("B", (), dict(stream="authorized", date_from="", date_to="", category="", performance=None,
                                                                                         min_views_to_followers=None, language=""))()))
    assert errors == [] and all(r["ranking"]["virality_percentile"] is None and "needed to rank" in r["ranking"]["note"] for r in doc["authorized_account_analytics"])
    assert doc["analysis"]["authorized"]["performance_patterns"]["status"] == "insufficient_data"


def test_filters_by_date_category_and_performance(client):
    _seed(client, n=50)
    c = _admin(client)
    count = lambda body: c.post("/api/admin/ilie/export/preview", json=body).json()["counts"]["authorized_account_analytics"]
    assert count({}) == 50
    assert 0 < count({"performance": "top"}) < 50
    assert count({"category": "technology"}) == 25 and count({"category": "food"}) == 25
    assert 0 < count({"date_from": "2026-11-10", "date_to": "2026-11-20"}) < 50
    assert count({"date_from": "2027-01-01"}) == 0
    assert count({"stream": "research"}) == 0
    assert c.post("/api/admin/ilie/export/preview", json={"date_from": "2026-12-01", "date_to": "2026-01-01"}).status_code == 400
    assert c.post("/api/admin/ilie/export/preview", json={"performance": "best"}).status_code == 400


# ------------------------------------------------------------------ learning

def test_insufficient_data_is_rejected_automatically(client):
    _seed(client, n=12)
    c = _admin(client)
    assert c.post("/api/admin/ilie/analytics/analyze", json={}).status_code == 200
    ev = c.post("/api/admin/ilie/analytics/evaluate", json={}).json()
    assert ev["status"] == "rejected" and ev["gate"]["reasons"][0].startswith("insufficient_data")
    assert c.post("/api/admin/ilie/analytics/promote", json={"version": ev["id"], "confirm": f"PROMOTE {ev['id']}"}).status_code == 400
    st = c.get("/api/admin/ilie/analytics").json()["status"]
    assert st["validated"] is False and "No validated learning" in st["claim"]


def test_incremental_analysis_candidate_gate_promotion_and_rollback(client):
    _seed(client, n=60)
    c = _admin(client)
    a = c.post("/api/admin/ilie/analytics/analyze", json={}).json()
    assert a["new_records"] > 0 and a["samples"] == a["new_records"]
    assert c.post("/api/admin/ilie/analytics/analyze", json={}).json()["new_records"] == 0         # incremental: nothing reprocessed
    v1 = c.post("/api/admin/ilie/analytics/evaluate", json={}).json()
    assert v1["status"] == "candidate" and v1["metrics"]["candidate"]["auc"] >= 0.6, v1
    assert c.post("/api/admin/ilie/analytics/promote", json={"version": v1["id"], "confirm": "nope"}).status_code == 400
    assert c.post("/api/admin/ilie/analytics/promote", json={"version": v1["id"], "confirm": f"PROMOTE {v1['id']}"}).status_code == 200
    st = c.get("/api/admin/ilie/analytics").json()["status"]
    assert st["active_version"] == v1["id"] and st["validated"] is True
    # an identical retrain on the same data cannot show improvement over the active version -> rejected automatically
    import time
    time.sleep(1.1)
    v2 = c.post("/api/admin/ilie/analytics/evaluate", json={}).json()
    assert v2["status"] == "rejected" and any("active" in r for r in v2["gate"]["reasons"])
    assert c.post("/api/admin/ilie/analytics/rollback", json={"confirm": "ROLLBACK"}).status_code == 400      # no previous version yet
    # force a second passing candidate to exercise promote + rollback
    reg = ilie_analytics._registry()
    cand = dict(next(v for v in reg["versions"] if v["id"] == v1["id"]), id="pa-second", status="candidate")
    reg["versions"].append(cand)
    ilie_analytics._write("registry.json", reg)
    assert c.post("/api/admin/ilie/analytics/promote", json={"version": "pa-second", "confirm": "PROMOTE pa-second"}).status_code == 200
    assert c.post("/api/admin/ilie/analytics/rollback", json={"confirm": "ROLLBACK"}).json()["active"] == v1["id"]
    assert {x["action"] for x in ilie_analytics.audit_log()} >= {"analyze", "candidate_evaluated", "promoted", "rolled_back"}


# ------------------------------------------------------------------ r5 freeze

FROZEN = ["jobs.py", "api.py", "instagram.py", "ig_discovery.py", "ig_connect.py", "meta_graph.py", "post_owner.py", "quota.py", "config.py"]


# ------------------------------------------------------------------ research stream stays separate

def test_research_stream_is_consent_based_separate_and_carries_no_performance_data(client, monkeypatch):
    from datetime import timedelta

    from app import ilie_insights, research
    from app.config import settings
    from app.db import iso, utcnow
    import test_ilie_learning as tl

    monkeypatch.setattr(settings, "research_enabled_categories", ("ilie_education_insights",))
    monkeypatch.setattr(settings, "research_program_enabled", True)
    monkeypatch.setattr(settings, "research_collection_enabled", True)
    monkeypatch.setattr(settings, "research_encryption_key", settings.research_encryption_key or "k" * 44)
    _seed(client, n=10)
    sign_in(client, "p1@example.com")
    uid = tl._uid("p1@example.com")
    research.decide(uid, "granted", ["ilie_education_insights"])
    later = iso(utcnow() + timedelta(hours=1))
    payload = ilie_insights.build({"source_type": "upload", "model": "base"}, text="We cooked pasta in the kitchen recipe", language="en", duration=20.0, processing_seconds=4.0)
    assert research.record(uid, "ilie_education_insights", {"record": payload}, job_created_at=later, event_key=f"{uid}:0")
    c = _admin(client)
    doc = c.post("/api/admin/ilie/export/download", json={"confirm": "EXPORT"}).json()
    assert doc["counts"]["research_consent_records"] == 1 and doc["counts"]["authorized_account_analytics"] == 10
    rr = doc["research_consent_records"][0]
    assert rr["stream"] == "research_consent_records" and "views" not in json.dumps(rr["topics"]) and "views" in rr["not_collected_by_design"]
    assert set(rr) & {"engagement", "account", "followers_count"} == set()
    assert all(a["stream"] == "authorized_account_analytics" for a in doc["authorized_account_analytics"])
    assert c.post("/api/admin/ilie/export/preview", json={"stream": "research", "performance": "top"}).json()["counts"]["total"] == 0
    # withdrawal removes the participant's records from the export at once
    research.withdraw(uid)
    assert c.post("/api/admin/ilie/export/preview", json={"stream": "research"}).json()["counts"]["research_consent_records"] == 0
