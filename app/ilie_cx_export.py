"""ILIE content intelligence exports (schema 6.0): single post, batch, profile and master.

Admin-only (see admin_ilie_cx.py). Authorized account analytics only: anonymous consent-based research records are never
included and never linked to accounts. Generated on demand and streamed (never written to disk): records are produced one at
a time, validated against the schema in a first pass, then streamed in a second pass, so memory stays flat for large datasets.
Formats: json, jsonl, json.gz, jsonl.gz."""
from __future__ import annotations

import json
import secrets
import zlib
from collections.abc import Iterator
from datetime import datetime, timezone

from . import ilie_cx_learning as L, ilie_perf as P, ilie_store as S, ilie_strategy as G, ilie_visual as V
from .config import BACKEND_VERSION
from .db import db
from .ilie_export import validate

EXPORT_SCHEMA_VERSION = "6.0"
from pathlib import Path

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schemas" / "ilie_export_schema_v6.json"
MODES = ("single_post", "batch", "profile", "master")
FORMATS = ("json", "jsonl", "json.gz", "jsonl.gz")
LIMITATIONS = [
    "Authorized account analytics only: public metrics (views, likes, comments) and follower counts that Meta returned; saves, shares and reach are not provided and stay null.",
    "profile category is not returned by Meta; derived_content_category is a rule-based label.",
    "Topics, hooks, formats, tones and CTAs are rule-based (see the classification evaluation report for measured accuracy and limits).",
    "No segment timestamps exist: hook start/duration are unavailable; windows and component timings are estimates or relative positions.",
    "Visual features are unavailable (no media is retained).",
    "Rankings compare posts only inside age-adjusted peer groups and are withheld when a group has fewer than 5 posts; associations are not causal.",
    "Transcripts and captions are not exported; only abstract analytical features are retained.",
]


def schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ selection

def list_batches(limit: int = 100) -> list[dict]:
    S.ensure()
    with db() as conn:
        out = []
        for j in conn.execute("SELECT id, source_type, source_label, max_videos, status, created_at FROM jobs WHERE source_type IN ('discover','own') ORDER BY created_at DESC LIMIT ?", (limit,)):
            t = conn.execute("SELECT status, COUNT(*) n FROM transcripts WHERE job_id=? GROUP BY status", (j["id"],)).fetchall()
            c = {r["status"]: r["n"] for r in t}
            uniq = conn.execute("SELECT COUNT(DISTINCT post_id) FROM ilx_post_obs WHERE source_job_id=?", (j["id"],)).fetchone()[0]
            out.append({"job_id": j["id"], "source": j["source_label"], "type": j["source_type"], "requested": j["max_videos"], "status": j["status"], "created_at": j["created_at"],
                        "processed": c.get("completed", 0), "skipped": c.get("skipped", 0), "failed": c.get("failed", 0), "unique_posts_in_store": uniq})
        return out


def _matches(r: dict, f: dict, post_info: dict) -> bool:
    if f.get("account") and (r["username"] or "") != f["account"].lower():
        return False
    d = (r["published_at"] or "")[:10]
    if f.get("date_from") and (not d or d < f["date_from"]):
        return False
    if f.get("date_to") and (not d or d > f["date_to"]):
        return False
    if f.get("topic") and (r["topic"] or "").lower() != f["topic"].lower():
        return False
    if f.get("subtopic") and f["subtopic"].lower() not in [s.lower() for s in post_info.get("subtopics", [])]:
        return False
    if f.get("language") and (r["language"] or "").lower() != f["language"].lower():
        return False
    if f.get("hook_type") and (r["hook_type"] or "").lower() != f["hook_type"].lower():
        return False
    if f.get("content_format") and (r["format"] or "").lower() != f["content_format"].lower():
        return False
    if f.get("performance_tier") and r["tier"] != f["performance_tier"]:
        return False
    if f.get("min_duration_s") is not None and (r["duration_s"] is None or r["duration_s"] < f["min_duration_s"]):
        return False
    if f.get("max_duration_s") is not None and (r["duration_s"] is None or r["duration_s"] > f["max_duration_s"]):
        return False
    return True


