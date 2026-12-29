"""ILIE Content Intelligence (schema 6.0): store, dedup, metrics, comparisons, classification, hooks, scripts, exports, learning, freeze.

All fixtures here are SYNTHETIC and clearly labelled; real-data acceptance runs are reported separately (docs/ILIE_TEST_REPORT.md)."""
import gzip
import hashlib
import json
import re
from pathlib import Path

import pytest

from app import ilie_cx_eval as E, ilie_cx_export as X, ilie_cx_learning as L, ilie_hooks, ilie_perf as P, ilie_store as S, ilie_strategy as G, ilie_taxonomy, ilie_text as T
from app.db import db
from conftest import sign_in
from test_admin import owner_env, owner_login  # noqa: F401  (autouse fixture + helper)

ROOT = Path(__file__).resolve().parent.parent
TOPICS = [
    ("hvac", "Why does your air conditioner freeze up? Because the refrigerant is low and the evaporator coil cannot absorb heat. Let me show you the pressure readings on the gauge. Follow for more HVAC tips.", "Why does your AC freeze? Learn the 3 causes. Save this for later #hvac #engineering"),
    ("ai", "Today I fine tuned a local language model and the prompt format mattered more than the training steps. The benchmark results show quantization costs little quality. Comment which model you want next.", "Local LLM test results. What do you think? #ai #llm"),
    ("biz", "Your startup needs one customer segment. The founder doubled revenue after changing the pricing and focusing on sales. Share this with a founder.", "Pricing story. Link in bio #business"),
    ("fa", "امروز می‌خواهم توضیح بدهم که شبکه عصبی چطور از داده آموزشی یاد می‌گیرد و چرا مدل زبانی گاهی اشتباه می‌کند", "آموزش هوش مصنوعی #ai"),
]
ACCOUNTS = [("alpha_hvac", 20000), ("beta_ai", 150000), ("gamma_biz", 800000)]


def seed_rows(uid, per_account=14, with_second_obs=True):
    """3 accounts x per_account posts; each post observed in two jobs (day 1 and day 10). Topic hvac performs best within its group."""
    with db() as conn:
        for ai, (uname, fol) in enumerate(ACCOUNTS):
            for jn, (jday, fscale) in enumerate((("2026-12-01", 1.0), ("2026-12-10", 1.02))[: 2 if with_second_obs else 1]):
                jid = f"job{ai}{jn}"
                conn.execute("INSERT INTO jobs(id,user_id,quota_key,quota_day,source_type,source_label,source_ref,max_videos,language,model,status,created_at) "
                             "VALUES(?,?,'k','2026-12-01','discover',?,?,?,'auto','base','completed',?)", (jid, uid, f"instagram.com/{uname}", uname, per_account, f"{jday}T10:00:00+00:00"))
                for i in range(per_account):
                    k = i % len(TOPICS)
                    key, text, caption = TOPICS[k]
                    ratio = (0.5 + (i % 5) * 0.02) if key == "hvac" else (0.1 + (i % 7) * 0.01)
                    views = int(fol * ratio * (1 if jn == 0 else 1.6))
                    meta = {"caption": caption, "view_count": views, "like_count": int(views * 0.05), "comments_count": int(views * 0.004),
                            "timestamp": f"2026-11-{1 + (i * 2) % 28:02d}T{8 + i % 10:02d}:00:00+0000", "shortcode": f"{uname[:2].upper()}{i:04d}", "media_type": "VIDEO",
                            "account": {"username": uname, "name": uname.title(), "followers_count": int(fol * fscale), "follows_count": 100, "media_count": 400}}
                    conn.execute("INSERT INTO transcripts(id,job_id,user_id,idx,source_label,language,duration_s,status,text,created_at,meta_json) VALUES(?,?,?,?,?,?,?,'completed',?,?,?)",
                                 (f"t{ai}{jn}{i}", jid, uid, i, f"instagram.com/reel/x{i}/", "fa" if key == "fa" else "en", 20 + i * 3, text, f"{jday}T10:{i:02d}:00+00:00", json.dumps(meta, ensure_ascii=False)))


def _seed_cx(client, per_account=14, with_second_obs=True):
    sign_in(client, "seed@example.com")
    with db() as conn:
        uid = conn.execute("SELECT id FROM users WHERE email='seed@example.com'").fetchone()["id"]
    seed_rows(uid, per_account, with_second_obs)
    return uid


