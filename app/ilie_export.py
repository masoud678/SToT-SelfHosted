"""ILIE admin JSON export (schema 5.0): builds, filters and validates the export. Admin-only (see admin_ilie.py).

Two strictly separate streams:
  authorized_account_analytics  public metrics of Business/Creator accounts obtained through the owner's authorized Meta
                                connection (jobs of type discover / own / authorized single posts). No transcript text,
                                caption, e-mail or user id leaves the database.
  research_consent_records      anonymous, consent-based education records from the research store (no engagement data).
Values Meta did not provide are null and listed in missing_fields. Nothing is estimated or invented."""
from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

from .config import BACKEND_VERSION, settings
from .db import db

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schemas" / "ilie_export_schema.json"
CONFIG_PATH = Path(__file__).resolve().parent.parent / "schemas" / "ilie_export_config.json"
SCHEMA_VERSION = "5.0"
AUTHORIZED_ROUTES = ("discover", "own")

LIMITATIONS = [
    "Authorized account analytics cover only public Business/Creator accounts reachable through the owner's Meta connection; Meta decides which fields it returns.",
    "profile category is not returned by Business Discovery and is reported as missing; derived_category is a rule-based content label, not Meta's category.",
    "Topics and keywords are rule-based (fixed vocabulary and word frequency), not a verified classifier.",
    "Rankings, patterns and trends are descriptive statistics, not causal findings; they are withheld when a group is too small.",
    "Research consent records carry no engagement metrics, followers or publication dates by design.",
]


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def load_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ minimal JSON-Schema validator (no extra dependency)

_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def _is(value, t: str) -> bool:
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return isinstance(value, _TYPES[t])


