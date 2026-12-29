"""ILIE performance and virality engine: deterministic metrics, observation windows, comparable groups, robust statistics.

Rules: every metric has an explicit definition; zero or missing denominators give null (never 0 or a guess); windows are
filled only from real observations; group rankings are withheld when the group is too small; metric decreases between
observations are flagged as provider revisions and excluded from growth rates. All results describe associations in the
observed data, never causes."""
from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

from . import ilie_store as S
from .db import db, iso, transaction, utcnow

CFG_PATH = Path(__file__).resolve().parent.parent / "schemas" / "ilie_cx_config.json"
PERF_VERSION = "perf-1.0"
DEFINITIONS = {
    "post_age_hours": "(observed_at - published_at) in hours; null without a publication timestamp",
    "engagement_rate_followers": "(likes + comments) / followers at observation; null when likes, comments or followers are missing or followers = 0",
    "engagement_rate_views": "(likes + comments) / views; null when views = 0 or a count is missing",
    "views_to_followers_ratio": "views / followers at observation",
    "likes_to_views_ratio": "likes / views", "comments_to_views_ratio": "comments / views",
    "views_gained": "views(later) - views(earlier) over observation pairs at least min_observation_gap_hours apart; decreases are provider revisions and excluded",
    "views_per_hour / views_per_day": "views_gained / hours between the two observations (and x24)",
    "growth_acceleration": "(rate_last - rate_previous) / hours between interval midpoints; needs 3 valid observations",
    "relative_account_performance": "views / median views of the same account's posts (needs >= 3 posts)",
    "performance_percentile": "mid-rank percentile of views_to_followers inside the comparable peer group (follower band x media type x age band)",
    "virality_rank": "1 = highest views_to_followers in the peer group", "performance_tier": "top >= 75th, low < 25th percentile, else middle (only when the group is large enough)",
}


