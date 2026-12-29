"""Admin-only ILIE Content Intelligence API (dashboard data, exports, learning, brand profile, experiments).

Every route is behind admin.require_admin (separate owner login + 2FA, CSRF on writes, optional IP allow-list). Customer product
sessions get 404. Nothing here calls Instagram, touches the job queue or changes extraction behaviour."""
from __future__ import annotations

import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from . import admin, ilie_cx_eval as E, ilie_cx_export as X, ilie_cx_learning as L, ilie_perf as P, ilie_store as S, ilie_strategy as G
from .db import db
from .errors import ApiError
from .security import rate_limit

router = APIRouter(prefix="/api/admin/ilie/cx")


class ExportBody(BaseModel):
    mode: str = "master"
    format: str = "json"
    shortcode: str = ""
    job_id: str = ""
    username: str = ""
    account: str = ""
    date_from: str = ""
    date_to: str = ""
    topic: str = ""
    subtopic: str = ""
    language: str = ""
    hook_type: str = ""
    content_format: str = ""
    performance_tier: str = ""
    min_duration_s: float | None = None
    max_duration_s: float | None = None
    since: str = ""
    confirm: str = ""


class ConfirmBody(BaseModel):
    confirm: str = ""
    kind: str = "pattern"
    version: str = ""


class BrandBody(BaseModel):
    confirm: str = ""
    profile: dict = {}


class ExpBody(BaseModel):
    hypothesis: str = ""
    variable: str = ""
    controlled: bool = False
    variant_a: list[str] = []
    variant_b: list[str] = []
    recommendation_id: str | None = None


class ExpEval(BaseModel):
    exp_id: str = ""
    close: bool = False


def _filters(b: ExportBody) -> dict:
    f = {"account": b.account.strip().lower(), "date_from": b.date_from, "date_to": b.date_to, "topic": b.topic.strip(), "subtopic": b.subtopic.strip(), "language": b.language.strip(),
         "hook_type": b.hook_type.strip(), "content_format": b.content_format.strip(), "performance_tier": b.performance_tier.strip(), "min_duration_s": b.min_duration_s,
         "max_duration_s": b.max_duration_s, "since": b.since}
    for k in ("date_from", "date_to", "since"):
        if f[k] and not (len(f[k]) >= 10 and f[k][4] == "-" and f[k][7] == "-"):
            raise ApiError(400, "export_filter", f"{k} must be an ISO date (YYYY-MM-DD).")
    if f["performance_tier"] and f["performance_tier"] not in ("top", "middle", "low"):
        raise ApiError(400, "export_filter", "performance_tier must be top, middle or low.")
    if any(len(str(v)) > 80 for v in f.values() if isinstance(v, str)):
        raise ApiError(400, "export_filter", "A filter value is too long.")
    return {k: v for k, v in f.items() if v not in ("", None)}


def _plan(b: ExportBody) -> X.Plan:
    if b.mode not in X.MODES or b.format not in X.FORMATS:
        raise ApiError(400, "export_mode", "Choose a valid export mode and format.")
    params = {"shortcode": b.shortcode.strip(), "job_id": b.job_id.strip(), "username": b.username.strip().lstrip("@")}
    try:
        return X.Plan(b.mode, params, _filters(b), b.format)
    except ValueError as exc:
        raise ApiError(400, "export_selection", str(exc)) from None


# ------------------------------------------------------------------ dashboard data

