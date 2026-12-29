"""ILIE caption and call-to-action analysis. Only features are returned/stored, never the caption text.

Instagram does not provide saves, shares or reach through Business Discovery, so none are inferred here."""
from __future__ import annotations

import re

from . import ilie_taxonomy, ilie_text as T

CAPTION_VERSION = "caption-1.0"
CTA_TYPES = {
    "Follow": r"\b(follow( me| us| for)?|follow @)\b|دنبال کن|فالو",
    "Comment": r"\b(comment|let me know in the comments|tell me below|drop a)\b|کامنت|نظر بده|زیر همین پست",
    "Share": r"\b(share (this|it|with)|send this to|tag a friend|tag someone)\b|به اشتراک بگذار|برای دوستت بفرست",
    "Save": r"\b(save (this|it|for later)|bookmark)\b|ذخیره کن|سیو کن",
    "Visit profile": r"\b(check (out )?my (profile|page)|visit (my )?profile|more on my (profile|page))\b|پروفایل|صفحه من",
    "Visit website": r"\b(link in (my )?bio|visit (our|my) (site|website)|go to [a-z0-9.-]+\.[a-z]{2,}|www\.)|لینک (در )?بیو|وب ?سایت",
    "Ask a question": r"\b(what do you think|which (one|do you)|have you (ever|tried)|do you)\b[^.!]*\?|نظر شما چیست|شما چه فکر می ?کنید|[^.]*؟$",
    "Join a discussion": r"\b(join the (discussion|conversation)|let'?s discuss|debate|share your (thoughts|experience))\b|بحث کنیم|تجربه خود را|نظرت را بگو",
    "Download resource": r"\b(download|free (guide|pdf|template|checklist)|grab (the|my)|get the (guide|pdf))\b|دانلود|رایگان",
    "Watch additional content": r"\b(watch (part|the next|more)|part (2|two)|next video|full (video|episode)|on youtube|stay tuned)\b|قسمت (بعد|دوم)|ویدیوی بعدی|کامل را ببین",
}
_CTA = {k: re.compile(v, re.I | re.M) for k, v in CTA_TYPES.items()}
HASHTAG = re.compile(r"#([^\s#]+)", re.UNICODE)
_STORY = re.compile(r"\b(i remember|one day|story|years? ago|when i|my journey|we started)\b|یادمه|داستان|روزی|سال پیش", re.I)
_EDU = re.compile(r"\b(learn|how to|explained|guide|tips?|tutorial|why|step|lesson|understand)\b|آموزش|یاد بگیر|چطور|نکته|درس", re.I)


def cta_types(text: str | None) -> list[dict]:
    t = T.normalize(text)
    out = []
    for k, rx in _CTA.items():
        m = rx.search(t)
        if m:
            out.append({"type": k, "relative_position": round(m.start() / max(1, len(t)), 2)})
    return out


def analyze_caption(caption: str | None) -> dict:
    out = {"caption_version": CAPTION_VERSION, "available": False, "length_chars": None, "word_count": None, "sentence_count": None,
           "paragraph_count": None, "question_count": None, "hashtag_count": None, "hashtag_categories": [], "technical_keywords": [],
           "opening_structure": None, "educational_intent": None, "storytelling": None, "complexity": None, "cta_types": [],
           "cta_position": None, "primary_cta": "Unknown", "notes": []}
    if caption is None:
        out["notes"].append("caption not provided by the source")
        return out
    if not caption.strip():
        out.update(available=True, length_chars=0, word_count=0, primary_cta="No CTA")
        return out
    tags = HASHTAG.findall(caption)
    body = HASHTAG.sub(" ", caption)
    words = T.tokens(body)
    sents = T.sentences(body)
    first = (sents[0] if sents else body).strip()
    out.update(available=True, length_chars=len(caption), word_count=len(words), sentence_count=len(sents),
               paragraph_count=len([p for p in re.split(r"\n\s*\n|\n", caption) if p.strip()]),
               question_count=len(re.findall(r"[?؟]", caption)), hashtag_count=len(tags))
    cats = set()
    for tag in tags:
        c = ilie_taxonomy.term_category(tag)
        if c:
            cats.add(c)
    out["hashtag_categories"] = sorted(cats)
    cl = ilie_taxonomy.classify(body, raw_text=body)
    out["technical_keywords"] = cl["technical_terms"][:12]
    out["opening_structure"] = {"first_sentence_words": len(first.split()),
                                "type": "question" if re.search(r"[?؟]", first) else "exclamation" if "!" in first else "statement",
                                "starts_with_emoji": bool(re.match(r"\W", first[:1])) and not first[:1].isalnum()}
    out["educational_intent"] = bool(_EDU.search(body))
    out["storytelling"] = bool(_STORY.search(body))
    awl = sum(len(w) for w in words) / max(1, len(words))
    score = (len(words) / max(1, len(sents))) / 12 + awl / 6
    out["complexity"] = "low" if score < 1.3 else "medium" if score < 1.9 else "high"
    ctas = cta_types(body)
    out["cta_types"] = ctas
    if ctas:
        out["primary_cta"] = ctas[0]["type"]
        pos = ctas[0]["relative_position"]
        out["cta_position"] = "start" if pos < 0.33 else "middle" if pos < 0.66 else "end"
    else:
        out["primary_cta"] = "No CTA"
    return out
