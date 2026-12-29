"""ILIE learning architecture: dataset authorisation, quality gate, registry, promotion, rollback, audit and the administrator endpoints.
All data here is isolated and authored; nothing reads or writes production research records except the dashboard overview test, which builds
its own records in a temporary store."""
import copy
import json
from datetime import timedelta

import pytest

from app import ilie_learning as L
from app import ilie_insights, research
from app.config import settings
from app.db import db, iso, utcnow
from conftest import sign_in
from test_admin import KEY, _uid, owner_env, owner_login, research_on  # noqa: F401


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    return tmp_path


def sample(i, text, topics, lang="en", **prov):
    p = {"source": "t", "license": "CC0-1.0", "authorized": True, "third_party_content": False, "consent_scope": "isolated_test_dataset", "contains_personal_data": False}
    p.update(prov)
    return {"id": f"s{i}", "lang": lang, "text": text, "topics": topics, "provenance": p}


def test_normalization_handles_persian_and_arabic_variants():
    assert L.normalize("كتاب ي ۱۲۳") == L.normalize("کتاب ی 123")                        # Arabic kaf/yeh and Persian digits unified
    assert L.normalize("نرم‌افزار") == "نرم افزار"                                      # ZWNJ is a word boundary
    assert L.normalize("Hello,   WORLD!!") == "hello world"


def test_dataset_validation_rejects_unauthorised_and_malformed_samples():
    good = sample(1, "The robot arm lifts the box carefully.", ["Robotics"])
    rows = [good,
            sample(2, "Another clean sentence about cooking pasta.", ["Cooking"], authorized=False),
            sample(3, "Scraped from a creator's reel about travel.", ["Travel"], third_party_content=True),
            sample(4, "My neighbour John Smith lives at 5 Main Street.", [], contains_personal_data=True),
            sample(5, "Used with the user's research consent only.", ["Sports"], consent_scope="anonymous_statistics"),
            sample(6, "No licence recorded for this sentence.", ["Sports"], license=""),
            sample(7, "the robot ARM lifts the box carefully!!", ["Robotics"]),            # duplicate after normalisation
            sample(8, "Bonjour tout le monde, voici une phrase.", [], lang="fr"),          # language not supported yet
            sample(9, "A sentence with an invented topic label.", ["Astrology"]),
            {"id": "x", "lang": "en", "text": "no provenance at all", "topics": []}]
    d = L.validate_dataset(rows)
    assert [s["id"] for s in d["accepted"]] == ["s1"]
    reasons = {r["id"]: " ".join(r["reasons"]) for r in d["rejected"]}
    assert "not authorised" in reasons["s2"] and "third-party" in reasons["s3"] and "personal data" in reasons["s4"]
    assert "consent scope" in reasons["s5"] and "licence" in reasons["s6"] and "duplicate" in reasons["s7"]
    assert "language" in reasons["s8"] and "topic" in reasons["s9"] and "no provenance" in reasons["x"]
    assert d["quality"] < L.MIN_QUALITY


def test_shipped_datasets_are_authorised_disjoint_and_good_quality():
    tr = L.validate_dataset(L.load_samples(L.SEED))
    ev = L.validate_dataset(L.load_samples(L.FROZEN))
    assert not tr["rejected"] and not ev["rejected"] and tr["quality"] >= L.MIN_QUALITY and len(ev["accepted"]) >= L.MIN_EVAL_SAMPLES
    assert {L.text_hash(s["text"]) for s in tr["accepted"]}.isdisjoint({L.text_hash(s["text"]) for s in ev["accepted"]})
    assert set(tr["per_language"]) == {"en", "fa"} and all(tr["per_topic"][t] >= 10 for t in L.TOPICS)


