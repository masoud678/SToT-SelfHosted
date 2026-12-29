"""Descriptive statistics over eligible ILIE research records (consented, current policy, within retention).

This is statistics over RULE-BASED labels. It is not machine learning: nothing here trains or updates any model. The numbers are
only as good as the fixed-vocabulary classifier (see ilie_eval for its measured accuracy)."""
from __future__ import annotations

import hashlib
import json
import math
import statistics
from collections import Counter
from datetime import date, datetime

CATEGORY = "ilie_education_insights"
MIN_FOR_TREND = 20            # per half-window; below this a trend would be noise


def _week(created: str) -> str | None:
    try:
        d = datetime.strptime(created[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def _share(counter: Counter, total: int, top: int = 12) -> list[dict]:
    return [{"value": k, "count": v, "share": round(v / total, 3)} for k, v in counter.most_common(top)] if total else []


def summarize(records: list[dict]) -> dict:
    from . import ilie_eval

    recs = [r for r in records if r.get("category") == CATEGORY and isinstance((r.get("data") or {}).get("record"), dict)]
    n = len(recs)
    out = {"engine": ilie_eval.engine_info(), "method": "descriptive_statistics_over_rule_based_labels", "learning": "none",
           "records": n}
    if not n:
        return out | {"note": "No eligible records yet."}
    weekly, topics, langs, dur, proc, kw = Counter(), Counter(), Counter(), Counter(), Counter(), Counter()
    platforms, by_week_topics, digests = Counter(), {}, Counter()
    with_topic = with_kw = with_lang = 0
    for r in recs:
        d = r["data"]["record"]
        wk = _week(r.get("created") or "")
        weekly[wk] += 1
        platforms[d.get("platform")] += 1
        ts = (d.get("analysis") or {}).get("main_topics") or []
        ks = (d.get("analysis") or {}).get("keywords") or []
        lg = (d.get("metadata") or {}).get("language")
        for t in ts:
            topics[t] += 1
            by_week_topics.setdefault(wk, Counter())[t] += 1
        kw.update(ks)
        langs[lg or "unknown"] += 1
        dur[(d.get("metadata") or {}).get("duration_band_seconds") or "unknown"] += 1
        proc[(d.get("performance") or {}).get("processing_band_seconds") or "unknown"] += 1
        with_topic += bool(ts); with_kw += bool(ks); with_lang += bool(lg)
        digests[hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()] += 1
    weeks = sorted(w for w in weekly if w)
    # trend: compare the share of each topic in the most recent half of the weeks against the earlier half (needs enough data)
    trend = {"status": "insufficient_data", "minimum_records_per_window": MIN_FOR_TREND}
    if len(weeks) >= 4:
        half = len(weeks) // 2
        early_w, late_w = weeks[:half], weeks[half:]
        e_total = sum(weekly[w] for w in early_w)
        l_total = sum(weekly[w] for w in late_w)
        if e_total >= MIN_FOR_TREND and l_total >= MIN_FOR_TREND:
            e, l = Counter(), Counter()
            for w in early_w:
                e.update(by_week_topics.get(w, {}))
            for w in late_w:
                l.update(by_week_topics.get(w, {}))
            trend = {"status": "ok", "earlier_weeks": early_w, "later_weeks": late_w,
                     "topic_share_change": sorted(({"topic": t, "earlier": round(e[t] / e_total, 3), "later": round(l[t] / l_total, 3),
                                                    "change": round(l[t] / l_total - e[t] / e_total, 3)} for t in set(e) | set(l)),
                                                  key=lambda x: -abs(x["change"]))[:10]}
    anomalies = []
    counts = [weekly[w] for w in weeks]
    if len(counts) >= 4:
        mean, sd = statistics.mean(counts), statistics.pstdev(counts)
        if sd > 0:
            anomalies = [{"week": w, "records": weekly[w], "z": round((weekly[w] - mean) / sd, 2)} for w in weeks
                         if abs((weekly[w] - mean) / sd) >= 2]
    dups = sum(c - 1 for c in digests.values() if c > 1)
    return out | {
        "period": {"from_week": weeks[0] if weeks else None, "to_week": weeks[-1] if weeks else None},
        "weekly": [{"week": w, "records": weekly[w]} for w in weeks],
        "platforms": _share(platforms, n), "topics": _share(topics, n), "languages": _share(langs, n),
        "duration_bands": _share(dur, n), "processing_bands": _share(proc, n), "top_keywords": _share(kw, sum(kw.values()) or 1, 15),
        "trend": trend, "anomalies": anomalies,
        "quality": {"with_topic": round(with_topic / n, 3), "with_keywords": round(with_kw / n, 3), "with_language": round(with_lang / n, 3),
                    "unclassified": round(1 - with_topic / n, 3), "identical_payloads": dups,
                    "note": "Low topic coverage means the fixed vocabulary does not describe the content; it is not a transcription error."},
    }
