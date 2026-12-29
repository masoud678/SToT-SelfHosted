"""ILIE hook intelligence: classifies how a video opens, from the transcript text only (rule-based, English + Persian).

No segment timestamps are stored by SToT, so hook start/duration are reported as unavailable. Opening windows (1/3/5/10 s)
can only be ESTIMATED from the video's own mean speaking rate (words / duration) and are labelled as estimates. The text of
the opening is analysed in memory; only abstract features (types, pattern signature, flags) are returned/stored."""
from __future__ import annotations

import re

from . import ilie_text as T

HOOK_VERSION = "hook-1.0"
HOOK_TYPES = ["Curiosity gap", "Question", "Surprising fact", "Contrarian statement", "Problem-solution", "Demonstration",
              "Before-and-after", "Storytelling", "Prediction", "Challenge", "Comparison", "Authority", "Direct benefit",
              "Mistake identification", "Common misconception", "Warning", "Experiment", "Discovery", "Mystery",
              "Emotional appeal", "No clear hook", "Unknown"]
WINDOWS_S = (1, 3, 5, 10)
MAX_OPENING_WORDS = 40

_P = {  # type -> [(regex, weight)] (English and normalized Persian together)
    "Curiosity gap": [(r"\b(secret|hidden|nobody (tells|talks)|no one (tells|talks)|what happens (when|if|next)|you (won't|will not|wouldn't) believe|here'?s why|the (real )?reason|the truth about|what they (don'?t|do not)|this one thing|wait (for|until)|you need to see)\b", 1.6),
                      (r"(راز|هیچ ?کس نمی ?(گوید|گه)|حقیقت (درباره|پشت)|دلیلش|باور نمی ?کنی|صبر کن|چه اتفاقی)", 1.6)],
    "Question": [(r"^\s*(what|why|how|when|where|who|which|do|does|did|can|could|should|would|will|is|are|have|has|ever)\b[^.!]{4,}\?", 2.2),
                 (r"\?", 1.0), (r"^\s*(آیا|چرا|چطور|چگونه|کی|کجا|چه|کدام)\b", 2.0), (r"؟", 1.0),
                 (r"\b(ever wonder|have you ever|do you know)\b", 1.6)],
    "Surprising fact": [(r"\b(did you know|fun fact|believe it or not|turns out|it turns out|only \d+|\d+ ?(%|percent|times)|\d+x\b|actually)\b", 1.6),
                        (r"(می ?دانستی|می ?دانید|جالبه|واقعیت جالب|درصد|برابر)", 1.6)],
    "Contrarian statement": [(r"\b(stop|forget|never|don'?t|is (wrong|overrated|dead)|are (wrong|overrated)|everyone is wrong|unpopular opinion|not what you think|you'?re doing it wrong)\b", 1.4),
                             (r"(فراموش کن|دست نگه دار|اشتباه است|نظر غیر محبوب|برعکس)", 1.4)],
    "Problem-solution": [(r"\b(struggling with|tired of|problem|fix|solve|solution|if your [^.]{2,30} (is|isn'?t|won'?t|doesn'?t)|how to (fix|solve|stop))\b", 1.6),
                         (r"(مشکل|حل (کنیم|کردن)|راه حل|اگر [^.]{2,30} (نمی|خراب))", 1.6)],
    "Demonstration": [(r"\b(watch (this|how)|let me show|i'?ll show|look at|as you can see|check (this|it) out|here i)\b", 1.6),
                      (r"(ببین|نگاه کن|نشانت می ?دهم|نشان می ?دهم|ببینید)", 1.6)],
    "Before-and-after": [(r"\b(before and after|used to [^.]{2,30} now|from zero to|transformation|before (i|we) [^.]{2,40} after)\b", 1.8),
                         (r"(قبل و بعد|قبلا [^.]{2,30} حالا|از صفر تا)", 1.8)],
    "Storytelling": [(r"\b(one day|i remember|last (year|week|month)|when i was|years? ago|the story|yesterday i|it was a)\b", 1.6),
                     (r"(یک روز|یادم است|یادمه|سال (پیش|قبل)|داستان|دیروز من)", 1.6)],
    "Prediction": [(r"\b(by 20\d\d|in the future|going to change|next (year|decade)|predict|the future of|will (replace|change|take over|disappear))\b", 1.6),
                   (r"(آینده|پیش ?بینی|به زودی|جایگزین (خواهد|می ?شود))", 1.6)],
    "Challenge": [(r"\b(can you|challenge|i bet|try this|let'?s see if|i dare|prove me wrong)\b", 1.4),
                  (r"(چالش|شرط می ?بندم|امتحان کن|می ?توانی)", 1.4)],
    "Comparison": [(r"\b(vs\.?|versus|better than|compared to|difference between|which is better|or is it)\b", 1.6),
                   (r"(در مقابل|بهتر از|تفاوت|مقایسه|کدام بهتر)", 1.6)],
    "Authority": [(r"\b(as an? (engineer|scientist|doctor|developer|technician|researcher)|years of experience|i'?ve been [^.]{2,30} for|phd|professor|i work (at|as|in)|after (working|spending)|certified|expert)\b", 1.6),
                  (r"(به عنوان (یک )?(مهندس|دانشمند|پزشک|تکنسین|پژوهشگر)|سال تجربه|متخصص|دکترا|استاد)", 1.6)],
    "Direct benefit": [(r"\b(in this video|you'?ll learn|you will learn|by the end|save (you )?(time|money)|get (more|better|faster)|faster|cheaper|double your|boost|improve your|without (any|having)|here'?s how|how to)\b", 1.4),
                       (r"(یاد می ?گیری|یاد می ?گیرید|صرفه جویی|سریع ?تر|ارزان ?تر|بدون|روش|چطور)", 1.4)],
    "Mistake identification": [(r"\b(mistake|mistakes|you'?re making|common error|wrong way|most people get this wrong|avoid)\b", 1.8),
                               (r"(اشتباه (رایج|بزرگ)|خطا|اشتباهی که|اشتباه می ?کنی)", 1.8)],
    "Common misconception": [(r"\b(myth|misconception|you'?ve been told|people think|most people think|everyone thinks|that'?s not true|not true)\b", 1.8),
                             (r"(باور غلط|افسانه|اشتباه رایج|همه فکر می ?کنند|درست نیست)", 1.8)],
    "Warning": [(r"\b(warning|careful|danger|dangerous|never do|don'?t ever|stop doing|be aware|before you)\b", 1.6),
                (r"(هشدار|مراقب باش|خطرناک|هرگز|قبل از اینکه)", 1.6)],
    "Experiment": [(r"\b(i tested|we tested|i tried|experiment|i built|what happens if|let'?s test|i ran|we ran)\b", 1.8),
                   (r"(آزمایش|تست کردم|امتحان کردم|چه می ?شود اگر|ساختم)", 1.8)],
    "Discovery": [(r"\b(i found|i discovered|just found|breakthrough|scientists (discovered|found)|finally|new (study|paper|research|discovery))\b", 1.6),
                  (r"(کشف|پیدا کردم|دانشمندان (کشف|پیدا)|تازه|مقاله جدید)", 1.6)],
    "Mystery": [(r"\b(mystery|unexplained|no one knows|nobody (knows|can explain)|strange|weird|puzzle|can'?t explain)\b", 1.6),
                (r"(معما|ناشناخته|عجیب|هیچ ?کس نمی ?داند|توضیح نداد)", 1.6)],
    "Emotional appeal": [(r"\b(love|hate|afraid|terrified|amazing|incredible|heartbreaking|shocking|unbelievable|i can'?t believe|insane)\b", 1.2),
                         (r"(عاشق|متنفر|ترسناک|شگفت ?انگیز|باور نکردنی|شوکه|وحشتناک)", 1.2)],
}
_GREETING = re.compile(r"^\s*(hey|hi|hello|what'?s up|welcome( back)?|good (morning|evening)|so+|um+|okay|ok|guys|everyone|سلام|درود|خب|خوب|دوستان)\b", re.I)
_NUM_CLAIM = re.compile(r"(\d[\d.,]*\s?(%|percent|times|x|hours?|minutes?|days?|years?|kg|ghz|mhz|v|a|w|°c|c\b|psi|bar|درصد|برابر|ساعت|دقیقه|روز|سال)|\b(one|two|three|five|ten|hundred|thousand|million|billion)\s+(times|percent|years|hours|days)\b)", re.I)
_WH = re.compile(r"^\s*(what|why|how|when|where|who|which|آیا|چرا|چطور|چگونه|کی|کجا|چه|کدام)\b", re.I)
_YOU = re.compile(r"\b(you|your|you'?re)\b|\b(تو|شما|ات|تان)\b", re.I)
_I = re.compile(r"\b(i|i'?m|i'?ve|my|we|our)\b|\b(من|ما|خودم)\b", re.I)
_OPEN_LOOP = re.compile(r"\b(but|until|here'?s why|the reason|and then|wait|find out|you'?ll see|let me explain)\b|(اما|تا اینکه|دلیلش|ببینید|صبر)", re.I)
_CURIOSITY = {"withheld_information": r"\b(secret|hidden|nobody tells|no one tells|what they don'?t)\b|راز|هیچ ?کس نمی",
              "teased_outcome": r"\b(what happens|you won'?t believe|wait for|until)\b|چه اتفاقی|باور نمی",
              "unanswered_question": r"\?|؟", "reason_promise": r"\b(here'?s why|the reason|the truth)\b|دلیلش|حقیقت"}