@pytest.fixture
def cx(client):
    S.reset_for_tests()
    _seed_cx(client)
    return client


def _refresh():
    return S.refresh_all()


# ------------------------------------------------------------------ store, dedup, observations

def test_unique_posts_and_repeated_observations_are_not_inflated(cx):
    r1 = _refresh()
    c = S.counts()
    assert c["unique_posts"] == 42 and c["metric_observations"] == 84 and c["accounts"] == 3 and c["posts_multi_observed"] == 42
    assert r1["ingest"]["new_posts"] == 42 and r1["ingest"]["new_observations"] == 84
    r2 = _refresh()                                                             # re-running adds nothing
    assert r2["ingest"]["new_observations"] == 0 and r2["ingest"]["new_posts"] == 0 and S.counts() == c


def test_identical_observation_within_minutes_is_skipped_as_duplicate(cx):
    with db() as conn:
        uid = conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]
        row = dict(conn.execute("SELECT * FROM transcripts WHERE id='t000'").fetchone())
        row.update(id="dup1", created_at="2026-12-01T10:03:00+00:00", job_id="job00")      # same post, same metrics, 3 minutes later
        conn.execute("INSERT INTO transcripts(id,job_id,user_id,idx,source_label,language,duration_s,status,text,created_at,meta_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (row["id"], row["job_id"], uid, 99, row["source_label"], row["language"], row["duration_s"], "completed", row["text"], row["created_at"], row["meta_json"]))
    r = _refresh()
    assert r["ingest"]["duplicate_observations_skipped"] == 1 and S.counts()["metric_observations"] == 84
    assert _refresh()["ingest"]["duplicate_observations_skipped"] == 0           # remembered, not re-counted


def test_deletion_is_honoured(cx):
    _refresh()
    with db() as conn:
        conn.execute("DELETE FROM transcripts WHERE job_id IN ('job00','job01')")
        conn.execute("DELETE FROM jobs WHERE id IN ('job00','job01')")
    r = S.reconcile()
    assert r["posts_removed"] == 14 and r["accounts_removed"] == 1 and S.counts()["unique_posts"] == 28
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ilx_classifications WHERE post_id NOT IN (SELECT post_id FROM ilx_posts)").fetchone()[0] == 0


# ------------------------------------------------------------------ metrics and comparisons

def _rank(shortcode):
    with db() as conn:
        return P.load_ranking(conn, S.post_id(shortcode))


def test_metric_calculations_are_deterministic_and_safe(cx):
    _refresh()
    r = _rank("AL0000")
    lat = r["metrics"]["latest"]
    fol2 = int(20000 * 1.02)
    views2 = int(20000 * 0.5 * 1.6)
    assert lat["followers_at_observation"] == fol2 and lat["views"] == views2
    assert lat["views_to_followers_ratio"] == round(views2 / fol2, 6)
    assert lat["engagement_rate_followers"] == round((int(views2 * 0.05) + int(views2 * 0.004)) / fol2, 6)
    assert lat["engagement_rate_views"] == round((int(views2 * 0.05) + int(views2 * 0.004)) / views2, 6)
    g = r["metrics"]["growth"]
    v1 = int(20000 * 0.5)
    assert g["total_views_gained"] == views2 - v1 and g["intervals"][0]["hours"] == 216.0
    assert g["average_views_per_day"] == round(24 * (views2 - v1) / 216.0, 3)
    assert g["growth_acceleration_views_per_hour2"] is None                      # needs 3 observations
    assert r["metrics"]["observation_count"] == 2 and lat["shares"] is None and lat["saves"] is None and lat["reach"] is None
    w = r["metrics"]["windows"]
    assert w["first_hour"] is None and w["first_24h"] is None and w["lifetime"]["views"] == views2      # windows only from real observations


def test_zero_denominators_missing_values_and_provider_revisions():
    c = P.cfg()
    post = {"published_at": "2026-12-01T00:00:00+0000"}
    obs = [{"observed_at": "2026-12-01T10:00:00+00:00", "views": 1000, "likes": None, "comments": 5, "followers_at_obs": 0},
           {"observed_at": "2026-12-02T10:00:00+00:00", "views": 900, "likes": None, "comments": 5, "followers_at_obs": 0},
           {"observed_at": "2026-12-02T10:20:00+00:00", "views": 950, "likes": 3, "comments": 5, "followers_at_obs": 100}]
    m = P.post_metrics(post, obs, None, c)
    lat = m["latest"]
    assert lat["engagement_rate_followers"] == round(8 / 100, 6) and lat["likes_to_views_ratio"] == round(3 / 950, 6)
    assert "provider_metric_revision_views_decreased" in m["flags"] and m["growth"] is None       # decrease excluded; 20-minute gap is below the minimum
    obs2 = [dict(obs[0], followers_at_obs=0), dict(obs[0], observed_at="2026-12-03T10:00:00+00:00", views=0)]
    lat2 = P.post_metrics(post, obs2, None, c)["latest"]
    assert lat2["views_to_followers_ratio"] is None and lat2["engagement_rate_views"] is None and lat2["engagement_rate_followers"] is None


def test_windows_are_populated_only_when_an_observation_exists_near_the_age():
    c = P.cfg()
    post = {"published_at": "2026-12-01T00:00:00+0000"}
    obs = [{"observed_at": "2026-12-02T00:30:00+00:00", "views": 500, "likes": 10, "comments": 1, "followers_at_obs": 1000},
           {"observed_at": "2026-12-20T00:00:00+00:00", "views": 5000, "likes": 100, "comments": 9, "followers_at_obs": 1100}]
    w = P.post_metrics(post, obs, None, c)["windows"]
    assert w["first_24h"]["views"] == 500 and w["first_hour"] is None and w["first_3d"] is None and w["first_30d"] is None and w["lifetime"]["views"] == 5000


def test_peer_groups_are_age_adjusted_and_small_groups_are_suppressed(cx):
    _refresh()
    r = _rank("AL0000")
    pg = r["comparisons"]["peer_group"]
    assert not pg["suppressed"] and "age_days" in pg["group"] and pg["n"] >= 5 and 0 <= pg["percentile"] <= 100 and pg["iqr"] >= 0
    assert r["virality"]["virality_percentile"] == pg["percentile"] and r["virality"]["performance_tier"] in ("top", "middle", "low")
    # a lone post in its own age band cannot be ranked
    with db() as conn:
        uid = conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]
        meta = {"caption": "x", "view_count": 5000, "like_count": 10, "comments_count": 1, "timestamp": "2026-12-09T09:00:00+0000", "shortcode": "NEWBORN01", "media_type": "VIDEO",
                "account": {"username": "alpha_hvac", "followers_count": 20000, "media_count": 401}}
        conn.execute("INSERT INTO transcripts(id,job_id,user_id,idx,source_label,language,duration_s,status,text,created_at,meta_json) VALUES('tn','job01',?,50,'x','en',20,'completed','hello there everyone',?,?)",
                     (uid, "2026-12-10T11:00:00+00:00", json.dumps(meta)))
    _refresh()
    new = _rank("NEWBORN01")
    assert new["virality"]["virality_percentile"] is None and new["comparisons"]["peer_group"]["suppressed"] and "fewer than" in new["comparisons"]["peer_group"]["reason"]
    assert "no ranking" in new["virality"]["note"]


