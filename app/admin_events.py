"""Administrator events (in-app alerts) and the admin-only research insight / evaluation endpoints.

Events exist so an alert is never lost when e-mail is unavailable: the 100-record research milestone, backup and monitoring
problems are stored here and shown in the admin dashboard until read. Everything in this module is behind `admin.require_admin`
(separate owner login, 2FA, CSRF for writes); Premium and the owner's ordinary product session grant nothing here.

CLI for server scripts:  python -m app.admin_events emit <kind> <severity> "<message>" [dedupe_key]
"""
from __future__ import annotations

import json
import sys

from fastapi import APIRouter, Request
from pydantic import BaseModel

from . import admin
from .db import db, iso, transaction, utcnow
from .errors import ApiError

router = APIRouter()

_SCHEMA = ("CREATE TABLE IF NOT EXISTS admin_events (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, kind TEXT NOT NULL, "
           "severity TEXT NOT NULL, message TEXT NOT NULL, data TEXT, dedupe_key TEXT UNIQUE, read_at TEXT)")
SEVERITIES = ("info", "warning", "critical")


def _ensure(conn) -> None:
    conn.execute(_SCHEMA)


def emit(kind: str, message: str, severity: str = "info", data: dict | None = None, dedupe_key: str | None = None, notify: bool = True) -> bool:
    """Store an event. With a dedupe key the same event is recorded once. CRITICAL events are also e-mailed to the administrator when
    e-mail is configured (once per event). Never raises into callers."""
    if severity not in SEVERITIES:
        severity = "info"
    try:
        with transaction() as conn:
            _ensure(conn)
            if dedupe_key and conn.execute("SELECT 1 FROM admin_events WHERE dedupe_key=?", (dedupe_key,)).fetchone():
                return False
            conn.execute("INSERT INTO admin_events(created_at, kind, severity, message, data, dedupe_key) VALUES(?,?,?,?,?,?)",
                         (iso(utcnow()), kind[:40], severity, message[:500], json.dumps(data or {}, separators=(",", ":")), dedupe_key))
        if notify and severity == "critical":
            from . import mailer

            mailer.notify_admin(f"{kind}: critical alert", message)
        return True
    except Exception:
        return False


def list_events(limit: int = 100, unread_only: bool = False) -> list[dict]:
    with db() as conn:
        _ensure(conn)
        sql = "SELECT id, created_at, kind, severity, message, read_at FROM admin_events"
        if unread_only:
            sql += " WHERE read_at IS NULL"
        rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", (max(1, min(limit, 500)),)).fetchall()
    return [dict(r) for r in rows]


def mark_read(ids: list[int] | None = None) -> int:
    with transaction() as conn:
        _ensure(conn)
        if ids:
            q = ",".join("?" * len(ids))
            cur = conn.execute(f"UPDATE admin_events SET read_at=? WHERE read_at IS NULL AND id IN ({q})", [iso(utcnow()), *ids])
        else:
            cur = conn.execute("UPDATE admin_events SET read_at=? WHERE read_at IS NULL", (iso(utcnow()),))
        return cur.rowcount


@router.get("/api/admin/events")
def events(request: Request, unread: bool = False):
    admin.require_admin(request)
    items = list_events(100, unread)
    return {"items": items, "unread": sum(1 for i in items if not i["read_at"]) if not unread else len(items)}


@router.get("/api/admin/email/status")
def email_status(request: Request):
    admin.require_admin(request)
    from . import mailer

    return mailer.delivery_stats()


@router.post("/api/admin/events/read")
def events_read(request: Request):
    user = admin.require_admin(request, write=True)
    n = mark_read()
    admin.audit(user, request, "events_read", {"count": n})
    return {"ok": True, "marked": n}


@router.get("/api/admin/research/insights")
def research_insights(request: Request):
    user = admin.require_admin(request)
    from . import ilie_trends, research

    records = [rec for rec, _ in research.iter_eligible_records()]
    admin.audit(user, request, "research_insights", {"records": len(records)})
    return ilie_trends.summarize(records)


