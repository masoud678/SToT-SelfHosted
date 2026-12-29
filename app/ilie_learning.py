"""ILIE learning architecture: isolated, auditable, gated. Nothing here runs automatically and nothing here touches production data.

Principles
- SEPARATION: learning works only on explicitly authorised datasets (JSON files with per-sample provenance). It never reads the production
  research store, user transcripts, media or accounts. Production research records contain no text, so they cannot train a text model.
- AUTHORISATION: a sample is trainable only if its provenance says authorized=true, third_party_content=false, contains_personal_data=false
  and its consent scope is an isolated dataset. User consent to anonymous statistics is NOT permission to train on anyone's content.
- NO SELF-TRAINING: candidates are trained and evaluated only when an administrator (or a developer on the command line) asks; promotion
  to active needs a separate explicit step that passes the quality gate. A worse model can never be activated, and the previous version
  can always be restored (rollback). Every action is written to an append-only audit log.
- HONESTY: metrics come from a frozen, separate evaluation set. They measure topic classification of text, not transcription accuracy.

Components: dataset validation and quality score; feature extraction (word, bigram and character n-grams with Persian/Arabic
normalisation); classifiers (the existing rules, an extended rule set, and a multi-label Naive Bayes model with confidence and unknown-topic
detection); evaluation (per topic, per language, negatives, calibration); registry with versions, rollback and audit log; emerging-term
detection on unknown samples; production-training eligibility report."""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .config import ROOT, settings

SEED = ROOT / "schemas" / "ilie_learning" / "seed_train.json"
FROZEN = ROOT / "schemas" / "ilie_learning" / "eval_frozen.json"
TOPICS = ("Business", "Cooking", "Education", "Engineering", "Robotics", "Sports", "Technology", "Travel")
LANGS = ("en", "fa")                       # languages with authorised data today
MIN_QUALITY = 0.8
MIN_EVAL_SAMPLES = 30
MIN_IMPROVEMENT = 0.02                     # macro-F1 the candidate must beat the active version by
MAX_LANG_REGRESSION = 0.02


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def store_dir() -> Path:
    d = Path(settings.data_dir) / "ilie_learning"
    (d / "models").mkdir(parents=True, exist_ok=True)
    return d


# ------------------------------------------------------------------ text features
_DIACRITICS = re.compile(r"[ً-ٰٟ]")
_DIGITS = {0x6F0 + i: ord("0") + i for i in range(10)} | {0x660 + i: ord("0") + i for i in range(10)}