def select_posts(mode: str, params: dict, filters: dict) -> list[str]:
    S.ensure()
    with db() as conn:
        rows = G.dataset(conn)
        cls = {r["post_id"]: json.loads(r["data"]) for r in conn.execute("SELECT post_id,data FROM ilx_classifications")}
        base: set[str] | None = None
        if mode == "single_post":
            pid = S.post_id(params["shortcode"]) if params.get("shortcode") else params.get("post_id")
            base = {pid} if pid else set()
        elif mode == "batch":
            base = {r[0] for r in conn.execute("SELECT DISTINCT post_id FROM ilx_post_obs WHERE source_job_id=?", (params.get("job_id", ""),))}
        elif mode == "profile":
            uname = (params.get("username") or "").lower()
            base = {r[0] for r in conn.execute("SELECT p.post_id FROM ilx_posts p JOIN ilx_accounts a ON a.account_id=p.account_id WHERE a.username=?", (uname,))}
        since = filters.get("since")
        changed = None
        if since:
            changed = {r[0] for r in conn.execute("SELECT DISTINCT post_id FROM ilx_post_obs WHERE observed_at > ?", (since,))} | \
                      {r[0] for r in conn.execute("SELECT post_id FROM ilx_posts WHERE analyzed_at > ?", (since,))}
    out = []
    for r in sorted(rows, key=lambda x: (x["username"] or "", x["published_at"] or "", x["post_id"])):
        if base is not None and r["post_id"] not in base:
            continue
        if changed is not None and r["post_id"] not in changed:
            continue
        if _matches(r, filters, cls.get(r["post_id"], {})):
            out.append(r["post_id"])
    return out


# ------------------------------------------------------------------ record

def _ev(rank: dict | None) -> tuple[str, float]:
    v = (rank or {}).get("virality") or {}
    n = v.get("group_size")
    if v.get("virality_percentile") is None:
        return ("insufficient" if n is not None else "none"), 0.0
    return ("strong" if n >= 30 else "moderate" if n >= 15 else "weak"), round(min(1.0, n / 30), 2)