_EMOTION = {"curiosity": r"secret|hidden|wonder|mystery|راز|عجیب", "surprise": r"shocking|unbelievable|insane|wow|باور نکردنی|شوکه", "fear_or_warning": r"danger|warning|afraid|careful|هشدار|خطرناک",
            "excitement": r"amazing|incredible|love|شگفت|عاشق", "urgency": r"now|stop|today|immediately|فوری|همین الان"}


def _conf(top: float, second: float) -> float:
    return round(min(0.95, 0.35 + 0.12 * min(top, 4) + 0.2 * ((top - second) / top if top else 0)), 2)


def _score(text: str) -> dict[str, float]:
    sents = T.sentences(text) or [text]
    first = sents[0]
    out: dict[str, float] = {}
    for typ, pats in _P.items():
        s = 0.0
        for rx, w in pats:
            if re.search(rx, T.normalize(first), re.I):
                s += w * 1.5                                        # the very first sentence carries the hook
            elif re.search(rx, T.normalize(" ".join(sents[1:3])), re.I):
                s += w * 0.7
        if s:
            out[typ] = round(s, 2)
    return out


def _window_words(duration_s, total_words, secs) -> int | None:
    if not duration_s or not total_words or duration_s <= 0:
        return None
    return max(3, int(round(total_words / duration_s * secs)))


