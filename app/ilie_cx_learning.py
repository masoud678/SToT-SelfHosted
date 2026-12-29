"""ILIE incremental learning for the Content Intelligence layer: versioned, gated, owner-controlled, CPU only.

Two learning products, both evaluated before they may be used:
 1. pattern model  - estimates how likely a post is a top performer within its comparable (age-adjusted) peer group from content
    features. One sample = one UNIQUE POST (all its observations are collapsed first), so repeated observations can never leak
    across the train/test split. Validation: temporal hold-out (newest posts) AND leave-one-account-out generalization when at
    least 3 accounts have enough posts. Compared with the active version only on posts the active version never trained on.
 2. taxonomy refinement - lexicon terms mined from analysed posts (unique posts and accounts required) evaluated against the
    frozen labelled classification set; accepted only if it measurably improves F1 without hurting any language.
Authorized account analytics only: consent-based research records never enter this pipeline. Nothing is promoted automatically;
a candidate that fails the gate is rejected automatically. No claim of validated learning is made unless the gate passed."""
from __future__ import annotations

import json
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone

from . import ilie_analytics as A, ilie_perf as P, ilie_store as S, ilie_strategy as G
from .db import db, iso, transaction, utcnow

_ext_cache: dict = {"v": None}


def _lc() -> dict:
    return P.cfg()["learning"]


def _now_id(prefix: str) -> str:
    return f"{prefix}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"


def _store(kind: str, version: str, status: str, data: dict) -> None:
    with transaction() as conn:
        S.ensure()
        conn.execute("INSERT INTO ilx_learning_evals(eval_id,created_at,kind,version,status,data) VALUES(?,?,?,?,?,?)",
                     (f"{kind}:{version}", iso(utcnow()), kind, version, status, json.dumps(data, ensure_ascii=False)))


def _load(conn, kind: str, version: str):
    r = conn.execute("SELECT * FROM ilx_learning_evals WHERE eval_id=?", (f"{kind}:{version}",)).fetchone()
    return None if r is None else (r["status"], json.loads(r["data"]))


def _set_status(kind: str, version: str, status: str, data: dict | None = None) -> None:
    with transaction() as conn:
        r = conn.execute("SELECT data FROM ilx_learning_evals WHERE eval_id=?", (f"{kind}:{version}",)).fetchone()
        d = json.loads(r["data"]) if r else {}
        if data:
            d.update(data)
        conn.execute("UPDATE ilx_learning_evals SET status=?, data=? WHERE eval_id=?", (status, json.dumps(d, ensure_ascii=False), f"{kind}:{version}"))


# ------------------------------------------------------------------ pattern model

def samples() -> list[dict]:
    out = []
    for r in G.dataset():
        if r["percentile"] is None:
            continue
        feats = [f"{k}:{r[k]}" for k in G.FEATURES if r.get(k) not in (None, "Unknown")]
        out.append({"id": r["post_id"], "f": feats, "y": 1 if r["tier"] == "top" else 0, "t": r["published_at"] or "", "a": r["account_id"]})
    return sorted(out, key=lambda s: (s["t"], s["id"]))


def _loao(items: list[dict], c: dict) -> dict:
    """Leave-one-account-out: train on all other accounts, score the held-out account; pooled AUC over held-out predictions."""
    by = defaultdict(list)
    for s in items:
        by[s["a"]].append(s)
    big = [a for a, v in by.items() if len(v) >= 5]
    if len(big) < c["min_accounts_for_generalization"]:
        return {"evaluable": False, "reason": f"needs {c['min_accounts_for_generalization']} accounts with >= 5 ranked posts (have {len(big)})", "auc": None}
    scores, labels = [], []
    for a in big:
        train = [s for s in items if s["a"] != a]
        if len(train) < 10:
            continue
        m = A._fit(train, c["prior_strength"])
        for s in by[a]:
            scores.append(A._score(m, s["f"]))
            labels.append(s["y"])
    return {"evaluable": bool(labels), "accounts": len(big), "auc": A._auc(scores, labels) if labels else None}