@router.get("/overview")
def overview(request: Request):
    admin.require_admin(request)
    S.ensure()
    counts = S.counts()
    rows = G.dataset()
    n = len(rows)
    assoc = G.associations(rows)
    with db() as conn:
        lr = S.meta_get(conn, "last_refresh")
        accounts = [G.account_summary(conn, r["account_id"]) for r in conn.execute("SELECT account_id FROM ilx_accounts")]
        caps = conn.execute("SELECT COUNT(*) FROM ilx_caption_analyses WHERE data LIKE '%\"available\": true%'").fetchone()[0]
    try:
        from . import research
        research_n = len([r for r in research.eligible_records() if r.get("category") == "ilie_education_insights"])
    except Exception:
        research_n = None
    comp = lambda k: sum(1 for r in rows if r.get(k) not in (None, "Unknown"))
    dist = lambda k: sorted(({"value": v, "posts": c} for v, c in __import__("collections").Counter(r[k] for r in rows if r.get(k) not in (None, "Unknown")).items()), key=lambda x: -x["posts"])
    feats = assoc.get("features", {})
    top = sorted((r for r in rows if r["percentile"] is not None), key=lambda r: -r["percentile"])[:10]
    weekly: dict = {}
    for r in rows:
        d = S._ts(r["published_at"])
        if d:
            w = weekly.setdefault(f"{d.isocalendar().year}-W{d.isocalendar().week:02d}", {"posts": 0, "pcts": []})
            w["posts"] += 1
            if r["percentile"] is not None:
                w["pcts"].append(r["percentile"])
    weekly_out = [{"week": k, "posts": v["posts"], "median_percentile": None if not v["pcts"] else round(P.percentile(sorted(v["pcts"]), 50), 1)} for k, v in sorted(weekly.items())][-26:]
    return {
        "counts": counts, "research_records": {"count": research_n, "note": "separate consent-based store; never linked to accounts"},
        "refresh": {"state": dict(S.refresh_state), "last": lr},
        "data_quality": {"unique_posts": n, "classification_coverage": round(comp("topic") / n, 2) if n else None, "unknown_topic_share": round(1 - comp("topic") / n, 2) if n else None,
                         "posts_with_duration": comp("duration_s"), "posts_with_ranking": counts["ranked_posts"], "posts_with_peer_percentile": sum(1 for r in rows if r["percentile"] is not None),
                         "posts_with_caption_analysis": caps, "posts_observed_more_than_once": counts["posts_multi_observed"]},
        "distributions": {"topic": dist("topic"), "language": dist("language"), "hook_type": dist("hook_type"), "format": dist("format"), "duration_band": dist("duration_band")},
        "performance": {"by_hook": (feats.get("hook_type") or {}).get("values", []), "by_duration": (feats.get("duration_band") or {}).get("values", []),
                        "by_format": (feats.get("format") or {}).get("values", []), "by_topic": (feats.get("topic") or {}).get("values", []), "outcome": assoc.get("outcome")},
        "virality_top": [{"username": r["username"], "post_id": r["post_id"], "percentile": r["percentile"], "tier": r["tier"], "topic": r["topic"], "hook_type": r["hook_type"], "views": r["views"]} for r in top],
        "account_comparison": [{"username": a["account_identity"]["username"], "followers": a["latest_observation"]["followers"], "analyzed_posts": a["coverage"]["analyzed_posts"],
                                "median_views": a["views"]["median"], "median_engagement_rate": a["engagement_rate_followers"]["median"], "derived_category": a["account_identity"]["derived_content_category"],
                                "main_topics": a["main_topics"]} for a in accounts if a],
        "trends": G.topic_trends(rows), "weekly_publication": weekly_out, "learning": L.status(), "brand_strategy": G.brand_profile(), "owner_tracking": G.owner_tracking(),
        "recommendation_counts": (lambda r: {"evidence_supported": len(r["evidence_supported"]), "exploratory": len(r["exploratory"])})(G.build_recommendations(rows)),
        "evidence_note": "Posts and observations are counted separately: unique posts carry all repeated observations."}


@router.get("/posts")
def posts(request: Request, account: str = "", topic: str = "", subtopic: str = "", language: str = "", hook_type: str = "", content_format: str = "",
          performance_tier: str = "", date_from: str = "", date_to: str = "", min_duration_s: float | None = None, max_duration_s: float | None = None,
          offset: int = 0, limit: int = 50):
    admin.require_admin(request)
    S.ensure()
    f = {k: v for k, v in dict(account=account.lower(), topic=topic, subtopic=subtopic, language=language, hook_type=hook_type, content_format=content_format,
                               performance_tier=performance_tier, date_from=date_from, date_to=date_to, min_duration_s=min_duration_s, max_duration_s=max_duration_s).items() if v not in ("", None)}
    ids = X.select_posts("master", {}, f)
    limit = max(1, min(limit, 200))
    rows = {r["post_id"]: r for r in G.dataset()}
    page = ids[max(0, offset): max(0, offset) + limit]
    return {"total": len(ids), "offset": offset, "items": [{k: rows[i][k] for k in ("post_id", "username", "published_at", "topic", "hook_type", "format", "duration_s", "views", "percentile", "tier", "language")}
                                                           | {"observations": len(rows[i]["observed"])} for i in page]}


@router.get("/batches")
def batches(request: Request):
    admin.require_admin(request)
    return {"items": X.list_batches()}


@router.get("/evaluation")
def evaluation(request: Request):
    admin.require_admin(request)
    return {"taxonomy": E.evaluate_taxonomy(), "hooks": E.evaluate_hooks()}


@router.post("/refresh")
def refresh(body: ConfirmBody, request: Request):
    user = admin.require_admin(request, write=True)
    rate_limit(f"admin-cx-refresh:{user['id']}", 30, 3600)
    st = S.refresh_async()
    admin.audit(user, request, "ilie_cx_refresh", {"running": st["running"]})
    return st


@router.get("/refresh")
def refresh_status(request: Request):
    admin.require_admin(request)
    return dict(S.refresh_state)


# ------------------------------------------------------------------ exports

@router.post("/export/preview")
def export_preview(body: ExportBody, request: Request):
    user = admin.require_admin(request, write=True)
    rate_limit(f"admin-cx-preview:{user['id']}", 60, 3600)
    return _plan(body).validate()