def normalize(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").casefold()
    t = (t.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک").replace("ـ", ""))
    t = _DIACRITICS.sub("", t).replace("‌", " ").replace("‍", "").translate(_DIGITS)
    t = "".join(" " if unicodedata.category(c)[0] in "PS" else c for c in t)
    return re.sub(r"\s+", " ", t).strip()


def features(text: str) -> Counter:
    words = normalize(text).split()
    f = Counter(f"w:{w}" for w in words)
    for w in words:                                   # character 4-grams catch inflection (Persian plurals, verb forms); chosen by cross-validation on training data
        padded = f"^{w}$"
        f.update(f"d:{padded[i:i + 4]}" for i in range(max(0, len(padded) - 3)))
    return f


def text_hash(text: str) -> str:
    return hashlib.sha256(normalize(text).encode()).hexdigest()[:16]


# ------------------------------------------------------------------ datasets: validation, provenance, quality
def load_samples(path: Path) -> list[dict]:
    return json.loads(Path(path).read_text(encoding="utf-8"))["samples"]


def sample_problems(s: dict) -> list[str]:
    p = s.get("provenance") or {}
    out = []
    if not isinstance(s.get("text"), str) or len(normalize(s["text"])) < 3:
        out.append("text missing or too short")
    elif len(s["text"]) > 2000:
        out.append("text too long")
    if s.get("lang") not in LANGS:
        out.append(f"language not supported yet ({s.get('lang')})")
    topics = s.get("topics")
    if not isinstance(topics, list) or any(t not in TOPICS for t in topics):
        out.append("unknown or malformed topic labels")
    if not p:
        out.append("no provenance")
    else:
        if p.get("authorized") is not True:
            out.append("not authorised for training")
        if p.get("third_party_content") is not False:
            out.append("third-party content (consent does not cover it)")
        if p.get("contains_personal_data") is not False:
            out.append("may contain personal data")
        if p.get("consent_scope") != "isolated_test_dataset":
            out.append("consent scope is not an isolated dataset")
        if not p.get("license"):
            out.append("no licence recorded")
    return out


def validate_dataset(samples: list[dict]) -> dict:
    """Accept only authorised, well-formed, non-duplicate samples; report why the others were rejected and a 0..1 quality score."""
    accepted, rejected, seen = [], [], set()
    for s in samples:
        probs = sample_problems(s)
        h = text_hash(s.get("text", "")) if not probs else None
        if h and h in seen:
            probs.append("duplicate text")
        if probs:
            rejected.append({"id": s.get("id"), "reasons": probs})
        else:
            seen.add(h)
            accepted.append(s)
    n = len(samples)
    support = Counter(t for s in accepted for t in s["topics"])
    by_lang = Counter(s["lang"] for s in accepted)
    coverage = sum(1 for t in TOPICS if support[t] >= 5) / len(TOPICS)
    balance = min(by_lang.values()) / max(by_lang.values()) if len(by_lang) > 1 else (1.0 if by_lang else 0.0)
    clean = len(accepted) / n if n else 0.0
    return {"total": n, "accepted": accepted, "rejected": rejected, "per_topic": dict(support), "per_language": dict(by_lang),
            "quality": round(0.5 * clean + 0.3 * coverage + 0.2 * balance, 3),
            "components": {"clean_share": round(clean, 3), "topic_coverage": round(coverage, 3), "language_balance": round(balance, 3)},
            "dataset_hash": hashlib.sha256(json.dumps(sorted((text_hash(s["text"]), tuple(s["topics"])) for s in accepted)).encode()).hexdigest()[:12]}


# ------------------------------------------------------------------ classifiers
class RulesV1:
    """The production classifier (`ilie.analyze_text`), unchanged. No confidence: it either matches a vocabulary term or not."""
    version, kind = "rules-v1", "rules"

    def predict(self, text: str) -> dict:
        from . import ilie

        topics = ilie.analyze_text(text)["topics"]
        return {"topics": topics, "confidence": None, "unknown": not topics, "scores": {}}


# Extension vocabulary for the extended rule set. Authored separately from the evaluation set; Persian entries are the point of this candidate.
EXTRA_TERMS = {
    "Technology": ("smartphone", "app", "apps", "firmware", "cloud", "database", "laptop", "bluetooth", "model", "internet", "code", "algorithm", "bot",
                   "نرم افزار", "نرم‌افزار", "گوشی", "برنامه", "اپلیکیشن", "اینترنت", "کد", "الگوریتم", "پایگاه داده", "ابری", "بلوتوث", "پایتون", "وای فای", "شبکه عصبی"),
    "Engineering": ("pump", "boiler", "weld", "gearbox", "circuit", "voltage", "prototype", "insulation", "pipe", "pipes", "fan", "condenser",
                    "پمپ", "موتور", "جوش", "گیربکس", "مدار", "ولتاژ", "نمونه اولیه", "عایق", "لوله", "کمپرسور", "فن", "دیگ", "برق"),
    "Robotics": ("robotic", "robots", "lidar", "gripper", "drone", "humanoid", "rover", "ربات", "رباتیک", "ربات‌ها", "پهپاد", "لیدار", "گیره", "رباتیک"),
    "Education": ("school", "teacher", "students", "student", "course", "exam", "lecture", "homework", "tutor", "university", "scholarship", "study",
                  "مدرسه", "معلم", "دانش آموز", "دانش‌آموز", "دانشجو", "درس", "دوره", "امتحان", "سخنرانی", "تکلیف", "دانشگاه", "آموزش", "کلاس", "یاد می‌گیرند", "یاد بگیرند"),
    "Business": ("sales", "revenue", "profit", "investors", "investor", "customers", "customer", "company", "brand", "budget", "market", "inflation", "interest rates",
                 "فروش", "درآمد", "سود", "سرمایه گذار", "سرمایه‌گذار", "مشتری", "شرکت", "برند", "بودجه", "بازار", "تورم", "بازاریابی", "کسب و کار", "کسب‌وکار", "استارتاپ"),
    "Travel": ("trip", "tourist", "tourists", "airport", "ticket", "tickets", "visa", "island", "beach", "journey", "itinerary", "ferry", "temples",
               "سفر", "گردشگر", "گردشگری", "فرودگاه", "بلیت", "ویزا", "جزیره", "ساحل", "هتل", "پرواز", "کشتی", "موزه", "قلعه"),
    "Cooking": ("bake", "baking", "roast", "stir", "oven", "chef", "dough", "sauce", "whisk", "boil", "soup", "dinner", "flour", "garlic",
                "آشپزی", "دستور پخت", "پخت", "فر", "سرآشپز", "خمیر", "سس", "سوپ", "پیاز", "آرد", "سرخ کنید", "بپزید", "تخم مرغ", "تخم‌مرغ", "سبزیجات", "مزه"),
    "Sports": ("match", "goal", "coach", "team", "teams", "league", "stadium", "marathon", "race", "sprinter", "championship", "tournament", "swimmers", "cyclist",
               "ورزش", "مسابقه", "گل", "مربی", "تیم", "لیگ", "ورزشگاه", "ماراتن", "دونده", "قهرمانی", "تورنمنت", "شناگران", "دوچرخه سوار", "دوچرخه‌سوار", "بازیکن", "بازیکنان", "هواداران"),
}


class RulesV2:
    """Production rules plus an extension vocabulary (English and, mainly, Persian). Still a rule matcher: no learning, no confidence."""
    version, kind = "rules-v2", "rules"

    def __init__(self, train_samples: list[dict] | None = None):
        from . import ilie

        # The extension is data-derived: an extra term is kept only if it occurs in a TRAINING sentence labelled with that topic. This keeps the
        # frozen evaluation set blind (a term that only appears in evaluation text can never be added) and makes the rule set auditable.
        train = train_samples if train_samples is not None else validate_dataset(load_samples(SEED))["accepted"]
        attested = {t: " ".join(" " + normalize(s["text"]) + " " for s in train if t in s["topics"]) for t in TOPICS}
        self.vocab = {t: set(ilie.TOPICS.get(t, ())) | {v for v in EXTRA_TERMS.get(t, ()) if f" {normalize(v)} " in attested[t]} for t in TOPICS}
        self.norm_vocab = {t: {normalize(v) for v in vs} for t, vs in self.vocab.items()}

    def predict(self, text: str) -> dict:
        t = " " + normalize(text) + " "
        scores = {}
        for topic, terms in self.norm_vocab.items():
            hits = sum(1 for term in terms if term and f" {term} " in t)
            if hits:
                scores[topic] = hits
        ranked = sorted(scores, key=lambda k: (-scores[k], k))[:3]
        return {"topics": ranked, "confidence": None, "unknown": not ranked, "scores": {}}


class NaiveBayes:
    """One-vs-rest multinomial Naive Bayes over word/bigram/character n-gram features. Gives a probability per topic, a confidence
    (the highest probability) and an unknown-topic flag when no topic is probable enough."""
    kind = "naive_bayes"

    def __init__(self, version: str, params: dict | None = None):
        self.version = version
        self.params = {"alpha": 0.1, "topic_threshold": 0.99, "unknown_threshold": 0.99, **(params or {})}     # thresholds chosen by cross-validation on training data
        self.pos: dict[str, Counter] = {}
        self.neg: dict[str, Counter] = {}
        self.n_pos: Counter = Counter()
        self.n_docs = 0
        self.vocab: set[str] = set()

    def fit(self, samples: list[dict]) -> "NaiveBayes":
        self.n_docs = len(samples)
        for t in TOPICS:
            self.pos[t], self.neg[t] = Counter(), Counter()
        for s in samples:
            f = features(s["text"])
            self.vocab.update(f)
            for t in TOPICS:
                (self.pos if t in s["topics"] else self.neg)[t].update(f)
                if t in s["topics"]:
                    self.n_pos[t] += 1
        return self

    def _prob(self, topic: str, f: Counter) -> float:
        a, V = self.params["alpha"], max(1, len(self.vocab))
        npos, nneg = self.n_pos[topic], self.n_docs - self.n_pos[topic]
        if npos == 0:
            return 0.0
        tp, tn = sum(self.pos[topic].values()), sum(self.neg[topic].values())
        llr = math.log((npos + 1) / (nneg + 1))
        for feat, c in f.items():
            if feat not in self.vocab:
                continue
            llr += c * (math.log((self.pos[topic][feat] + a) / (tp + a * V)) - math.log((self.neg[topic][feat] + a) / (tn + a * V)))
        llr = max(-60.0, min(60.0, llr / max(1.0, math.sqrt(sum(f.values()) / 12.0))))      # damp length effects
        return 1.0 / (1.0 + math.exp(-llr))

    def predict(self, text: str) -> dict:
        f = features(text)
        scores = {t: round(self._prob(t, f), 4) for t in TOPICS}
        best = max(scores.values())
        unknown = best < self.params["unknown_threshold"]
        topics = [] if unknown else sorted((t for t, p in scores.items() if p >= self.params["topic_threshold"]), key=lambda t: -scores[t])[:3]
        return {"topics": topics, "confidence": round(best, 4), "unknown": unknown, "scores": scores}

    # -- persistence (plain JSON: reviewable, no pickle)
    def to_dict(self) -> dict:
        return {"kind": self.kind, "version": self.version, "params": self.params, "n_docs": self.n_docs, "n_pos": dict(self.n_pos),
                "pos": {t: dict(c) for t, c in self.pos.items()}, "neg": {t: dict(c) for t, c in self.neg.items()}}

    @classmethod
    def from_dict(cls, d: dict) -> "NaiveBayes":
        m = cls(d["version"], d["params"])
        m.n_docs, m.n_pos = d["n_docs"], Counter(d["n_pos"])
        m.pos = {t: Counter(c) for t, c in d["pos"].items()}
        m.neg = {t: Counter(c) for t, c in d["neg"].items()}
        m.vocab = {f for c in list(m.pos.values()) + list(m.neg.values()) for f in c}
        return m


# ------------------------------------------------------------------ evaluation
def _prf(tp: int, fp: int, fn: int):
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    f = 2 * p * r / (p + r) if p and r else (0.0 if tp + fp + fn else None)
    return p, r, f


def _macro(per: dict) -> float:
    vals = [v["f1"] for v in per.values() if v["f1"] is not None and v["support"] > 0]
    return round(sum(vals) / len(vals), 4) if vals else 0.0


def _score(preds: list[tuple[set, set]]) -> dict:
    per = {}
    for t in TOPICS:
        tp = sum(t in p and t in g for p, g in preds)
        fp = sum(t in p and t not in g for p, g in preds)
        fn = sum(t not in p and t in g for p, g in preds)
        p, r, f = _prf(tp, fp, fn)
        per[t] = {"precision": None if p is None else round(p, 3), "recall": None if r is None else round(r, 3), "f1": None if f is None else round(f, 3), "support": tp + fn}
    TP = sum(t in p and t in g for p, g in preds for t in TOPICS)
    FP = sum(t in p and t not in g for p, g in preds for t in TOPICS)
    FN = sum(t not in p and t in g for p, g in preds for t in TOPICS)
    mp, mr, mf = _prf(TP, FP, FN)
    return {"macro_f1": _macro(per), "micro_f1": round(mf, 4) if mf is not None else 0.0, "micro_precision": round(mp, 3) if mp is not None else None,
            "micro_recall": round(mr, 3) if mr is not None else None, "exact_match": round(sum(p == g for p, g in preds) / len(preds), 3) if preds else 0.0,
            "per_topic": per, "samples": len(preds)}


def evaluate(model, samples: list[dict]) -> dict:
    """Metrics on a (frozen, authorised) evaluation set: overall, per topic, per language, negatives (unknown detection), calibration."""
    rows = []
    for s in samples:
        out = model.predict(s["text"])
        rows.append((s, set(out["topics"]), set(s["topics"]), out))
    overall = _score([(p, g) for _, p, g, _ in rows])
    by_lang = {lang: _score([(p, g) for s, p, g, _ in rows if s["lang"] == lang]) for lang in sorted({s["lang"] for s, *_ in rows})}
    neg = [(s, o) for s, p, g, o in rows if not g]
    pos = [(s, o) for s, p, g, o in rows if g]
    conf_ok = [o["confidence"] for s, p, g, o in rows if o["confidence"] is not None and p == g]
    conf_bad = [o["confidence"] for s, p, g, o in rows if o["confidence"] is not None and p != g]
    return {"model": model.version, "kind": model.kind, "overall": overall, "by_language": by_lang,
            "negatives": {"count": len(neg), "flagged_unknown": sum(o["unknown"] for _, o in neg),
                          "unknown_rate_on_positives": round(sum(o["unknown"] for _, o in pos) / len(pos), 3) if pos else None},
            "confidence": {"mean_when_correct": round(sum(conf_ok) / len(conf_ok), 3) if conf_ok else None,
                           "mean_when_wrong": round(sum(conf_bad) / len(conf_bad), 3) if conf_bad else None},
            "errors": [{"id": s["id"], "lang": s["lang"], "expected": sorted(g), "got": sorted(p)} for s, p, g, _ in rows if p != g][:20]}


def cross_validate(samples: list[dict], k: int = 5) -> dict:
    """k-fold on the TRAINING data only (deterministic folds). Shows stability; the frozen set remains the deciding measure."""
    ordered = sorted(samples, key=lambda s: text_hash(s["text"]))
    folds = [ordered[i::k] for i in range(k)]
    scores = []
    for i in range(k):
        train = [s for j, f in enumerate(folds) if j != i for s in f]
        m = NaiveBayes("cv").fit(train)
        scores.append(evaluate(m, folds[i])["overall"]["macro_f1"])
    mean = sum(scores) / k
    return {"folds": k, "macro_f1_per_fold": [round(x, 3) for x in scores], "mean": round(mean, 3),
            "stdev": round((sum((x - mean) ** 2 for x in scores) / k) ** 0.5, 3)}


# ------------------------------------------------------------------ quality gate
def gate(candidate: dict, active: dict, dataset_quality: float, eval_samples: int) -> dict:
    """A candidate may be activated only if it is measurably better and not worse for any language. Deterministic and explicit."""
    reasons, passed = [], True

    def need(ok: bool, text: str):
        nonlocal passed
        passed &= ok
        reasons.append(("PASS: " if ok else "FAIL: ") + text)

    need(eval_samples >= MIN_EVAL_SAMPLES, f"evaluation set has {eval_samples} samples (minimum {MIN_EVAL_SAMPLES})")
    need(dataset_quality >= MIN_QUALITY, f"training dataset quality {dataset_quality} (minimum {MIN_QUALITY})")
    c, a = candidate["overall"]["macro_f1"], active["overall"]["macro_f1"]
    need(c >= a + MIN_IMPROVEMENT, f"macro-F1 {c} vs active {a} (needs at least +{MIN_IMPROVEMENT})")
    for lang, sc in candidate["by_language"].items():
        base = active["by_language"].get(lang, {}).get("macro_f1", 0.0)
        need(sc["macro_f1"] >= base - MAX_LANG_REGRESSION, f"{lang} macro-F1 {sc['macro_f1']} vs active {base} (no regression beyond {MAX_LANG_REGRESSION})")
    cn, an = candidate["negatives"], active["negatives"]
    need(cn["flagged_unknown"] / max(1, cn["count"]) >= an["flagged_unknown"] / max(1, an["count"]) - 0.1,
         f"negatives flagged unknown {cn['flagged_unknown']}/{cn['count']} vs active {an['flagged_unknown']}/{an['count']}")
    return {"passed": passed, "reasons": reasons}


# ------------------------------------------------------------------ registry, audit log, rollback
def _read_registry() -> dict:
    p = store_dir() / "registry.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"active": "rules-v1", "history": ["rules-v1"], "versions": {"rules-v1": {"id": "rules-v1", "kind": "rules", "status": "active", "created_at": _now(),
            "note": "production classifier (ilie.analyze_text), unchanged", "metrics": None}}}


