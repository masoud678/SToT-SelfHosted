"""ILIE script and storytelling analysis: structure, pacing, density and content format from the transcript (rule-based).

Without segment timestamps, positions are RELATIVE (share of the spoken words). Seconds are provided only as estimates
(relative position x video duration) and are flagged `estimated`. The transcript is analysed in memory; only features are
returned/stored, never the passage text."""
from __future__ import annotations

import re
from collections import Counter

from . import ilie_taxonomy, ilie_text as T

SCRIPT_VERSION = "script-1.0"

COMPONENT_CUES = {
    "context_introduction": r"\b(today|in this video|let'?s talk|let me explain|i want to (talk|show|explain)|we'?re going to|welcome)\b|امروز|در این ویدیو|می ?خواهم (توضیح|نشان)",
    "problem_statement": r"\b(problem|issue|struggle|struggling|doesn'?t work|isn'?t working|broken|fails?|why (does|is|do))\b|مشکل|خراب|کار نمی ?کند",
    "information_gap": r"\b(but (why|how)|here'?s the (catch|thing)|the question is|nobody knows|what if|wait)\b|اما چرا|سوال این است|چه می ?شود اگر",
    "explanation": r"\b(because|which means|that means|this is (how|why)|so (the|that)|works by|in other words|the reason)\b|چون|یعنی|به همین دلیل|دلیلش",
    "evidence": r"\b(study|studies|research|data|measured|tested|according to|percent|results? (show|showed)|paper|experiment|\d+ ?%)\b|مطالعه|پژوهش|داده|اندازه ?گیری|نتایج|درصد",
    "demonstration": r"\b(watch|look at|as you can see|let me show|now i|here i|you can see|on screen)\b|ببین|نگاه کن|همان ?طور که می ?بینید|نشان می ?دهم",
    "example": r"\b(for example|for instance|say you|let'?s say|such as|like when)\b|برای مثال|مثلا|فرض کن",
    "analogy": r"\b(like a|imagine|think of|as if|similar to|it'?s like)\b|مثل|تصور کن|فرض کنید",
    "story_development": r"\b(one day|i remember|when i|then i|years? ago|yesterday|story)\b|یک روز|یادم|سال (پیش|قبل)|داستان",
    "turning_point": r"\b(but then|suddenly|until|that'?s when|plot twist|turned out)\b|ناگهان|اما بعد|تا اینکه|معلوم شد",
    "resolution": r"\b(so (we|i|the)|finally|in the end|the result|turns out|that solved|it worked)\b|در نهایت|نتیجه|حل شد|جواب داد",
    "conclusion": r"\b(in summary|to sum up|so remember|the takeaway|that'?s (it|all)|in conclusion|bottom line)\b|خلاصه|نتیجه می ?گیریم|یادتان باشد|همین",
    "call_to_action": r"\b(follow|subscribe|comment|share|save this|link in (my )?bio|dm me|sign up|check out|visit|download)\b|دنبال کن|فالو|کامنت|اشتراک|ذخیره|لینک|دانلود",
}
FORMAT_CUES = {
    "Educational explanation": r"\b(because|means|explained|how it works|the reason|understand|concept)\b|توضیح|یعنی|چطور کار|مفهوم",
    "Tutorial": r"\b(step (one|1|two|2)|first,|then you|how to|let me show you how|follow along|next,)\b|مرحله|قدم|اول |بعد |آموزش",
    "Scientific demonstration": r"\b(demonstrat|you can see|measure|reading|the (gauge|meter|scope)|observe)\b|مشاهده|اندازه|نشان می ?دهد",
    "Experiment": r"\b(i tested|we tested|experiment|i tried|trial|i built|the result was|control group)\b|آزمایش|تست کردم|امتحان کردم",
    "Technical comparison": r"\b(vs\.?|versus|compared (to|with)|better than|difference between|pros and cons|benchmark)\b|در مقابل|مقایسه|تفاوت|بهتر از",
    "Product demonstration": r"\b(this (product|device|unit|board|gadget)|unboxing|review|features|price|buy|order)\b|محصول|دستگاه|بررسی|قیمت|خرید",
    "Research announcement": r"\b(new (paper|study|research)|researchers|published|preprint|arxiv|peer reviewed)\b|مقاله جدید|پژوهشگران|منتشر",
    "News analysis": r"\b(breaking|announced|just released|news|reported|launch(ed)?|this week)\b|خبر|اعلام کرد|منتشر شد|این هفته",
    "Opinion": r"\b(i think|in my opinion|i believe|unpopular|hot take|my take)\b|به نظر من|فکر می ?کنم|عقیده",
    "Storytelling": r"\b(one day|i remember|story|years? ago|when i was|then suddenly)\b|یک روز|یادمه|داستان|سال پیش",
    "Interview": r"\b(interview|asked me|guest|my guest|tell us|can you tell)\b|مصاحبه|مهمان|پرسید",
    "Case study": r"\b(case study|client|customer|we helped|real world|project|deployment)\b|مطالعه موردی|پروژه|مشتری",
    "Myth debunking": r"\b(myth|misconception|not true|actually|people think|debunk|wrong)\b|افسانه|باور غلط|درست نیست|اشتباه",
    "Problem-solving": r"\b(fix|solve|troubleshoot|diagnos|root cause|problem|solution)\b|عیب ?یابی|حل|مشکل|راه حل",
    "Motivation": r"\b(never give up|discipline|mindset|success|hustle|your goals|believe in yourself)\b|انگیزه|موفقیت|نظم|هرگز تسلیم",
    "Entertainment": r"\b(funny|lol|prank|joke|hilarious|comedy|skit)\b|خنده|شوخی|کمدی",
}
_COMPILED = {k: re.compile(v, re.I) for k, v in COMPONENT_CUES.items()}
_FORMAT = {k: re.compile(v, re.I) for k, v in FORMAT_CUES.items()}