def test_training_refuses_unauthorised_data_and_evaluation_leakage(store, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"samples": [sample(1, "Third party text about robots.", ["Robotics"], third_party_content=True)]}), encoding="utf-8")
    with pytest.raises(ValueError, match="no authorised"):
        L.run_candidate_training("nb-x", "t", train_path=bad)
    leak = tmp_path / "leak.json"
    ev = L.load_samples(L.FROZEN)
    leak.write_text(json.dumps({"samples": ev[:3] + [sample(99, "Plenty of other training text about soccer matches.", ["Sports"])]}), encoding="utf-8")
    with pytest.raises(ValueError, match="evaluation sentences also appear in the training data"):
        L.run_candidate_training("nb-y", "t", train_path=leak)
    assert not [a for a in L.audit_log() if a["action"] == "training_started"]              # refused before anything started


def test_the_production_classifier_is_the_unchanged_baseline_and_nothing_is_active_by_default(store):
    st = L.status()
    assert st["active"] == "rules-v1" and st["automatic_training"] is False and st["last_evaluation"] is None
    out = L.RulesV1().predict("We tested the ESP32 board with a Python script")
    assert out["topics"] == ["Technology"] and out["confidence"] is None


def test_naive_bayes_gives_confidence_and_flags_unknown_text():
    tr = L.validate_dataset(L.load_samples(L.SEED))["accepted"]
    m = L.NaiveBayes("t").fit(tr)
    a = m.predict("The goalkeeper saved a penalty in the final minute of the football match")
    assert "Sports" in a["topics"] and a["confidence"] >= 0.9 and not a["unknown"] and set(a["scores"]) == set(L.TOPICS)
    b = m.predict("زیر باران تیم میهمان اول گل زد و هواداران ورزشگاه را پر کردند")
    assert "Sports" in b["topics"]
    c = m.predict("qwertyuiop zxcvbnm lkjhgf")
    assert c["unknown"] and c["topics"] == []
    again = L.NaiveBayes.from_dict(json.loads(json.dumps(m.to_dict())))
    assert again.predict("The goalkeeper saved a penalty")["scores"] == m.predict("The goalkeeper saved a penalty")["scores"]


def metrics(macro, en, fa, neg_flagged=8, neg=8):
    sc = lambda f: {"macro_f1": f}
    return {"overall": {"macro_f1": macro}, "by_language": {"en": sc(en), "fa": sc(fa)}, "negatives": {"count": neg, "flagged_unknown": neg_flagged}}


def test_quality_gate_blocks_worse_or_uneven_candidates():
    active = metrics(0.60, 0.60, 0.60)
    assert L.gate(metrics(0.70, 0.70, 0.70), active, 0.9, 48)["passed"]
    assert not L.gate(metrics(0.61, 0.61, 0.61), active, 0.9, 48)["passed"]                   # not enough better
    assert not L.gate(metrics(0.55, 0.55, 0.55), active, 0.9, 48)["passed"]                   # worse
    uneven = L.gate(metrics(0.75, 0.90, 0.55), active, 0.9, 48)                              # better overall, worse for Persian
    assert not uneven["passed"] and any("fa macro-F1" in r and r.startswith("FAIL") for r in uneven["reasons"])
    assert not L.gate(metrics(0.7, 0.7, 0.7, neg_flagged=2), active, 0.9, 48)["passed"]      # invents topics for neutral text
    assert not L.gate(metrics(0.7, 0.7, 0.7), active, 0.5, 48)["passed"]                     # poor training data
    assert not L.gate(metrics(0.7, 0.7, 0.7), active, 0.9, 10)["passed"]                     # evaluation set too small


