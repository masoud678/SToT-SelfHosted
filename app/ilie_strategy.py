"""ILIE content strategy intelligence: associations between content features and age-adjusted performance, topic trends,
account and category comparisons, the brand profile, recommendations, owner tracking and experiments.

Everything here is observational: associations are not causes. Every conclusion carries its sample size, unique post and
account counts, comparison group, measurement period, data completeness, evidence strength and limitations. Small or
biased datasets yield `insufficient`/`weak` evidence and exploratory (not evidence-supported) recommendations."""
from __future__ import annotations

import json
import math
import re
import uuid
from collections import Counter, defaultdict
from pathlib import Path

from . import ilie_perf as P, ilie_store as S
from .db import db, iso, transaction, utcnow

STRATEGY_VERSION = "strategy-1.0"
PROFILE_PATH = Path(__file__).resolve().parent.parent / "schemas" / "ilie_brand_profile.json"
LIMITS = ["Associations within the observed posts, not causal effects.", "Posts come from a small, non-random set of accounts chosen by the owner (selection bias).",
          "Many features were compared; some apparent differences will be chance.", "Only metrics Meta provides (views, likes, comments) are used; saves, shares and reach are unavailable."]


# ------------------------------------------------------------------ dataset view

def dataset(conn=None) -> list[dict]:
    """One dict per unique post with the latest-observation performance and all analysis features."""
    own = conn is None
    if own:
        ctx = db()
        conn = ctx.__enter__()
    try:
        posts = {r["post_id"]: dict(r) for r in conn.execute("SELECT * FROM ilx_posts")}
        accts = {r["account_id"]: dict(r) for r in conn.execute("SELECT * FROM ilx_accounts")}
        tabs = {k: {r["post_id"]: json.loads(r["data"]) for r in conn.execute(f"SELECT post_id,data FROM {t}")}
                for k, t in (("cls", "ilx_classifications"), ("hook", "ilx_hook_analyses"), ("script", "ilx_script_analyses"),
                             ("cap", "ilx_caption_analyses"), ("comm", "ilx_comm_analyses"), ("rank", "ilx_rankings"))}
        rows = []
        for pid, p in posts.items():
            rk, cl, hk, sc, cp = (tabs["rank"].get(pid) or {}), tabs["cls"].get(pid) or {}, tabs["hook"].get(pid) or {}, tabs["script"].get(pid) or {}, tabs["cap"].get(pid) or {}
            lat = (rk.get("metrics") or {}).get("latest") or {}
            vir = rk.get("virality") or {}
            d = S._ts(p["published_at"])
            dur = p["duration_s"]
            rows.append({"post_id": pid, "account_id": p["account_id"], "username": accts.get(p["account_id"], {}).get("username"), "published_at": p["published_at"],
                         "percentile": vir.get("virality_percentile"), "tier": vir.get("performance_tier"), "views": lat.get("views"), "vtf": lat.get("views_to_followers_ratio"),
                         "er": lat.get("engagement_rate_followers"), "topic": cl.get("primary_topic"), "subtopics": cl.get("subtopics", []), "language": p["language"], "media_type": p["media_type"],
                         "hook_type": hk.get("primary_hook_type"), "format": sc.get("content_format"), "narrative": sc.get("narrative_structure"),
                         "complexity": cl.get("technical_complexity"), "duration_s": dur,
                         "duration_band": P._band(dur, P.cfg()["duration_bands_s"], "duration_s") if dur else None,
                         "cta": cp.get("primary_cta") if cp.get("available") else None,
                         "caption_length": (None if not cp.get("available") else "short" if (cp.get("word_count") or 0) < 20 else "medium" if cp["word_count"] < 60 else "long"),
                         "weekday": d.strftime("%A") if d else None, "hour_bucket": (None if not d else "00-05" if d.hour < 6 else "06-11" if d.hour < 12 else "12-17" if d.hour < 18 else "18-23"),
                         "speaking_rate": (None if not sc.get("speaking_rate_wps") else "slow" if sc["speaking_rate_wps"] < 2.0 else "medium" if sc["speaking_rate_wps"] < 3.0 else "fast"),
                         "info_density": (None if sc.get("information_density") is None else "low" if sc["information_density"] < 40 else "medium" if sc["information_density"] < 60 else "high"),
                         "observed": [lat.get("observed_at")]})
        return rows
    finally:
        if own:
            ctx.__exit__(None, None, None)