def _ideas(sents: list[list[str]]) -> int:
    seen: list[set] = []
    for toks in sents:
        s = set(toks)
        if len(s) < 2:
            continue
        if all(len(s & p) / max(1, len(s | p)) < 0.35 for p in seen):
            seen.append(s)
    return len(seen)


def _band(v, cuts, names):
    for c, n in zip(cuts, names):
        if v < c:
            return n
    return names[-1]


def analyze_script(text: str | None, duration_s: float | None = None) -> dict:
    out = {"script_version": SCRIPT_VERSION, "available": False, "duration_s": round(duration_s, 1) if duration_s else None,
           "spoken_word_count": None, "speaking_rate_wps": None, "sentence_count": None, "avg_sentence_words": None,
           "information_density": None, "distinct_ideas": None, "technical_terminology_density": None, "question_frequency": None,
           "explanation_complexity": None, "components": {}, "structure_signature": None, "narrative_structure": None,
           "educational_structure": None, "time_to_first_substantive_point": None, "time_to_conclusion": None, "cta_timing": None,
           "content_format": "Unknown", "format_confidence": 0.0, "format_secondary": [], "timing_basis": "relative_position_by_words",
           "notes": ["Positions are relative (share of spoken words); seconds are estimates, because SToT stores no segment timestamps."]}
    words = (text or "").split()
    if len(words) < 8:
        out["notes"].append("too little text for script analysis")
        return out
    sents = T.sentences(text)
    stoks = [T.content_tokens(s) for s in sents]
    ctoks = [w for t in stoks for w in t]
    out.update(available=True, spoken_word_count=len(words), sentence_count=len(sents),
               avg_sentence_words=round(len(words) / len(sents), 1))
    if duration_s and duration_s > 0:
        out["speaking_rate_wps"] = round(len(words) / duration_s, 2)
    out["information_density"] = round(100 * len(set(ctoks)) / max(1, len(words)), 1)         # distinct content words per 100 words
    out["distinct_ideas"] = _ideas(stoks)
    idx, _ = ilie_taxonomy._index()
    nt = T.tokens(text)
    hits = sum(1 for w in nt if w in idx) + sum(1 for g in T.ngrams(nt, 2) if g in idx)
    out["technical_terminology_density"] = round(100 * hits / len(words), 1)
    qn = len(re.findall(r"[?؟]", text))
    out["question_frequency"] = {"questions": qn, "per_100_words": round(100 * qn / len(words), 2)}
    awl = sum(len(w) for w in ctoks) / max(1, len(ctoks))
    score = out["avg_sentence_words"] / 10 + awl / 6 + out["technical_terminology_density"] / 10
    out["explanation_complexity"] = _band(score, (1.6, 2.6), ("low", "medium", "high"))
    comp: dict[str, dict] = {}
    n = len(sents)
    hook_present = n > 0
    comp["opening_hook"] = {"present": hook_present, "relative_position": 0.0}
    for name, rx in _COMPILED.items():
        pos = [i for i, s in enumerate(sents) if rx.search(T.normalize(s))]
        if pos:
            comp[name] = {"present": True, "relative_position": round(pos[0] / n, 2), "occurrences": len(pos),
                          "estimated_seconds": round(pos[0] / n * duration_s, 1) if duration_s else None, "estimated": True}
    out["components"] = comp
    order = sorted(((v["relative_position"], k) for k, v in comp.items() if k != "opening_hook"))
    seq = ["hook"] + [k for _, k in order]
    out["structure_signature"] = ">".join(dict.fromkeys(seq))
    story = all(k in comp for k in ("story_development", "turning_point")) or ("story_development" in comp and "resolution" in comp)
    ps = "problem_statement" in comp and ("resolution" in comp or "explanation" in comp)
    out["narrative_structure"] = "story arc" if story else "problem then solution" if ps else "explanatory" if "explanation" in comp else "unstructured"
    out["educational_structure"] = bool("context_introduction" in comp and "explanation" in comp and any(k in comp for k in ("example", "evidence", "demonstration")))
    first_sub = [comp[k]["relative_position"] for k in ("problem_statement", "explanation", "evidence", "demonstration") if k in comp]
    if first_sub:
        r = min(first_sub)
        out["time_to_first_substantive_point"] = {"relative_position": r, "estimated_seconds": round(r * duration_s, 1) if duration_s else None, "estimated": True}
    for key, comp_name in (("time_to_conclusion", "conclusion"), ("cta_timing", "call_to_action")):
        if comp_name in comp:
            out[key] = {"relative_position": comp[comp_name]["relative_position"], "estimated_seconds": comp[comp_name]["estimated_seconds"], "estimated": True}
    fs = {k: len(rx.findall(T.normalize(text))) for k, rx in _FORMAT.items()}
    ranked = sorted(((k, v) for k, v in fs.items() if v), key=lambda kv: -kv[1])
    if ranked and ranked[0][1] >= 2:
        top = ranked[0][1]
        out["content_format"] = ranked[0][0]
        out["format_secondary"] = [k for k, v in ranked[1:3] if v >= max(2, 0.5 * top)]
        out["format_confidence"] = round(min(0.9, 0.35 + 0.1 * top + 0.2 * (top - (ranked[1][1] if len(ranked) > 1 else 0)) / top), 2)
    else:
        out["notes"].append("no format cue reached the threshold; format is Unknown")
    return out