def build_post_record(conn, pid: str) -> dict | None:
    p = conn.execute("SELECT * FROM ilx_posts WHERE post_id=?", (pid,)).fetchone()
    if not p:
        return None
    a = conn.execute("SELECT * FROM ilx_accounts WHERE account_id=?", (p["account_id"],)).fetchone()
    ld = lambda t: S.load_json(conn, t, pid) or {}
    cls, hook, scr, cap, com, rk = (ld("ilx_classifications"), ld("ilx_hook_analyses"), ld("ilx_script_analyses"), ld("ilx_caption_analyses"), ld("ilx_comm_analyses"), ld("ilx_rankings"))
    obs = [dict(r) for r in conn.execute("SELECT * FROM ilx_post_obs WHERE post_id=? ORDER BY observed_at, obs_id", (pid,))]
    aobs = [dict(r) for r in conn.execute("SELECT * FROM ilx_account_obs WHERE account_id=? ORDER BY observed_at", (p["account_id"],))][-60:]
    d = S._ts(p["published_at"])
    ev, rconf = _ev(rk)
    vir = dict(rk.get("virality") or {"virality_percentile": None, "virality_rank": None, "performance_tier": None, "comparison_group": None, "group_size": None, "note": "not computed"})
    vir["relative_account_performance"] = rk.get("relative_account_performance")
    metrics = rk.get("metrics") or {"observation_count": len(obs), "latest": None, "windows": {}}
    metrics = {**metrics, "definitions": rk.get("definitions") or P.DEFINITIONS}
    rec = {
        "post_identity": {"post_id": pid, "shortcode": p["shortcode"], "permalink": f"https://www.instagram.com/reel/{p['shortcode']}/" if (p["media_type"] or "") == "VIDEO" else f"https://www.instagram.com/p/{p['shortcode']}/",
                          "media_type": p["media_type"], "product_type": p["product_type"], "authorization_type": p["authorization_type"]},
        "account_identity": {"account_id": a["account_id"], "username": a["username"], "display_name": a["display_name"], "account_type": a["account_type"],
                             "provider_category": a["provider_category"], "provider_category_status": "not provided by Meta" if not a["provider_category"] else "provided",
                             "derived_content_category": a["derived_category"], "is_owner_account": bool(a["is_owner"])},
        "account_observations": [{"observed_at": o["observed_at"], "followers": o["followers"], "following": o["following"], "total_posts": o["media_count"]} for o in aobs],
        "publication_metadata": {"published_at": p["published_at"], "weekday": d.strftime("%A") if d else None, "hour_utc": d.hour if d else None,
                                 "duration_seconds": round(p["duration_s"], 1) if p["duration_s"] else None, "language_detected": p["language"]},
        "content_classification": {"primary_topic": cls.get("primary_topic", "Unknown"), "primary_path": cls.get("primary_path"), "secondary_topics": cls.get("secondary_topics", []),
                                   "subtopics": cls.get("subtopics", []), "technical_terms": cls.get("technical_terms", []), "keywords": cls.get("keywords", []),
                                   "named_technical_concepts": cls.get("named_technical_concepts", []), "intended_audience": cls.get("audience"),
                                   "technical_complexity": cls.get("technical_complexity"), "educational_level": cls.get("educational_level"), "content_purpose": cls.get("content_purpose"),
                                   "taxonomy_version": cls.get("taxonomy_version", "n/a"), "method": cls.get("method", "rule_based_lexicon"),
                                   "evidence_strength": cls.get("evidence_strength", "none"), "confidence": cls.get("confidence", 0.0), "uncertainty": cls.get("uncertainty", 1.0)},
        "language_analysis": {"whisper_language": p["language"], "script_detected": cls.get("language_script", "unknown"), "caption_script": None,
                              "persian_support_note": "Persian classification uses a smaller lexicon than English; see the classification evaluation."},
        "hook_analysis": hook or {"primary_hook_type": "Unknown", "timing_available": False},
        "script_analysis": scr or {"available": False, "content_format": "Unknown"},
        "caption_analysis": cap or {"available": False, "primary_cta": "Unknown"},
        "visual_analysis": V.analyze_visual(),
        "communication_analysis": com or {"available": False},
        "engagement_observations": [{"observed_at": o["observed_at"], "views": o["views"], "likes": o["likes"], "comments": o["comments"], "shares": None, "saves": None, "reach": None,
                                     "followers_at_observation": o["followers_at_obs"], "source_job_id": o["source_job_id"]} for o in obs],
        "performance_metrics": metrics, "virality_analysis": vir, "comparative_analysis": rk.get("comparisons") or {},
        "sample_size": {"observations": len(obs), "unique_posts": 1}, "evidence_strength": ev,
        "confidence": {"classification": cls.get("confidence", 0.0), "hook": hook.get("confidence", 0.0) if hook else 0.0, "ranking": rconf},
        "provenance": {"metadata_provider": "meta_graph_api", "authorization_type": p["authorization_type"], "first_observed_at": p["first_seen"], "last_observed_at": p["last_seen"],
                       "analysis_version": p["analysis_version"] or "not analysed", "retention_note": "No transcript, caption or media is stored in this record; only abstract features."}}
    miss = []
    for sec, key in (("account_identity", "provider_category"), ("publication_metadata", "duration_seconds"), ("publication_metadata", "language_detected"),
                     ("publication_metadata", "published_at")):
        if rec[sec][key] is None:
            miss.append(f"{sec}.{key}")
    latest = (metrics.get("latest") or {})
    for k in ("views", "likes", "comments", "followers_at_observation", "engagement_rate_followers", "views_to_followers_ratio"):
        if latest.get(k) is None:
            miss.append(f"performance_metrics.latest.{k}")
    miss += ["engagement.shares", "engagement.saves", "engagement.reach", "hook_analysis.hook_start_time_s", "hook_analysis.hook_duration_s", "visual_analysis.*"]
    if vir["virality_percentile"] is None:
        miss.append("virality_analysis.virality_percentile")
    if not cap.get("available"):
        miss.append("caption_analysis")
    if not scr.get("available"):
        miss.append("script_analysis")
    rec["missing_fields"] = miss
    return rec


# ------------------------------------------------------------------ head (dataset-level blocks)