def evaluate_pattern_candidate(actor: str = "admin") -> dict:
    c = _lc()
    items = samples()
    n = len(items)
    version = _now_id("cxp")
    reasons: list[str] = []
    rec = {"id": version, "kind": "pattern", "created_at": iso(utcnow()), "unique_posts": n, "metrics": None, "gate": {"passed": False, "reasons": reasons},
           "model": None, "train_ids": [], "method": "frequency pattern model, temporal + account hold-out"}
    n_hold = int(round(n * c["holdout_fraction"]))
    train, hold = items[: n - n_hold], items[n - n_hold:]
    if n < c["min_posts"]:
        reasons.append(f"insufficient_data: {n} ranked unique posts, at least {c['min_posts']} are needed")
    else:
        pos = sum(s["y"] for s in hold)
        if n_hold < c["min_holdout_posts"]:
            reasons.append(f"hold-out too small: {n_hold} < {c['min_holdout_posts']}")
        if min(pos, n_hold - pos) < c["min_holdout_per_class"]:
            reasons.append(f"hold-out lacks both classes (at least {c['min_holdout_per_class']} each)")
    if not reasons:
        model = A._fit(train, c["prior_strength"])
        sc = [A._score(model, s["f"]) for s in hold]
        auc = A._auc(sc, [s["y"] for s in hold])
        loao = _loao(items, c)
        rec.update(model=model, train_ids=[s["id"] for s in train],
                   metrics={"temporal_holdout": {"posts": n_hold, "auc": auc, "train_posts": len(train)}, "account_generalization": loao, "baseline_auc": 0.5})
        if auc is None or auc < c["min_auc"]:
            reasons.append(f"temporal hold-out AUC {auc} is below the minimum {c['min_auc']}")
        if loao["evaluable"] and (loao["auc"] is None or loao["auc"] < c["min_account_generalization_auc"]):
            reasons.append(f"account generalization AUC {loao['auc']} is below {c['min_account_generalization_auc']}")
        with db() as conn:
            act = _active(conn, "pattern")
            prev = _load(conn, "pattern", act) if act else None
        if prev and prev[1].get("model"):
            fresh = [s for s in hold if s["id"] not in set(prev[1]["train_ids"])]
            if len(fresh) < c["min_holdout_posts"]:
                reasons.append(f"cannot compare with active {act}: only {len(fresh)} hold-out posts are new to it")
            else:
                a_auc = A._auc([A._score(prev[1]["model"], s["f"]) for s in fresh], [s["y"] for s in fresh])
                c_auc = A._auc([A._score(model, s["f"]) for s in fresh], [s["y"] for s in fresh])
                rec["metrics"]["comparison_on_fresh_posts"] = {"active": a_auc, "candidate": c_auc, "posts": len(fresh)}
                if a_auc is not None and (c_auc is None or c_auc < a_auc + c["min_auc_improvement_over_active"]):
                    reasons.append(f"not better than active {act} (AUC {c_auc} vs {a_auc})")
    rec["gate"]["passed"] = not reasons
    status = "candidate" if not reasons else "rejected"
    if status == "rejected":
        rec["model"] = None
    _store("pattern", version, status, rec)
    _audit(actor, "pattern_candidate_evaluated", version, {"status": status, "reasons": reasons})
    return _public("pattern", version, status, rec)


# ------------------------------------------------------------------ taxonomy refinement