def analyze_hook(text: str | None, duration_s: float | None = None, raw_text: str | None = None) -> dict:
    words = (text or "").split()
    base = {"hook_version": HOOK_VERSION, "primary_hook_type": "Unknown", "secondary_hook_types": [], "confidence": 0.0,
            "hook_start_time_s": None, "hook_duration_s": None, "timing_available": False,
            "opening_sentence_structure": None, "linguistic_pattern": None, "emotional_appeal": [], "specificity": None,
            "question_present": None, "numeric_claim_present": None, "curiosity_mechanism": [], "information_gap": None,
            "opening_windows": {f"first_{s}s": None for s in WINDOWS_S}, "evidence_source": "transcript_text_first_words",
            "basis": "first_%d_words" % MAX_OPENING_WORDS,
            "notes": ["No segment timestamps are stored: hook start time and duration are unavailable; opening windows are estimates from the mean speaking rate."]}
    if len(words) < 4:
        base["notes"].append("too little text to analyse")
        return base
    opening = " ".join(words[:MAX_OPENING_WORDS])
    scores = _score(opening)
    greeting = bool(_GREETING.match(T.normalize(opening)))
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    if not ranked or ranked[0][1] < 1.0:
        base["primary_hook_type"] = "No clear hook"
        base["confidence"] = 0.55 if greeting else 0.4
        base["notes"].append("no opening pattern reached the threshold")
    else:
        top = ranked[0][1]
        base["primary_hook_type"] = ranked[0][0]
        base["secondary_hook_types"] = [k for k, v in ranked[1:4] if v >= max(1.0, 0.4 * top)]
        base["confidence"] = _conf(top, ranked[1][1] if len(ranked) > 1 else 0.0)
    first = (T.sentences(opening) or [opening])[0]
    nf = T.normalize(first)
    ftoks = first.split()
    qtype = "question" if re.search(r"[?؟]", first) or _WH.match(nf) else ("exclamation" if "!" in first else "statement")
    starts = ("wh_word" if _WH.match(nf) else "direct_address" if _YOU.match(nf) else "first_person" if _I.match(nf)
              else "number" if re.match(r"\d", nf) else "other")
    base["opening_sentence_structure"] = {"first_sentence_words": len(ftoks), "sentence_type": qtype, "starts_with": starts,
                                          "length_bucket": "short" if len(ftoks) <= 6 else "medium" if len(ftoks) <= 14 else "long"}
    base["question_present"] = bool(re.search(r"[?؟]", opening) or _WH.match(nf))
    base["numeric_claim_present"] = bool(_NUM_CLAIM.search(T.normalize(opening)))
    n_spec = (1 if re.search(r"\d", opening) else 0) + min(len(T.technical_tokens(raw_text or opening)), 3) + min(len(re.findall(r"(?<!^)\b[A-Z][a-z]{2,}\b", opening)), 3)
    base["specificity"] = "high" if n_spec >= 3 else "medium" if n_spec >= 1 else "low"
    base["curiosity_mechanism"] = [k for k, rx in _CURIOSITY.items() if re.search(rx, T.normalize(opening), re.I)]
    markers = _OPEN_LOOP.findall(T.normalize(opening))
    base["information_gap"] = {"present": bool(base["curiosity_mechanism"] and (markers or base["question_present"])),
                               "open_loop_markers": len(markers), "unanswered_question": base["question_present"]}
    base["emotional_appeal"] = [k for k, rx in _EMOTION.items() if re.search(rx, T.normalize(opening), re.I)]
    base["linguistic_pattern"] = "|".join([("wh-question" if starts == "wh_word" else qtype), starts.replace("_", "-"),
                                           "numeric-claim" if base["numeric_claim_present"] else "no-number",
                                           "open-loop" if base["information_gap"]["present"] else "closed"])
    for secs in WINDOWS_S:
        n = _window_words(duration_s, len(words), secs)
        if n is None:
            continue
        w_text = " ".join(words[:n])
        sc = sorted(_score(w_text).items(), key=lambda kv: -kv[1])
        base["opening_windows"][f"first_{secs}s"] = {"estimated_words": n, "basis": "estimate_from_mean_speaking_rate",
                                                      "primary_hook_type": sc[0][0] if sc and sc[0][1] >= 1.0 else "No clear hook",
                                                      "question_present": bool(re.search(r"[?؟]", w_text))}
    return base
