"""ILIE JSON v4 builder (schema 4.0).

Produces a per-video record for the user's OWN, explicitly authorized data (connected Instagram
account). It is returned to that user only: nothing here writes to the research archive, and
the consented research collection (app/research.py) is unchanged.

Rules: values Meta does not provide are null and listed in data_quality.missing_fields; nothing
is estimated or invented. The `analysis` block is RULE-BASED (word frequency, regexes and small
keyword lists), never AI-generated, and says so in data_quality.analysis_method."""
from __future__ import annotations

import json
import re
from collections import Counter

SCHEMA_VERSION = "4.0"
HASHTAG = re.compile(r"#(\w+)", re.UNICODE)
MENTION = re.compile(r"@([A-Za-z0-9._]{1,30})")
WORD = re.compile(r"[^\W\d_]{3,}", re.UNICODE)
SENTENCE = re.compile(r"(?<=[.!?؟])\s+")
STOP = set("""the and for that this with you your are was were have has had not but from they them their what when
which will would can could about into out just like get got all any one our its there here then than also more
most very really been being how why who whom said say says""".split())
CTA_PATTERNS = [r"\bfollow\b", r"\blink in (?:my )?bio\b", r"\bsubscribe\b", r"\bcomment\b", r"\bshare\b",
                r"\bsave this\b", r"\bdm me\b", r"\bsign up\b", r"\bclick\b", r"\bbuy\b", r"\bgo to\b", r"\bvisit\b"]
SECTORS = {
    "technology": {"software", "app", "tech", "code", "startup", "data", "cloud", "device", "technology"},
    "business": {"business", "marketing", "sales", "brand", "customer", "client", "revenue", "profit", "entrepreneur"},
    "finance": {"money", "invest", "investing", "stock", "crypto", "finance", "budget", "savings", "trading"},
    "health": {"health", "fitness", "workout", "diet", "nutrition", "wellness", "doctor", "sleep"},
    "education": {"learn", "learning", "course", "teach", "student", "study", "education", "lesson"},
    "food": {"recipe", "cooking", "food", "restaurant", "chef", "meal", "kitchen"},
    "travel": {"travel", "trip", "hotel", "flight", "tour", "destination", "vacation"},
    "fashion_beauty": {"fashion", "style", "beauty", "makeup", "skincare", "outfit"},
    "entertainment": {"music", "movie", "film", "game", "gaming", "show", "comedy"},
}


def _extract_tags(caption: str | None) -> tuple[list[str], list[str]]:
    if not caption:
        return [], []
    return (list(dict.fromkeys(h.lower() for h in HASHTAG.findall(caption))),
            list(dict.fromkeys(m.lower() for m in MENTION.findall(caption))))


def rule_based_analysis(text: str) -> dict:
    """Extractive, deterministic analysis. Empty text gives all-null results."""
    text = (text or "").strip()
    if not text:
        return {"summary": None, "main_topics": [], "keywords": [], "business_sectors": [],
                "target_audience": None, "hook_first_3s": None, "call_to_action": None}
    words = [w.lower() for w in WORD.findall(text)]
    counts = Counter(w for w in words if w not in STOP)
    keywords = [w for w, _ in counts.most_common(8)]
    sentences = [s.strip() for s in SENTENCE.split(text) if s.strip()]
    sectors = [name for name, vocab in SECTORS.items() if len(vocab & set(words)) >= 2]
    cta = None
    for s in sentences:
        if any(re.search(p, s.lower()) for p in CTA_PATTERNS):
            cta = s[:200]
            break
    return {
        "summary": " ".join(sentences[:2])[:400] or None,           # extractive: the first two sentences
        "main_topics": keywords[:3],
        "keywords": keywords,
        "business_sectors": sectors,
        "target_audience": None,                                    # not derivable by rules; never guessed
        # No word timestamps are stored, so the first ~3 seconds are approximated by the first 8 words.
        "hook_first_3s": " ".join(text.split()[:8]),
        "call_to_action": cta,
    }


def build(*, platform="instagram", url, shortcode, collected_at, authorization_type, media_type, caption, published_at, duration_seconds,
          language, account: dict | None, engagement: dict | None, transcript_text, model, processing_seconds,
          outcome, metadata_provider) -> dict:
    hashtags, mentions = _extract_tags(caption)
    account = account or {}
    engagement = engagement or {}
    doc = {
        "schema_version": SCHEMA_VERSION,
        "engine": "ILIE",
        "platform": platform,
        "source": {"url": url, "shortcode": shortcode, "collected_at": collected_at,
                   "authorization_type": authorization_type},
        "metadata": {"media_type": media_type, "caption": caption, "hashtags": hashtags, "mentions": mentions,
                     "published_at": published_at, "duration_seconds": duration_seconds, "language": language},
        "account": {k: account.get(k) for k in ("creator_username", "creator_id", "display_name",
                                                "followers_count", "following_count", "posts_count")},
        "engagement": {"views": engagement.get("views"), "likes": engagement.get("likes"),
                       "comments": engagement.get("comments"), "snapshot_at": engagement.get("snapshot_at")},
        "transcript": {"source": "speech_to_text", "model": model or "base", "text": transcript_text},
        "analysis": rule_based_analysis(transcript_text or ""),
        "performance": {"processing_seconds": processing_seconds, "outcome": outcome},
        "data_quality": {"metadata_provider": metadata_provider,
                         "analysis_method": "rule_based" if transcript_text else None,
                         "missing_fields": []},
    }
    doc["data_quality"]["missing_fields"] = _missing(doc)
    return doc


def _missing(doc: dict) -> list[str]:
    out = []
    for section in ("source", "metadata", "account", "engagement", "analysis"):
        for k, v in doc[section].items():
            if v is None:
                out.append(f"{section}.{k}")
    if doc["transcript"]["text"] is None:
        out.append("transcript.text")
    return out


def dumps(doc: dict) -> str:
    return json.dumps(doc, ensure_ascii=False, indent=2)