def mine_terms() -> dict[str, dict[str, list[str]]]:
    """Candidate lexicon extensions {primary: {"Mined": [terms]}} from confidently classified posts (text read in memory only)."""
    from . import ilie_taxonomy as X, ilie_text as T

    c = _lc()
    idx, _ = X._index()
    per_term_posts: dict[str, set] = defaultdict(set)
    per_term_cat: dict[str, Counter] = defaultdict(Counter)
    per_term_acc: dict[str, set] = defaultdict(set)
    with db() as conn:
        for p in conn.execute("SELECT p.post_id, p.account_id, c.data FROM ilx_posts p JOIN ilx_classifications c ON c.post_id=p.post_id"):
            cl = json.loads(p["data"])
            if cl.get("primary_topic") in (None, "Unknown") or cl.get("confidence", 0) < 0.6:
                continue
            row = conn.execute("SELECT t.text FROM ilx_post_obs o JOIN transcripts t ON t.id=o.source_transcript_id WHERE o.post_id=? AND t.text IS NOT NULL ORDER BY o.observed_at DESC LIMIT 1", (p["post_id"],)).fetchone()
            if not row:
                continue
            toks = T.tokens(row["text"])
            grams = {w for w in toks if not T.is_stop(w) and len(w) > 3 and not w.isdigit()} | {g for g in T.ngrams(toks, 2) if not T.is_stop(g.split()[0]) and not T.is_stop(g.split()[1])}
            for g in grams:
                if g in idx:
                    continue
                per_term_posts[g].add(p["post_id"])
                per_term_acc[g].add(p["account_id"])
                per_term_cat[g][cl["primary_topic"]] += 1
    ext: dict[str, dict[str, list[str]]] = {}
    for g, posts in per_term_posts.items():
        if len(posts) < c["mined_term_min_posts"] or len(per_term_acc[g]) < c["mined_term_min_accounts"]:
            continue
        cat, n = per_term_cat[g].most_common(1)[0]
        if n / sum(per_term_cat[g].values()) >= c["mined_term_purity"]:
            ext.setdefault(cat, {}).setdefault("Mined", []).append(g)
    return ext


def evaluate_taxonomy_candidate(actor: str = "admin", extension: dict | None = None) -> dict:
    from . import ilie_cx_eval as E, ilie_taxonomy as X

    c = _lc()
    ext = extension if extension is not None else mine_terms()
    version = _now_id("cxt")
    reasons: list[str] = []
    X.set_override({})
    base = E.evaluate_taxonomy()
    X.set_override(ext)
    try:
        cand = E.evaluate_taxonomy()
    finally:
        X.set_override(None)
    rec = {"id": version, "kind": "taxonomy", "created_at": iso(utcnow()), "extension": ext, "terms_added": sum(len(t) for s in ext.values() for t in s.values()),
           "metrics": {"baseline": {k: base[k] for k in ("accuracy", "macro_f1", "per_language_accuracy")}, "candidate": {k: cand[k] for k in ("accuracy", "macro_f1", "per_language_accuracy")},
                       "eval_samples": base["samples"]}, "gate": {"passed": False, "reasons": reasons}}
    if not ext:
        reasons.append("no term met the support criteria (unique posts, accounts, purity)")
    else:
        if cand["macro_f1"] is None or cand["macro_f1"] < base["macro_f1"] + c["taxonomy_min_f1_gain"]:
            reasons.append(f"no demonstrated improvement: macro-F1 {cand['macro_f1']} vs {base['macro_f1']} (needs +{c['taxonomy_min_f1_gain']})")
        if cand["accuracy"] < base["accuracy"]:
            reasons.append("accuracy decreased")
        for lang, v in base["per_language_accuracy"].items():
            if cand["per_language_accuracy"].get(lang, 0) < v - c["taxonomy_max_language_drop"]:
                reasons.append(f"language {lang} accuracy dropped")
    rec["gate"]["passed"] = not reasons
    status = "candidate" if not reasons else "rejected"
    _store("taxonomy", version, status, rec)
    _audit(actor, "taxonomy_candidate_evaluated", version, {"status": status, "reasons": reasons})
    return _public("taxonomy", version, status, rec)


def active_taxonomy_extension() -> dict:
    if _ext_cache["v"] is not None:
        return _ext_cache["v"]
    try:
        with db() as conn:
            S.ensure()
            act = S.meta_get(conn, "learn_taxonomy_active")
            r = _load(conn, "taxonomy", act) if act else None
    except Exception:
        return {}
    _ext_cache["v"] = (r[1].get("extension") or {}) if r else {}
    return _ext_cache["v"]


# ------------------------------------------------------------------ registry actions