# ------------------------------------------------------------------ classification, hooks, scripts

def test_taxonomy_evaluation_and_bilingual_examples():
    ev = E.evaluate_taxonomy()
    assert ev["samples"] >= 80 and ev["accuracy"] >= 0.9 and ev["macro_f1"] >= 0.9 and ev["per_language_accuracy"]["fa"] >= 0.9 and ev["per_language_accuracy"]["en"] >= 0.9
    en = ilie_taxonomy.classify("The compressor and evaporator need the right refrigerant charge and superheat for the heat pump to work")
    assert en["primary_topic"] == "HVAC" and en["primary_path"].startswith("HVAC") and en["evidence_strength"] in ("moderate", "strong")
    fa = ilie_taxonomy.classify("امروز می‌خواهم توضیح بدهم که شبکه عصبی چطور از داده آموزشی یاد می‌گیرد و چرا مدل زبانی اشتباه می‌کند")
    assert fa["primary_topic"] == "Artificial Intelligence" and fa["language_script"] == "fa"
    unk = ilie_taxonomy.classify("Hey everyone thanks for watching and see you in the next one")
    assert unk["primary_topic"] == "Unknown" and unk["uncertainty"] > 0.5                  # no arbitrary label for uncertain content
    assert ilie_taxonomy.classify("hi")["primary_topic"] == "Unknown"
    assert T.normalize("كتاب ي‌ك") == "کتاب ی ک" and T.normalize("۱۲۳") == "123"


