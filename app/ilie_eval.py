"""Measured evaluation and versioning of the ILIE topic classifier.

The classifier (`ilie.analyze_text`) is a fixed-vocabulary rule matcher. This module measures it against an independently written,
human-labelled reference set (`schemas/ilie_reference_set.json`) and reports precision, recall and F1 per topic. It performs no
training and changes nothing: a different ruleset or vocabulary produces a different `ruleset_version`, and every evaluation result
is tied to that version so improvements (or regressions) are measurable rather than claimed."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

REFERENCE = Path(__file__).resolve().parent.parent / "schemas" / "ilie_reference_set.json"


def engine_info() -> dict:
    from . import ilie

    vocab = json.dumps({k: sorted(v) for k, v in sorted(ilie.TOPICS.items())}, ensure_ascii=False, sort_keys=True)
    return {"classifier": "fixed_vocabulary_rules", "ruleset_version": hashlib.sha256(vocab.encode()).hexdigest()[:10],
            "topics": sorted(ilie.TOPICS), "record_schema": "3.0", "trained_model": None}


def evaluate(samples: list[dict] | None = None) -> dict:
    from . import ilie

    data = samples if samples is not None else json.loads(REFERENCE.read_text(encoding="utf-8"))["samples"]
    topics = sorted(ilie.TOPICS)
    tp = {t: 0 for t in topics}; fp = dict(tp); fn = dict(tp)
    exact = neg_total = neg_clean = 0
    misses = []
    for s in data:
        pred = set(ilie.analyze_text(s["text"])["topics"])
        gold = set(s["topics"])
        exact += pred == gold
        if not gold:
            neg_total += 1; neg_clean += not pred
        for t in topics:
            tp[t] += t in pred and t in gold
            fp[t] += t in pred and t not in gold
            fn[t] += t not in pred and t in gold
        if pred != gold:
            misses.append({"text": s["text"][:90], "expected": sorted(gold), "got": sorted(pred), "lang": s.get("lang")})

    def prf(a, b, c):
        p = a / (a + b) if a + b else None
        r = a / (a + c) if a + c else None
        return p, r, (2 * p * r / (p + r) if p and r else (0.0 if (p is not None and r is not None) else None))

    per = {}
    for t in topics:
        p, r, f = prf(tp[t], fp[t], fn[t])
        per[t] = {"precision": None if p is None else round(p, 3), "recall": None if r is None else round(r, 3),
                  "f1": None if f is None else round(f, 3), "support": tp[t] + fn[t]}
    TP, FP, FN = sum(tp.values()), sum(fp.values()), sum(fn.values())
    mp, mr, mf = prf(TP, FP, FN)
    by_lang = {}
    for lang in sorted({s.get("lang", "?") for s in data}):
        sub = [s for s in data if s.get("lang", "?") == lang]
        by_lang[lang] = {"samples": len(sub), "exact_match": round(sum(set(ilie.analyze_text(s["text"])["topics"]) == set(s["topics"]) for s in sub) / len(sub), 3)}
    return {"engine": engine_info(), "samples": len(data), "exact_match_rate": round(exact / len(data), 3),
            "micro": {"precision": None if mp is None else round(mp, 3), "recall": None if mr is None else round(mr, 3), "f1": None if mf is None else round(mf, 3)},
            "negative_samples": {"count": neg_total, "correctly_empty": neg_clean}, "per_topic": per, "by_language": by_lang,
            "misclassified": misses[:25],
            "interpretation": "Measures how well the fixed vocabulary covers independently written text. It is not a learned model."}