def _head(mode: str, params: dict, filters: dict, post_ids: list[str]) -> dict:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = G.dataset()
    sel = [r for r in rows if r["post_id"] in set(post_ids)]
    with db() as conn:
        n_obs = conn.execute("SELECT COUNT(*) FROM ilx_post_obs").fetchone()[0] if mode == "master" and not filters else None
        if post_ids:
            q = ",".join("?" * len(post_ids))
            n_obs_sel = conn.execute(f"SELECT COUNT(*) FROM ilx_post_obs WHERE post_id IN ({q})", post_ids).fetchone()[0] if len(post_ids) < 900 else sum(
                conn.execute("SELECT COUNT(*) FROM ilx_post_obs WHERE post_id=?", (p,)).fetchone()[0] for p in post_ids)
        else:
            n_obs_sel = 0
        accts = {r["account_id"] for r in sel}
        owner = G.owner_tracking() if mode in ("profile", "master") else {"status": "not_included_in_this_mode"}
    assoc = G.associations(rows)
    compact = {f: {k: v for k, v in d.items() if k != "values"} | {"top_values": d["values"][:5]} for f, d in assoc.get("features", {}).items()}
    recs = G.build_recommendations(rows)
    lst = L.status()
    ranked = assoc["unique_posts_ranked"]
    overall = "insufficient" if ranked < P.cfg()["evidence"]["min_posts"] else "weak" if ranked < P.cfg()["evidence"]["moderate_posts"] else "moderate" if ranked < P.cfg()["evidence"]["strong_posts"] else "strong"
    head = {
        "schema_version": EXPORT_SCHEMA_VERSION, "export_id": secrets.token_hex(8), "export_mode": mode, "generated_at": now,
        "source_build": {"backend_version": BACKEND_VERSION, "store_version": S.STORE_VERSION, "analysis_version": S.ANALYSIS_VERSION, "config_version": P.cfg()["config_version"]},
        "filters": {k: v for k, v in filters.items() if v not in (None, "")},
        "dataset_summary": {"unique_posts": len(post_ids), "metric_observations": n_obs_sel, "accounts": len(accts), "research_records_included": False,
                            "whole_dataset": S.counts(), "ranked_unique_posts_in_dataset": ranked},
        "content_patterns": {"scope": "whole dataset (context), not only the selected posts", "associations": compact, "topic_breakdown": G.breakdown(rows, "topic")[:12],
                             "account_breakdown": G.breakdown(rows, "username")[:12], "format_breakdown": G.breakdown(rows, "format")[:12]},
        "trend_analysis": G.topic_trends(rows),
        "brand_strategy": {"profile": G.brand_profile(), "owner_tracking": owner},
        "recommendations": recs,
        "learning_status": {k: lst[k] for k in ("readiness", "active", "validated", "claim", "method")},
        "sample_size": {"unique_posts": len(post_ids), "observations": n_obs_sel, "ranked_unique_posts_in_dataset": ranked},
        "evidence_strength": overall, "confidence": {"dataset": round(min(1.0, ranked / P.cfg()["evidence"]["strong_posts"]), 2)},
        "provenance": {"collected_by": "SToT / ILIE (self-hosted)", "authorized_vs_research": "authorized account analytics only; consent-based research records are a separate store and are not included or linked",
                       "notes": ["Generated on demand; no export file is stored on the server.", "No transcript, caption or media is included."]},
        "missing_fields": ["shares", "saves", "reach", "profile_category", "hook_start_time", "hook_duration", "visual_features"], "limitations": LIMITATIONS}
    return head


def _name(mode: str, params: dict, head: dict, post_ids: list[str], fmt: str) -> str:
    day = head["generated_at"][:10].replace("-", "")
    ext = "." + fmt
    if mode == "single_post":
        with db() as conn:
            r = conn.execute("SELECT p.shortcode, a.username FROM ilx_posts p JOIN ilx_accounts a ON a.account_id=p.account_id WHERE p.post_id=?", (post_ids[0] if post_ids else "",)).fetchone()
        return f"ILIE_{r['username'] if r else 'unknown'}_{r['shortcode'] if r else 'none'}_{day}{ext}"
    if mode == "batch":
        with db() as conn:
            j = conn.execute("SELECT max_videos, source_ref FROM jobs WHERE id=?", (params.get("job_id", ""),)).fetchone()
        return f"ILIE_{(j['source_ref'] if j else 'unknown')}_batch{j['max_videos'] if j else 0}_{day}_{(params.get('job_id') or '')[:12]}{ext}"
    if mode == "profile":
        return f"ILIE_{(params.get('username') or 'unknown').lower()}_profile_{day}{ext}"
    return f"ILIE_master_{day}{ext}"


