"""Admin-only ILIE JSON export and analytics learning endpoints.

Every route sits behind admin.require_admin (separate owner login + 2FA, CSRF on writes, optional IP allow-list). Customer
product sessions get a 404 exactly like the other /api/admin routes."""
from __future__ import annotations

import json

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from . import admin, ilie_analytics, ilie_export
from .errors import ApiError
from .security import rate_limit

router = APIRouter()


class FilterBody(BaseModel):
    stream: str = "both"
    date_from: str = ""
    date_to: str = ""
    category: str = ""
    performance: str | None = None
    min_views_to_followers: float | None = None
    language: str = ""


class DownloadBody(FilterBody):
    confirm: str = ""


class ConfirmBody(BaseModel):
    confirm: str = ""
    version: str = ""


def _filters(body) -> dict:
    try:
        return ilie_export.parse_filters(body)
    except ValueError as exc:
        raise ApiError(400, "export_filter", str(exc)) from None


@router.get("/api/admin/ilie/export/schema")
def export_schema(request: Request):
    admin.require_admin(request)
    return {"schema": ilie_export.load_schema(), "config": ilie_export.load_config()}


@router.post("/api/admin/ilie/export/preview")
def export_preview(body: FilterBody, request: Request):
    """Record counts and validation status for the chosen filters. Nothing is downloaded."""
    user = admin.require_admin(request, write=True)
    rate_limit(f"admin-ilie-preview:{user['id']}", 60, 3600)
    try:
        doc, errors = ilie_export.build_validated(_filters(body))
    except ValueError as exc:
        raise ApiError(400, "export_too_large", str(exc)) from None
    size = len(json.dumps(doc, ensure_ascii=False).encode())
    return {"status": "valid" if not errors else "invalid", "validation_errors": errors, "counts": doc["counts"], "bytes": size,
            "schema_version": ilie_export.SCHEMA_VERSION, "config_version": doc["provenance"]["config_version"],
            "learning": doc["analysis"]["learning"]["claim"]}


@router.post("/api/admin/ilie/export/download")
def export_download(body: DownloadBody, request: Request):
    user = admin.require_admin(request, write=True)
    rate_limit(f"admin-ilie-export:{user['id']}", 20, 3600)
    if body.confirm != "EXPORT":
        raise ApiError(400, "confirm_required", "Type EXPORT to confirm.")
    try:
        doc, errors = ilie_export.build_validated(_filters(body))
    except ValueError as exc:
        raise ApiError(400, "export_too_large", str(exc)) from None
    if errors:
        admin.audit(user, request, "ilie_export_refused", {"errors": errors[:5]})
        raise ApiError(422, "export_invalid", "The export does not match the schema and was not produced.", errors=errors[:10])
    blob = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
    admin.audit(user, request, "ilie_export", {"records": doc["counts"], "bytes": len(blob), "export_id": doc["export_id"]})
    return Response(blob, media_type="application/json", headers={
        "Content-Disposition": f'attachment; filename="stot-ilie-export-{doc["export_id"]}.json"', "Cache-Control": "no-store",
        "X-Record-Count": str(doc["counts"]["total"]), "X-Export-Status": "valid", "X-Schema-Version": ilie_export.SCHEMA_VERSION})


@router.get("/api/admin/ilie/analytics")
def analytics_status(request: Request):
    admin.require_admin(request)
    return {"status": ilie_analytics.public_status(), "audit": ilie_analytics.audit_log(30),
            "gate": ilie_export.load_config()["learning"]}


@router.post("/api/admin/ilie/analytics/analyze")
def analytics_analyze(body: ConfirmBody, request: Request):
    user = admin.require_admin(request, write=True)
    rate_limit(f"admin-ilie-analyze:{user['id']}", 30, 3600)
    out = ilie_analytics.analyze("admin")
    admin.audit(user, request, "ilie_analyze", out)
    return out


@router.post("/api/admin/ilie/analytics/evaluate")
def analytics_evaluate(body: ConfirmBody, request: Request):
    user = admin.require_admin(request, write=True)
    rate_limit(f"admin-ilie-eval:{user['id']}", 30, 3600)
    ilie_analytics.analyze("admin")                                  # make sure the sample store is current
    rec = ilie_analytics.evaluate_candidate("admin")
    admin.audit(user, request, "ilie_analytics_candidate", {"version": rec["id"], "status": rec["status"]})
    return rec


@router.post("/api/admin/ilie/analytics/promote")
def analytics_promote(body: ConfirmBody, request: Request):
    user = admin.require_admin(request, write=True)
    if not body.version or body.confirm != f"PROMOTE {body.version}":
        raise ApiError(400, "confirm_required", f"Type PROMOTE {body.version} to confirm.")
    try:
        v = ilie_analytics.promote(body.version, "admin")
    except ValueError as exc:
        raise ApiError(400, "promotion_refused", str(exc)) from None
    admin.audit(user, request, "ilie_analytics_promoted", {"version": body.version})
    return v


@router.post("/api/admin/ilie/analytics/rollback")
def analytics_rollback(body: ConfirmBody, request: Request):
    user = admin.require_admin(request, write=True)
    if body.confirm != "ROLLBACK":
        raise ApiError(400, "confirm_required", "Type ROLLBACK to confirm.")
    try:
        active = ilie_analytics.rollback("admin")
    except ValueError as exc:
        raise ApiError(400, "rollback_refused", str(exc)) from None
    admin.audit(user, request, "ilie_analytics_rolled_back", {"active": active})
    return {"active": active}
