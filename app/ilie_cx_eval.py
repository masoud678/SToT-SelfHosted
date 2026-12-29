"""Measured evaluation of the ILIE rule-based analyzers against labelled test files (schemas/ilie_*_eval.json).

Scoring (taxonomy and hooks): each sample has acceptable labels; labels[0] is the canonical class. A prediction is correct when
it is one of the acceptable labels. Per class: support = samples whose canonical class it is; TP = correct among those;
FP = predictions of the class that are not acceptable; FN = support - TP. This is single-label accuracy with alternates, so it
is reported next to the per-class limits (support counts) and never as 'accuracy on real traffic'."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

SCHEMAS = Path(__file__).resolve().parent.parent / "schemas"
MIN_SUPPORT_FOR_CLAIM = 5


def _prf(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    f = 2 * p * r / (p + r) if p and r else (0.0 if p is not None and r is not None else None)
    return {"precision": None if p is None else round(p, 3), "recall": None if r is None else round(r, 3), "f1": None if f is None else round(f, 3)}


def score(samples: list[dict], predict) -> dict:
    tp, fp, fn, support = Counter(), Counter(), Counter(), Counter()
    by_lang: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    wrong = []
    for s in samples:
        pred = predict(s)
        gold = s["labels"]
        ok = pred in gold
        support[gold[0]] += 1
        by_lang[s.get("lang", "?")][1] += 1
        if ok:
            tp[gold[0]] += 1
            by_lang[s.get("lang", "?")][0] += 1
        else:
            fn[gold[0]] += 1
            fp[pred] += 1
            wrong.append({"id": s["id"], "gold": gold, "predicted": pred})
    per = {}
    for c in sorted(support):
        d = _prf(tp[c], fp[c], fn[c])
        d.update(support=support[c], limitation=("fewer than %d test samples: result is indicative only" % MIN_SUPPORT_FOR_CLAIM) if support[c] < MIN_SUPPORT_FOR_CLAIM else None)
        per[c] = d
    f1s = [v["f1"] for v in per.values() if v["f1"] is not None]
    n = len(samples)
    return {"samples": n, "accuracy": round(sum(tp.values()) / n, 3) if n else None,
            "macro_f1": round(sum(f1s) / len(f1s), 3) if f1s else None,
            "micro_precision": round(sum(tp.values()) / (sum(tp.values()) + sum(fp.values())), 3) if (sum(tp.values()) + sum(fp.values())) else None,
            "micro_recall": round(sum(tp.values()) / sum(support.values()), 3) if support else None,
            "per_category": per, "per_language_accuracy": {k: round(v[0] / v[1], 3) for k, v in by_lang.items()},
            "errors": wrong[:40]}


def load(name: str) -> list[dict]:
    return json.loads((SCHEMAS / name).read_text(encoding="utf-8"))["samples"]


def evaluate_taxonomy() -> dict:
    from . import ilie_taxonomy

    out = score(load("ilie_taxonomy_eval.json"), lambda s: ilie_taxonomy.classify(s["text"])["primary_topic"])
    out.update(kind="taxonomy", taxonomy_version=ilie_taxonomy.taxonomy_version(),
               note="Test set authored by the engineer, not independent human annotation; real-traffic accuracy is unmeasured.")
    return out


def evaluate_hooks() -> dict:
    from . import ilie_hooks

    out = score(load("ilie_hook_eval.json"), lambda s: ilie_hooks.analyze_hook(s["text"], duration_s=None)["primary_hook_type"])
    out.update(kind="hooks", hook_version=ilie_hooks.HOOK_VERSION,
               note="Test set authored by the engineer, not independent human annotation; real-traffic accuracy is unmeasured.")
    return out