FEATURES = ["hook_type", "duration_band", "topic", "format", "narrative", "cta", "caption_length", "weekday", "hour_bucket", "speaking_rate", "info_density", "complexity"]


def _welch(a: list[float], b: list[float]) -> float | None:
    if len(a) < 2 or len(b) < 2:
        return None
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((x - ma) ** 2 for x in a) / (len(a) - 1)
    vb = sum((x - mb) ** 2 for x in b) / (len(b) - 1)
    se = math.sqrt(va / len(a) + vb / len(b))
    return None if se == 0 else (ma - mb) / se


def associations(rows: list[dict] | None = None) -> dict:
    """Feature value -> performance association over unique posts that have an age-adjusted peer percentile."""
    c = P.cfg()
    rows = dataset() if rows is None else rows
    ranked = [r for r in rows if r["percentile"] is not None]
    out = {"strategy_version": STRATEGY_VERSION, "outcome": "age-adjusted peer percentile of views-to-followers (0-100)",
           "unique_posts_total": len(rows), "unique_posts_ranked": len(ranked), "limitations": LIMITS, "features": {}}
    if not ranked:
        out["status"] = "insufficient_data"
        return out
    out["status"] = "ok"
    out["overall_mean_percentile"] = round(sum(r["percentile"] for r in ranked) / len(ranked), 1)
    dates = sorted(r["published_at"] for r in ranked if r["published_at"])
    period = [dates[0][:10], dates[-1][:10]] if dates else None
    for f in FEATURES:
        have = [r for r in ranked if r[f] not in (None, "Unknown")]
        groups: dict[str, list[dict]] = defaultdict(list)
        for r in have:
            groups[r[f]].append(r)
        rowsf = []
        for val, g in groups.items():
            rest = [r["percentile"] for r in have if r[f] != val]
            vals = [r["percentile"] for r in g]
            z = _welch(vals, rest)
            n_acc = len({r["account_id"] for r in g})
            rowsf.append({"value": val, "unique_posts": len(g), "unique_accounts": n_acc, "mean_percentile": round(sum(vals) / len(vals), 1),
                          "median_percentile": round(P.percentile(sorted(vals), 50), 1), "uplift_vs_other_values": round(sum(vals) / len(vals) - (sum(rest) / len(rest) if rest else 0), 1),
                          "z_score": None if z is None else round(z, 2), "evidence_strength": P._evidence(len(g), n_acc, z, c)})
        rowsf.sort(key=lambda x: -x["uplift_vs_other_values"])
        out["features"][f] = {"comparison_group": "all ranked posts (peer-group percentile already adjusts for followers, media type and post age)",
                              "measurement_period": period, "data_completeness": round(len(have) / len(ranked), 2), "posts_with_feature": len(have), "values": rowsf}
    return out


def topic_trends(rows: list[dict] | None = None) -> dict:
    c = P.cfg()["trends"]
    rows = dataset() if rows is None else rows
    dated = [(S._ts(r["published_at"]), r) for r in rows if r["published_at"] and S._ts(r["published_at"]) and r["topic"] not in (None, "Unknown")]
    if not dated:
        return {"status": "insufficient_data", "reason": "no dated, classified posts"}
    end = max(d for d, _ in dated)
    from datetime import timedelta
    cut = end - timedelta(days=c["period_days"])
    cut0 = end - timedelta(days=2 * c["period_days"])
    cur = [r for d, r in dated if d > cut]
    prev = [r for d, r in dated if cut0 < d <= cut]
    if len(cur) < c["min_posts_per_period"] or len(prev) < c["min_posts_per_period"]:
        return {"status": "insufficient_data", "period_days": c["period_days"], "recent_posts": len(cur), "previous_posts": len(prev),
                "needed_per_period": c["min_posts_per_period"], "reason": "not enough posts in both periods to call a topic emerging or declining"}
    cc, pc = Counter(r["topic"] for r in cur), Counter(r["topic"] for r in prev)
    shifts = sorted(({"topic": t, "share_previous": round(pc[t] / len(prev), 3), "share_recent": round(cc[t] / len(cur), 3),
                      "change": round(cc[t] / len(cur) - pc[t] / len(prev), 3)} for t in set(cc) | set(pc)), key=lambda x: -x["change"])
    return {"status": "ok", "period_days": c["period_days"], "recent_posts": len(cur), "previous_posts": len(prev), "emerging": [s for s in shifts if s["change"] > 0][:5],
            "declining": [s for s in shifts[::-1] if s["change"] < 0][:5], "limitations": LIMITS}


