"""Generates schemas/ilie_export_schema_v6.json (run: python tools/make_export_schema_v6.py)."""
import json
from pathlib import Path

TOP = ["schema_version", "export_id", "export_mode", "generated_at", "source_build", "filters", "dataset_summary", "content_patterns", "trend_analysis",
       "brand_strategy", "recommendations", "learning_status", "sample_size", "evidence_strength", "confidence", "provenance", "missing_fields", "limitations"]


def nullable(*t):
    return {"type": list(t) + ["null"]}


obj = {"type": "object"}
post = {
    "type": "object", "additionalProperties": False,
    "required": ["post_identity", "account_identity", "account_observations", "publication_metadata", "content_classification", "language_analysis", "hook_analysis",
                 "script_analysis", "caption_analysis", "visual_analysis", "communication_analysis", "engagement_observations", "performance_metrics",
                 "virality_analysis", "comparative_analysis", "sample_size", "evidence_strength", "confidence", "provenance", "missing_fields"],
    "properties": {
        "post_identity": {"type": "object", "required": ["post_id", "shortcode", "media_type", "authorization_type"],
                          "properties": {"post_id": {"type": "string", "pattern": "^post_[0-9a-f]{12}$"}, "shortcode": {"type": "string"}, "permalink": nullable("string"),
                                         "media_type": nullable("string"), "product_type": nullable("string"), "authorization_type": {"type": "string"}}},
        "account_identity": {"type": "object", "required": ["account_id", "username", "provider_category", "derived_content_category"],
                             "properties": {"account_id": {"type": "string", "pattern": "^acc_[0-9a-f]{12}$"}, "username": {"type": "string"}, "display_name": nullable("string"),
                                            "account_type": nullable("string"), "provider_category": nullable("string"), "provider_category_status": {"type": "string"},
                                            "derived_content_category": nullable("string"), "is_owner_account": {"type": "boolean"}}},
        "account_observations": {"type": "array", "items": {"type": "object", "required": ["observed_at", "followers", "following", "total_posts"],
                                                            "properties": {"observed_at": {"type": "string"}, "followers": nullable("integer"), "following": nullable("integer"), "total_posts": nullable("integer")}}},
        "publication_metadata": {"type": "object", "required": ["published_at", "duration_seconds", "language_detected"],
                                 "properties": {"published_at": nullable("string"), "weekday": nullable("string"), "hour_utc": nullable("integer"), "duration_seconds": nullable("number"),
                                                "language_detected": nullable("string")}},
        "content_classification": {"type": "object", "required": ["primary_topic", "taxonomy_version", "method", "evidence_strength", "confidence", "uncertainty"],
                                   "properties": {"primary_topic": {"type": "string"}, "primary_path": nullable("string"), "secondary_topics": {"type": "array", "items": {"type": "string"}},
                                                  "subtopics": {"type": "array", "items": {"type": "string"}}, "technical_terms": {"type": "array", "items": {"type": "string"}},
                                                  "keywords": {"type": "array", "items": {"type": "string"}}, "named_technical_concepts": {"type": "array", "items": {"type": "string"}},
                                                  "intended_audience": nullable("string"), "technical_complexity": nullable("string"), "educational_level": nullable("string"),
                                                  "content_purpose": nullable("string"), "taxonomy_version": {"type": "string"}, "method": {"type": "string"},
                                                  "evidence_strength": {"type": "string"}, "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                                                  "uncertainty": {"type": "number", "minimum": 0, "maximum": 1}}},
        "language_analysis": {"type": "object", "required": ["whisper_language", "script_detected"],
                              "properties": {"whisper_language": nullable("string"), "script_detected": {"type": "string"}, "caption_script": nullable("string"), "persian_support_note": {"type": "string"}}},
        "hook_analysis": {"type": "object", "required": ["primary_hook_type", "timing_available"],
                          "properties": {"primary_hook_type": {"type": "string"}, "secondary_hook_types": {"type": "array", "items": {"type": "string"}}, "confidence": {"type": "number"},
                                         "timing_available": {"type": "boolean"}, "hook_start_time_s": nullable("number"), "hook_duration_s": nullable("number")}},
        "script_analysis": {"type": "object", "required": ["available", "content_format"],
                            "properties": {"available": {"type": "boolean"}, "content_format": {"type": "string"}, "spoken_word_count": nullable("integer"), "speaking_rate_wps": nullable("number")}},
        "caption_analysis": {"type": "object", "required": ["available", "primary_cta"],
                             "properties": {"available": {"type": "boolean"}, "primary_cta": {"type": "string"}, "hashtag_count": nullable("integer")}},
        "visual_analysis": {"type": "object", "required": ["status"], "properties": {"status": {"type": "string", "enum": ["unavailable"]}}},
        "communication_analysis": {"type": "object", "required": ["available"], "properties": {"available": {"type": "boolean"}, "dominant_tone": {"type": "string"}}},
        "engagement_observations": {"type": "array", "items": {"type": "object", "required": ["observed_at", "views", "likes", "comments", "shares", "saves", "reach", "followers_at_observation"],
                                                               "properties": {"observed_at": {"type": "string"}, "views": nullable("integer"), "likes": nullable("integer"), "comments": nullable("integer"),
                                                                              "shares": {"type": "null"}, "saves": {"type": "null"}, "reach": {"type": "null"},
                                                                              "followers_at_observation": nullable("integer"), "source_job_id": {"type": "string"}}}},
        "performance_metrics": {"type": "object", "required": ["observation_count", "latest", "windows"], "properties": {"observation_count": {"type": "integer", "minimum": 0}}},
        "virality_analysis": {"type": "object", "required": ["virality_percentile", "virality_rank", "performance_tier", "comparison_group", "group_size", "note"],
                              "properties": {"virality_percentile": {"type": ["number", "null"], "minimum": 0, "maximum": 100}, "virality_rank": nullable("integer"),
                                             "performance_tier": {"type": ["string", "null"], "enum": ["top", "middle", "low", None]}, "comparison_group": nullable("string"),
                                             "group_size": nullable("integer"), "relative_account_performance": nullable("number"), "note": nullable("string")}},
        "comparative_analysis": obj,
        "sample_size": {"type": "object", "required": ["observations", "unique_posts"], "properties": {"observations": {"type": "integer", "minimum": 0}, "unique_posts": {"type": "integer", "minimum": 1}}},
        "evidence_strength": {"type": "string", "enum": ["none", "weak", "moderate", "strong", "insufficient"]},
        "confidence": {"type": "object", "required": ["classification", "ranking"]},
        "provenance": {"type": "object", "required": ["metadata_provider", "authorization_type", "first_observed_at", "last_observed_at", "analysis_version", "retention_note"]},
        "missing_fields": {"type": "array", "items": {"type": "string"}}}}


def mode(extra_req, extra_props):
    return {"type": "object", "required": TOP + extra_req, "properties": {
        "schema_version": {"type": "string", "enum": ["6.0"]}, "export_id": {"type": "string", "pattern": "^[0-9a-f]{16}$"},
        "export_mode": {"type": "string", "enum": ["single_post", "batch", "profile", "master"]}, "generated_at": {"type": "string"},
        "source_build": {"type": "object", "required": ["backend_version", "store_version", "analysis_version"]}, "filters": obj,
        "dataset_summary": {"type": "object", "required": ["unique_posts", "metric_observations", "accounts"],
                            "properties": {"unique_posts": {"type": "integer", "minimum": 0}, "metric_observations": {"type": "integer", "minimum": 0}, "accounts": {"type": "integer", "minimum": 0},
                                           "research_records_included": {"type": "boolean"}}},
        "content_patterns": obj, "trend_analysis": obj, "brand_strategy": obj, "recommendations": obj, "learning_status": obj,
        "sample_size": {"type": "object", "required": ["unique_posts", "observations"]}, "evidence_strength": {"type": "string"}, "confidence": obj,
        "provenance": {"type": "object", "required": ["collected_by", "authorized_vs_research", "notes"]},
        "missing_fields": {"type": "array", "items": {"type": "string"}}, "limitations": {"type": "array", "items": {"type": "string"}}, **extra_props}}


schema = {
    "$id": "stot-ilie-content-intelligence-export/6.0", "title": "SToT ILIE content intelligence export 6.0",
    "description": "Admin-only. Authorized account analytics only (Business Discovery / own connected account). Anonymous consent-based research records are never included and never linked to accounts. Unavailable values are null and listed in missing_fields. Relation to schema 5.0: see docs/ILIE_SCHEMA_MIGRATION.md.",
    "$defs": {"post_record": post},
    "modes": {
        "single_post": mode(["post"], {"post": {"$ref": "#/$defs/post_record"}}),
        "batch": mode(["batch", "posts"], {"batch": {"type": "object", "required": ["job_id", "requested_count", "processed_count", "skipped_count", "unique_post_count"],
                                                     "properties": {"job_id": {"type": "string"}, "requested_count": nullable("integer"), "processed_count": {"type": "integer"},
                                                                    "skipped_count": {"type": "integer"}, "unique_post_count": {"type": "integer"}}},
                                      "posts": {"type": "array", "items": {"$ref": "#/$defs/post_record"}}}),
        "profile": mode(["account", "posts", "coverage"], {"account": obj, "coverage": {"type": "object", "required": ["analyzed_posts", "statement"]},
                                                           "posts": {"type": "array", "items": {"$ref": "#/$defs/post_record"}}}),
        "master": mode(["accounts", "posts"], {"accounts": {"type": "array", "items": obj}, "posts": {"type": "array", "items": {"$ref": "#/$defs/post_record"}}})}}

if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "schemas" / "ilie_export_schema_v6.json"
    out.write_text(json.dumps(schema, indent=1), encoding="utf-8")
    print(out, len(json.dumps(schema)))