def test_hook_evaluation_and_features():
    ev = E.evaluate_hooks()
    assert ev["samples"] >= 40 and ev["accuracy"] >= 0.88
    h = ilie_hooks.analyze_hook("Why does your air conditioner freeze up even when the filter is clean? Most technicians miss this.", duration_s=40)
    assert h["primary_hook_type"] == "Question" and h["question_present"] is True and h["timing_available"] is False
    assert h["hook_start_time_s"] is None and h["hook_duration_s"] is None                # timing is never fabricated
    assert h["opening_windows"]["first_3s"]["basis"] == "estimate_from_mean_speaking_rate"
    assert ilie_hooks.analyze_hook("Why does it freeze up in winter and what can we do?", duration_s=None)["opening_windows"]["first_3s"] is None
    assert ilie_hooks.analyze_hook("Um okay")["primary_hook_type"] == "Unknown"
    n = ilie_hooks.analyze_hook("Did you know only 5 percent of homes use the setting that saves the most energy")
    assert n["numeric_claim_present"] is True and n["primary_hook_type"] == "Surprising fact"


def test_script_caption_communication_and_visual_capabilities():
    from app import ilie_caption, ilie_comm, ilie_script, ilie_visual

    s = ilie_script.analyze_script(TOPICS[0][1], 30)
    assert s["available"] and s["spoken_word_count"] > 20 and s["speaking_rate_wps"] == round(s["spoken_word_count"] / 30, 2) and "call_to_action" in s["components"]
    assert s["timing_basis"] == "relative_position_by_words" and s["components"]["explanation"]["estimated"] is True
    assert ilie_script.analyze_script("too short", 5)["available"] is False
    c = ilie_caption.analyze_caption("Why does your AC freeze? Learn the 3 causes.\n\nSave this for later and follow! #hvac #engineering")
    assert c["hashtag_count"] == 2 and {"HVAC", "Engineering"} <= set(c["hashtag_categories"]) and {x["type"] for x in c["cta_types"]} >= {"Save", "Follow"}
    assert ilie_caption.analyze_caption(None)["available"] is False and ilie_caption.analyze_caption("")["primary_cta"] == "No CTA"
    m = ilie_comm.analyze_communication("Why does this secret happen? Imagine a heat pump like a refrigerator. Studies show 30 percent savings, but most people think it is a myth.")
    assert "Curiosity" in m["tones"] and {"Analogy", "Numerical examples", "Myth correction"} <= set(m["rhetorical_techniques"]) and "viewers" in m["scope"]
    v = ilie_visual.analyze_visual()
    assert v["status"] == "unavailable" and all(f["status"] == "unavailable" and f["value"] is None for f in v["features"].values())


def test_missing_fields_are_explicit(client):
    S.reset_for_tests()
    sign_in(client, "seed@example.com")
    with db() as conn:
        uid = conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]
        conn.execute("INSERT INTO jobs(id,user_id,quota_key,quota_day,source_type,source_label,source_ref,max_videos,language,model,status,created_at) VALUES('jm',?,'k','d','discover','x','solo_acct',1,'auto','base','completed','2026-12-01T10:00:00+00:00')", (uid,))
        meta = {"caption": None, "view_count": 100, "like_count": None, "comments_count": None, "timestamp": None, "shortcode": "SPARSE00001", "media_type": "VIDEO", "account": {"username": "solo_acct"}}
        conn.execute("INSERT INTO transcripts(id,job_id,user_id,idx,source_label,language,duration_s,status,text,created_at,meta_json) VALUES('ts','jm',?,0,'x',NULL,NULL,'skipped',NULL,'2026-12-01T10:01:00+00:00',?)", (uid, json.dumps(meta)))
    _refresh()
    with db() as conn:
        rec = X.build_post_record(conn, S.post_id("SPARSE00001"))
    assert rec["content_classification"]["primary_topic"] == "Unknown" and rec["caption_analysis"]["available"] is False and rec["script_analysis"]["available"] is False
    assert rec["virality_analysis"]["virality_percentile"] is None and rec["evidence_strength"] in ("none", "insufficient")
    for f in ("publication_metadata.published_at", "publication_metadata.duration_seconds", "performance_metrics.latest.likes", "engagement.saves", "caption_analysis", "script_analysis"):
        assert f in rec["missing_fields"], f
    assert ilie_validate(rec) == []


def ilie_validate(rec):
    from app.ilie_export import validate

    sc = X.schema()
    return validate(json.loads(json.dumps(rec)), sc["$defs"]["post_record"], sc)