def breakdown(rows: list[dict], key: str) -> list[dict]:
    """Descriptive performance per account / category (unique posts, medians) with small-sample flags."""
    g: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r[key] not in (None, "Unknown"):
            g[r[key]].append(r)
    out = []
    for k, v in g.items():
        pcts = sorted(r["percentile"] for r in v if r["percentile"] is not None)
        views = sorted(r["views"] for r in v if r["views"] is not None)
        out.append({"value": k, "unique_posts": len(v), "ranked_posts": len(pcts), "median_percentile": None if not pcts else round(P.percentile(pcts, 50), 1),
                    "median_views": None if not views else round(P.percentile(views, 50)), "small_sample": len(pcts) < P.cfg()["min_group_size"]})
    return sorted(out, key=lambda x: -(x["median_percentile"] or -1))


# ------------------------------------------------------------------ accounts

def account_summary(conn, aid: str) -> dict | None:
    a = conn.execute("SELECT * FROM ilx_accounts WHERE account_id=?", (aid,)).fetchone()
    if not a:
        return None
    obs = [dict(r) for r in conn.execute("SELECT * FROM ilx_account_obs WHERE account_id=? ORDER BY observed_at", (aid,))]
    posts = [dict(r) for r in conn.execute("SELECT * FROM ilx_posts WHERE account_id=?", (aid,))]
    rows = [r for r in dataset(conn) if r["account_id"] == aid]
    last = obs[-1] if obs else {}
    views = sorted(r["views"] for r in rows if r["views"] is not None)
    ers = sorted(r["er"] for r in rows if r["er"] is not None)
    topics = Counter(r["topic"] for r in rows if r["topic"] not in (None, "Unknown"))
    sec = Counter()
    for r in conn.execute("SELECT c.data FROM ilx_classifications c JOIN ilx_posts p ON p.post_id=c.post_id WHERE p.account_id=?", (aid,)):
        for t in json.loads(r["data"]).get("secondary_topics", []):
            sec[t] += 1
    dates = sorted(S._ts(p["published_at"]) for p in posts if p["published_at"] and S._ts(p["published_at"]))
    freq = None
    if len(dates) >= 3 and (dates[-1] - dates[0]).days >= 7:
        freq = {"posts_per_week": round(len(dates) / ((dates[-1] - dates[0]).days / 7), 2), "based_on_posts": len(dates), "span_days": (dates[-1] - dates[0]).days,
                "note": "frequency of the analysed subset, not of the whole account"}
    durs = sorted(p["duration_s"] for p in posts if p["duration_s"])
    by_topic = breakdown(rows, "topic")
    hist = []
    for o in obs:
        hist.append({"observed_at": o["observed_at"], "followers": o["followers"], "following": o["following"], "total_posts": o["media_count"]})
    return {
        "account_identity": {"account_id": aid, "username": a["username"], "display_name": a["display_name"], "account_type": a["account_type"],
                             "provider_category": a["provider_category"], "provider_category_status": "not provided by Meta" if not a["provider_category"] else "provided",
                             "derived_content_category": a["derived_category"], "derived_category_method": "most frequent rule-based primary topic (needs >= 3 classified posts)",
                             "is_owner_account": bool(a["is_owner"])},
        "latest_observation": {"observed_at": last.get("observed_at"), "followers": last.get("followers"), "following": last.get("following"), "total_published_posts": last.get("media_count")},
        "coverage": {"analyzed_posts": len(posts), "analyzable_videos": sum(1 for p in posts if (p["media_type"] or "") == "VIDEO"),
                     "total_published_posts": last.get("media_count"), "share_of_account_analyzed": None if not last.get("media_count") else round(len(posts) / last["media_count"], 4),
                     "first_published_in_subset": dates[0].date().isoformat() if dates else None, "last_published_in_subset": dates[-1].date().isoformat() if dates else None,
                     "note": "Only the posts present in completed jobs are analysed; do not read this as a complete audit of the account."},
        "main_topics": [{"topic": t, "posts": n} for t, n in topics.most_common(3)], "secondary_topics": [{"topic": t, "posts": n} for t, n in sec.most_common(5)],
        "languages": dict(Counter(p["language"] for p in posts if p["language"])), "posting_frequency": freq,
        "typical_video_duration_s": None if not durs else round(P.percentile(durs, 50), 1),
        "views": {"average": None if not views else round(sum(views) / len(views)), "median": None if not views else round(P.percentile(views, 50))},
        "engagement_rate_followers": {"average": None if not ers else round(sum(ers) / len(ers), 6), "median": None if not ers else round(P.percentile(ers, 50), 6), "posts_with_likes_and_comments": len(ers)},
        "highest_performing_categories": [b for b in by_topic if not b["small_sample"]][:3], "performance_history": hist,
    }