def _write_registry(reg: dict) -> None:
    p = store_dir() / "registry.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def audit(actor: str, action: str, version: str | None, details: dict | None = None) -> None:
    with open(store_dir() / "audit.log", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": _now(), "actor": actor, "action": action, "version": version, "details": details or {}}, ensure_ascii=False) + "\n")


def audit_log(limit: int = 100) -> list[dict]:
    p = store_dir() / "audit.log"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()[-limit:]][::-1]


def load_model(version: str):
    if version == "rules-v1":
        return RulesV1()
    if version == "rules-v2":
        return RulesV2()
    return NaiveBayes.from_dict(json.loads((store_dir() / "models" / f"{version}.json").read_text(encoding="utf-8")))


def active_model():
    return load_model(_read_registry()["active"])


def register_candidate(model, train_report: dict, eval_samples: list[dict], actor: str) -> dict:
    """Evaluate a candidate on the frozen set, run the gate against the ACTIVE model and store the result. Never activates anything."""
    reg = _read_registry()
    act = evaluate(load_model(reg["active"]), eval_samples)
    cand = evaluate(model, eval_samples)
    verdict = gate(cand, act, train_report["quality"], len(eval_samples))
    vid = model.version
    if isinstance(model, NaiveBayes):
        (store_dir() / "models" / f"{vid}.json").write_text(json.dumps(model.to_dict(), ensure_ascii=False), encoding="utf-8")
    reg["versions"][vid] = {"id": vid, "kind": model.kind, "status": "candidate" if verdict["passed"] else "rejected", "created_at": _now(),
                            "training": {"dataset_hash": train_report["dataset_hash"], "samples": len(train_report["accepted"]), "quality": train_report["quality"],
                                         "rejected_samples": len(train_report["rejected"])},
                            "metrics": cand, "compared_with": {"version": reg["active"], "macro_f1": act["overall"]["macro_f1"]}, "gate": verdict}
    _write_registry(reg)
    audit(actor, "candidate_evaluated", vid, {"macro_f1": cand["overall"]["macro_f1"], "active_macro_f1": act["overall"]["macro_f1"], "gate_passed": verdict["passed"]})
    return reg["versions"][vid]


