"""Admin alerts, ILIE analytics and the measured classifier evaluation. Authorization is the separate owner login + 2FA; product
sessions (free, Premium, owner) never reach these endpoints."""
import pytest

from app import admin_events, ilie_eval, ilie_milestone, ilie_trends, jobs, youtube as yt
from app.config import settings
from app.db import db
from conftest import sign_in
from test_admin import owner_env, owner_login  # noqa: F401  (autouse fixture + helper)

ADMIN_GETS = ["/api/admin/events", "/api/admin/research/insights", "/api/admin/ilie/evaluation"]


def test_events_are_stored_once_and_marked_read(client):
    assert admin_events.emit("t", "first", "warning", dedupe_key="k1") is True
    assert admin_events.emit("t", "first again", "warning", dedupe_key="k1") is False          # same key: recorded once
    assert admin_events.emit("t", "second", "bogus-severity") is True
    items = admin_events.list_events()
    assert [i["message"] for i in items] == ["second", "first"] and items[0]["severity"] == "info" and all(i["read_at"] is None for i in items)
    assert admin_events.mark_read() == 2 and all(i["read_at"] for i in admin_events.list_events())


@pytest.mark.parametrize("path", ADMIN_GETS)
def test_product_sessions_cannot_reach_admin_analytics(client, monkeypatch, path):
    assert client.get(path).status_code == 404                                                  # anonymous
    monkeypatch.setenv("OWNER_TRANSCRIPTION_EMAIL", "owner@example.com")
    for email in ("free@example.com", "owner@example.com"):
        sign_in(client, email)
        assert client.get(path).status_code == 404, email
    with db() as conn:
        uid = conn.execute("SELECT id FROM users WHERE email='free@example.com'").fetchone()["id"]
    yt.grant(uid, "monthly", 100, days=30)                                                       # Premium changes nothing here
    sign_in(client, "free@example.com")
    assert client.get(path).status_code == 404


def test_admin_can_read_events_insights_and_evaluation(client):
    admin_events.emit("ilie_milestone", "100 records", "info", dedupe_key="m1")
    c = owner_login(client.app)
    ev = c.get("/api/admin/events").json()
    assert ev["unread"] == 1 and ev["items"][0]["kind"] == "ilie_milestone"
    assert c.post("/api/admin/events/read").json()["marked"] == 1
    ins = c.get("/api/admin/research/insights").json()
    assert ins["records"] == 0 and ins["learning"] == "none" and ins["engine"]["trained_model"] is None
    evl = c.get("/api/admin/ilie/evaluation").json()
    assert evl["samples"] >= 30 and "micro" in evl and evl["engine"]["classifier"] == "fixed_vocabulary_rules"


def test_milestone_creates_an_in_app_alert_even_without_smtp(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "research_dir", tmp_path / "research")
    folder = settings.research_dir / "records" / "p1"
    folder.mkdir(parents=True)
    for i in range(ilie_milestone.THRESHOLD):
        (folder / f"{i:03d}.rec").write_bytes(b"x")
    monkeypatch.setattr(ilie_milestone, "status", lambda: {"ready": True, "eligible_records": 100, "milestone": 1, "next_milestone": 200, "threshold": 100, "smtp_configured": False})
    monkeypatch.setattr(ilie_milestone, "notify", lambda: "NO_SMTP")
    jobs.milestone_check()
    jobs.milestone_check()
    ev = [e for e in admin_events.list_events() if e["kind"] == "ilie_milestone"]
    assert len(ev) == 1 and "SMTP is not configured" in ev[0]["message"] and "100 eligible" in ev[0]["message"]


def rec(week_day, topics, lang="en", **kw):
    return {"category": "ilie_education_insights", "participant": "p", "created": f"2026-{week_day}T10:00Z",
            "data": {"record": {"schema_version": "3.0", "engine": "ILIE", "platform": kw.get("platform", "instagram"),
                                "metadata": {"language": lang, "duration_band_seconds": kw.get("dur", "under_60")},
                                "analysis": {"main_topics": topics, "keywords": ["k"] if topics else [], "method": "x"},
                                "performance": {"model": "base", "processing_band_seconds": "under_30", "outcome": "success", "n": kw.get("n")}}}}


def test_trends_statistics_are_descriptive_and_flag_insufficient_data():
    s = ilie_trends.summarize([rec("12-01", ["Technology"]), rec("12-02", []), rec("12-03", ["Cooking"], "fa")])
    assert s["records"] == 3 and s["learning"] == "none" and s["trend"]["status"] == "insufficient_data"
    assert {t["value"] for t in s["topics"]} == {"Technology", "Cooking"} and s["quality"]["unclassified"] == round(1 / 3, 3)
    assert {l["value"] for l in s["languages"]} == {"en", "fa"}
    assert ilie_trends.summarize([])["note"].startswith("No eligible")


def test_trends_compute_changes_anomalies_and_duplicates():
    recs = []
    for day in ("01-05", "01-12", "01-19", "01-26", "02-02", "02-09"):          # six consecutive weeks
        n = 30 if day == "02-09" else 8
        for i in range(n):
            recs.append(rec(day, ["Technology"] if day < "01-26" else ["Cooking"], n=i))
    s = ilie_trends.summarize(recs)
    assert s["trend"]["status"] == "ok" and s["trend"]["topic_share_change"][0]["topic"] in ("Technology", "Cooking")
    assert any(a["week"].endswith("W07") or a["z"] >= 2 for a in s["anomalies"])           # the 30-record week is an outlier
    dup = ilie_trends.summarize([rec("03-01", ["Technology"], n=1)] * 3)
    assert dup["quality"]["identical_payloads"] == 2


def test_classifier_evaluation_is_measured_versioned_and_guarded():
    r = ilie_eval.evaluate()
    assert r["samples"] >= 39 and len(r["engine"]["ruleset_version"]) == 10 and r["engine"]["trained_model"] is None
    assert r["micro"]["f1"] >= 0.70, r["micro"]                      # regression gate: a vocabulary change must not make it worse
    assert r["negative_samples"]["correctly_empty"] == r["negative_samples"]["count"]
    assert set(r["per_topic"]) == set(r["engine"]["topics"])
    perfect = ilie_eval.evaluate([{"text": "tennis", "topics": ["Sports"]}, {"text": "nothing here", "topics": []}])
    assert perfect["exact_match_rate"] == 1.0 and perfect["micro"]["f1"] == 1.0