# ------------------------------------------------------------------ brand profile, recommendations

def brand_profile() -> dict:
    with db() as conn:
        S.ensure()
        custom = S.meta_get(conn, "brand_profile")
    base = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    return {**base, **(custom or {}), "source": "admin override" if custom else "default"}


def set_brand_profile(profile: dict) -> dict:
    allowed = {"brand", "positioning", "core_subjects", "audience", "tone", "languages", "constraints", "idea_seeds", "experiment_dimensions"}
    clean = {k: v for k, v in profile.items() if k in allowed}
    base = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    merged = {**base, **clean, "profile_version": f"brand-custom-{iso(utcnow())[:10]}"}
    with transaction() as conn:
        S.ensure()
        S.meta_set(conn, "brand_profile", merged)
    return merged


HOOK_TEMPLATES = {
    "Question": "Why does {thing} fail at exactly the moment you need it?", "Curiosity gap": "There is one measurement on {thing} that most people never take.",
    "Surprising fact": "One number can tell you whether {thing} is healthy, and it is not the one you expect.", "Contrarian statement": "Stop blaming {thing}; the real cause is usually upstream.",
    "Problem-solution": "If {thing} keeps misbehaving, here is the first test I run.", "Demonstration": "Watch me test {thing} live and read what it tells us.",
    "Before-and-after": "Same {thing}, before and after one single change.", "Storytelling": "The day {thing} taught me to distrust my first diagnosis.",
    "Prediction": "In two years {thing} will work very differently, and here is the evidence.", "Challenge": "Can you tell what is wrong with {thing} from this one reading?",
    "Comparison": "{thing} under real load: which approach actually wins?", "Authority": "After years around {thing}, this is the check I never skip.",
    "Direct benefit": "In 60 seconds you will know how to check {thing} properly.", "Mistake identification": "The most common mistake when setting up {thing}.",
    "Common misconception": "A myth about {thing} that even experienced people repeat.", "Warning": "Before you touch {thing}, do this safety check first.",
    "Experiment": "I tested {thing} three different ways and measured the difference.", "Discovery": "I found something unexpected while measuring {thing}.",
    "Mystery": "Why did {thing} behave differently only at night?", "Emotional appeal": "This small change to {thing} completely changed how I build."}


def _reco(kind: str, category: str, title: str, detail: str, assoc: dict | None, extra: dict | None = None) -> dict:
    ev = (assoc or {}).get("evidence_strength", "insufficient")
    supported = ev in ("moderate", "strong") and (assoc or {}).get("uplift_vs_other_values", 0) > 0
    n = (assoc or {}).get("unique_posts", 0)
    conf = {"strong": 0.8, "moderate": 0.6, "weak": 0.35}.get(ev, 0.15)
    return {"rec_id": "rec_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{category}|{title}").hex[:12], "kind": "evidence_supported" if supported else "exploratory", "category": category,
            "title": title, "detail": detail,
            "reasoning": (f"Observed association: mean peer percentile {assoc['mean_percentile']} ({assoc['uplift_vs_other_values']:+} vs other values) across {n} unique posts "
                          f"and {assoc['unique_accounts']} accounts; evidence {ev}." if assoc else "No observed data supports or contradicts this yet; proposed as a test."),
            "sample_count": n, "unique_posts": n, "unique_accounts": (assoc or {}).get("unique_accounts", 0), "comparison_group": "age-adjusted peer percentile, all ranked posts" if assoc else None,
            "confidence": conf, "evidence_strength": ev, "limitations": ["Association, not causation."] + (["Small sample: treat as an experiment."] if not supported else []), **(extra or {})}


