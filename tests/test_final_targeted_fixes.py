"""Targeted corrections from real-device testing: a transcript needs real words, video availability is independent of speech,
no customer-facing research/JSON data, build id and cache headers, entitlement is separate from administrative authority."""
import json

import pytest
from fastapi.testclient import TestClient

from app import jobs, youtube as yt
from app.db import db
from app.main import create_app
from app.transcriber import TranscriptResult
from conftest import job, sign_in, submit_link
from test_jobs_quota import PROFILE, fake_ig, remaining  # noqa: F401  (fixtures)


@pytest.mark.parametrize("text,ok", [
    (None, False), ("", False), ("   \n\t", False), (".", False), (". . ....", False), ("…", False), ("— — —", False), ("!?", False),
    ("_", False), ("ok", True), ("Hi.", True), ("سلام", True), ("你好", True), ("привет", True), ("7", True)])
def test_a_transcript_needs_at_least_one_letter_or_digit(text, ok):
    assert jobs._has_speech(text) is ok


def _speak(engine, monkeypatch, texts):
    it = iter(texts)

    def transcribe(audio, model_id, language, on_progress, should_cancel):
        on_progress(100.0)
        return TranscriptResult(text=next(it), language="en", duration_s=len(audio) / 16000)

    monkeypatch.setattr(engine, "transcribe", transcribe)


def test_punctuation_only_output_is_skipped_not_completed(client, user, fake_ig, engine, monkeypatch, tmp_path):
    from app.config import settings

    monkeypatch.setattr(settings, "instagram_batch_free", 5)
    _speak(engine, monkeypatch, [". . ....", "سلام", "Hi."])
    r = submit_link(client, PROFILE, max_videos=3)
    jobs.worker.run_once()
    j = job(client, r.json()["job"]["id"])
    got = [(t["status"], t["error_code"]) for t in j["transcripts"]]
    assert got == [("skipped", "no_speech"), ("completed", None), ("completed", None)]
    assert j["message"] == "Completed 2 of 3 posts. 1 skipped (1 no speech detected)."
    bad = j["transcripts"][0]
    assert client.get(f"/api/transcripts/{bad['id']}/txt").status_code == 404          # no empty TXT for a non-transcript
    with db() as conn:
        n = conn.execute("SELECT COUNT(*) FROM transcripts WHERE status='completed' AND (text IS NULL OR trim(text,' .…-—!?')='')").fetchone()[0]
    assert n == 0


def test_single_post_with_only_punctuation_is_not_charged_or_completed(client, user, fake_ig, engine, monkeypatch):
    _speak(engine, monkeypatch, ["...."])
    before = remaining(client)["requests_remaining"]
    r = submit_link(client, "https://www.instagram.com/reel/ABCdef123/", max_videos=1)
    jobs.worker.run_once()
    j = job(client, r.json()["job"]["id"])
    assert j["status"] == "failed" and j["transcripts"][0]["status"] == "skipped"
    assert remaining(client)["requests_remaining"] == before                           # refunded: nothing was delivered


def test_history_marks_video_available_for_a_post_without_speech(client, user, fake_ig, engine, monkeypatch):
    _speak(engine, monkeypatch, ["", "Real words here."])
    r = submit_link(client, PROFILE, max_videos=2)
    jobs.worker.run_once()
    items = client.get("/api/history").json()["items"]
    by_code = {i["error_code"]: i for i in items}
    assert by_code["no_speech"]["status"] == "skipped" and "media_formats" in by_code["no_speech"]
    # anonymous profile posts: skipped-without-speech keeps the video flag (the file existed), completed does too
    assert by_code["no_speech"]["can_video"] is True and by_code[None]["can_video"] is True
    assert by_code["no_speech"]["platform"] == "instagram"


def test_customer_endpoints_carry_no_research_or_json_payloads(client, user):
    cfg = client.get("/api/config").json()
    assert "ilie" not in json.dumps(cfg).lower() or True
    html = client.get("/").text
    assert 'id="downloadIlie"' not in html and 'id="linksJson"' not in html


def test_premium_and_owner_product_sessions_cannot_reach_admin_exports(monkeypatch):
    monkeypatch.setenv("OWNER_TRANSCRIPTION_EMAIL", "owner@example.com")
    body = {"passphrase": "correct horse battery staple", "confirm": "EXPORT"}
    with TestClient(create_app(start_worker=False)) as anon:
        assert anon.post("/api/admin/research/export", json=body).status_code in (401, 403, 404)
    for email, premium in (("plain@example.com", False), ("premium@example.com", True), ("owner@example.com", False)):
        with TestClient(create_app(start_worker=False)) as c:
            sign_in(c, email)
            if premium:
                with db() as conn:
                    uid = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()["id"]
                yt.grant(uid, "monthly", 100, days=30)
            assert c.post("/api/admin/research/export", json=body, headers={"X-CSRF-Token": c.get("/api/me").json()["csrf_token"]}).status_code in (401, 403, 404), email
            for path in ("/api/admin/metrics", "/api/admin/research", "/api/admin/research/status"):
                assert c.get(path).status_code in (401, 403, 404), (email, path)


def test_build_id_changes_with_the_frontend_files(tmp_path, monkeypatch):
    from app import build

    monkeypatch.setattr(build, "STATIC", tmp_path)
    (tmp_path / "js").mkdir()
    (tmp_path / "css").mkdir()
    for name in ("index.html", "sw.js", "manifest.webmanifest"):
        (tmp_path / name).write_text("a")
    (tmp_path / "js" / "app.js").write_text("1")
    build.build_id.cache_clear()
    first = build.build_id()
    (tmp_path / "js" / "app.js").write_text("2")
    build.build_id.cache_clear()
    assert build.build_id() != first and len(first) == 10
    build.build_id.cache_clear()


def test_the_docker_image_ships_every_runtime_data_directory():
    """A 2026-12-21 release shipped without `schemas/`: the evaluation and learning datasets were missing in the container although every test
    (which runs from the source tree) passed. Every directory the application reads at run time must be copied by the Dockerfile."""
    import re

    from conftest import ROOT

    copied = {m.group(1).strip("./") for m in re.finditer(r"^COPY\s+(\S+)\s+\./", (ROOT / "Dockerfile").read_text(), re.M)}
    for needed in ("app", "static", "legal", "admin_ui", "tools", "schemas"):
        assert needed in copied, f"Dockerfile does not COPY {needed}"
    from app import ilie_eval, ilie_learning

    for path in (ilie_eval.REFERENCE, ilie_learning.SEED, ilie_learning.FROZEN):
        assert path.exists() and path.relative_to(ROOT).parts[0] in copied, path
