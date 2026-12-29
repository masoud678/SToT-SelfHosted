"""Multilingual (English + Persian) text utilities for ILIE: normalization, tokenization, stop-words, phrases.

Pure Python, deterministic, CPU-only. Persian handling: Arabic/Persian letter unification (ي->ی, ك->ک), diacritic and tatweel
removal, ZWNJ (half-space) treated as a word separator, Persian/Arabic-Indic digits mapped to ASCII."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter

_FA_MAP = str.maketrans({"ي": "ی", "ى": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه", "ؤ": "و", "أ": "ا", "إ": "ا", "ٱ": "ا",
                         "‌": " ", "‍": "", "‏": "", "‎": "", "ـ": ""})
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_DIACRITICS = re.compile("[ً-ٰٟۖ-ۭ]")
_WORD = re.compile(r"[^\W_]+(?:[-'’][^\W_]+)*", re.UNICODE)
_SENT = re.compile(r"(?<=[.!?؟؛…])\s+|\n+")
_PERSIAN = re.compile(r"[؀-ۿ]")
_LATIN = re.compile(r"[A-Za-z]")

STOP_EN = set("""a an the and or but if then than that this these those is are was were be been being am do does did done have has had
having i me my we us our you your he him his she her it its they them their what which who whom whose when where why how not no yes
so as at by for from in into of on onto to up out over under with without about above after before again all any both each few more
most other some such only own same too very can could should would will just also there here now like get got going gonna really
one two three well oh okay ok right actually basically literally thing things stuff lot lots much many""".split())
STOP_FA = set("""و در به از که این آن را با برای است هست بود بودن شد شود می های ها تا یا اما اگر هم نیز یک من تو او ما شما آنها خود
بر چه چرا چگونه کدام همه هر بعد قبل پس بدون روی زیر بین مثل مانند فقط خیلی بسیار حتی هنوز دیگر باید می‌شود شده کرد کنید کنم کنیم
داره داشت دارد دارم هستند نیست نه بله آره پس خب یعنی اینکه آنکه چون وقتی همین همان اینجا آنجا حالا الان""".split())
STOP_FA = {normalize_w for normalize_w in (w.translate(_FA_MAP) for w in STOP_FA)}


def normalize(text: str | None) -> str:
    if not text:
        return ""
    t = unicodedata.normalize("NFKC", text).translate(_FA_MAP).translate(_DIGITS)
    t = _DIACRITICS.sub("", t)
    return re.sub(r"[ \t\r\f\v]+", " ", t).strip().lower()


def script_of(text: str | None) -> str:
    """'fa' / 'en' / 'mixed' / 'unknown' by letter counts (language *detection* itself comes from Whisper)."""
    if not text:
        return "unknown"
    fa, en = len(_PERSIAN.findall(text)), len(_LATIN.findall(text))
    if fa + en < 3:
        return "unknown"
    if fa >= 0.8 * (fa + en):
        return "fa"
    if en >= 0.8 * (fa + en):
        return "en"
    return "mixed"


def tokens(text: str | None) -> list[str]:
    return _WORD.findall(normalize(text))


def is_stop(w: str) -> bool:
    return w in STOP_EN or w in STOP_FA or (len(w) < 2 and not w.isdigit())


def content_tokens(text: str | None) -> list[str]:
    return [w for w in tokens(text) if not is_stop(w) and not w.isdigit()]


def sentences(text: str | None, fallback_words: int = 18) -> list[str]:
    """Sentence split on terminal punctuation (English and Persian); unpunctuated Whisper output is chunked by word count."""
    if not text or not text.strip():
        return []
    parts = [p.strip() for p in _SENT.split(text.strip()) if p and p.strip()]
    out = []
    for p in parts:
        w = p.split()
        if len(w) > fallback_words * 2:                       # unpunctuated run-on: chunk
            out.extend(" ".join(w[i:i + fallback_words]) for i in range(0, len(w), fallback_words))
        else:
            out.append(p)
    return out


def ngrams(toks: list[str], n: int) -> list[str]:
    return [" ".join(toks[i:i + n]) for i in range(len(toks) - n + 1)]


def key_phrases(text: str | None, top: int = 8) -> list[str]:
    """Frequent content bigrams (no stop-word at either end) - lightweight phrase extraction."""
    toks = tokens(text)
    c = Counter(g for g in ngrams(toks, 2) if not is_stop(g.split()[0]) and not is_stop(g.split()[1]))
    return [g for g, n in c.most_common(top) if n >= 2]


def keywords(text: str | None, top: int = 10) -> list[str]:
    c = Counter(content_tokens(text))
    return [w for w, _ in c.most_common(top) if len(w) > 2]


_TECH_TOKEN = re.compile(r"\b(?:[A-Z]{2,}[A-Za-z0-9]*(?:-\d+)?|[A-Za-z]+\d+[A-Za-z0-9]*|\d+[A-Za-z]{1,3}\b)")


def technical_tokens(raw_text: str | None) -> list[str]:
    """Acronyms and model-style identifiers (GPT-4, ESP32, R410A, CO2), case preserved from the raw text."""
    if not raw_text:
        return []
    out = []
    for m in _TECH_TOKEN.findall(raw_text):
        k = m.lower()
        if k not in out and k not in STOP_EN and len(k) >= 2:
            out.append(k)
    return out[:25]