@router.post("/export/download")
def export_download(body: ExportBody, request: Request):
    user = admin.require_admin(request, write=True)
    rate_limit(f"admin-cx-export:{user['id']}", 20, 3600)
    if body.confirm != "EXPORT":
        raise ApiError(400, "confirm_required", "Type EXPORT to confirm.")
    plan = _plan(body)
    v = plan.validate()
    if v["status"] != "valid":
        admin.audit(user, request, "ilie_cx_export_refused", {"mode": body.mode, "errors": v["errors"][:5]})
        raise ApiError(422, "export_invalid", "The export does not match the schema and was not produced.", errors=v["errors"][:10])
    admin.audit(user, request, "ilie_cx_export", {"mode": body.mode, "format": body.format, "unique_posts": v["unique_posts"], "observations": v["metric_observations"]})
    return StreamingResponse(plan.stream(), media_type=plan.media_type, headers={
        "Content-Disposition": f'attachment; filename="{plan.filename}"', "Cache-Control": "no-store", "X-Record-Count": str(v["records"]), "X-Export-Status": "valid",
        "X-Schema-Version": X.EXPORT_SCHEMA_VERSION, "X-Export-Mode": body.mode})


@router.get("/export/schema")
def export_schema(request: Request):
    admin.require_admin(request)
    return {"schema": X.schema(), "config": P.cfg(), "metric_definitions": P.DEFINITIONS}


# ------------------------------------------------------------------ strategy, brand, experiments

@router.get("/strategy")
def strategy(request: Request):
    admin.require_admin(request)
    rows = G.dataset()
    return {"associations": G.associations(rows), "recommendations": G.build_recommendations(rows), "usefulness": G.recommendation_usefulness()}


@router.get("/brand")
def brand_get(request: Request):
    admin.require_admin(request)
    return G.brand_profile()


@router.post("/brand")
def brand_set(body: BrandBody, request: Request):
    user = admin.require_admin(request, write=True)
    if body.confirm != "SAVE PROFILE":
        raise ApiError(400, "confirm_required", "Type SAVE PROFILE to confirm.")
    out = G.set_brand_profile(body.profile)
    admin.audit(user, request, "ilie_cx_brand_profile", {"version": out["profile_version"]})
    return out


@router.get("/experiments")
def experiments(request: Request):
    admin.require_admin(request)
    return {"items": G.experiments_with_results()}


@router.post("/experiments")
def experiment_create(body: ExpBody, request: Request):
    user = admin.require_admin(request, write=True)
    if not body.hypothesis.strip():
        raise ApiError(400, "hypothesis_required", "State the hypothesis.")
    out = G.create_experiment(body.hypothesis, body.variable, body.controlled, body.variant_a[:50], body.variant_b[:50], body.recommendation_id)
    admin.audit(user, request, "ilie_cx_experiment_created", out)
    return out


@router.post("/experiments/evaluate")
def experiment_evaluate(body: ExpEval, request: Request):
    user = admin.require_admin(request, write=True)
    try:
        out = G.evaluate_experiment(body.exp_id, body.close)
    except ValueError as exc:
        raise ApiError(404, "unknown_experiment", str(exc)) from None
    admin.audit(user, request, "ilie_cx_experiment_evaluated", {"exp_id": body.exp_id, "closed": body.close})
    return out


# ------------------------------------------------------------------ learning

@router.get("/learning")
def learning(request: Request):
    admin.require_admin(request)
    return L.status()


@router.post("/learning/evaluate")
def learning_evaluate(body: ConfirmBody, request: Request):
    user = admin.require_admin(request, write=True)
    rate_limit(f"admin-cx-learn:{user['id']}", 30, 3600)
    S.refresh_all() if not S.refresh_state["running"] else None
    if body.kind == "pattern":
        rec = L.evaluate_pattern_candidate("admin")
    elif body.kind == "taxonomy":
        rec = L.evaluate_taxonomy_candidate("admin")
    else:
        raise ApiError(400, "learning_kind", "kind must be pattern or taxonomy.")
    admin.audit(user, request, "ilie_cx_candidate", {"kind": body.kind, "version": rec["id"], "status": rec["status"]})
    return rec


@router.post("/learning/promote")
def learning_promote(body: ConfirmBody, request: Request):
    user = admin.require_admin(request, write=True)
    if not body.version or body.confirm != f"PROMOTE {body.version}":
        raise ApiError(400, "confirm_required", f"Type PROMOTE {body.version} to confirm.")
    try:
        out = L.promote(body.kind, body.version, "admin")
    except ValueError as exc:
        raise ApiError(400, "promotion_refused", str(exc)) from None
    admin.audit(user, request, "ilie_cx_promoted", {"kind": body.kind, "version": body.version})
    return out


@router.post("/learning/rollback")
def learning_rollback(body: ConfirmBody, request: Request):
    user = admin.require_admin(request, write=True)
    if body.confirm != "ROLLBACK":
        raise ApiError(400, "confirm_required", "Type ROLLBACK to confirm.")
    try:
        active = L.rollback(body.kind, "admin")
    except ValueError as exc:
        raise ApiError(400, "rollback_refused", str(exc)) from None
    admin.audit(user, request, "ilie_cx_rolled_back", {"kind": body.kind, "active": active})
    return {"active": active}