def promote(version: str, actor: str) -> dict:
    """Make a gate-passing candidate the active classifier. Refuses anything else (including re-running the gate against the current active)."""
    reg = _read_registry()
    v = reg["versions"].get(version)
    if v is None:
        raise ValueError("unknown version")
    if v["status"] not in ("candidate", "retired"):
        raise ValueError(f"version is {v['status']}: only an evaluated candidate that passed the gate can be activated")
    if not v["gate"]["passed"]:
        raise ValueError("version did not pass the quality gate")
    # re-check against whatever is active NOW (the active model may have changed since the candidate was evaluated)
    eval_samples = validate_dataset(load_samples(FROZEN))["accepted"]
    now_active = evaluate(load_model(reg["active"]), eval_samples)
    verdict = gate(v["metrics"], now_active, v["training"]["quality"], len(eval_samples))
    if not verdict["passed"]:
        audit(actor, "promotion_refused", version, {"reasons": verdict["reasons"]})
        raise ValueError("quality gate failed against the currently active version: " + "; ".join(r for r in verdict["reasons"] if r.startswith("FAIL")))
    reg["versions"][reg["active"]]["status"] = "retired"
    reg["active"] = version
    reg["history"].append(version)
    v["status"] = "active"
    v["promoted_at"] = _now()
    _write_registry(reg)
    audit(actor, "promoted", version, {"previous": reg["history"][-2]})
    return v