# ------------------------------------------------------------------ strategy and brand

def test_associations_carry_sample_sizes_and_never_overclaim(cx):
    _refresh()
    a = G.associations()
    assert a["unique_posts_ranked"] > 0 and "not causal" in " ".join(a["limitations"]).lower() or "causal" in " ".join(a["limitations"]).lower()
    topic = {v["value"]: v for v in a["features"]["topic"]["values"]}
    assert "HVAC" in topic and topic["HVAC"]["unique_posts"] >= 8 and topic["HVAC"]["unique_accounts"] == 3 and topic["HVAC"]["uplift_vs_other_values"] > 0
    assert topic["HVAC"]["evidence_strength"] in ("weak", "moderate", "strong") and a["features"]["topic"]["measurement_period"]
    assert all(v["evidence_strength"] == "insufficient" for v in a["features"]["weekday"]["values"] if v["unique_posts"] < 8)
    recs = G.build_recommendations()
    assert recs["brand"] == "Your brand" and recs["exploratory"] and all(r["sample_count"] >= 0 and "limitations" in r for r in recs["exploratory"] + recs["evidence_supported"])
    assert any(r["category"] == "hook" and r.get("original_hook_examples") for r in recs["exploratory"] + recs["evidence_supported"])
    assert all(r["kind"] == "exploratory" for r in recs["exploratory"]) and all(r["evidence_strength"] in ("moderate", "strong") for r in recs["evidence_supported"])
    empty = G.build_recommendations([])
    assert not empty["evidence_supported"]                                          # no data: nothing is evidence-supported


def test_owner_tracking_and_experiments(cx):
    _refresh()
    assert G.owner_tracking()["status"] == "no_owner_posts"
    e = G.create_experiment("Question hooks beat statements", "hook type", False, ["AL0000", "AL0004"], ["AL0001"])
    res = G.evaluate_experiment(e["exp_id"], close=True)
    assert res["verdict"] == "inconclusive" and res["notes"] and res["design"].startswith("observational")
    assert G.experiments_with_results()[0]["status"] == "closed"


# ------------------------------------------------------------------ exports

def _admin(client):
    return owner_login(client.app)


def _dl(c, **kw):
    body = {"mode": "master", "format": "json", "confirm": "EXPORT"}
    body.update(kw)
    return c.post("/api/admin/ilie/cx/export/download", json=body)


def test_all_four_export_modes_validate_and_are_named_correctly(cx):
    _refresh()
    c = _admin(cx)
    sc = X.schema()
    from app.ilie_export import validate

    r = _dl(c, mode="single_post", shortcode="AL0000")
    assert r.status_code == 200, r.text
    assert re.fullmatch(r'attachment; filename="ILIE_alpha_hvac_AL0000_\d{8}\.json"', r.headers["content-disposition"])
    d = r.json()
    assert d["export_mode"] == "single_post" and validate(d, sc["modes"]["single_post"], sc) == [] and len(d["post"]["engagement_observations"]) == 2
    assert d["post"]["sample_size"] == {"observations": 2, "unique_posts": 1}
    with db() as conn:
        job = conn.execute("SELECT id FROM jobs WHERE id='job10'").fetchone()["id"]
    b = _dl(c, mode="batch", job_id=job)
    d = b.json()
    assert re.fullmatch(r'attachment; filename="ILIE_beta_ai_batch14_\d{8}_job10\.json"', b.headers["content-disposition"]) and validate(d, sc["modes"]["batch"], sc) == []
    assert d["batch"] == {"job_id": job, "source": "instagram.com/beta_ai", "requested_count": 14, "processed_count": 14, "skipped_count": 0, "unique_post_count": 14} and len(d["posts"]) == 14
    p = _dl(c, mode="profile", username="@gamma_biz")
    d = p.json()
    assert "ILIE_gamma_biz_profile_" in p.headers["content-disposition"] and validate(d, sc["modes"]["profile"], sc) == [] and len(d["posts"]) == 14
    assert "PARTIAL coverage" in d["coverage"]["statement"] and d["coverage"]["analyzed_posts"] == 14 and d["account"]["account_identity"]["provider_category"] is None
    m = _dl(c)
    d = m.json()
    assert "ILIE_master_" in m.headers["content-disposition"] and validate(d, sc["modes"]["master"], sc) == [] and len(d["posts"]) == 42 and len(d["accounts"]) == 3
    assert m.headers["x-export-status"] == "valid" and m.headers["x-record-count"] == "42" and m.headers["x-schema-version"] == "6.0"
    assert d["dataset_summary"]["metric_observations"] == 84 and d["dataset_summary"]["research_records_included"] is False
    for k in ("content_patterns", "trend_analysis", "brand_strategy", "recommendations", "learning_status", "limitations", "missing_fields"):
        assert d[k], k
    text = json.dumps(d, ensure_ascii=False)
    assert "Why does your air conditioner freeze up" not in text and "seed@example.com" not in text and "Learn the 3 causes" not in text        # no transcript, caption or e-mail
    assert _dl(c, mode="single_post", shortcode="NOPE").status_code == 400 and _dl(c, mode="bogus").status_code == 400
    assert c.post("/api/admin/ilie/cx/export/download", json={"mode": "master"}).json()["error"] == "confirm_required"