def test_pipeline_registry_promotion_rollback_and_audit(store):
    v2 = L.register_rules_v2("tester")
    assert v2["status"] == "candidate" and v2["gate"]["passed"] and v2["metrics"]["by_language"]["fa"]["macro_f1"] > 0.5
    nb = L.run_candidate_training("nb-test", "tester")
    assert nb["status"] in ("candidate", "rejected") and nb["cross_validation"]["folds"] == 5
    if nb["status"] == "rejected":
        with pytest.raises(ValueError, match="did not pass the quality gate|only an evaluated candidate"):
            L.promote("nb-test", "tester")
    assert L.status()["active"] == "rules-v1"                                                  # nothing activates by itself
    # a second candidate that is equal to the first passes against rules-v1 ...
    twin = L.RulesV2(); twin.version = "rules-v2b"
    twin_rec = L.register_candidate(twin, L.validate_dataset(L.load_samples(L.SEED)), L.validate_dataset(L.load_samples(L.FROZEN))["accepted"], "tester")
    assert twin_rec["gate"]["passed"]
    assert L.promote("rules-v2", "tester")["status"] == "active" and L.status()["active"] == "rules-v2"
    # ... but is refused once rules-v2 is active: the gate is re-run against the CURRENT active model
    with pytest.raises(ValueError, match="quality gate failed against the currently active"):
        L.promote("rules-v2b", "tester")
    assert L.rollback("tester") == "rules-v1" and L.status()["active"] == "rules-v1"
    with pytest.raises(ValueError, match="nothing to roll back"):
        L.rollback("tester")
    actions = [a["action"] for a in L.audit_log(50)][::-1]
    assert actions[:2] == ["candidate_evaluated", "training_started"] and {"promoted", "promotion_refused", "rolled_back"} <= set(actions)
    assert all(a["actor"] == "tester" and a["ts"] for a in L.audit_log(50))


def test_persian_classification_is_measured_separately_from_transcription():
    ev = L.validate_dataset(L.load_samples(L.FROZEN))["accepted"]
    base = L.evaluate(L.RulesV1(), ev)["by_language"]["fa"]
    ext = L.evaluate(L.RulesV2(), ev)["by_language"]["fa"]
    # the reported ~50% Persian exact match came from vocabulary coverage (3 Persian terms in production), not from the speech model
    assert base["exact_match"] < 0.4 and ext["exact_match"] > base["exact_match"] + 0.2 and ext["macro_f1"] > base["macro_f1"] + 0.3


def test_emerging_terms_come_from_unknown_samples_only():
    tr = L.validate_dataset(L.load_samples(L.SEED))["accepted"]
    m = L.NaiveBayes("t").fit(tr)
    unk = [sample(i, f"Quantum computing qubits are fragile number {i}", [], ) for i in range(4)] + [sample(10, "The football match ended late", ["Sports"])]
    terms = {t["term"] for t in L.emerging_terms(unk, m)}
    assert "quantum" in terms and "qubits" in terms and "football" not in terms


def test_production_training_is_never_permitted_today():
    e = L.production_training_eligibility(7)
    assert e["allowed"] is False and any("no transcript text" in r for r in e["reasons"]) and any("third-party" in r for r in e["reasons"])
    assert L.production_training_eligibility(50000)["allowed"] is False                       # volume alone never unlocks it


# ------------------------------------------------------------------ administrator endpoints
@pytest.mark.parametrize("method,path", [("get", "/api/admin/research/overview"), ("get", "/api/admin/ilie/learning"),
                                         ("post", "/api/admin/ilie/learning/evaluate"), ("post", "/api/admin/ilie/learning/promote"),
                                         ("post", "/api/admin/ilie/learning/rollback"), ("post", "/api/admin/ilie/classify")])
def test_learning_endpoints_are_invisible_to_product_sessions(client, monkeypatch, method, path):
    kw = {"json": {"kind": "rules-v2", "confirm": "ROLLBACK", "text": "x"}} if method == "post" else {}
    assert getattr(client, method)(path, **kw).status_code == 404
    monkeypatch.setenv("OWNER_TRANSCRIPTION_EMAIL", "owner@example.com")
    sign_in(client, "owner@example.com")
    assert getattr(client, method)(path, **kw).status_code == 404                           # the owner's product session is not an administrator


