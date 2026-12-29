"""Instagram batch through the REAL Whisper engine and REAL media files (clear speech, silence with an audio track, a tone standing in for
music, a video without any audio track). Only the Meta API calls and the download are faked: the decode, speech detection, transcription,
validation and classification of results run for real. Opt in with RUN_REAL=1 (needs Windows speech synthesis and the Whisper Base model).
Speech is synthesized (clean); this verifies the pipeline's classification of outcomes, not real-world accuracy."""
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from app import ig_discovery, jobs, meta_graph
from app.config import settings
from app.main import create_app
from app.transcriber import transcriber
from conftest import job, sign_in
from test_ig_unified import ACCOUNT, _connect, _count_post, _open_phase, _pg, meta, unified_on  # noqa: F401

pytestmark = pytest.mark.skipif(os.environ.get("RUN_REAL") != "1" or sys.platform != "win32", reason="set RUN_REAL=1 (Windows)")


def make_clips(tmp):
    import imageio_ffmpeg

    ff = imageio_ffmpeg.get_ffmpeg_exe()
    wav = tmp / "speech.wav"
    ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          f"$s.SetOutputToWaveFile('{wav}'); $s.Speak('Welcome to our channel. Today we explain how a heat pump saves energy in winter.'); $s.Dispose()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    sources = {"speech": ["-i", str(wav)], "silence": ["-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "6"],
               "tone": ["-f", "lavfi", "-i", "sine=frequency=440:duration=6"], "noaudio": None}
    out = {}
    for name, src in sources.items():
        mp4 = tmp / f"{name}.mp4"
        cmd = [ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=8"]
        cmd += (src + ["-c:a", "aac", "-shortest"]) if src else []
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(mp4)]
        subprocess.run(cmd, check=True)
        out[name] = mp4
    return out


def test_real_engine_classifies_speech_silence_music_and_missing_audio(meta, monkeypatch, tmp_path):
    _open_phase(monkeypatch)
    monkeypatch.setattr(settings, "instagram_page_delay_s", 0)
    monkeypatch.setattr(settings, "instagram_batch_interval_s", 0)
    monkeypatch.setenv("OWNER_TRANSCRIPTION_EMAIL", "owner@example.com")
    monkeypatch.setattr(jobs, "ENGINE", transcriber)                                       # the real Whisper engine
    ig_discovery._cache.clear()
    clips = make_clips(tmp_path)
    order = ["speech", "silence", "tone", "noaudio"]                                       # newest first: PG0004 is processed first
    media = [_pg(i, "VIDEO", day=i + 1, with_url=True) for i in range(1, 5)]
    by_url = {m["media_url"]: clips[order[len(media) - 1 - k]] for k, m in enumerate(media)}   # newest (last) post = "speech"

    def download(url, dest, max_bytes, on_progress, should_cancel):
        f = dest / "media.mp4"
        f.write_bytes(by_url[url].read_bytes())
        return f

    monkeypatch.setattr(meta_graph, "download", download)
    meta.discovery["ted_like"] = {"account": ACCOUNT, "media": media}
    with TestClient(create_app(start_worker=False)) as c:
        sign_in(c, "owner@example.com")
        _connect(c)
        r = _count_post(c, "https://www.instagram.com/ted_like/", 4)
        assert r.status_code == 200, r.text
        jid = r.json()["job"]["id"]
        jobs.worker.run_once()
        j = job(c, jid)
        by_code = {t["source_label"].split("/")[-2]: (t["status"], t["error_code"]) for t in j["transcripts"]}
        assert by_code["PG0004"] == ("completed", None)                                     # real speech
        assert by_code["PG0003"] == ("skipped", "no_speech")                                # silence with an audio track
        assert by_code["PG0002"] == ("skipped", "no_speech")                                # tone / music-like, no speech
        assert by_code["PG0001"] == ("skipped", "no_speech")                                # no audio track at all
        done = [t for t in j["transcripts"] if t["status"] == "completed"][0]
        text = c.get(f"/api/transcripts/{done['id']}").json()["text"].lower()
        assert "heat pump" in text and "energy" in text                                      # the real words were transcribed
        assert j["message"] == "Completed 1 of 4 posts. 3 skipped."
        # every non-speech post keeps its video action; none has a TXT
        for t in j["transcripts"]:
            assert t["can_video"] is True
            assert (c.get(f"/api/transcripts/{t['id']}/txt").status_code == 200) is (t["status"] == "completed")
        assert not list(jobs.job_dir(jid).rglob("*.mp4")) if jobs.job_dir(jid).exists() else True       # temporary media removed
