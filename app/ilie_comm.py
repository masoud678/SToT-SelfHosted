"""ILIE communication analysis: content-level emotional tone and rhetorical techniques from the transcript (rule-based).

It describes what the CONTENT expresses. It never claims to know viewers' emotions or private psychological states."""
from __future__ import annotations

import re

from . import ilie_text as T

COMM_VERSION = "comm-1.0"
TONES = {
    "Curiosity": r"\b(wonder|curious|secret|mystery|what if|how come|why does)\b|کنجکاو|راز|معما|چرا",
    "Surprise": r"\b(surpris|shock|unbelievable|wow|unexpected|insane|didn'?t expect)\b|شگفت|شوکه|باور نکردنی|غیرمنتظره",
    "Inspiration": r"\b(inspir|dream|believe in|possible|never give up|achieve)\b|الهام|رویا|ممکن است|هرگز تسلیم",
    "Humor": r"\b(funny|lol|joke|hilarious|haha|silly)\b|خنده|شوخی|طنز",
    "Urgency": r"\b(now|immediately|right away|before it'?s too late|don'?t wait|urgent|today)\b|همین الان|فوری|دیر نشده",
    "Educational interest": r"\b(learn|understand|explain|lesson|how it works|concept|knowledge)\b|یاد بگیر|بفهم|توضیح|مفهوم|آموزش",
    "Problem awareness": r"\b(problem|issue|struggle|pain|frustrat|broken|fails?)\b|مشکل|خراب|دردسر",
    "Hope": r"\b(hope|better future|improve|get better|solution|possible)\b|امید|بهتر می ?شود|راه حل",
    "Achievement": r"\b(achiev|accomplish|milestone|proud|won|success|finished|built)\b|دستاورد|موفق|افتخار|ساختم",
    "Discovery": r"\b(discover|found|new|reveal|uncover|breakthrough|first time)\b|کشف|پیدا کردم|جدید|اولین بار",
    "Uncertainty": r"\b(maybe|perhaps|not sure|might|uncertain|we don'?t know|unclear)\b|شاید|مطمئن نیستم|نامشخص|ممکن است",
    "Challenge": r"\b(challenge|hard|difficult|tough|impossible|push|limit)\b|چالش|سخت|دشوار|غیرممکن",
}
RHETORIC = {
    "Contrast": r"\b(but|however|instead|unlike|while|on the other hand|rather than)\b|اما|ولی|در عوض|برخلاف",
    "Analogy": r"\b(like a|imagine|think of|as if|similar to|it'?s like)\b|مثل|تصور کن|فرض کنید|مانند",
    "Simplification": r"\b(simply|in simple terms|basically|just means|to put it simply|in other words)\b|به زبان ساده|ساده بگویم|یعنی",
    "Repetition": None,                                   # computed from repeated phrases
    "Question and answer": None,                          # computed from a question followed by an answer sentence
    "Evidence-based explanation": r"\b(study|studies|data|measured|research|according to|results?)\b|مطالعه|داده|پژوهش|نتایج",
    "Numerical examples": r"\b\d[\d.,]*\s?(%|percent|times|x|kg|hz|v|w|psi|bar|degrees|درصد|برابر|درجه)|\b(for example|for instance) \d|برای مثال \d",
    "Myth correction": r"\b(myth|misconception|not true|people think|actually|wrong)\b|افسانه|باور غلط|درست نیست|اشتباه",
    "Future prediction": r"\b(will|going to|in the future|by 20\d\d|soon|next year|predict)\b|آینده|پیش ?بینی|به زودی|خواهد",
    "Before-and-after comparison": r"\b(before|after|used to|now|compared to (before|then))\b|قبل|بعد|قبلا|حالا",
}
_TONE = {k: re.compile(v, re.I) for k, v in TONES.items()}
_RH = {k: re.compile(v, re.I) for k, v in RHETORIC.items() if v}


def analyze_communication(text: str | None) -> dict:
    out = {"comm_version": COMM_VERSION, "available": False, "tones": [], "dominant_tone": "Neutral explanation", "tone_scores": {},
           "rhetorical_techniques": [], "scope": "content-level characteristics only; no claim about viewers' actual emotions",
           "method": "rule_based_lexicon", "notes": []}
    words = T.tokens(text)
    if len(words) < 8:
        out["notes"].append("too little text")
        return out
    t = T.normalize(text)
    scores = {k: len(rx.findall(t)) for k, rx in _TONE.items()}
    per100 = {k: round(100 * v / len(words), 2) for k, v in scores.items() if v}
    ranked = sorted(per100.items(), key=lambda kv: -kv[1])
    out.update(available=True, tone_scores=per100, tones=[k for k, v in ranked if v >= 0.5][:4])
    out["dominant_tone"] = ranked[0][0] if ranked and ranked[0][1] >= 0.8 else "Neutral explanation"
    techs = [k for k, rx in _RH.items() if rx.search(t)]
    sents = T.sentences(text)
    if any(re.search(r"[?؟]", s) and i + 1 < len(sents) and len(sents[i + 1].split()) >= 5 for i, s in enumerate(sents)):
        techs.append("Question and answer")
    grams = T.ngrams([w for w in T.tokens(text)], 3)
    if any(c >= 3 for c in __import__("collections").Counter(g for g in grams if not all(T.is_stop(x) for x in g.split())).values()):
        techs.append("Repetition")
    out["rhetorical_techniques"] = sorted(set(techs))
    return out