def test_export_filters_formats_and_incremental(cx):
    _refresh()
    c = _admin(cx)
    prev = lambda **kw: c.post("/api/admin/ilie/cx/export/preview", json={"mode": "master", **kw}).json()
    assert prev()["unique_posts"] == 42 and prev(account="alpha_hvac")["unique_posts"] == 14 and prev(topic="HVAC")["unique_posts"] == 12
    assert prev(language="fa")["unique_posts"] == 9 and prev(hook_type="Question")["unique_posts"] > 0
    assert 0 < prev(performance_tier="top")["unique_posts"] < 42 and prev(date_from="2027-01-01")["unique_posts"] == 0
    assert 0 < prev(min_duration_s=30, max_duration_s=45)["unique_posts"] < 42
    assert prev(since="2099-01-01")["unique_posts"] == 0 and prev(since="2000-01-01")["unique_posts"] == 42        # incremental
    assert prev(performance_tier="best") .get("error") == "export_filter"
    # jsonl and gzip
    j = _dl(c, format="jsonl").content.decode().splitlines()
    assert json.loads(j[0])["_type"] == "header" and len(j) == 43 and all(json.loads(x)["_type"] == "post" for x in j[1:])
    g = gzip.decompress(_dl(c, format="json.gz").content)
    assert len(json.loads(g)["posts"]) == 42
    gj = gzip.decompress(_dl(c, format="jsonl.gz").content).decode().splitlines()
    assert len(gj) == 43
    # nothing is stored on the server
    assert not list(Path(__import__("app.config", fromlist=["settings"]).settings.data_dir).rglob("ILIE_*"))


def test_invalid_export_is_refused(cx, monkeypatch):
    _refresh()
    c = _admin(cx)
    orig = X.build_post_record

    def bad(conn, pid):
        r = orig(conn, pid)
        r["virality_analysis"]["performance_tier"] = "excellent"
        return r
    monkeypatch.setattr(X, "build_post_record", bad)
    r = _dl(c, mode="single_post", shortcode="AL0000")
    assert r.status_code == 422 and r.json()["error"] == "export_invalid"


# ------------------------------------------------------------------ admin access

CX_ROUTES = [("get", "/overview"), ("get", "/posts"), ("get", "/batches"), ("get", "/evaluation"), ("post", "/refresh"), ("get", "/refresh"), ("post", "/export/preview"),
             ("post", "/export/download"), ("get", "/export/schema"), ("get", "/strategy"), ("get", "/brand"), ("post", "/brand"), ("get", "/experiments"), ("post", "/experiments"),
             ("post", "/experiments/evaluate"), ("get", "/learning"), ("post", "/learning/evaluate"), ("post", "/learning/promote"), ("post", "/learning/rollback")]


@pytest.mark.parametrize("method,path", CX_ROUTES)
def test_product_sessions_never_reach_content_intelligence(client, monkeypatch, method, path):
    monkeypatch.setenv("OWNER_TRANSCRIPTION_EMAIL", "owner@example.com")
    for email in (None, "free@example.com", "owner@example.com"):
        if email:
            sign_in(client, email)
        r = getattr(client, method)("/api/admin/ilie/cx" + path, **({"json": {}} if method == "post" else {}))
        assert r.status_code == 404, (email, r.status_code)