def test_admin_runs_the_gated_pipeline_through_the_api(client, store):
    c = owner_login(client.app)
    d = c.get("/api/admin/ilie/learning").json()
    assert d["data_origin"].startswith("isolated authored test datasets") and d["status"]["active"] == "rules-v1" and d["datasets"]["frozen_evaluation"]["accepted"] >= 30
    r = c.post("/api/admin/ilie/learning/evaluate", json={"kind": "rules-v2"}).json()
    assert r["version"] == "rules-v2" and r["gate"]["passed"]
    assert c.post("/api/admin/ilie/learning/evaluate", json={"kind": "nonsense"}).status_code == 400
    assert c.post("/api/admin/ilie/learning/promote", json={"version": "rules-v2", "confirm": "yes"}).status_code == 400      # typed confirmation required
    no_csrf = c.post("/api/admin/ilie/learning/promote", json={"version": "rules-v2", "confirm": "PROMOTE rules-v2"}, headers={"X-CSRF-Token": "wrong"})
    assert no_csrf.status_code == 403
    assert c.post("/api/admin/ilie/learning/promote", json={"version": "rules-v2", "confirm": "PROMOTE rules-v2"}).json()["active"] == "rules-v2"
    out = c.post("/api/admin/ilie/classify", json={"text": "The striker scored twice and the team won the match"}).json()
    assert out["model"] == "rules-v2" and "Sports" in out["topics"]
    assert c.post("/api/admin/ilie/learning/rollback", json={"confirm": "ROLLBACK"}).json()["active"] == "rules-v1"
    assert c.post("/api/admin/ilie/learning/promote", json={"version": "ghost", "confirm": "PROMOTE ghost"}).status_code == 400


def test_research_overview_reports_real_store_counts_and_reasons(client, research_on, monkeypatch):
    monkeypatch.setattr(settings, "research_enabled_categories", ("ilie_education_insights",))
    monkeypatch.setattr(settings, "research_program_enabled", True)
    monkeypatch.setattr(settings, "research_collection_enabled", True)
    sign_in(client, "p1@example.com")
    sign_in(client, "p2@example.com")
    uid1, uid2 = _uid("p1@example.com"), _uid("p2@example.com")
    for uid in (uid1, uid2):
        research.decide(uid, "granted", ["ilie_education_insights"])
    later = iso(utcnow() + timedelta(hours=1))
    job = {"source_type": "upload", "model": "base"}
    for uid, n in ((uid1, 3), (uid2, 2)):
        for i in range(n):
            payload = ilie_insights.build(job, text="We cooked pasta with garlic and a sauce in the kitchen recipe", language="en", duration=20.0, processing_seconds=4.0)
            assert research.record(uid, "ilie_education_insights", {"record": payload}, job_created_at=later, event_key=f"{uid}:{i}")
    c = owner_login(client.app)
    first = c.get("/api/admin/research/overview").json()
    assert first["data_origin"].startswith("production research store")
    assert first["records"]["total"] == 5 and first["records"]["eligible"] == 5 and first["records"]["rejected"] == 0
    assert first["records"]["duplicates"] == 4                                               # identical payloads (same synthetic text) are counted, not hidden
    assert first["consent"]["by_status"]["granted"] == 2 and first["topics"][0]["value"] == "Cooking"
    assert first["learning"]["eligibility_from_production"]["allowed"] is False and first["milestone"]["threshold"] == 100
    research.withdraw(uid2)                                                                  # withdrawal makes that participant's records ineligible at once
    after = c.get("/api/admin/research/overview").json()["records"]
    # withdrawal stops eligibility immediately; the files stay until the participant uses "delete my contributions" (retain/delete choice)
    assert after["total"] == 5 and after["eligible"] == 3 and after["rejected"] == 2
    assert after["rejected_reasons"] == {"consent withdrawn or missing": 2}
    research.delete_contributions(uid2)
    assert c.get("/api/admin/research/overview").json()["records"]["total"] == 3