def build_recommendations(rows: list[dict] | None = None, profile: dict | None = None) -> dict:
    prof = profile or brand_profile()
    assoc = associations(rows)
    feats = assoc.get("features", {})

    def best(feature: str, k: int = 3):
        return (feats.get(feature) or {}).get("values", [])[:k]

    recs: list[dict] = []
    seeds = prof.get("idea_seeds", {})
    subjects = [s for s in prof.get("core_subjects", []) if s in seeds] or list(seeds)
    things = [t for s in subjects for t in seeds.get(s, {}).get("things", [])][:12] or ["your system"]
    hooks_seen = {v["value"]: v for v in (feats.get("hook_type") or {}).get("values", [])}
    ranked_hooks = [h["value"] for h in best("hook_type", 8) if h["value"] in HOOK_TEMPLATES and h["uplift_vs_other_values"] > 0][:3]
    fillers = [h for h in ("Question", "Demonstration", "Experiment", "Mistake identification", "Curiosity gap", "Comparison") if h not in ranked_hooks]
    for i, h in enumerate((ranked_hooks + fillers)[:6]):
        thing = things[i % len(things)]
        recs.append(_reco("hook", "hook", f"Test a '{h}' opening", "Original example: \"" + HOOK_TEMPLATES[h].format(thing=thing) + "\"", hooks_seen.get(h),
                          {"original_hook_examples": [HOOK_TEMPLATES[h].format(thing=things[(i + j) % len(things)]) for j in range(3)]}))
    dur = best("duration_band", 1)
    recs.append(_reco("duration", "duration", "Video duration range to test", (f"Best observed band: {dur[0]['value']}." if dur else "No duration band has enough data; test 20-45 s against 45-75 s."),
                      dur[0] if dur else None))
    nar = best("narrative", 1)
    recs.append(_reco("script", "script_structure", "Script structure", (f"Best observed structure: {nar[0]['value']}. Pair a question hook with one measured demonstration and a one-line takeaway." if nar
                                                                    else "Test: hook, one measurement shown on screen, explanation of what it means, one takeaway. Keep scripts original."), nar[0] if nar else None))
    recs.append(_reco("storytelling", "storytelling", "Storytelling technique", "Frame each diagnosis as a short investigation: symptom, hypothesis, measurement, surprise, resolution.", None))
    cap = best("caption_length", 1)
    recs.append(_reco("caption", "caption", "Caption strategy", (f"Best observed caption length: {cap[0]['value']}." if cap else "Test a short caption that states the takeaway plus 3-5 specific technical hashtags."), cap[0] if cap else None))
    cta = best("cta", 1)
    recs.append(_reco("cta", "cta", "Call to action", (f"Best observed CTA: {cta[0]['value']}." if cta else "Test one CTA per video (Ask a question vs Save) and keep the rest constant."), cta[0] if cta else None))
    for s in subjects[:6]:
        sd = seeds.get(s, {})
        for q in sd.get("scientific_questions", [])[:2]:
            recs.append(_reco("idea", "scientific_question", f"[{s}] {q}", "Turn this into a 45-90 s investigation with one measured result.", None))
        for d in sd.get("demonstrations", [])[:1]:
            recs.append(_reco("idea", "educational_demonstration" if s not in ("Artificial intelligence", "AI research") else "ai_experiment", f"[{s}] {d}", "Show the setup, the measurement and what it means.", None))
        for sr in sd.get("series", [])[:1]:
            recs.append(_reco("series", "content_series", f"Series: {sr}", "Recurring format with a fixed title card and one measured takeaway per episode.", None))
    wd = best("weekday", 2)
    recs.append(_reco("publication", "publication_experiment", "Posting day experiment", (f"Best observed days so far: {', '.join(w['value'] for w in wd)}; verify with your own account." if wd else "Post the same format on two different weekdays for four weeks."), wd[0] if wd else None))
    recs.append(_reco("ab", "ab_test", "A/B test: hook type", "Publish the same demonstration twice with a Question opening vs a Demonstration opening; compare after the same post age.", None))
    recs.append(_reco("ab", "ab_test", "A/B test: duration", "Cut the same story into 30 s and 60 s versions; compare engagement rate at the same age.", None))
    return {"strategy_version": STRATEGY_VERSION, "brand": prof["brand"], "brand_profile_version": prof["profile_version"], "constraints": prof.get("constraints", []),
            "dataset": {"unique_posts": assoc["unique_posts_total"], "ranked_posts": assoc["unique_posts_ranked"]},
            "evidence_supported": [r for r in recs if r["kind"] == "evidence_supported"], "exploratory": [r for r in recs if r["kind"] == "exploratory"],
            "note": "Evidence-supported items need moderate or strong evidence; everything else is an exploratory test idea. No universal best strategy is claimed."}


