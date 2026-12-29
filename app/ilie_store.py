"""ILIE canonical analytics store: one SQLite database (the existing one), logically separate `ilx_*` entities.

Downstream only: it READS permitted outputs of finished extraction jobs (jobs / transcripts) and never writes to them, never
calls Instagram and never touches the job queue. Entities: accounts, account observations, unique posts, post metric
observations, classifications, hook / script / caption / communication analyses, rankings, recommendations, experiments,
learning evaluations. Consent-based research records stay in the research store and are never linked to accounts.

Stable ids: account = sha1(username)[:12], post = sha1(shortcode)[:12]. A post seen again is the SAME post with another
timestamped observation; an identical observation (same metrics within 10 minutes) is skipped as a duplicate."""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone

from .db import db, iso, transaction, utcnow

STORE_VERSION = "store-1.0"
ANALYSIS_VERSION = "an-1.0"
DUP_WINDOW_S = 600

DDL = [
    "CREATE TABLE IF NOT EXISTS ilx_accounts (account_id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, display_name TEXT, account_type TEXT, "
    "provider_category TEXT, derived_category TEXT, is_owner INTEGER NOT NULL DEFAULT 0, first_seen TEXT, last_seen TEXT)",
    "CREATE TABLE IF NOT EXISTS ilx_account_obs (obs_id INTEGER PRIMARY KEY AUTOINCREMENT, account_id TEXT NOT NULL, observed_at TEXT NOT NULL, "
    "followers INTEGER, following INTEGER, media_count INTEGER, source_job_id TEXT NOT NULL, UNIQUE(account_id, source_job_id))",
    "CREATE TABLE IF NOT EXISTS ilx_posts (post_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, shortcode TEXT NOT NULL UNIQUE, media_type TEXT, "
    "product_type TEXT, published_at TEXT, duration_s REAL, language TEXT, authorization_type TEXT, first_seen TEXT, last_seen TEXT, "
    "analysis_version TEXT, analyzed_at TEXT)",
    "CREATE TABLE IF NOT EXISTS ilx_post_obs (obs_id INTEGER PRIMARY KEY AUTOINCREMENT, post_id TEXT NOT NULL, observed_at TEXT NOT NULL, views INTEGER, "
    "likes INTEGER, comments INTEGER, shares INTEGER, saves INTEGER, reach INTEGER, followers_at_obs INTEGER, source_job_id TEXT NOT NULL, "
    "source_transcript_id TEXT NOT NULL UNIQUE, UNIQUE(post_id, source_job_id))",
    "CREATE INDEX IF NOT EXISTS ilx_post_obs_post ON ilx_post_obs(post_id, observed_at)",
    "CREATE TABLE IF NOT EXISTS ilx_ingest_skips (source_transcript_id TEXT PRIMARY KEY, reason TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS ilx_posts_account ON ilx_posts(account_id)",
] + [f"CREATE TABLE IF NOT EXISTS {t} (post_id TEXT PRIMARY KEY, version TEXT NOT NULL, data TEXT NOT NULL, updated_at TEXT NOT NULL)"
     for t in ("ilx_classifications", "ilx_hook_analyses", "ilx_script_analyses", "ilx_caption_analyses", "ilx_comm_analyses", "ilx_rankings")] + [
    "CREATE TABLE IF NOT EXISTS ilx_recommendations (rec_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL, brand_version TEXT, data TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open')",
    "CREATE TABLE IF NOT EXISTS ilx_experiments (exp_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, hypothesis TEXT NOT NULL, variable TEXT, controlled INTEGER NOT NULL DEFAULT 0, "
    "recommendation_id TEXT, status TEXT NOT NULL DEFAULT 'planned', variant_a TEXT, variant_b TEXT, outcome TEXT, closed_at TEXT)",
    "CREATE TABLE IF NOT EXISTS ilx_learning_evals (eval_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL, version TEXT, status TEXT NOT NULL, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS ilx_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
]
_ANALYSIS_TABLES = {"classification": "ilx_classifications", "hook": "ilx_hook_analyses", "script": "ilx_script_analyses",
                    "caption": "ilx_caption_analyses", "communication": "ilx_comm_analyses", "ranking": "ilx_rankings"}
