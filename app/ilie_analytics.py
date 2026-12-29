"""ILIE analytics learning: lightweight, CPU-only, versioned and gated. Pure Python, no model downloads, no paid services.

What "learning" means here: a pattern model that estimates, from topic / duration band / media type / language / weekday /
keyword features, how likely a post is to be a top performer WITHIN ITS COMPARABLE GROUP (virality tier from ilie_export).
It learns only from the authorized_account_analytics stream (public performance metrics); consent-based research records
contribute topic/keyword frequency and trends only and are never mixed with them.

Pipeline: analyze() adds only NEW records to a compact sample store (incremental) -> evaluate_candidate() trains a
versioned candidate on the older records and tests it on the newest (temporal hold-out) -> the gate rejects it automatically
when data are insufficient or it is not better than the active version -> promote() (admin action, gate re-checked) ->
rollback() restores the previous version. Nothing is claimed as validated unless the hold-out gate passed."""
from __future__ import annotations

import json
import math
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .config import settings


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def store_dir() -> Path:
    p = settings.data_dir / "ilie_analytics"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _read(name: str, default):
    try:
        return json.loads((store_dir() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(name: str, value) -> None:
    d = store_dir()
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False)
    os.replace(tmp, d / name)


def audit(actor: str, action: str, version: str | None = None, details: dict | None = None) -> None:
    with (store_dir() / "audit.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": _now(), "actor": actor, "action": action, "version": version, "details": details or {}}) + "\n")


