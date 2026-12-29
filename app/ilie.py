"""InstaTranscribe Link Intelligence Engine."""
import re
from urllib.parse import urlsplit
from datetime import datetime, timezone, date
import math

from .instagram import classify

SCHEMA_VERSION = "1.0"

TOPICS = {
    "Technology": (
        "esp32", "esp-now", "wifi", "wi-fi", "software",
        "python", "arduino", "robot", "artificial intelligence", "ai", "esp32-s3", "microphone", "mic", "speaker", "screen", "هوش مصنوعی", "ربات"
    ),
    "Engineering": (
        "compressor", "hvac", "refrigeration",
        "motor", "electrical", "engineering", "servo", "servos", "3d printing", "electronics", "embedded systems", "مهندسی"
    ),
    "Robotics": ("robot", "robotics", "servo", "servos", "ربات"),
    "Education": (
        "tutorial", "lesson", "learning", "education"
    ),
    "Business": (
        "business", "marketing", "startup", "investment"
    ),
    "Travel": (
        "travel", "hotel", "flight", "tourism"
    ),
    "Cooking": (
        "cooking", "recipe", "ingredients", "kitchen"
    ),
    "Sports": (
        "football", "basketball", "tennis", "soccer"
    )
}


def analyze_link(raw):
    link = classify(raw)
    path = urlsplit(link.url).path
    kind = path.strip("/").split("/")[0]

    return {
        "schema_version": SCHEMA_VERSION,
        "engine": "ILIE",
        "platform": "instagram",
        "source_type": link.kind,
        "content_type": (
            "profile" if link.kind == "profile"
            else "reel" if kind == "reel"
            else "share" if kind == "share"
            else "video" if kind == "tv"
            else "post"
        ),
        "normalized_url": link.url,
        "access_status": "not_checked"
    }


def analyze_text(text):
    text = (text or "")[:50000].casefold()
    # Normalize common spoken spellings without changing the saved transcript.
    text = re.sub(r"\besp[ -]?32[ -]?s3\b", "esp32-s3", text)
    text = re.sub(r"\b3[ -]?d[ -]print(?:ed|ing|er|ers)?\b", "3d printing", text)
    scores = []
    keywords = set()

    for topic, terms in TOPICS.items():
        hits = [
            term for term in terms
            if re.search(
                r"(?<!\w)" + re.escape(term) + r"(?!\w)",
                text
            )
        ]
        if hits:
            scores.append((topic, len(hits)))
            keywords.update(hits)

    scores.sort(key=lambda item: (-item[1], item[0]))

    return {
        "schema_version": SCHEMA_VERSION,
        "engine": "ILIE",
        "method": "local_rule_based",
        "topics": [topic for topic, score in scores[:3]],
        "keywords": sorted(keywords)[:30]
    }



def publication_from_info(info):
    """Report source-supplied dates; never invent a time from date-only metadata."""
    stamp = info.get("timestamp")
    when = None
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool) and math.isfinite(stamp):
        try:
            when = datetime.fromtimestamp(stamp, timezone.utc)
        except (ValueError, OverflowError, OSError):
            pass
    day = None
    raw = info.get("upload_date")
    if isinstance(raw, str) and re.fullmatch(r"[0-9]{8}", raw):
        try:
            day = datetime.strptime(raw, "%Y%m%d").date().isoformat()
        except ValueError:
            pass
    return {"published_at": when.isoformat().replace("+00:00", "Z") if when else None,
            "published_date": when.date().isoformat() if when else day}


def publication_record(entry):
    link = analyze_link(entry.url)
    if link["source_type"] != "post" or link["content_type"] == "share":
        return None
    when = None
    if entry.timestamp:
        try:
            parsed = datetime.fromisoformat(entry.timestamp.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                when = parsed.astimezone(timezone.utc)
        except (ValueError, TypeError):
            pass
    day = getattr(entry, "publication_date", None)
    if day:
        try:
            day = date.fromisoformat(day).isoformat()
        except (ValueError, TypeError):
            day = None
    return {"schema_version": SCHEMA_VERSION, "engine": "ILIE",
            "url": link["normalized_url"], "video_id": link["normalized_url"].rstrip("/").split("/")[-1],
            "content_type": link["content_type"],
            "published_at": when.isoformat().replace("+00:00", "Z") if when else None,
            "published_date": when.date().isoformat() if when else day,
            "publication_date_source": (getattr(entry, "publication_date_source", None) or "profile_metadata") if when or day else None}