def validate(value, schema: dict, root: dict | None = None, path: str = "$", errors: list | None = None, limit: int = 25) -> list[str]:
    """Return a list of error strings (empty = valid). Supports type, enum, required, properties, additionalProperties,
    items, minimum, maximum, pattern and local $ref."""
    root = root or schema
    errors = [] if errors is None else errors
    if len(errors) >= limit:
        return errors
    if "$ref" in schema:
        node = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        return validate(value, node, root, path, errors, limit)
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        if not any(_is(value, x) for x in types):
            errors.append(f"{path}: expected {'/'.join(types)}")
            return errors
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: not one of {schema['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: below minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: above maximum {schema['maximum']}")
    if isinstance(value, str) and "pattern" in schema and not re.search(schema["pattern"], value):
        errors.append(f"{path}: does not match pattern")
    if isinstance(value, dict):
        for k in schema.get("required", []):
            if k not in value:
                errors.append(f"{path}: missing required '{k}'")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for k in value:
                if k not in props:
                    errors.append(f"{path}: unexpected field '{k}'")
        for k, sub in props.items():
            if k in value:
                validate(value[k], sub, root, f"{path}.{k}", errors, limit)
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            validate(item, schema["items"], root, f"{path}[{i}]", errors, limit)
            if len(errors) >= limit:
                break
    return errors


# ------------------------------------------------------------------ helpers

def _rid(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _band(value, bounds):
    if not isinstance(value, (int, float)) or value < 0:
        return None
    for b in bounds:
        if value < b:
            return f"under_{b}"
    return f"{bounds[-1]}_plus"


def _topics_keywords(text: str | None) -> tuple[list[str], list[str], str | None]:
    if not text or not text.strip():
        return [], [], None
    from .ilie_v4 import rule_based_analysis

    a = rule_based_analysis(text)
    return list(a["business_sectors"]), list(a["keywords"]), "rule_based_keywords_and_sector_vocabulary"


def _percentile_rank(sorted_vals: list[float], v: float) -> float:
    below = sum(1 for x in sorted_vals if x < v)
    equal = sum(1 for x in sorted_vals if x == v)
    n = len(sorted_vals)
    return round(100.0 * (below + 0.5 * equal) / n, 1) if n else 0.0


# ------------------------------------------------------------------ authorized account analytics

def _authorized_rows():
    with db() as conn:
        return conn.execute(
            "SELECT t.id, t.text, t.language, t.duration_s, t.created_at, t.meta_json, j.source_type "
            "FROM transcripts t JOIN jobs j ON j.id = t.job_id WHERE t.status = 'completed' AND t.meta_json IS NOT NULL").fetchall()


def authorized_records(cfg: dict | None = None) -> list[dict]:
    """All authorized-analytics records with metrics and within-group rankings (computed over the whole population)."""
    cfg = cfg or load_config()
    out = []
    for r in _authorized_rows():
        try:
            meta = json.loads(r["meta_json"])
        except (TypeError, ValueError):
            continue
        route = meta.get("post_route")
        if r["source_type"] not in AUTHORIZED_ROUTES and route not in ("discover", "own"):
            continue                                              # anonymous retrieval carries no authorized metrics
        acct = meta.get("account") or {}
        followers, posts = _int(acct.get("followers_count")), _int(acct.get("media_count"))
        views, likes, comments = _int(meta.get("view_count")), _int(meta.get("like_count")), _int(meta.get("comments_count"))
        topics, keywords, method = _topics_keywords(r["text"])
        dur = r["duration_s"] if isinstance(r["duration_s"], (int, float)) and r["duration_s"] > 0 else None
        er = round((likes + comments) / followers, 6) if (followers and likes is not None and comments is not None) else None
        vtf = round(views / followers, 6) if (followers and views is not None) else None
        auth_type = "own_connected_account" if (r["source_type"] == "own" or route == "own") else "instagram_business_discovery"
        rec = {
            "record_id": _rid("auth", r["id"]),
            "stream": "authorized_account_analytics",
            "account": {"username": (str(acct.get("username")).lower() if acct.get("username") and cfg["include_account_username"] else None),
                        "category": None, "category_source": None,
                        "followers_count": followers, "posts_count": posts},
            "post": {"shortcode": meta.get("shortcode"), "media_type": meta.get("media_type"),
                     "published_at": meta.get("timestamp"), "duration_seconds": round(dur, 1) if dur else None,
                     "language": r["language"] if r["language"] else None},
            "content": {"topics": topics, "keywords": keywords, "derived_category": (topics[0] if topics else ("unclassified" if method else None)),
                        "analysis_method": method},
            "engagement": {"views": views, "likes": likes, "comments": comments},
            "metrics": {"engagement_rate": er, "views_to_followers_ratio": vtf,
                        "definitions": {"engagement_rate": "(likes + comments) / followers", "views_to_followers_ratio": "views / followers"}},
            "ranking": {"comparison_group": None, "group_size": None, "virality_percentile": None, "virality_rank": None,
                        "performance_tier": None, "note": None},
            "provenance": {"authorization_type": auth_type, "collected_at": r["created_at"],
                           "metadata_provider": "meta_graph_api", "source_job_type": r["source_type"]},
            "missing_fields": [],
        }
        out.append(rec)
    _rank(out, cfg)
    for rec in out:
        rec["missing_fields"] = _missing_authorized(rec)
    return out


def _group_key(rec: dict, cfg: dict) -> str | None:
    f = rec["account"]["followers_count"]
    if f is None or rec["post"]["media_type"] is None:
        return None
    bounds = cfg["follower_bands"]
    band = next((f"followers_under_{b}" for b in bounds if f < b), f"followers_{bounds[-1]}_plus")
    return f"{band}|{rec['post']['media_type']}"


def _rank(recs: list[dict], cfg: dict) -> None:
    groups: dict[str, list[dict]] = defaultdict(list)
    for rec in recs:
        key = _group_key(rec, cfg)
        if key and rec["metrics"]["views_to_followers_ratio"] is not None:
            groups[key].append(rec)
        else:
            rec["ranking"]["note"] = "no comparable group: followers, media type or views missing"
    mn, top, low = cfg["min_group_size_for_ranking"], cfg["tiers"]["top_percentile"], cfg["tiers"]["low_percentile"]
    for key, members in groups.items():
        vals = sorted(m["metrics"]["views_to_followers_ratio"] for m in members)
        ordered = sorted(members, key=lambda m: -m["metrics"]["views_to_followers_ratio"])
        for rec in members:
            rec["ranking"]["comparison_group"], rec["ranking"]["group_size"] = key, len(members)
            if len(members) < mn:
                rec["ranking"]["note"] = f"group has {len(members)} records; at least {mn} are needed to rank"
                continue
            pct = _percentile_rank(vals, rec["metrics"]["views_to_followers_ratio"])
            rec["ranking"]["virality_percentile"] = pct
            rec["ranking"]["virality_rank"] = 1 + ordered.index(rec)
            rec["ranking"]["performance_tier"] = "top" if pct >= top else ("low" if pct < low else "middle")


def _missing_authorized(rec: dict) -> list[str]:
    miss = []
    for section in ("account", "post", "engagement"):
        for k, v in rec[section].items():
            if v is None:
                miss.append(f"{section}.{k}")
    for k in ("engagement_rate", "views_to_followers_ratio"):
        if rec["metrics"][k] is None:
            miss.append(f"metrics.{k}")
    if rec["ranking"]["virality_percentile"] is None:
        miss.append("ranking.virality_percentile")
    if rec["content"]["analysis_method"] is None:
        miss.append("content.topics")
    return miss


# ------------------------------------------------------------------ consent-based research records

def research_records(cfg: dict | None = None) -> list[dict]:
    from . import research

    out = []
    for rec in research.eligible_records():
        if rec.get("category") != "ilie_education_insights":
            continue                                              # only the anonymous education records are exported here
        try:
            r = rec["data"]["record"] if "record" in rec["data"] else rec["data"]
        except (KeyError, TypeError):
            continue
        meta, ana = r.get("metadata") or {}, r.get("analysis") or {}
        out.append({
            "record_id": _rid("res", rec.get("id") or json.dumps(r, sort_keys=True), rec.get("created")),
            "stream": "research_consent_records",
            "collected_date": (rec.get("created") or "")[:10] or None,
            "language": meta.get("language"),
            "duration_band_seconds": meta.get("duration_band_seconds"),
            "topics": list(ana.get("main_topics") or []),
            "keywords": list(ana.get("keywords") or []),
            "provenance": {"consent_category": rec.get("category"), "policy_version": rec.get("policy_version"),
                           "analysis_method": ana.get("method")},
            "not_collected_by_design": ["followers_count", "views", "likes", "comments", "publication_date", "account", "transcript_text"],
            "missing_fields": [k for k, v in (("language", meta.get("language")), ("duration_band_seconds", meta.get("duration_band_seconds"))) if v is None],
        })
    return out


# ------------------------------------------------------------------ filters

def parse_filters(body) -> dict:
    def d(s):
        return date.fromisoformat(s) if s else None
    f = {"stream": (body.stream or "both"), "date_from": body.date_from or None, "date_to": body.date_to or None,
         "category": (body.category or "").strip().lower() or None, "performance": body.performance or None,
         "min_views_to_followers": body.min_views_to_followers, "language": (body.language or "").strip().lower() or None}
    if f["stream"] not in ("both", "authorized", "research"):
        raise ValueError("stream must be both, authorized or research")
    if f["performance"] not in (None, "top", "middle", "low"):
        raise ValueError("performance must be top, middle or low")
    a, b = d(f["date_from"]), d(f["date_to"])
    if a and b and a > b:
        raise ValueError("Invalid date range.")
    if f["category"] and len(f["category"]) > 80 or f["language"] and len(f["language"]) > 12:
        raise ValueError("Filter too long.")
    if f["min_views_to_followers"] is not None and not 0 <= f["min_views_to_followers"] <= 10**9:
        raise ValueError("Invalid minimum views-to-followers ratio.")
    return f


def _day(s: str | None):
    try:
        return date.fromisoformat((s or "")[:10])
    except ValueError:
        return None


def _keep_authorized(rec: dict, f: dict) -> bool:
    day = _day(rec["post"]["published_at"])
    if f["date_from"] or f["date_to"]:
        if day is None or (f["date_from"] and day < date.fromisoformat(f["date_from"])) or (f["date_to"] and day > date.fromisoformat(f["date_to"])):
            return False
    if f["category"] and f["category"] not in [t.lower() for t in rec["content"]["topics"]] + [(rec["content"]["derived_category"] or "").lower()]:
        return False
    if f["language"] and (rec["post"]["language"] or "").lower() != f["language"]:
        return False
    if f["performance"] and rec["ranking"]["performance_tier"] != f["performance"]:
        return False
    if f["min_views_to_followers"] is not None:
        v = rec["metrics"]["views_to_followers_ratio"]
        if v is None or v < f["min_views_to_followers"]:
            return False
    return True


def _keep_research(rec: dict, f: dict) -> bool:
    if f["performance"] or f["min_views_to_followers"] is not None:
        return False                                              # research records carry no performance data
    day = _day(rec["collected_date"])
    if f["date_from"] or f["date_to"]:
        if day is None or (f["date_from"] and day < date.fromisoformat(f["date_from"])) or (f["date_to"] and day > date.fromisoformat(f["date_to"])):
            return False
    if f["category"] and f["category"] not in [t.lower() for t in rec["topics"]]:
        return False
    if f["language"] and (rec["language"] or "").lower() != f["language"]:
        return False
    return True


# ------------------------------------------------------------------ analysis block

def _freq(items: list[list[str]], top: int) -> list[dict]:
    c = Counter(x for lst in items for x in set(lst))
    n = len(items)
    return [{"term": k, "records": v, "share": round(v / n, 3)} for k, v in c.most_common(top)] if n else []


def _median(vals: list[float]) -> float | None:
    vals = sorted(vals)
    n = len(vals)
    if not n:
        return None
    return vals[n // 2] if n % 2 else round((vals[n // 2 - 1] + vals[n // 2]) / 2, 6)


def patterns(auth: list[dict], cfg: dict) -> dict:
    """Descriptive performance patterns: mean virality percentile per topic / duration band / media type / language / weekday
    versus the overall mean, only for ranked records and values with at least min_support records."""
    ranked = [r for r in auth if r["ranking"]["virality_percentile"] is not None]
    ms = cfg["patterns"]["min_support"]
    if len(ranked) < 2 * ms:
        return {"status": "insufficient_data", "ranked_records": len(ranked), "needed": 2 * ms, "patterns": []}
    overall = sum(r["ranking"]["virality_percentile"] for r in ranked) / len(ranked)
    feats: dict[tuple, list[float]] = defaultdict(list)
    for r in ranked:
        p = r["ranking"]["virality_percentile"]
        for t in r["content"]["topics"] or ["unclassified"]:
            feats[("topic", t)].append(p)
        feats[("duration_band", _band(r["post"]["duration_seconds"], cfg["duration_bands_seconds"]) or "unknown")].append(p)
        feats[("media_type", r["post"]["media_type"] or "unknown")].append(p)
        feats[("language", r["post"]["language"] or "unknown")].append(p)
        day = _day(r["post"]["published_at"])
        feats[("weekday", day.strftime("%A") if day else "unknown")].append(p)
    rows = [{"feature": k, "value": v, "records": len(ps), "mean_percentile": round(sum(ps) / len(ps), 1),
             "lift_vs_overall": round(sum(ps) / len(ps) - overall, 1)} for (k, v), ps in feats.items() if len(ps) >= ms and v != "unknown"]
    rows.sort(key=lambda x: -x["lift_vs_overall"])
    return {"status": "ok", "ranked_records": len(ranked), "overall_mean_percentile": round(overall, 1),
            "interpretation": "descriptive association within comparable groups, not causal", "patterns": rows[:30]}


def trends(auth: list[dict], cfg: dict) -> dict:
    t = cfg["trends"]
    dated = sorted(((_day(r["post"]["published_at"]), r) for r in auth if _day(r["post"]["published_at"])), key=lambda x: x[0])
    if len(dated) < 2 * t["min_records_per_half"]:
        return {"status": "insufficient_data", "records_with_date": len(dated), "needed": 2 * t["min_records_per_half"]}
    half = len(dated) // 2
    first, second = [r for _, r in dated[:half]], [r for _, r in dated[half:]]
    sh = lambda rs, key: Counter(x for r in rs for x in set(r["content"]["topics"])) if key == "topics" else None
    n1, n2 = len(first), len(second)
    c1, c2 = sh(first, "topics"), sh(second, "topics")
    shifts = sorted(({"topic": k, "share_earlier": round(c1.get(k, 0) / n1, 3), "share_later": round(c2.get(k, 0) / n2, 3),
                      "change": round(c2.get(k, 0) / n2 - c1.get(k, 0) / n1, 3)} for k in set(c1) | set(c2)), key=lambda x: -abs(x["change"]))[:10]
    v1 = _median([r["metrics"]["views_to_followers_ratio"] for r in first if r["metrics"]["views_to_followers_ratio"] is not None])
    v2 = _median([r["metrics"]["views_to_followers_ratio"] for r in second if r["metrics"]["views_to_followers_ratio"] is not None])
    weeks = Counter(f"{d.isocalendar().year}-W{d.isocalendar().week:02d}" for d, _ in dated)
    return {"status": "ok", "period": [dated[0][0].isoformat(), dated[-1][0].isoformat()], "records_with_date": len(dated),
            "median_views_to_followers": {"earlier_half": v1, "later_half": v2},
            "topic_share_shifts": shifts, "weekly_volume": dict(sorted(weeks.items())),
            "interpretation": "descriptive comparison of the earlier and later half of the filtered records"}


def analysis_block(auth: list[dict], res: list[dict], cfg: dict) -> dict:
    from . import ilie_analytics

    return {
        "method": "descriptive_statistics_and_rule_based_labels",
        "authorized": {"record_count": len(auth),
                       "topic_frequency": _freq([r["content"]["topics"] for r in auth if r["content"]["analysis_method"]], cfg["patterns"]["top_topics"]),
                       "keyword_frequency": _freq([r["content"]["keywords"] for r in auth if r["content"]["analysis_method"]], cfg["patterns"]["top_keywords"]),
                       "performance_patterns": patterns(auth, cfg), "trends": trends(auth, cfg)},
        "research": {"record_count": len(res),
                     "topic_frequency": _freq([r["topics"] for r in res], cfg["patterns"]["top_topics"]),
                     "keyword_frequency": _freq([r["keywords"] for r in res], cfg["patterns"]["top_keywords"])},
        "learning": ilie_analytics.public_status(),
    }


# ------------------------------------------------------------------ build

def build_export(filters: dict, cfg: dict | None = None) -> dict:
    cfg = cfg or load_config()
    auth = [r for r in authorized_records(cfg) if _keep_authorized(r, filters)] if filters["stream"] in ("both", "authorized") else []
    res = [r for r in research_records(cfg) if _keep_research(r, filters)] if filters["stream"] in ("both", "research") else []
    cap = cfg["limits"]["max_records_per_export"]
    if len(auth) + len(res) > cap:
        raise ValueError(f"Export has {len(auth) + len(res)} records, above the limit of {cap}. Narrow the filters.")
    return {
        "schema_version": SCHEMA_VERSION, "format": "stot-ilie-admin-export", "export_id": secrets.token_hex(8),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "status": "valid", "filters": filters,
        "counts": {"authorized_account_analytics": len(auth), "research_consent_records": len(res), "total": len(auth) + len(res)},
        "authorized_account_analytics": auth, "research_consent_records": res,
        "analysis": analysis_block(auth, res, cfg),
        "provenance": {"backend_version": BACKEND_VERSION, "config_version": cfg["config_version"], "collected_by": "SToT / ILIE (self-hosted)",
                       "notes": ["authorized_account_analytics and research_consent_records are separate streams and are never merged or cross-linked.",
                                 "No transcript text, caption, e-mail, user id or media is included."]},
        "limitations": LIMITATIONS,
    }


def build_validated(filters: dict) -> tuple[dict, list[str]]:
    doc = build_export(filters)
    errors = validate(json.loads(json.dumps(doc)), load_schema())
    return doc, errors