def test_admin_dashboard_endpoints_and_csrf(cx):
    c = _admin(cx)
    assert c.post("/api/admin/ilie/cx/refresh", json={}).status_code == 200
    import time
    for _ in range(100):
        if not c.get("/api/admin/ilie/cx/refresh").json()["running"]:
            break
        time.sleep(0.1)
    o = c.get("/api/admin/ilie/cx/overview").json()
    assert o["counts"]["unique_posts"] == 42 and o["counts"]["metric_observations"] == 84 and o["data_quality"]["classification_coverage"] > 0.5
    assert o["distributions"]["topic"] and o["performance"]["by_hook"] and o["account_comparison"] and o["virality_top"] and "recommendation_counts" in o and o["research_records"]["note"]
    assert len(c.get("/api/admin/ilie/cx/posts?limit=5").json()["items"]) == 5 and c.get("/api/admin/ilie/cx/batches").json()["items"]
    assert c.get("/api/admin/ilie/cx/export/schema").json()["schema"]["modes"].keys() == {"single_post", "batch", "profile", "master"}
    tok = c.headers.pop("X-CSRF-Token", None)
    assert c.post("/api/admin/ilie/cx/export/preview", json={"mode": "master"}).status_code == 403
    c.headers["X-CSRF-Token"] = tok
    b = c.get("/api/admin/ilie/cx/brand").json()
    assert b["brand"] == "Your brand" and c.post("/api/admin/ilie/cx/brand", json={"profile": {"tone": ["x"]}}).json()["error"] == "confirm_required"
    assert c.post("/api/admin/ilie/cx/brand", json={"confirm": "SAVE PROFILE", "profile": {"tone": ["clear"], "evil_key": 1}}).json()["tone"] == ["clear"]
    assert "evil_key" not in G.brand_profile()


# ------------------------------------------------------------------ research separation and consent

def test_research_records_are_separate_and_withdrawal_is_respected(cx, monkeypatch):
    from datetime import timedelta

    from app import ilie_insights, research
    from app.config import settings
    from app.db import iso, utcnow
    import test_ilie_learning as tl

    monkeypatch.setattr(settings, "research_enabled_categories", ("ilie_education_insights",))
    monkeypatch.setattr(settings, "research_program_enabled", True)
    monkeypatch.setattr(settings, "research_collection_enabled", True)
    monkeypatch.setattr(settings, "research_encryption_key", settings.research_encryption_key or "k" * 44)
    sign_in(cx, "p1@example.com")
    uid = tl._uid("p1@example.com")
    research.decide(uid, "granted", ["ilie_education_insights"])
    payload = ilie_insights.build({"source_type": "upload", "model": "base"}, text="We cooked pasta in the kitchen recipe", language="en", duration=20.0, processing_seconds=4.0)
    assert research.record(uid, "ilie_education_insights", {"record": payload}, job_created_at=iso(utcnow() + timedelta(hours=1)), event_key=f"{uid}:0")
    _refresh()
    c = _admin(cx)
    d = _dl(c).json()
    assert d["dataset_summary"]["research_records_included"] is False and "research_consent_records" not in d
    assert "pasta" not in json.dumps(d) and uid not in json.dumps(d)                     # anonymous research data is never mixed in or linked
    with db() as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'ilx_%'")]
        cols = " ".join(c2["name"] for t in tables for c2 in conn.execute(f"PRAGMA table_info({t})"))
    assert "participant" not in cols and "research" not in cols                           # no research identifiers in the analytics store
    research.withdraw(uid)                                                                  # consent withdrawal affects only the research store
    assert len(_dl(c).json()["posts"]) == 42


# ------------------------------------------------------------------ learning

def test_learning_insufficient_data_is_rejected_and_never_claimed(client):
    S.reset_for_tests()
    _seed_cx(client, per_account=3, with_second_obs=False)
    _refresh()
    r = L.evaluate_pattern_candidate()
    assert r["status"] == "rejected" and r["gate"]["reasons"][0].startswith("insufficient_data")
    st = L.status()
    assert st["validated"] is False and "No validated learning" in st["claim"] and st["readiness"]["ready"] is False
    with pytest.raises(ValueError):
        L.promote("pattern", r["id"])


def test_learning_unique_post_samples_and_validation(cx):
    _refresh()
    items = L.samples()
    assert len({s["id"] for s in items}) == len(items) and len(items) <= 42                  # one sample per unique post, never per observation
    r = L.evaluate_pattern_candidate()
    assert r["metrics"]["temporal_holdout"]["posts"] >= 10 and r["metrics"]["account_generalization"]["evaluable"] is True and r["metrics"]["account_generalization"]["accounts"] == 3
    assert r["status"] in ("candidate", "rejected")
    if r["status"] == "candidate":
        assert r["metrics"]["temporal_holdout"]["auc"] >= 0.6 and r["metrics"]["account_generalization"]["auc"] >= 0.55


