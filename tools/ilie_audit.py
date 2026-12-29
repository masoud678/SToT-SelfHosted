"""Read-only audit of the ILIE research store. Run INSIDE the app container:

    sudo docker exec -i instatranscribe python - < tools/ilie_audit.py

What it proves (from the real files and database, not file counts):
  * every .rec decrypts, has the v1 envelope and a known category, and carries only the fields that category may hold
  * ilie_education_insights payloads follow the v3.0 shape, use only the fixed topic/keyword vocabulary, and contain no
    link, title, caption, username or text
  * every record belongs to a participant whose CURRENT consent covers its category (nothing outside consent)
  * how many completed jobs were eligible for an education-insight record versus how many records exist
It prints structure, counts and verdicts only: never record content, tokens or identities. It writes nothing."""
import json
import sqlite3
from collections import Counter

from app import research
from app.config import settings
from app.ilie import TOPICS

FORBIDDEN_KEYS = {"url", "link", "permalink", "title", "caption", "text", "transcript", "username", "creator_username", "email", "user_id", "shortcode"}
VOCAB = {k for terms in TOPICS.values() for k in terms}
MODELS = {"tiny", "base", "small", "medium", "large-v3", "other"}
PLATFORMS = {"upload", "instagram", "youtube"}


def walk_keys(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield path + "/" + k
            yield from walk_keys(v, path + "/" + k)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk_keys(v, path)


def check_insight(d):
    errs = []
    r = d.get("record") or {}
    if r.get("schema_version") != "3.0" or r.get("engine") != "ILIE":
        errs.append("schema/engine")
    if r.get("platform") not in PLATFORMS:
        errs.append("platform")
    md, an, pf = r.get("metadata") or {}, r.get("analysis") or {}, r.get("performance") or {}
    if set(md) - {"language", "duration_band_seconds"}:
        errs.append("metadata keys")
    if not set(an.get("main_topics") or []) <= set(TOPICS):
        errs.append("topics outside vocabulary")
    if not set(an.get("keywords") or []) <= VOCAB:
        errs.append("keywords outside vocabulary")
    if pf.get("model") not in MODELS or pf.get("outcome") != "success":
        errs.append("performance")
    bad = [p for p in walk_keys(r) if p.rsplit("/", 1)[-1].lower() in FORBIDDEN_KEYS]
    if bad:
        errs.append("forbidden keys " + ",".join(sorted(set(bad))[:3]))
    return errs


def main():
    out = {"research_enabled": getattr(settings, "research_enabled", None), "collection_active": research.collection_active(),
           "enabled_categories": sorted(settings.research_enabled_categories)}
    con = sqlite3.connect(f"file:{settings.data_dir}/instatranscribe.db?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    consent = {research.participant_id(r["user_id"]): dict(r) for r in con.execute("SELECT * FROM research_consent")}
    out["consent_rows"] = [{"status": c["status"], "policy_version": c["policy_version"], "categories": json.loads(c["categories"]),
                            "rights_confirmed": bool(c["rights_confirmed"]), "granted_at": c["granted_at"]} for c in consent.values()]
    root = settings.research_dir / "records"
    files = sorted(root.glob("*/*.rec")) if root.exists() else []
    cats, plats, problems, per_pid = Counter(), Counter(), [], Counter()
    sample = None
    for f in files:
        try:
            rec = research._decrypt(f.read_bytes())
        except Exception:
            problems.append((f.name, "does not decrypt"))
            continue
        errs = []
        cat = rec.get("category")
        if rec.get("schema") != 1 or cat not in research.BY_ID:
            errs.append("envelope/category")
        else:
            if set(rec.get("data") or {}) - research._ALLOWED_FIELDS[cat]:
                errs.append("fields beyond the category allowance")
            c = consent.get(rec.get("participant"))
            if c is None or c["status"] != "granted" or cat not in json.loads(c["categories"]):
                errs.append("not covered by current consent")
            if f.parent.name != rec.get("participant"):
                errs.append("stored under another participant")
            if not str(rec.get("created", "")).endswith(":00Z"):
                errs.append("timestamp not coarse")
            if cat == "ilie_education_insights":
                errs += check_insight(rec.get("data") or {})
                plats[(rec["data"].get("record") or {}).get("platform")] += 1
                if sample is None:
                    r = rec["data"]["record"]
                    sample = {"top_level": sorted(r), "metadata": r.get("metadata"), "analysis_keys": sorted(r.get("analysis", {})),
                              "performance_keys": sorted(r.get("performance", {})), "main_topics": r["analysis"].get("main_topics"),
                              "keyword_count": len(r["analysis"].get("keywords") or [])}
            if cat == "publication_metadata":
                d = rec["data"]
                if not (d.get("url") and (d.get("published_at") or d.get("published_date"))):
                    errs.append("publication record without url or date")
        cats[cat] += 1
        per_pid[rec.get("participant")] += 1
        if errs:
            problems.append((f.name, "; ".join(errs)))
    out.update(files=len(files), by_category=dict(cats), education_by_platform=dict(plats), valid=len(files) - len(problems),
               problems=problems[:20], sample_education_record_structure=sample)

    # eligibility: completed transcripts that SHOULD have produced an education-insight record under the current consent
    elig = {}
    for uid_row in con.execute("SELECT user_id FROM research_consent WHERE status='granted'"):
        uid = uid_row["user_id"]
        c = consent[research.participant_id(uid)]
        if "ilie_education_insights" not in json.loads(c["categories"]) or c["policy_version"] != research.RESEARCH_POLICY_VERSION:
            continue
        n = con.execute(
            "SELECT COUNT(*) FROM transcripts t JOIN jobs j ON j.id=t.job_id WHERE t.user_id=? AND t.status='completed' "
            "AND j.created_at > ? AND j.source_type NOT IN ('own','discover')", (uid, c["granted_at"] or "")).fetchone()[0]
        have = sum(1 for f in (root / research.participant_id(uid)).glob("*.rec")
                   if (research._decrypt(f.read_bytes()).get("category") == "ilie_education_insights")) if (root / research.participant_id(uid)).exists() else 0
        elig[research.participant_id(uid)[:6]] = {"eligible_completed_transcripts": n, "education_records": have, "match": n == have}
    out["eligibility_vs_records"] = elig
    out["verdict"] = "PASS" if not problems and files else ("NO RECORDS" if not files else "PROBLEMS FOUND")
    print(json.dumps(out, indent=2, default=str))


main()