def store_recommendations(rec: dict) -> int:
    with transaction() as conn:
        S.ensure()
        n = 0
        for r in rec["evidence_supported"] + rec["exploratory"]:
            conn.execute("INSERT INTO ilx_recommendations(rec_id,created_at,kind,brand_version,data) VALUES(?,?,?,?,?) ON CONFLICT(rec_id) DO UPDATE SET data=excluded.data, kind=excluded.kind",
                         (r["rec_id"], iso(utcnow()), r["kind"], rec["brand_profile_version"], json.dumps(r, ensure_ascii=False)))
            n += 1
    return n


# ------------------------------------------------------------------ owner tracking and experiments

def owner_tracking() -> dict:
    S.ensure()
    with db() as conn:
        acc = conn.execute("SELECT account_id FROM ilx_accounts WHERE is_owner=1").fetchall()
        if not acc:
            return {"status": "no_owner_posts", "reason": "No posts of the owner's own connected account have been analysed yet (the connected account currently has no videos in completed jobs).",
                    "experiments": list_experiments(conn)}
        aid = acc[0]["account_id"]
        summary = account_summary(conn, aid)
        rows = [r for r in dataset(conn) if r["account_id"] == aid]
        peers = [r for r in dataset(conn) if r["account_id"] != aid and r["percentile"] is not None]
    fol = [h["followers"] for h in summary["performance_history"] if h["followers"] is not None]
    growth = None
    if len(fol) >= 2:
        growth = {"first": fol[0], "latest": fol[-1], "change": fol[-1] - fol[0], "observations": len(fol)}
    return {"status": "ok", "account": summary, "follower_growth": growth,
            "topic_performance": breakdown(rows, "topic"), "hook_performance": breakdown(rows, "hook_type"), "duration_performance": breakdown(rows, "duration_band"),
            "format_performance": breakdown(rows, "format"), "peer_reference_median_percentile": None if not peers else round(P.percentile(sorted(r["percentile"] for r in peers), 50), 1),
            "posting_consistency": summary["posting_frequency"], "experiments": experiments_with_results(),
            "note": "Observational. Use experiments (below) with a stated control to test a change."}


def create_experiment(hypothesis: str, variable: str, controlled: bool, variant_a: list[str], variant_b: list[str], recommendation_id: str | None = None) -> dict:
    eid = "exp_" + uuid.uuid4().hex[:10]
    with transaction() as conn:
        S.ensure()
        conn.execute("INSERT INTO ilx_experiments(exp_id,created_at,hypothesis,variable,controlled,recommendation_id,status,variant_a,variant_b) VALUES(?,?,?,?,?,?,?,?,?)",
                     (eid, iso(utcnow()), hypothesis[:500], (variable or "")[:100], int(controlled), recommendation_id, "planned", json.dumps(variant_a), json.dumps(variant_b)))
    return {"exp_id": eid, "status": "planned"}


def list_experiments(conn=None) -> list[dict]:
    S.ensure()
    own = conn is None
    ctx = db() if own else None
    c = ctx.__enter__() if own else conn
    try:
        return [{**dict(r), "variant_a": json.loads(r["variant_a"] or "[]"), "variant_b": json.loads(r["variant_b"] or "[]"), "outcome": json.loads(r["outcome"]) if r["outcome"] else None,
                 "controlled": bool(r["controlled"])} for r in c.execute("SELECT * FROM ilx_experiments ORDER BY created_at DESC")]
    finally:
        if own:
            ctx.__exit__(None, None, None)


