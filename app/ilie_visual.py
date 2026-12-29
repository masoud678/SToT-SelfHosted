"""ILIE visual intelligence: capability probe. Visual features are NOT computed.

SToT deletes downloaded media after transcription and keeps no frames, so visual features cannot be derived afterwards, and
the extraction pipeline is frozen. Adding frame analysis would need (a) a hook in the frozen job pipeline, (b) a decision on
retaining third-party media, and (c) OCR/vision models that are not approved (no GPU, no heavy models). Every visual field is
therefore reported as `unavailable`; none is inferred from the transcript."""
from __future__ import annotations

VISUAL_VERSION = "visual-1.0"
FIELDS = ["on_screen_text_presence", "opening_text_overlay", "subtitle_presence", "text_duration", "text_density", "scientific_diagrams",
          "technical_demonstrations", "talking_head_format", "screen_recording", "product_close_up", "animation", "visual_comparison",
          "camera_framing", "scene_transition_frequency"]
REASON = "no frames or media are retained after transcription; visual analysis needs an owner-approved, optional module"


def analyze_visual(_media=None) -> dict:
    return {"visual_version": VISUAL_VERSION, "status": "unavailable", "reason": REASON,
            "features": {f: {"status": "unavailable", "value": None} for f in FIELDS}}


def capability() -> dict:
    return {"implemented": False, "reason": REASON, "approval_needed": ["retain or re-fetch media", "OCR / vision model installation", "pipeline hook"]}