def cfg() -> dict:
    return json.loads(CFG_PATH.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ robust statistics

def percentile(sorted_vals: list[float], q: float) -> float | None:
    """Linear-interpolated quantile, q in [0, 100]."""
    n = len(sorted_vals)
    if not n:
        return None
    if n == 1:
        return sorted_vals[0]
    k = (n - 1) * q / 100
    lo, hi = math.floor(k), math.ceil(k)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def rank_percentile(sorted_vals: list[float], v: float) -> float:
    below = sum(1 for x in sorted_vals if x < v)
    equal = sum(1 for x in sorted_vals if x == v)
    return round(100 * (below + 0.5 * equal) / len(sorted_vals), 1)


def describe(vals: list[float]) -> dict:
    s = sorted(vals)
    n = len(s)
    if not n:
        return {"n": 0}
    q1, med, q3 = percentile(s, 25), percentile(s, 50), percentile(s, 75)
    iqr = q3 - q1
    lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    pos = [x for x in s if x > 0]
    bins: dict[str, int] = defaultdict(int)
    for x in s:
        bins["0" if x <= 0 else f"1e{math.floor(math.log10(x))}"] += 1
    return {"n": n, "min": round(s[0], 6), "p25": round(q1, 6), "median": round(med, 6), "p75": round(q3, 6), "max": round(s[-1], 6), "iqr": round(iqr, 6),
            "mean": round(sum(s) / n, 6), "outlier_fences": [round(lo, 6), round(hi, 6)], "outliers": sum(1 for x in s if x < lo or x > hi),
            "distribution_log10_bins": dict(sorted(bins.items())), "positive_values": len(pos)}


# ------------------------------------------------------------------ per-post metrics

def _hours(a: str | None, b: str | None) -> float | None:
    x, y = S._ts(a), S._ts(b)
    return None if x is None or y is None else (y - x).total_seconds() / 3600


def _ratio(n, d):
    return None if n is None or not d else round(n / d, 6)


def _er(likes, comments):
    return None if likes is None or comments is None else likes + comments


def post_metrics(post: dict, obs: list[dict], account_followers: int | None, c: dict) -> dict:
    """All deterministic metrics for one post from its (time-ordered) observations."""
    out = {"perf_version": PERF_VERSION, "observation_count": len(obs), "latest": None, "windows": {}, "growth": None, "flags": []}
    if not obs:
        return out
    last = obs[-1]
    fol = last["followers_at_obs"] if last["followers_at_obs"] else account_followers
    age = _hours(post["published_at"], last["observed_at"])
    if age is not None and age < 0:
        age = None
        out["flags"].append("observed_before_publication_timestamp")
    ex = _er(last["likes"], last["comments"])
    out["latest"] = {"observed_at": last["observed_at"], "views": last["views"], "likes": last["likes"], "comments": last["comments"],
                     "followers_at_observation": fol, "post_age_hours": None if age is None else round(age, 2),
                     "views_per_day_since_publication": None if age is None or age < 24 or last["views"] is None else round(last["views"] / (age / 24), 2),
                     "engagement_rate_followers": _ratio(ex, fol), "engagement_rate_views": _ratio(ex, last["views"]),
                     "views_to_followers_ratio": _ratio(last["views"], fol), "likes_to_views_ratio": _ratio(last["likes"], last["views"]),
                     "comments_to_views_ratio": _ratio(last["comments"], last["views"]),
                     "shares": None, "saves": None, "reach": None}
    out["missing_authorized_metrics"] = ["shares", "saves", "reach"]                 # Meta does not provide these through this connection
    for name, hrs in c["windows_hours"].items():
        tol = c["window_tolerance"]
        cand = [(o, _hours(post["published_at"], o["observed_at"])) for o in obs]
        cand = [(o, a) for o, a in cand if a is not None and hrs * (1 - tol) <= a <= hrs * (1 + tol)]
        if cand:
            o, a = min(cand, key=lambda t: abs(t[1] - hrs))
            out["windows"][name] = {"views": o["views"], "likes": o["likes"], "comments": o["comments"], "age_hours_at_observation": round(a, 1)}
        else:
            out["windows"][name] = None                                              # no observation near this age: never reconstructed
    out["windows"]["lifetime"] = {"views": last["views"], "likes": last["likes"], "comments": last["comments"], "age_hours_at_observation": None if age is None else round(age, 1)}
    # growth between observations
    valid, revised = [], False
    prev = obs[0]
    for o in obs[1:]:
        dt = _hours(prev["observed_at"], o["observed_at"])
        if dt is None or dt < c["min_observation_gap_hours"]:
            continue
        if prev["views"] is None or o["views"] is None:
            prev = o
            continue
        if o["views"] < prev["views"]:
            revised = True
            prev = o
            continue
        valid.append({"from": prev["observed_at"], "to": o["observed_at"], "hours": round(dt, 2), "views_gained": o["views"] - prev["views"],
                      "views_per_hour": round((o["views"] - prev["views"]) / dt, 4), "views_per_day": round(24 * (o["views"] - prev["views"]) / dt, 3)})
        prev = o
    if revised:
        out["flags"].append("provider_metric_revision_views_decreased")
    if valid:
        total = sum(v["views_gained"] for v in valid)
        hours = sum(v["hours"] for v in valid)
        g = {"intervals": valid[-6:], "total_views_gained": total, "observed_hours": round(hours, 2),
             "average_views_per_hour": round(total / hours, 4) if hours else None, "average_views_per_day": round(24 * total / hours, 3) if hours else None,
             "growth_acceleration_views_per_hour2": None}
        if len(valid) >= 2:
            a, b = valid[-2], valid[-1]
            mid = (a["hours"] + b["hours"]) / 2
            g["growth_acceleration_views_per_hour2"] = round((b["views_per_hour"] - a["views_per_hour"]) / mid, 6) if mid else None
        out["growth"] = g
    return out


# ------------------------------------------------------------------ grouping and ranking

def _band(v, bounds, prefix):
    if v is None:
        return None
    for b in bounds:
        if v < b:
            return f"{prefix}_under_{b}"
    return f"{prefix}_{bounds[-1]}_plus"


def _age_band(age_h, c):
    return None if age_h is None else _band(age_h / 24, c["age_bands_days"], "age_days")


def _evidence(n: int, accounts: int, z: float | None, c: dict) -> str:
    e = c["evidence"]
    if n < e["min_posts"] or accounts < 1:
        return "insufficient"
    az = abs(z) if z is not None else 0
    if n >= e["strong_posts"] and accounts >= e["strong_accounts"] and az >= e["z_strong"]:
        return "strong"
    if n >= e["moderate_posts"] and accounts >= e["moderate_accounts"] and az >= e["z_moderate"]:
        return "moderate"
    return "weak"


def compute_all() -> dict:
    """Compute metrics + comparable-group rankings for every post and store them (ilx_rankings). Deterministic and idempotent."""
    S.ensure()
    c = cfg()
    with db() as conn:
        posts = [dict(r) for r in conn.execute("SELECT * FROM ilx_posts")]
        accounts = {r["account_id"]: dict(r) for r in conn.execute("SELECT * FROM ilx_accounts")}
        obs: dict[str, list[dict]] = defaultdict(list)
        for r in conn.execute("SELECT * FROM ilx_post_obs ORDER BY observed_at, obs_id"):
            obs[r["post_id"]].append(dict(r))
        last_fol = {}
        for r in conn.execute("SELECT account_id, followers FROM ilx_account_obs WHERE followers IS NOT NULL ORDER BY observed_at"):
            last_fol[r["account_id"]] = r["followers"]
        cls = {r["post_id"]: json.loads(r["data"]) for r in conn.execute("SELECT post_id,data FROM ilx_classifications")}
        scr = {r["post_id"]: json.loads(r["data"]) for r in conn.execute("SELECT post_id,data FROM ilx_script_analyses")}
    metrics: dict[str, dict] = {}
    for p in posts:
        metrics[p["post_id"]] = post_metrics(p, obs.get(p["post_id"], []), last_fol.get(p["account_id"]), c)
    # attributes used for grouping
    attr: dict[str, dict] = {}
    for p in posts:
        m = metrics[p["post_id"]]["latest"] or {}
        fol = m.get("followers_at_observation")
        attr[p["post_id"]] = {
            "account": p["account_id"], "vtf": m.get("views_to_followers_ratio"), "views": m.get("views"),
            "follower_band": _band(fol, c["follower_bands"], "followers"), "age_band": _age_band(m.get("post_age_hours"), c),
            "media": p["media_type"], "topic": (cls.get(p["post_id"]) or {}).get("primary_topic"),
            "language": p["language"], "duration_band": _band(p["duration_s"], c["duration_bands_s"], "duration_s"),
            "format": (scr.get(p["post_id"]) or {}).get("content_format")}
    ms = c["min_group_size"]

    def build_groups(keyfn, valfn):
        g: dict[str, list[str]] = defaultdict(list)
        for pid, a in attr.items():
            k = keyfn(a)
            if k is not None and valfn(a) is not None:
                g[k].append(pid)
        return g

    specs = {
        "same_account": (lambda a: a["account"], lambda a: a["views"]),
        "peer_group": (lambda a: None if None in (a["follower_band"], a["media"], a["age_band"]) else f"{a['follower_band']}|{a['media']}|{a['age_band']}", lambda a: a["vtf"]),
        "same_topic_and_age": (lambda a: None if a["topic"] in (None, "Unknown") or a["age_band"] is None else f"{a['topic']}|{a['age_band']}", lambda a: a["vtf"]),
        "same_language_and_age": (lambda a: None if not a["language"] or a["age_band"] is None else f"{a['language']}|{a['age_band']}", lambda a: a["vtf"]),
        "similar_duration_and_age": (lambda a: None if a["duration_band"] is None or a["age_band"] is None else f"{a['duration_band']}|{a['age_band']}", lambda a: a["vtf"]),
        "same_format_and_age": (lambda a: None if a["format"] in (None, "Unknown") or a["age_band"] is None else f"{a['format']}|{a['age_band']}", lambda a: a["vtf"]),
    }
    val_of = {"same_account": "views"}
    comparisons: dict[str, dict] = {pid: {} for pid in attr}
    peer_rank: dict[str, dict] = {}
    for name, (kf, vf) in specs.items():
        key = val_of.get(name, "vtf")
        for gk, members in build_groups(kf, vf).items():
            vals = sorted(attr[m][key] for m in members)
            accts = len({attr[m]["account"] for m in members})
            stats = describe(vals) if len(members) >= ms else {"n": len(members)}
            for pid in members:
                if len(members) < ms:
                    comparisons[pid][name] = {"group": gk, "n": len(members), "unique_accounts": accts, "suppressed": True,
                                              "reason": f"fewer than {ms} comparable posts"}
                    continue
                v = attr[pid][key]
                pct = rank_percentile(vals, v)
                comparisons[pid][name] = {"group": gk, "n": len(members), "unique_accounts": accts, "suppressed": False, "metric": "views" if key == "views" else "views_to_followers_ratio",
                                          "value": v, "percentile": pct, "median": stats["median"], "p25": stats["p25"], "p75": stats["p75"], "iqr": stats["iqr"],
                                          "is_outlier": v < stats["outlier_fences"][0] or v > stats["outlier_fences"][1],
                                          "ratio_to_group_median": round(v / stats["median"], 3) if stats["median"] else None}
                if name == "peer_group":
                    order = sorted(members, key=lambda m: -attr[m]["vtf"])
                    peer_rank[pid] = {"percentile": pct, "rank": 1 + order.index(pid), "group": gk, "n": len(members)}
    t = c["tiers"]
    # account-relative performance
    by_acc: dict[str, list[int]] = defaultdict(list)
    for a in attr.values():
        if a["views"] is not None:
            by_acc[a["account"]].append(a["views"])
    now = iso(utcnow())
    with transaction() as conn:
        for p in posts:
            pid = p["post_id"]
            a, m = attr[pid], metrics[pid]
            pr = peer_rank.get(pid)
            accv = sorted(by_acc.get(a["account"], []))
            rel = None
            if len(accv) >= 3 and a["views"] is not None and percentile(accv, 50):
                rel = round(a["views"] / percentile(accv, 50), 3)
            virality = {"comparison_group": pr["group"] if pr else None, "group_size": pr["n"] if pr else None,
                        "virality_percentile": pr["percentile"] if pr else None, "virality_rank": pr["rank"] if pr else None,
                        "performance_tier": None if not pr else ("top" if pr["percentile"] >= t["top_percentile"] else "low" if pr["percentile"] < t["low_percentile"] else "middle"),
                        "note": None if pr else "no ranking: followers, media type, publication age or views are missing, or the peer group has fewer than %d posts" % ms}
            sc = comparisons[pid].get("same_account")
            data = {"perf_version": PERF_VERSION, "metrics": m, "relative_account_performance": rel, "virality": virality,
                    "comparisons": comparisons[pid], "grouping_attributes": {k: v for k, v in a.items() if k not in ("vtf", "views", "account")},
                    "definitions": DEFINITIONS}
            S._save(conn, "ranking", pid, PERF_VERSION, data)
    return {"posts": len(posts), "ranked_in_peer_group": len(peer_rank), "suppressed_or_unranked": len(posts) - len(peer_rank)}


def load_ranking(conn, pid: str) -> dict | None:
    return S.load_json(conn, "ilx_rankings", pid)