def _variant_stats(conn, shortcodes: list[str]) -> dict:
    ids = [S.post_id(s) for s in shortcodes]
    vals, ers, ages = [], [], []
    for pid in ids:
        r = P.load_ranking(conn, pid)
        lat = ((r or {}).get("metrics") or {}).get("latest") or {}
        if lat.get("views_to_followers_ratio") is not None:
            vals.append(lat["views_to_followers_ratio"])
        if lat.get("engagement_rate_followers") is not None:
            ers.append(lat["engagement_rate_followers"])
        if lat.get("post_age_hours") is not None:
            ages.append(lat["post_age_hours"])
    med = lambda v: None if not v else round(P.percentile(sorted(v), 50), 6)
    return {"posts_requested": len(ids), "posts_measured": len(vals), "median_views_to_followers": med(vals), "median_engagement_rate": med(ers),
            "median_post_age_hours": med(ages)}


def evaluate_experiment(exp_id: str, close: bool = False) -> dict:
    S.ensure()
    with db() as conn:
        e = conn.execute("SELECT * FROM ilx_experiments WHERE exp_id=?", (exp_id,)).fetchone()
        if not e:
            raise ValueError("Unknown experiment.")
        a, b = _variant_stats(conn, json.loads(e["variant_a"] or "[]")), _variant_stats(conn, json.loads(e["variant_b"] or "[]"))
    ages_ok = a["median_post_age_hours"] is not None and b["median_post_age_hours"] is not None and abs(a["median_post_age_hours"] - b["median_post_age_hours"]) <= 0.5 * max(a["median_post_age_hours"], b["median_post_age_hours"])
    enough = a["posts_measured"] >= 3 and b["posts_measured"] >= 3
    diff = None
    if a["median_views_to_followers"] is not None and b["median_views_to_followers"]:
        diff = round(a["median_views_to_followers"] / b["median_views_to_followers"] - 1, 3)
    verdict = "inconclusive"
    notes = []
    if not enough:
        notes.append("fewer than 3 measured posts per variant")
    if not ages_ok:
        notes.append("variants were measured at clearly different post ages; comparison is not age-matched")
    if enough and ages_ok and diff is not None:
        verdict = "variant_a_higher" if diff > 0.2 else "variant_b_higher" if diff < -0.2 else "no_clear_difference"
    out = {"exp_id": exp_id, "hypothesis": e["hypothesis"], "variable": e["variable"], "design": "controlled (as declared by the admin)" if e["controlled"] else "observational (no declared control)",
           "variant_a": a, "variant_b": b, "relative_difference_views_to_followers": diff, "verdict": verdict, "notes": notes,
           "interpretation": "Association only." if not e["controlled"] else "Declared controlled; still limited by the small number of posts."}
    if close:
        with transaction() as conn:
            conn.execute("UPDATE ilx_experiments SET status='closed', outcome=?, closed_at=? WHERE exp_id=?", (json.dumps(out), iso(utcnow()), exp_id))
    return out


def experiments_with_results() -> list[dict]:
    res = []
    for e in list_experiments():
        r = {k: e[k] for k in ("exp_id", "hypothesis", "variable", "controlled", "status", "recommendation_id", "created_at")}
        r["result"] = e["outcome"] if e["status"] == "closed" else (evaluate_experiment(e["exp_id"]) if e["variant_a"] or e["variant_b"] else None)
        res.append(r)
    return res


def recommendation_usefulness() -> list[dict]:
    """Which earlier recommendations were tested and how it turned out (measured results only)."""
    out = []
    with db() as conn:
        S.ensure()
        for r in conn.execute("SELECT rec_id, data FROM ilx_recommendations"):
            ex = [e for e in list_experiments(conn) if e["recommendation_id"] == r["rec_id"]]
            d = json.loads(r["data"])
            out.append({"rec_id": r["rec_id"], "title": d["title"], "kind": d["kind"],
                        "tested": bool(ex), "experiments": [{"exp_id": e["exp_id"], "status": e["status"], "verdict": (e["outcome"] or {}).get("verdict")} for e in ex]})
    return out