@router.get("/api/admin/ilie/evaluation")
def ilie_evaluation(request: Request):
    admin.require_admin(request)
    from . import ilie_eval

    return ilie_eval.evaluate()


# ------------------------------------------------------------------ research overview and learning pipeline (administrator only)
class ConfirmBody(BaseModel):
    version: str = ""
    confirm: str = ""
    kind: str = ""
    text: str = ""


def research_overview() -> dict:
    """Actual PRODUCTION research statistics. Counts come from the real store; nothing synthetic is mixed in. The learning/evaluation figures
    elsewhere on the dashboard come from isolated authored test datasets and are labelled as such."""
    import time
    from collections import Counter

    from . import ilie_eval, ilie_learning, ilie_milestone, ilie_trends, research
    from .config import settings

    granted = research._granted_participants()
    cutoff = time.time() - settings.research_retention_days * 86400
    root = settings.research_dir / "records"
    total, reasons, eligible = 0, Counter(), []
    if root.exists() and settings.research_encryption_key:
        for f in sorted(root.rglob("*.rec")):
            total += 1
            try:
                rec = research._decrypt(f.read_bytes())
            except Exception:
                reasons["unreadable (cannot be decrypted)"] += 1
                continue
            cat, c = rec.get("category"), granted.get(f.parent.name)
            if c is None:
                reasons["consent withdrawn or missing"] += 1
            elif f.stat().st_mtime < cutoff:
                reasons["past retention period"] += 1
            elif cat not in c["categories"]:
                reasons["category no longer consented"] += 1
            elif cat not in settings.research_enabled_categories:
                reasons["category disabled on the server"] += 1
            elif cat in research.BY_ID and research.BY_ID[cat].requires_rights and not c["rights"]:
                reasons["rights confirmation missing"] += 1
            else:
                eligible.append(rec)
    with db() as conn:
        by_status = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) n FROM research_consent GROUP BY status")}
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        cats = Counter()
        for r in conn.execute("SELECT categories FROM research_consent WHERE status='granted'"):
            cats.update(json.loads(r["categories"]))
    insights = ilie_trends.summarize(eligible)
    ms = ilie_milestone.status()
    learning = ilie_learning.status()
    return {
        "data_origin": "production research store (real consented records only)",
        "records": {"total": total, "eligible": len(eligible), "rejected": total - len(eligible), "rejected_reasons": dict(reasons),
                    "duplicates": (insights.get("quality") or {}).get("identical_payloads", 0)},
        "consent": {"users": users, "by_status": by_status, "granted_by_category": dict(cats),
                    "undecided": max(0, users - sum(by_status.values()))},
        "languages": insights.get("languages", []), "topics": insights.get("topics", []), "weekly": insights.get("weekly", []),
        "trend": insights.get("trend"), "anomalies": insights.get("anomalies", []), "quality": insights.get("quality"),
        "classifier": {"production_labeller": ilie_eval.engine_info(), "active_version": learning["active"], "last_evaluation": learning["last_evaluation"],
                       "automatic_training": learning["automatic_training"]},
        "storage": research.storage_stats(),
        "milestone": {"eligible_records": ms["eligible_records"], "threshold": ms["threshold"], "next_milestone": ms["next_milestone"],
                      "progress_pct": round(100 * (ms["eligible_records"] % ms["threshold"]) / ms["threshold"], 1), "email_possible": ms["smtp_configured"]},
        "learning": {"eligibility_from_production": ilie_learning.production_training_eligibility(len(eligible)), "status": learning},
    }


@router.get("/api/admin/research/overview")
def research_overview_endpoint(request: Request):
    user = admin.require_admin(request)
    admin.audit(user, request, "research_overview")
    return research_overview()