def test_learning_promotion_rejection_and_rollback(cx):
    _refresh()
    r1 = L.evaluate_pattern_candidate()
    assert r1["status"] == "candidate", r1                                                   # topic is genuinely predictive in the synthetic data
    with pytest.raises(ValueError):
        L.promote("pattern", "cxp-nope")
    L.promote("pattern", r1["id"])
    st = L.status()
    assert st["active"]["pattern"] == r1["id"] and st["validated"] is True and "passed the temporal hold-out gate" in st["claim"]
    r2 = L.evaluate_pattern_candidate()                                                      # same data: cannot beat the active version on fresh posts
    assert r2["status"] == "rejected" and any("active" in x for x in r2["gate"]["reasons"])
    with pytest.raises(ValueError):
        L.rollback("pattern")                                                                # nothing earlier to restore
    # force a second candidate through the registry to exercise promote + rollback
    with db() as conn:
        row = conn.execute("SELECT data FROM ilx_learning_evals WHERE eval_id=?", (f"pattern:{r1['id']}",)).fetchone()
        d = json.loads(row["data"]) | {"id": "cxp-second"}
        conn.execute("INSERT INTO ilx_learning_evals(eval_id,created_at,kind,version,status,data) VALUES('pattern:cxp-second','2026-12-28','pattern','cxp-second','candidate',?)", (json.dumps(d),))
    L.promote("pattern", "cxp-second")
    assert L.rollback("pattern") == r1["id"] and L.status()["active"]["pattern"] == r1["id"]
    assert {a["action"] for a in L.status()["audit"]} >= {"pattern_candidate_evaluated", "pattern_promoted", "pattern_rolled_back"}


def test_taxonomy_candidates_are_gated_promoted_and_rolled_back(cx):
    _refresh()
    bad = L.evaluate_taxonomy_candidate(extension={"Finance": {"Mined": ["compressor", "evaporator", "refrigerant", "superheat", "condenser"]}})
    assert bad["status"] == "rejected" and bad["gate"]["reasons"]                             # terms that hurt HVAC samples are rejected automatically
    none = L.evaluate_taxonomy_candidate(extension={})
    assert none["status"] == "rejected" and "no term met" in none["gate"]["reasons"][0]
    good = L.evaluate_taxonomy_candidate(extension={"Robotics": {"Mined": ["segmentation mask", "grasp", "where to grasp"]}})
    assert good["status"] == "candidate", good
    base = ilie_taxonomy.classify("Vision models detect objects in the frame and the segmentation mask tells the robot where to grasp")["primary_topic"]
    L.promote("taxonomy", good["id"])
    after = ilie_taxonomy.classify("Vision models detect objects in the frame and the segmentation mask tells the robot where to grasp")["primary_topic"]
    assert ilie_taxonomy.taxonomy_version().startswith("tax-1.0+") and after in ("Robotics", "Artificial Intelligence")
    with pytest.raises(ValueError):
        L.rollback("taxonomy")
    assert base in ("Unknown", "Artificial Intelligence", "Robotics")


# ------------------------------------------------------------------ resources and freeze

def test_refresh_and_streaming_export_are_lightweight(client):
    import time, tracemalloc

    S.reset_for_tests()
    _seed_cx(client, per_account=120, with_second_obs=True)            # 360 posts, 720 observations
    t0 = time.perf_counter()
    r = _refresh()
    took = time.perf_counter() - t0
    assert S.counts()["unique_posts"] == 360 and took < 60, took
    plan = X.Plan("master", {}, {}, "json")
    tracemalloc.start()
    size = sum(len(b) for b in plan.stream())
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert size > 100_000 and peak < 40_000_000, (size, peak)


def test_ilie_modules_do_not_import_extraction_internals():
    new = ("ilie_text", "ilie_taxonomy", "ilie_hooks", "ilie_script", "ilie_caption", "ilie_comm", "ilie_visual", "ilie_store", "ilie_perf", "ilie_strategy",
           "ilie_cx_learning", "ilie_cx_export", "ilie_cx_eval", "admin_ilie_cx")
    for p in [ROOT / "app" / f"{n}.py" for n in new]:
        src = p.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(from|import)\s+(\.|app\.)?(jobs|instagram|ig_discovery|meta_graph|post_owner|transcriber)\b", src, re.M), p.name