class Plan:
    def __init__(self, mode: str, params: dict, filters: dict, fmt: str):
        if mode not in MODES or fmt not in FORMATS:
            raise ValueError("Unknown export mode or format.")
        S.ensure()
        self.mode, self.params, self.filters, self.fmt = mode, params, filters, fmt
        self.post_ids = select_posts(mode, params, filters)
        self.head = _head(mode, params, filters, self.post_ids)
        self.filename = _name(mode, params, self.head, self.post_ids, fmt)
        if mode == "batch":
            self.head["batch"] = self._batch()
        if mode == "profile":
            self._profile()
        if mode == "master":
            with db() as conn:
                ids = {r["account_id"] for r in G.dataset(conn) if r["post_id"] in set(self.post_ids)}
                self.head["accounts"] = [x for x in (G.account_summary(conn, a) for a in sorted(ids)) if x]
        if mode == "single_post" and not self.post_ids:
            raise ValueError("No post matches the selection and filters.")
        if mode == "batch" and not self.head["batch"]["job_id"]:
            raise ValueError("Choose a batch job.")

    def _batch(self) -> dict:
        jid = self.params.get("job_id", "")
        with db() as conn:
            j = conn.execute("SELECT id, max_videos, source_label FROM jobs WHERE id=?", (jid,)).fetchone()
            c = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) n FROM transcripts WHERE job_id=? GROUP BY status", (jid,))}
        return {"job_id": jid if j else "", "source": j["source_label"] if j else None, "requested_count": j["max_videos"] if j else None, "processed_count": c.get("completed", 0),
                "skipped_count": c.get("skipped", 0), "unique_post_count": len(self.post_ids)}

    def _profile(self) -> None:
        uname = (self.params.get("username") or "").lower()
        with db() as conn:
            a = conn.execute("SELECT account_id FROM ilx_accounts WHERE username=?", (uname,)).fetchone()
            if not a:
                raise ValueError("Unknown account.")
            summ = G.account_summary(conn, a["account_id"])
        cov = summ["coverage"]
        self.head["account"] = summ
        self.head["coverage"] = {"analyzed_posts": cov["analyzed_posts"], "total_published_posts": cov["total_published_posts"], "date_range": [cov["first_published_in_subset"], cov["last_published_in_subset"]],
                                 "exported_posts": len(self.post_ids),
                                 "statement": ("PARTIAL coverage: %d of %s published posts are analysed; this is not a comprehensive analysis of the account." % (cov["analyzed_posts"], cov["total_published_posts"] or "an unknown number of")
                                               if not cov["total_published_posts"] or cov["analyzed_posts"] < cov["total_published_posts"] else "All published posts of the account are analysed.")}

    # -- validation pass -------------------------------------------------
    def validate(self) -> dict:
        sc = schema()
        errors: list[str] = []
        probe = dict(self.head)
        if self.mode == "single_post":
            probe["post"] = {}
        else:
            probe["posts"] = []
        for e in validate(json.loads(json.dumps(probe)), sc["modes"][self.mode], sc):
            if not (self.mode == "single_post" and e.startswith("$.post")):
                errors.append(e)
        n = 0
        with db() as conn:
            for pid in self.post_ids:
                rec = build_post_record(conn, pid)
                if rec is None:
                    continue
                for e in validate(json.loads(json.dumps(rec)), sc["$defs"]["post_record"], sc, path=f"$.posts[{pid}]"):
                    errors.append(e)
                n += 1
                if len(errors) >= 25:
                    break
        return {"status": "valid" if not errors else "invalid", "errors": errors[:25], "records": n, "unique_posts": len(self.post_ids),
                "metric_observations": self.head["dataset_summary"]["metric_observations"], "schema_version": EXPORT_SCHEMA_VERSION, "filename": self.filename, "mode": self.mode}

    # -- streaming pass --------------------------------------------------
    def _chunks(self) -> Iterator[str]:
        jsonl = self.fmt.startswith("jsonl")
        dumps = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":"))
        if self.mode == "single_post":
            with db() as conn:
                rec = build_post_record(conn, self.post_ids[0])
            if jsonl:
                yield dumps({"_type": "header", **self.head}) + "\n" + dumps({"_type": "post", **rec}) + "\n"
            else:
                yield json.dumps({**self.head, "post": rec}, ensure_ascii=False, indent=1)
            return
        if jsonl:
            yield dumps({"_type": "header", **self.head}) + "\n"
        else:
            yield dumps(self.head)[:-1] + ',"posts":['
        first = True
        with db() as conn:
            for pid in self.post_ids:
                rec = build_post_record(conn, pid)
                if rec is None:
                    continue
                if jsonl:
                    yield dumps({"_type": "post", **rec}) + "\n"
                else:
                    yield ("" if first else ",") + dumps(rec)
                    first = False
        if not jsonl:
            yield "]}"

    def stream(self) -> Iterator[bytes]:
        if self.fmt.endswith(".gz"):
            z = zlib.compressobj(6, zlib.DEFLATED, 31)
            for c in self._chunks():
                b = z.compress(c.encode("utf-8"))
                if b:
                    yield b
            yield z.flush()
        else:
            for c in self._chunks():
                yield c.encode("utf-8")

    @property
    def media_type(self) -> str:
        return "application/gzip" if self.fmt.endswith(".gz") else ("application/x-ndjson" if self.fmt.startswith("jsonl") else "application/json")