@router.get("/api/admin/ilie/learning")
def learning_status(request: Request):
    admin.require_admin(request)
    from . import ilie_learning

    tr = ilie_learning.validate_dataset(ilie_learning.load_samples(ilie_learning.SEED))
    ev = ilie_learning.validate_dataset(ilie_learning.load_samples(ilie_learning.FROZEN))
    summ = lambda d: {k: v for k, v in d.items() if k not in ("accepted", "rejected")} | {"accepted": len(d["accepted"]), "rejected": len(d["rejected"])}
    return {"data_origin": "isolated authored test datasets (NOT production data)", "status": ilie_learning.status(), "audit": ilie_learning.audit_log(30),
            "datasets": {"training_seed": summ(tr), "frozen_evaluation": summ(ev)},
            "gate": {"min_improvement": ilie_learning.MIN_IMPROVEMENT, "max_language_regression": ilie_learning.MAX_LANG_REGRESSION,
                     "min_quality": ilie_learning.MIN_QUALITY, "min_eval_samples": ilie_learning.MIN_EVAL_SAMPLES}}


@router.post("/api/admin/ilie/learning/evaluate")
def learning_evaluate(body: ConfirmBody, request: Request):
    """Administrator-initiated only: evaluate a candidate on the frozen set and record the gate verdict. Activates nothing."""
    user = admin.require_admin(request, write=True)
    from datetime import datetime, timezone

    from . import ilie_learning

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    try:
        if body.kind == "rules-v2":
            rec = ilie_learning.register_rules_v2("admin")
        elif body.kind == "naive-bayes":
            rec = ilie_learning.run_candidate_training(f"nb-{stamp}", "admin")
        else:
            raise ValueError("kind must be rules-v2 or naive-bayes")
    except ValueError as exc:
        raise ApiError(400, "learning_refused", str(exc))
    admin.audit(user, request, "ilie_candidate_evaluated", {"version": rec["id"], "gate_passed": rec["gate"]["passed"]})
    return {"version": rec["id"], "status": rec["status"], "gate": rec["gate"], "macro_f1": rec["metrics"]["overall"]["macro_f1"]}


@router.post("/api/admin/ilie/learning/promote")
def learning_promote(body: ConfirmBody, request: Request):
    user = admin.require_admin(request, write=True)
    from . import ilie_learning

    if body.confirm != f"PROMOTE {body.version}":
        raise ApiError(400, "confirm_required", f"Type PROMOTE {body.version} to confirm.")
    try:
        v = ilie_learning.promote(body.version, "admin")
    except ValueError as exc:
        raise ApiError(400, "promotion_refused", str(exc))
    admin.audit(user, request, "ilie_promoted", {"version": body.version})
    return {"active": v["id"]}


@router.post("/api/admin/ilie/learning/rollback")
def learning_rollback(body: ConfirmBody, request: Request):
    user = admin.require_admin(request, write=True)
    from . import ilie_learning

    if body.confirm != "ROLLBACK":
        raise ApiError(400, "confirm_required", "Type ROLLBACK to confirm.")
    try:
        active = ilie_learning.rollback("admin")
    except ValueError as exc:
        raise ApiError(400, "rollback_refused", str(exc))
    admin.audit(user, request, "ilie_rolled_back", {"active": active})
    return {"active": active}


@router.post("/api/admin/ilie/classify")
def learning_classify(body: ConfirmBody, request: Request):
    """Admin playground: classify a short text with the ACTIVE classifier (topics, confidence, unknown flag). Nothing is stored."""
    admin.require_admin(request, write=True)
    from . import ilie_learning

    model = ilie_learning.active_model()
    return {"model": model.version} | model.predict(body.text[:2000])


if __name__ == "__main__":
    if len(sys.argv) >= 5 and sys.argv[1] == "emit":
        ok = emit(sys.argv[2], sys.argv[4], sys.argv[3], dedupe_key=sys.argv[5] if len(sys.argv) > 5 else None)
        print("emitted" if ok else "not emitted (duplicate or error)")
    else:
        print(__doc__)