def rollback(actor: str) -> str:
    reg = _read_registry()
    if len(reg["history"]) < 2:
        raise ValueError("nothing to roll back to")
    bad = reg["history"].pop()
    reg["versions"][bad]["status"] = "rolled_back"
    reg["active"] = reg["history"][-1]
    reg["versions"][reg["active"]]["status"] = "active"
    _write_registry(reg)
    audit(actor, "rolled_back", bad, {"restored": reg["active"]})
    return reg["active"]


# ------------------------------------------------------------------ pipeline entry points
def run_candidate_training(version: str, actor: str, train_path: Path = SEED, eval_path: Path = FROZEN, params: dict | None = None) -> dict:
    train = validate_dataset(load_samples(train_path))
    ev = validate_dataset(load_samples(eval_path))
    overlap = {text_hash(s["text"]) for s in train["accepted"]} & {text_hash(s["text"]) for s in ev["accepted"]}
    if overlap:
        raise ValueError(f"{len(overlap)} evaluation sentences also appear in the training data: refusing to evaluate on training data")
    if not train["accepted"]:
        raise ValueError("no authorised training samples")
    audit(actor, "training_started", version, {"dataset_hash": train["dataset_hash"], "accepted": len(train["accepted"]), "rejected": len(train["rejected"])})
    model = NaiveBayes(version, params).fit(train["accepted"])
    rec = register_candidate(model, train, ev["accepted"], actor)
    rec["cross_validation"] = cross_validate(train["accepted"])
    return rec


