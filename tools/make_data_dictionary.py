"""Generates docs/ILIE_DATA_DICTIONARY.md from schemas/ilie_export_schema_v6.json and the metric definitions."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import ilie_perf as P  # noqa: E402

schema = json.loads((ROOT / "schemas" / "ilie_export_schema_v6.json").read_text(encoding="utf-8"))
NOTES = {
    "post_identity.post_id": "Stable id = 'post_' + first 12 hex of sha1(shortcode). One id per post however many times it was observed.",
    "account_identity.account_id": "Stable id = 'acc_' + first 12 hex of sha1(lower-case username). A renamed account would appear as a new account.",
    "account_identity.provider_category": "Category supplied by Meta. Always null today (Business Discovery does not return it); derived_content_category is a separate rule-based label.",
    "content_classification.confidence": "0-1 heuristic confidence from the score margin and number of matched terms; not a calibrated probability.",
    "content_classification.uncertainty": "1 - confidence.",
    "hook_analysis.timing_available": "False whenever no segment timestamps exist (always, today). hook_start_time_s and hook_duration_s are then null.",
    "engagement_observations.shares": "Always null: Meta does not provide shares for third-party accounts.",
    "engagement_observations.saves": "Always null: not provided.", "engagement_observations.reach": "Always null: not provided.",
    "engagement_observations.followers_at_observation": "Follower count returned in the same observation; used for ratios so growth of the account does not distort older posts.",
    "virality_analysis.virality_percentile": "Mid-rank percentile of views_to_followers inside the peer group (follower band x media type x post-age band); null when the group has fewer than 5 posts.",
    "virality_analysis.performance_tier": "top >= 75th, low < 25th percentile, else middle; null when unranked.",
    "sample_size.observations": "Number of timestamped metric observations of this post. unique_posts is always 1 inside a record.",
    "evidence_strength": "Strength of the ranking evidence: by peer-group size (>=30 strong, >=15 moderate, else weak; insufficient when suppressed).",
}
lines = ["# ILIE data dictionary (export schema 6.0)", "", "Generated from `schemas/ilie_export_schema_v6.json`. Timestamps are ISO 8601 (UTC unless an offset is shown); durations are seconds; ratios are unit-less decimals (0.05 = 5%); null means unavailable and is always listed in `missing_fields`.", "",
         "## Post record fields", "", "| Field | Type | Required | Notes |", "|---|---|---|---|"]
pr = schema["$defs"]["post_record"]
for sec, spec in pr["properties"].items():
    lines.append(f"| `{sec}` | {spec.get('type')} | {'yes' if sec in pr['required'] else 'no'} | {NOTES.get(sec, '')} |")
    for k, sub in (spec.get("properties") or {}).items():
        t = sub.get("type")
        t = "/".join(t) if isinstance(t, list) else t
        lines.append(f"| `{sec}.{k}` | {t} | {'yes' if k in spec.get('required', []) else 'no'} | {NOTES.get(sec + '.' + k, '')} |")
lines += ["", "## Metric definitions", ""] + [f"- **{k}**: {v}" for k, v in P.DEFINITIONS.items()]
lines += ["", "## Top-level fields per export mode", ""]
for m, s in schema["modes"].items():
    lines.append(f"- **{m}**: " + ", ".join(f"`{k}`" for k in s["required"]))
lines += ["", "## Analysis versions", "", "Every record carries `provenance.analysis_version` (store / taxonomy / hook / script versions). Re-running analysis with a newer analyzer updates the stored features; exports always show the version used.", "",
          "## Windows", "", "`performance_metrics.windows` keys: first_hour, first_24h, first_3d, first_7d, first_30d, lifetime. A window is filled only if a real observation was taken within 25% of that age; otherwise it is null (never reconstructed)."]
(ROOT / "docs" / "ILIE_DATA_DICTIONARY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
print("ok", len(lines))