def _active(conn, kind: str):
    return S.meta_get(conn, f"learn_{kind}_active")


def _public(kind: str, version: str, status: str, rec: dict) -> dict:
    return {"id": version, "kind": kind, "status": status, "created_at": rec.get("created_at"), "unique_posts": rec.get("unique_posts"), "metrics": rec.get("metrics"),
            "gate": rec.get("gate"), "terms_added": rec.get("terms_added")}


def promote(kind: str, version: str, actor: str = "admin") -> dict:
    with db() as conn:
        r = _load(conn, kind, version)
        act = _active(conn, kind)
    if r is None:
        raise ValueError("Unknown version.")
    status, data = r
    if status != "candidate" or not data["gate"]["passed"]:
        raise ValueError("Only a candidate that passed the quality gate can be promoted.")
    with transaction() as conn:
        hist = S.meta_get(conn, f"learn_{kind}_history", [])
        if act:
            hist.append(act)
            S.meta_set(conn, f"learn_{kind}_history", hist)
        S.meta_set(conn, f"learn_{kind}_active", version)
    if act:
        _set_status(kind, act, "retired")
    _set_status(kind, version, "active")
    _ext_cache["v"] = None
    _audit(actor, f"{kind}_promoted", version)
    return {"id": version, "kind": kind, "status": "active"}


def rollback(kind: str, actor: str = "admin") -> str:
    with db() as conn:
        act, hist = _active(conn, kind), S.meta_get(conn, f"learn_{kind}_history", [])
    if not act or not hist:
        raise ValueError("There is no previous learning version to roll back to.")
    prev = hist[-1]
    with transaction() as conn:
        S.meta_set(conn, f"learn_{kind}_history", hist[:-1])
        S.meta_set(conn, f"learn_{kind}_active", prev)
    _set_status(kind, act, "rolled_back")
    _set_status(kind, prev, "active")
    _ext_cache["v"] = None
    _audit(actor, f"{kind}_rolled_back", prev, {"from": act})
    return prev


def _audit(actor: str, action: str, version: str | None, details: dict | None = None) -> None:
    with transaction() as conn:
        S.ensure()
        log = S.meta_get(conn, "learn_audit", [])
        log.append({"at": iso(utcnow()), "actor": actor, "action": action, "version": version, "details": details or {}})
        S.meta_set(conn, "learn_audit", log[-200:])


def status() -> dict:
    S.ensure()
    c = _lc()
    items = samples()
    with db() as conn:
        rows = [dict(r) for r in conn.execute("SELECT eval_id, kind, version, status, created_at, data FROM ilx_learning_evals ORDER BY created_at DESC LIMIT 30")]
        active = {k: _active(conn, k) for k in ("pattern", "taxonomy")}
        log = S.meta_get(conn, "learn_audit", [])[-30:][::-1]
    versions = []
    for r in rows:
        d = json.loads(r["data"])
        versions.append({"id": r["version"], "kind": r["kind"], "status": r["status"], "created_at": r["created_at"], "unique_posts": d.get("unique_posts"),
                         "gate_passed": d["gate"]["passed"], "reasons": d["gate"]["reasons"], "metrics": d.get("metrics")})
    pat = next((v for v in versions if v["id"] == active["pattern"]), None)
    validated = bool(pat and pat["gate_passed"])
    pos = sum(s["y"] for s in items)
    return {"readiness": {"ranked_unique_posts": len(items), "positives": pos, "negatives": len(items) - pos, "min_posts_required": c["min_posts"],
                          "ready": len(items) >= c["min_posts"], "accounts": len({s["a"] for s in items})},
            "active": active, "validated": validated,
            "claim": ("Active pattern version passed the temporal hold-out gate (AUC %s). Still associative, not causal." % pat["metrics"]["temporal_holdout"]["auc"]) if validated
            else "No validated learning: too little data or no candidate has passed the gate. Patterns shown elsewhere are descriptive statistics.",
            "method": "frequency pattern model (not a neural network); unique-post samples; temporal and leave-one-account-out validation",
            "versions": versions, "audit": log, "gate": c}
