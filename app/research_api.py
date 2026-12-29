"""Research participation endpoints (Mission 03.2). All require a signed-in user with current
terms; state-changing calls require the CSRF token."""
from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from . import research
from .db import db
from .errors import ApiError
from .security import require_user

router = APIRouter(prefix="/api/research")


def _err(exc: research.ResearchError) -> ApiError:
    status = 403 if exc.code == "program_disabled" else 400
    return ApiError(status, exc.code, exc.message)


@router.get("")
def status(request: Request):
    user = require_user(request)
    return research.status_for(user)


@router.post("/prompt-shown")
def prompt_shown(request: Request):
    user = require_user(request)
    if not research.prompt_due(user):
        return {"ok": False}
    return {"ok": research.mark_prompt_shown(user["id"])}


class Decision(BaseModel):
    decision: str                      # granted | declined | dismissed
    categories: list[str] = []
    rights_confirmed: bool = False


@router.post("/consent")
def consent(body: Decision, request: Request):
    user = require_user(request)
    try:
        research.decide(user["id"], body.decision, body.categories, body.rights_confirmed)
    except research.ResearchError as exc:
        raise _err(exc)
    return research.status_for(user)


@router.post("/withdraw")
def withdraw(request: Request):
    user = require_user(request)
    try:
        research.withdraw(user["id"])
    except research.ResearchError as exc:
        raise _err(exc)
    return research.status_for(user)


@router.post("/delete-contributions")
def delete_contributions(request: Request):
    user = require_user(request)
    return {"deleted": research.delete_contributions(user["id"]), **research.status_for(user)}


# --------------------------------------------------- prepared categories (no UI produces them yet)

class Feedback(BaseModel):
    transcript_id: str
    rating: int | None = None
    corrected_text: str | None = None


@router.post("/feedback")
def feedback(body: Feedback, request: Request):
    """Quality ratings and transcript corrections. Stored only with consent for that category
    and only for the caller's own transcripts. Nothing calls this from the UI yet."""
    user = require_user(request)
    with db() as conn:
        t = conn.execute("SELECT text, source_label, job_id FROM transcripts WHERE id=? AND user_id=?",
                         (body.transcript_id, user["id"])).fetchone()
        job = conn.execute("SELECT source_type, created_at FROM jobs WHERE id=?", (t["job_id"],)).fetchone() if t else None
    if t is None:
        raise ApiError(404, "not_found", "Not found.")
    stored = []
    if body.rating is not None:
        if not 1 <= body.rating <= 5:
            raise ApiError(400, "invalid_rating", "Rating must be 1 to 5.")
        if research.record(user["id"], "quality_feedback", {"rating": body.rating}):
            stored.append("quality_feedback")
    if body.corrected_text is not None and job["source_type"] == "upload":  # own content only
        if research.record(user["id"], "transcript_corrections",
                           {"original_text": t["text"], "corrected_text": body.corrected_text[:20000]}):
            stored.append("transcript_corrections")
    return {"stored": stored}