_ensured = False
_lock = threading.Lock()
status_lock = threading.Lock()
refresh_state: dict = {"running": False, "started_at": None, "finished_at": None, "last_result": None, "error": None}


def ensure() -> None:
    global _ensured
    if _ensured:
        return
    with transaction() as conn:
        for stmt in DDL:
            conn.execute(stmt)
    _ensured = True


def reset_for_tests() -> None:
    global _ensured
    _ensured = False


def account_id(username: str) -> str:
    return "acc_" + hashlib.sha1(username.lower().encode()).hexdigest()[:12]


def post_id(shortcode: str) -> str:
    return "post_" + hashlib.sha1(shortcode.encode()).hexdigest()[:12]


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _ts(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            d = datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def meta_get(conn, key: str, default=None):
    r = conn.execute("SELECT value FROM ilx_meta WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def meta_set(conn, key: str, value) -> None:
    conn.execute("INSERT INTO ilx_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value, ensure_ascii=False)))


# ------------------------------------------------------------------ ingest (incremental, idempotent)

def _source_rows(conn):
    return conn.execute(
        "SELECT t.id, t.job_id, t.status, t.language, t.duration_s, t.created_at, t.meta_json, j.source_type, j.source_ref "
        "FROM transcripts t JOIN jobs j ON j.id = t.job_id WHERE t.meta_json IS NOT NULL AND t.status IN ('completed','skipped') "
        "ORDER BY t.created_at, t.id").fetchall()


def ingest() -> dict:
    """Add new authorized observations. Returns counters; running it twice without new data changes nothing."""
    ensure()
    stats = {"scanned": 0, "new_observations": 0, "duplicate_observations_skipped": 0, "new_posts": 0, "new_accounts": 0, "skipped_not_authorized": 0}
    with transaction() as conn:
        seen = {r[0] for r in conn.execute("SELECT source_transcript_id FROM ilx_post_obs UNION SELECT source_transcript_id FROM ilx_ingest_skips")}
        owner_names = {(r["username"] or "").lower() for r in conn.execute("SELECT username FROM ig_connections")}
        for r in _source_rows(conn):
            if r["id"] in seen:
                continue
            stats["scanned"] += 1
            try:
                meta = json.loads(r["meta_json"])
            except (TypeError, ValueError):
                continue
            route = meta.get("post_route")
            if r["source_type"] not in ("discover", "own") and route not in ("discover", "own"):
                stats["skipped_not_authorized"] += 1
                continue
            sc = meta.get("shortcode")
            if not sc or not isinstance(sc, str):
                continue
            acct = meta.get("account") or {}
            uname = (acct.get("username") or (r["source_ref"] if r["source_type"] in ("discover", "own") and "/" not in (r["source_ref"] or "/") else None) or "")
            uname = str(uname).strip().lower()
            if not uname:
                continue
            observed = r["created_at"]
            aid, pid = account_id(uname), post_id(sc)
            own = r["source_type"] == "own" or route == "own" or uname in owner_names
            auth = "own_connected_account" if own else "instagram_business_discovery"
            if conn.execute("SELECT 1 FROM ilx_accounts WHERE account_id=?", (aid,)).fetchone() is None:
                stats["new_accounts"] += 1
                conn.execute("INSERT INTO ilx_accounts(account_id,username,display_name,account_type,is_owner,first_seen,last_seen) VALUES(?,?,?,?,?,?,?)",
                             (aid, uname, acct.get("name"), "professional (Business/Creator)", 1 if own else 0, observed, observed))
            else:
                conn.execute("UPDATE ilx_accounts SET last_seen=MAX(last_seen,?), display_name=COALESCE(?,display_name), is_owner=MAX(is_owner,?) WHERE account_id=?",
                             (observed, acct.get("name"), 1 if own else 0, aid))
            if acct:
                conn.execute("INSERT OR IGNORE INTO ilx_account_obs(account_id,observed_at,followers,following,media_count,source_job_id) VALUES(?,?,?,?,?,?)",
                             (aid, observed, _int(acct.get("followers_count")), _int(acct.get("follows_count")), _int(acct.get("media_count")), r["job_id"]))
            if conn.execute("SELECT 1 FROM ilx_posts WHERE post_id=?", (pid,)).fetchone() is None:
                stats["new_posts"] += 1
                conn.execute("INSERT INTO ilx_posts(post_id,account_id,shortcode,media_type,product_type,published_at,duration_s,language,authorization_type,first_seen,last_seen) "
                             "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                             (pid, aid, sc, meta.get("media_type"), meta.get("product_type"), meta.get("timestamp"),
                              r["duration_s"] or None, r["language"], auth, observed, observed))
            else:
                conn.execute("UPDATE ilx_posts SET last_seen=MAX(last_seen,?), duration_s=COALESCE(duration_s,?), language=COALESCE(language,?), "
                             "media_type=COALESCE(media_type,?), published_at=COALESCE(published_at,?) WHERE post_id=?",
                             (observed, r["duration_s"] or None, r["language"], meta.get("media_type"), meta.get("timestamp"), pid))
            views, likes, comments = _int(meta.get("view_count")), _int(meta.get("like_count")), _int(meta.get("comments_count"))
            if views is None and likes is None and comments is None:
                conn.execute("INSERT OR IGNORE INTO ilx_ingest_skips VALUES(?,?)", (r["id"], "no_metrics"))
                continue                                                       # a listed-but-unmeasured post adds no observation
            ot = _ts(observed)
            dup = False
            for o in conn.execute("SELECT observed_at, views, likes, comments FROM ilx_post_obs WHERE post_id=?", (pid,)):
                p = _ts(o["observed_at"])
                if ot and p and abs((ot - p).total_seconds()) <= DUP_WINDOW_S and (o["views"], o["likes"], o["comments"]) == (views, likes, comments):
                    dup = True
                    break
            if dup:
                stats["duplicate_observations_skipped"] += 1
                conn.execute("INSERT OR IGNORE INTO ilx_ingest_skips VALUES(?,?)", (r["id"], "duplicate_observation"))
                continue
            cur = conn.execute("INSERT OR IGNORE INTO ilx_post_obs(post_id,observed_at,views,likes,comments,followers_at_obs,source_job_id,source_transcript_id) VALUES(?,?,?,?,?,?,?,?)",
                               (pid, observed, views, likes, comments, _int(acct.get("followers_count")), r["job_id"], r["id"]))
            stats["new_observations"] += cur.rowcount
    return stats


def reconcile() -> dict:
    """Honor deletions: observations whose source transcript no longer exists are removed, then orphaned posts, analyses,
    account observations and accounts. (Transcripts disappear when a user deletes history or their account.)"""
    ensure()
    out = {"observations_removed": 0, "posts_removed": 0, "accounts_removed": 0}
    with transaction() as conn:
        conn.execute("DELETE FROM ilx_ingest_skips WHERE source_transcript_id NOT IN (SELECT id FROM transcripts)")
        cur = conn.execute("DELETE FROM ilx_post_obs WHERE source_transcript_id NOT IN (SELECT id FROM transcripts)")
        out["observations_removed"] = cur.rowcount
        orphans = [r[0] for r in conn.execute("SELECT post_id FROM ilx_posts WHERE post_id NOT IN (SELECT post_id FROM ilx_post_obs)")]
        for pid in orphans:
            for t in _ANALYSIS_TABLES.values():
                conn.execute(f"DELETE FROM {t} WHERE post_id=?", (pid,))
            conn.execute("DELETE FROM ilx_posts WHERE post_id=?", (pid,))
        out["posts_removed"] = len(orphans)
        conn.execute("DELETE FROM ilx_account_obs WHERE source_job_id NOT IN (SELECT id FROM jobs)")
        dead = [r[0] for r in conn.execute("SELECT account_id FROM ilx_accounts WHERE account_id NOT IN (SELECT account_id FROM ilx_posts)")]
        for aid in dead:
            conn.execute("DELETE FROM ilx_account_obs WHERE account_id=?", (aid,))
            conn.execute("DELETE FROM ilx_accounts WHERE account_id=?", (aid,))
        out["accounts_removed"] = len(dead)
    return out


# ------------------------------------------------------------------ per-post analysis

def _latest_source(conn, pid: str):
    """Latest observation row with its transcript text/caption (text only lives in memory during analysis)."""
    return conn.execute(
        "SELECT o.source_transcript_id sid, t.text, t.duration_s, t.language, t.meta_json FROM ilx_post_obs o JOIN transcripts t ON t.id=o.source_transcript_id "
        "WHERE o.post_id=? ORDER BY o.observed_at DESC, o.obs_id DESC", (pid,)).fetchall()


def _save(conn, kind: str, pid: str, version: str, data: dict) -> None:
    conn.execute(f"INSERT INTO {_ANALYSIS_TABLES[kind]}(post_id,version,data,updated_at) VALUES(?,?,?,?) "
                 "ON CONFLICT(post_id) DO UPDATE SET version=excluded.version,data=excluded.data,updated_at=excluded.updated_at",
                 (pid, version, json.dumps(data, ensure_ascii=False), iso(utcnow())))


def analyze_posts(force: bool = False) -> dict:
    """Run the analyzers for posts that have no analysis for the current analyzer versions. Transcript text and captions are
    read, analysed in memory and discarded; only abstract features are stored."""
    ensure()
    from . import ilie_caption, ilie_comm, ilie_hooks, ilie_script, ilie_taxonomy

    ver = f"{ANALYSIS_VERSION}/{ilie_taxonomy.taxonomy_version()}/{ilie_hooks.HOOK_VERSION}/{ilie_script.SCRIPT_VERSION}"
    done = 0
    with db() as conn:
        todo = [r["post_id"] for r in conn.execute("SELECT post_id, analysis_version FROM ilx_posts") if force or r["analysis_version"] != ver]
    for pid in todo:
        with db() as conn:
            rows = _latest_source(conn, pid)
        text = next((r["text"] for r in rows if r["text"]), None)
        dur = next((r["duration_s"] for r in rows if r["duration_s"]), None)
        caption = None
        for r in rows:
            try:
                m = json.loads(r["meta_json"])
            except (TypeError, ValueError):
                continue
            if m.get("caption") is not None:
                caption = m["caption"]
                break
        cls = ilie_taxonomy.classify(text, raw_text=text)
        hook = ilie_hooks.analyze_hook(text, dur, raw_text=text)
        script = ilie_script.analyze_script(text, dur)
        cap = ilie_caption.analyze_caption(caption)
        comm = ilie_comm.analyze_communication(text)
        cls["audience"], cls["technical_complexity"], cls["educational_level"], cls["content_purpose"] = _derive_audience(cls, script, cap)
        with transaction() as conn:
            _save(conn, "classification", pid, cls["taxonomy_version"], cls)
            _save(conn, "hook", pid, hook["hook_version"], hook)
            _save(conn, "script", pid, script["script_version"], script)
            _save(conn, "caption", pid, cap["caption_version"], cap)
            _save(conn, "communication", pid, comm["comm_version"], comm)
            conn.execute("UPDATE ilx_posts SET analysis_version=?, analyzed_at=? WHERE post_id=?", (ver, iso(utcnow()), pid))
        done += 1
    _update_derived_categories()
    return {"posts_analyzed": done, "analysis_version": ver}


def _derive_audience(cls: dict, script: dict, cap: dict):
    """Heuristic audience / complexity / level / purpose (method: rule_based, evidence weak) - never an assertion about real viewers."""
    cx = script.get("explanation_complexity")
    tech = script.get("technical_terminology_density") or 0
    complexity = cx or ("unknown" if not script.get("available") else "medium")
    level = {"low": "introductory", "medium": "intermediate", "high": "advanced"}.get(complexity, "unknown")
    audience = ("technical professionals" if tech >= 8 and complexity == "high" else
                "general audience" if complexity in ("low", "medium") and script.get("available") else "unknown")
    fmt = script.get("content_format")
    purpose = {"Educational explanation": "educate", "Tutorial": "educate", "Scientific demonstration": "demonstrate", "Experiment": "demonstrate",
               "Technical comparison": "inform", "Product demonstration": "promote", "Research announcement": "inform", "News analysis": "inform",
               "Opinion": "persuade", "Storytelling": "entertain", "Interview": "inform", "Case study": "educate", "Myth debunking": "educate",
               "Problem-solving": "educate", "Motivation": "inspire", "Entertainment": "entertain"}.get(fmt, "unknown")
    return audience, complexity, level, purpose


def _update_derived_categories() -> None:
    with transaction() as conn:
        for a in conn.execute("SELECT account_id FROM ilx_accounts").fetchall():
            c = {}
            for r in conn.execute("SELECT c.data FROM ilx_classifications c JOIN ilx_posts p ON p.post_id=c.post_id WHERE p.account_id=?", (a["account_id"],)):
                t = json.loads(r["data"]).get("primary_topic")
                if t and t != "Unknown":
                    c[t] = c.get(t, 0) + 1
            top = max(c.items(), key=lambda kv: kv[1]) if c else None
            conn.execute("UPDATE ilx_accounts SET derived_category=? WHERE account_id=?",
                         ((top[0] if top and sum(c.values()) >= 3 else None), a["account_id"]))


# ------------------------------------------------------------------ refresh (background)

def refresh_all() -> dict:
    """ingest -> reconcile -> analyze -> performance. Pure local computation; never touches Instagram or the job queue."""
    from . import ilie_perf

    res = {"started_at": iso(utcnow())}
    res["ingest"] = ingest()
    res["reconcile"] = reconcile()
    res["analysis"] = analyze_posts()
    res["performance"] = ilie_perf.compute_all()
    res["finished_at"] = iso(utcnow())
    with transaction() as conn:
        meta_set(conn, "last_refresh", res)
    return res


def refresh_async() -> dict:
    """Start refresh_all in a daemon thread (low priority, one at a time). Returns the current state immediately."""
    with status_lock:
        if refresh_state["running"]:
            return dict(refresh_state)
        refresh_state.update(running=True, started_at=iso(utcnow()), error=None)

    def run():
        try:
            import os
            try:
                os.nice(10)                                                    # keep transcription responsive
            except (AttributeError, OSError):
                pass
            r = refresh_all()
            with status_lock:
                refresh_state.update(last_result=r, finished_at=iso(utcnow()))
        except Exception as exc:                                               # surfaced in the dashboard, never raised into a request
            with status_lock:
                refresh_state.update(error=f"{type(exc).__name__}: {exc}"[:300], finished_at=iso(utcnow()))
        finally:
            with status_lock:
                refresh_state["running"] = False

    threading.Thread(target=run, name="ilie-refresh", daemon=True).start()
    return dict(refresh_state)


def counts() -> dict:
    ensure()
    with db() as conn:
        q = lambda s: conn.execute(s).fetchone()[0]
        return {"accounts": q("SELECT COUNT(*) FROM ilx_accounts"), "unique_posts": q("SELECT COUNT(*) FROM ilx_posts"),
                "metric_observations": q("SELECT COUNT(*) FROM ilx_post_obs"), "account_observations": q("SELECT COUNT(*) FROM ilx_account_obs"),
                "posts_multi_observed": q("SELECT COUNT(*) FROM (SELECT post_id FROM ilx_post_obs GROUP BY post_id HAVING COUNT(*)>1)"),
                "classified_posts": q("SELECT COUNT(*) FROM ilx_classifications"), "ranked_posts": q("SELECT COUNT(*) FROM ilx_rankings")}


def load_json(conn, table: str, pid: str):
    r = conn.execute(f"SELECT data FROM {table} WHERE post_id=?", (pid,)).fetchone()
    return json.loads(r["data"]) if r else None