def audit_log(limit: int = 50) -> list[dict]:
    try:
        lines = (store_dir() / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [json.loads(x) for x in lines[-limit:]][::-1]


# ------------------------------------------------------------------ samples (incremental)

def _features(rec: dict, cfg: dict) -> list[str]:
    from .ilie_export import _band, _day

    f = [f"topic:{t}" for t in (rec["content"]["topics"] or ["unclassified"])]
    f.append("dur:" + (_band(rec["post"]["duration_seconds"], cfg["duration_bands_seconds"]) or "unknown"))
    f.append("media:" + (rec["post"]["media_type"] or "unknown"))
    f.append("lang:" + (rec["post"]["language"] or "unknown"))
    d = _day(rec["post"]["published_at"])
    f.append("weekday:" + (d.strftime("%A") if d else "unknown"))
    f.extend(f"kw:{k}" for k in rec["content"]["keywords"][:5])
    return f


def analyze(actor: str = "admin") -> dict:
    """Incremental: only records whose id is not yet in the sample store are processed. Re-running without new data is a no-op."""
    from . import ilie_export

    cfg = ilie_export.load_config()
    store = _read("samples.json", {})
    new = 0
    for rec in ilie_export.authorized_records(cfg):
        if rec["record_id"] in store or rec["ranking"]["performance_tier"] is None:
            continue
        store[rec["record_id"]] = {"f": _features(rec, cfg), "y": 1 if rec["ranking"]["performance_tier"] == "top" else 0,
                                   "t": rec["post"]["published_at"] or ""}
        new += 1
    if new:
        _write("samples.json", store)
    pos = sum(s["y"] for s in store.values())
    out = {"new_records": new, "samples": len(store), "positives": pos, "negatives": len(store) - pos}
    audit(actor, "analyze", None, out)
    return out


# ------------------------------------------------------------------ model

def _fit(samples: list[dict], prior: float) -> dict:
    counts: dict[str, list[int]] = {}
    for s in samples:
        for f in set(s["f"]):
            c = counts.setdefault(f, [0, 0])
            c[0] += s["y"]
            c[1] += 1
    base = sum(s["y"] for s in samples) / len(samples) if samples else 0.0
    return {"kind": "pattern-v1", "base_rate": round(base, 6), "prior": prior,
            "features": {f: c for f, c in counts.items() if c[1] >= 2}}


def _score(model: dict, feats: list[str]) -> float:
    base, prior = model["base_rate"], model["prior"]
    vals = []
    for f in set(feats):
        c = model["features"].get(f)
        if c:
            vals.append((c[0] + prior * base) / (c[1] + prior) - base)
    return sum(vals) / len(vals) if vals else 0.0


def _auc(scores: list[float], labels: list[int]) -> float | None:
    pos = [s for s, y in zip(scores, labels) if y]
    neg = [s for s, y in zip(scores, labels) if not y]
    if not pos or not neg:
        return None
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return round(wins / (len(pos) * len(neg)), 4)


def _eval(model: dict, holdout: list[tuple[str, dict]]) -> dict:
    scores = [_score(model, s["f"]) for _, s in holdout]
    labels = [s["y"] for _, s in holdout]
    return {"n": len(holdout), "positives": sum(labels), "auc": _auc(scores, labels)}


# ------------------------------------------------------------------ registry

def _registry() -> dict:
    return _read("registry.json", {"versions": [], "active": None, "history": []})


def _version(reg: dict, vid: str) -> dict | None:
    return next((v for v in reg["versions"] if v["id"] == vid), None)


def evaluate_candidate(actor: str = "admin") -> dict:
    """Train a versioned candidate on the older samples and test it on the newest. The gate decides automatically:
    insufficient data or a candidate that is not better than the active version is REJECTED here, never promoted."""
    from . import ilie_export

    cfg = ilie_export.load_config()["learning"]
    store = _read("samples.json", {})
    items = sorted(store.items(), key=lambda kv: (kv[1]["t"], kv[0]))
    reg = _registry()
    vid = "pa-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    reasons: list[str] = []
    rec = {"id": vid, "created_at": _now(), "kind": "pattern-v1", "status": "rejected", "samples": len(items), "metrics": None,
           "gate": {"passed": False, "reasons": reasons}, "model": None, "train_ids": []}
    n = len(items)
    n_hold = max(int(round(n * cfg["holdout_fraction"])), 0)
    train, hold = items[: n - n_hold], items[n - n_hold:]
    if n < cfg["min_records_total"]:
        reasons.append(f"insufficient_data: {n} ranked records, at least {cfg['min_records_total']} are needed")
    else:
        if n_hold < cfg["min_holdout_records"]:
            reasons.append(f"hold-out too small: {n_hold} < {cfg['min_holdout_records']}")
        pos = sum(s["y"] for _, s in hold)
        if min(pos, n_hold - pos) < cfg["min_holdout_per_class"]:
            reasons.append(f"hold-out lacks both classes (at least {cfg['min_holdout_per_class']} each)")
    if not reasons:
        model = _fit([s for _, s in train], cfg["prior_strength"])
        met = _eval(model, hold)
        rec.update(model=model, train_ids=[i for i, _ in train], metrics={"candidate": met, "baseline_auc": 0.5})
        if met["auc"] is None or met["auc"] < cfg["min_auc"]:
            reasons.append(f"hold-out AUC {met['auc']} is below the minimum {cfg['min_auc']}")
        active = _version(reg, reg["active"]) if reg["active"] else None
        if active and active.get("model"):
            seen = set(active["train_ids"])
            fresh = [(i, s) for i, s in hold if i not in seen]
            if len(fresh) < cfg["min_holdout_records"]:
                reasons.append(f"cannot compare with active {active['id']}: only {len(fresh)} records are new to it")
            else:
                a, c = _eval(active["model"], fresh), _eval(model, fresh)
                rec["metrics"]["active_on_fresh_holdout"], rec["metrics"]["candidate_on_fresh_holdout"] = a, c
                if a["auc"] is not None and (c["auc"] is None or c["auc"] < a["auc"] + cfg["min_auc_improvement_over_active"]):
                    reasons.append(f"not better than active {active['id']} (AUC {c['auc']} vs {a['auc']})")
    rec["gate"]["passed"] = not reasons
    rec["status"] = "candidate" if not reasons else "rejected"
    if rec["status"] == "rejected":
        rec["model"] = None                                           # rejected candidates keep only their evidence
    reg["versions"].append(rec)
    reg["versions"] = reg["versions"][-30:]
    _write("registry.json", reg)
    audit(actor, "candidate_evaluated", vid, {"status": rec["status"], "reasons": reasons})
    return _public(rec)


def promote(version: str, actor: str = "admin") -> dict:
    reg = _registry()
    v = _version(reg, version)
    if v is None:
        raise ValueError("Unknown version.")
    if v["status"] != "candidate" or not v["gate"]["passed"] or not v.get("model"):
        raise ValueError("Only a candidate that passed the quality gate can be promoted.")
    if reg["active"]:
        reg["history"].append(reg["active"])
        old = _version(reg, reg["active"])
        if old:
            old["status"] = "retired"
    v["status"], reg["active"] = "active", version
    _write("registry.json", reg)
    audit(actor, "promoted", version)
    return _public(v)


def rollback(actor: str = "admin") -> str:
    reg = _registry()
    if not reg["active"] or not reg["history"]:
        raise ValueError("There is no previous learning version to roll back to.")
    cur = _version(reg, reg["active"])
    if cur:
        cur["status"] = "rolled_back"
    prev = reg["history"].pop()
    pv = _version(reg, prev)
    if pv is None or not pv.get("model"):
        raise ValueError("The previous version is no longer available.")
    pv["status"], reg["active"] = "active", prev
    _write("registry.json", reg)
    audit(actor, "rolled_back", prev, {"from": cur["id"] if cur else None})
    return prev


def _public(v: dict) -> dict:
    return {k: v[k] for k in ("id", "created_at", "kind", "status", "samples", "metrics", "gate")}


def public_status() -> dict:
    """Honest capability statement for the export and the dashboard."""
    from . import ilie_export

    cfg = ilie_export.load_config()["learning"]
    reg, store = _registry(), _read("samples.json", {})
    active = _version(reg, reg["active"]) if reg["active"] else None
    validated = bool(active and active["gate"]["passed"])
    return {"model_kind": "pattern-v1 (frequency based, CPU only, no paid services)", "samples": len(store),
            "min_records_required": cfg["min_records_total"], "active_version": reg["active"],
            "validated": validated,
            "claim": ("Active version passed the temporal hold-out gate (AUC %s). Still descriptive, not causal." % active["metrics"]["candidate"]["auc"])
            if validated else "No validated learning: insufficient data or no candidate has passed the gate. Patterns shown are descriptive statistics only.",
            "versions": [_public(v) for v in reg["versions"][-10:]][::-1]}


def predict(feats_rec: dict) -> float | None:
    """Pattern score of the ACTIVE version for an authorized record (None when nothing is active)."""
    reg = _registry()
    a = _version(reg, reg["active"]) if reg["active"] else None
    if not a or not a.get("model"):
        return None
    from . import ilie_export

    return round(_score(a["model"], _features(feats_rec, ilie_export.load_config())), 4)