def register_rules_v2(actor: str) -> dict:
    ev = validate_dataset(load_samples(FROZEN))
    train = validate_dataset(load_samples(SEED))           # rules are not trained; dataset quality is still recorded
    return register_candidate(RulesV2(), train, ev["accepted"], actor)


def production_training_eligibility(eligible_records: int) -> dict:
    """Why the production research store cannot train a text model today (shown on the dashboard)."""
    reasons = []
    if eligible_records < 1000:
        reasons.append(f"only {eligible_records} eligible research records (at least 1000 needed for any claim)")
    reasons += ["research records contain no transcript text, so a text classifier cannot learn from them",
                "current consent covers anonymous statistics only, not model training on content",
                "labels would be the rule outputs themselves, so training on them only copies the rules",
                "third-party Instagram/YouTube content is never eligible, whatever the user consented to"]
    return {"allowed": False, "reasons": reasons, "policy": "Training uses only authorised, isolated datasets with provenance. Changing this needs owner approval and a new consent scope."}


def status() -> dict:
    reg = _read_registry()
    versions = sorted(reg["versions"].values(), key=lambda v: v["created_at"])
    last_eval = max((v["created_at"] for v in versions if v.get("metrics")), default=None)
    return {"active": reg["active"], "history": reg["history"], "last_evaluation": last_eval, "automatic_training": False,
            "versions": [{"id": v["id"], "kind": v["kind"], "status": v["status"], "created_at": v["created_at"], "gate_passed": (v.get("gate") or {}).get("passed"),
                          "macro_f1": ((v.get("metrics") or {}).get("overall") or {}).get("macro_f1"),
                          "by_language_f1": {k: s["macro_f1"] for k, s in ((v.get("metrics") or {}).get("by_language") or {}).items()},
                          "gate_reasons": (v.get("gate") or {}).get("reasons")} for v in versions]}


# ------------------------------------------------------------------ emerging terms (isolated datasets only)
_STOP = set("the a an and or of to in on for with is are was were it this that at by as from be has have had not but i you he she we they my our your their".split())


def emerging_terms(samples: list[dict], model, top: int = 10) -> list[dict]:
    """Frequent words in samples the model cannot place (unknown) that are not already known features: candidates for new topics."""
    known = set()
    if isinstance(model, NaiveBayes):
        known = {f[2:] for f in model.vocab if f.startswith("w:")}
    c = Counter()
    for s in samples:
        if model.predict(s["text"])["unknown"]:
            c.update(w for w in set(normalize(s["text"]).split()) if len(w) > 2 and w not in _STOP and w not in known)
    return [{"term": w, "unknown_samples": n} for w, n in c.most_common(top) if n >= 2]
