"""Real (non-faked) checks. Slow; opt in with RUN_SLOW=1.

- Whisper Base transcribes a speech clip produced by Windows text-to-speech, through the
  full upload -> queue -> worker -> TXT path.
- LIVE_INSTAGRAM=1 additionally makes one anonymous request to Instagram and records how
  it is classified (Instagram often requires login for anonymous clients)."""
import os
import shutil
import subprocess
import sys

import pytest

from app import instagram, jobs
from app.transcriber import transcriber
from conftest import job, sign_in, submit_link

pytestmark = pytest.mark.skipif(os.environ.get("RUN_SLOW") != "1", reason="set RUN_SLOW=1")

SENTENCE = "The quick brown fox jumps over the lazy dog. InstaTranscribe keeps the original language."


def tts_wav(path):
    if sys.platform != "win32":
        pytest.skip("Windows speech synthesis not available")
    ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          f"$s.SetOutputToWaveFile('{path}'); $s.Speak('{SENTENCE}'); $s.Dispose()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)


def test_whisper_base_end_to_end(client, monkeypatch, tmp_path):
    import imageio_ffmpeg

    monkeypatch.setattr(jobs, "ENGINE", transcriber)          # the real Whisper engine
    wav = tmp_path / "speech.wav"
    tts_wav(wav)
    mp4 = tmp_path / "speech.mp4"
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=blue:s=160x120:r=10", "-i", str(wav), "-shortest", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(mp4)], check=True)
    sign_in(client)
    with mp4.open("rb") as fh:
        r = client.post("/api/jobs", data={"mode": "upload", "language": "auto", "model": "base"},
                        files={"file": ("speech.mp4", fh, "video/mp4")})
    assert r.status_code == 200, r.text
    jid = r.json()["job"]["id"]
    jobs.worker.run_once()
    j = job(client, jid)
    assert j["status"] == "completed", j
    t = j["transcripts"][0]
    text = client.get(f"/api/transcripts/{t['id']}/txt").text.lower()
    print("\nWHISPER OUTPUT:", text, "| language:", t["language"], "| duration:", t["duration_s"])
    assert t["language"] == "en"
    for word in ("quick", "brown", "fox", "lazy", "dog", "original", "language"):
        assert word in text


# Real public Instagram URLs with known, verified outcomes (checked 2026-12-09).
# expected = set of acceptable result codes ("ok" = media with audio downloaded).
LIVE_URLS = [
    # TED reels with speech (found on instagram.com/ted/reels/)
    ("ted_reel_1", "https://www.instagram.com/ted/reel/Dgi2Wm0hl-7/", {"ok"}),
    ("ted_reel_2", "https://www.instagram.com/ted/reel/Dgdqc6lONF_/", {"ok"}),
    # yt-dlp extractor test cases
    ("reel_with_audio", "https://www.instagram.com/reel/CDUMkliABpa/", {"ok"}),
    ("post_with_audio", "https://instagram.com/p/-Cmh1cukG2/", {"ok"}),
    ("silent_reel", "https://www.instagram.com/reel/Chunk8-jurw/", {"no_audio_track"}),   # Instagram: has_audio=false
    ("silent_post", "https://instagram.com/p/aye83DjauH/", {"no_audio_track"}),
    ("login_walled_igtv", "https://www.instagram.com/tv/BkfuX9UB-eK/", {"instagram_restricted"}),
    ("profile", "https://www.instagram.com/instagram/", {"profile_unavailable"}),        # yt-dlp _WORKING=False
]


@pytest.mark.skipif(os.environ.get("LIVE_INSTAGRAM") != "1", reason="set LIVE_INSTAGRAM=1")
@pytest.mark.parametrize("label,url,expected", LIVE_URLS, ids=[u[0] for u in LIVE_URLS])
def test_live_instagram_anonymous(label, url, expected, tmp_path):
    """One anonymous request per real URL (no login, no cookies). Public content must never
    be classified as private or missing."""
    from app.config import settings
    # Live tests use only real credentials from the environment, never the unit-test placeholders.
    settings.meta_graph_token = os.environ.get("META_GRAPH_TOKEN", "")
    settings.meta_ig_user_id = os.environ.get("META_IG_USER_ID", "")
    link = instagram.classify(url)
    try:
        entries = instagram.list_media(link, 1)
        media = instagram.download_media(entries[0], tmp_path, 200 * 1_048_576, lambda p: None, lambda: False)
        result = "ok"
        print(f"\nLIVE INSTAGRAM {label}: DOWNLOADED {media.name} ({media.stat().st_size} bytes)")
        assert media.stat().st_size > 0
    except instagram.RetrievalError as exc:
        result = exc.code
        print(f"\nLIVE INSTAGRAM {label}: {exc.code}: {exc.message}")
    assert result not in ("private_account", "not_found")
    assert result in expected, f"{label}: got {result}, expected {expected}"


@pytest.mark.skipif(os.environ.get("LIVE_INSTAGRAM") != "1", reason="set LIVE_INSTAGRAM=1")
def test_live_reel_link_end_to_end(client, monkeypatch):
    """The product path: a real reel link submitted through the API, processed by the real
    queue/worker with real retrieval and Whisper Base, downloaded as TXT."""
    monkeypatch.setattr(jobs, "ENGINE", transcriber)
    sign_in(client)
    r = client.post("/api/jobs", data={"mode": "link", "url": "https://www.instagram.com/ted/reel/Dgi2Wm0hl-7/",
                                       "language": "auto", "model": "base"})
    assert r.status_code == 200, r.text
    jid = r.json()["job"]["id"]
    jobs.worker.run_once()
    j = job(client, jid)
    assert j["status"] == "completed", j
    t = j["transcripts"][0]
    text = client.get(f"/api/transcripts/{t['id']}/txt").text
    print(f"\nLIVE E2E: lang={t['language']} audio={t['duration_s']:.1f}s words={len(text.split())}: {text[:160]!r}")
    assert t["language"] == "en" and len(text.split()) > 50
    assert "cheat" in text.lower()
    assert client.get("/api/me").json()["quota"]["requests_remaining"] == 4


def test_resource_consumption(client, monkeypatch, tmp_path):
    """Measure peak RAM, CPU time, wall time, disk usage and temp cleanup for one real
    Whisper Base job (single worker)."""
    import threading
    import time

    import imageio_ffmpeg
    import psutil

    from app.config import settings

    monkeypatch.setattr(jobs, "ENGINE", transcriber)
    wav, mp4 = tmp_path / "s.wav", tmp_path / "speech.mp4"
    tts_wav(wav)
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=blue:s=160x120:r=10", "-i", str(wav), "-shortest", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(mp4)], check=True)
    sign_in(client)
    with mp4.open("rb") as fh:
        jid = client.post("/api/jobs", data={"mode": "upload", "model": "base"},
                          files={"file": ("speech.mp4", fh, "video/mp4")}).json()["job"]["id"]
    proc = psutil.Process()
    base_rss = proc.memory_info().rss
    peak = {"rss": base_rss, "threads": proc.num_threads()}
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            peak["rss"] = max(peak["rss"], proc.memory_info().rss)
            peak["threads"] = max(peak["threads"], proc.num_threads())
            time.sleep(0.05)

    t = threading.Thread(target=sample)
    t.start()
    cpu0, wall0 = proc.cpu_times(), time.monotonic()
    jobs.worker.run_once()
    wall = time.monotonic() - wall0
    cpu1 = proc.cpu_times()
    stop.set()
    t.join()
    cpu_s = (cpu1.user - cpu0.user) + (cpu1.system - cpu0.system)
    data_mb = sum(f.stat().st_size for f in settings.data_dir.rglob("*") if f.is_file()) / 1_048_576
    tmp_left = list(settings.tmp_dir.iterdir())
    print(f"\nRESOURCES: audio={job(client, jid)['transcripts'][0]['duration_s']:.1f}s wall={wall:.1f}s "
          f"cpu={cpu_s:.1f}s avg_cores={cpu_s / wall:.2f} peak_rss={peak['rss'] / 1_048_576:.0f}MB "
          f"(+{(peak['rss'] - base_rss) / 1_048_576:.0f}MB) peak_threads={peak['threads']} "
          f"data_dir={data_mb:.2f}MB tmp_left={len(tmp_left)}")
    assert job(client, jid)["status"] == "completed"
    assert tmp_left == []                                   # media deleted
    assert peak["rss"] < 1500 * 1_048_576                   # Whisper Base fits a small VPS
    assert cpu_s / wall <= settings.whisper_threads + 1.5   # CPU use bounded by WHISPER_THREADS


@pytest.mark.skipif(os.environ.get("LIVE_INSTAGRAM") != "1", reason="set LIVE_INSTAGRAM=1")
def test_live_direct_video_download_for_public_reel(client, monkeypatch):
    """Real public reel -> real transcription -> /video-link. The server must hand back a Meta CDN URL
    that serves the original MP4 (checked with a 2 KB range request), and store no video itself."""
    import httpx
    from app import jobs
    from app.config import settings
    from app.transcriber import transcriber

    monkeypatch.setattr(jobs, "ENGINE", transcriber)
    sign_in(client)
    r = submit_link(client, "https://www.instagram.com/ted/reel/Dgi2Wm0hl-7/")
    assert r.status_code == 200, r.text
    jobs.worker.run_once()
    j = job(client, r.json()["job"]["id"])
    assert j["status"] == "completed", j
    tid = j["transcripts"][0]["id"]
    before = sorted(p.name for p in settings.tmp_dir.rglob("*"))
    link = client.get(f"/api/transcripts/{tid}/video-link")
    assert link.status_code == 200, link.text
    body = link.json()
    assert body["filename"] == "ted-Dgi2Wm0hl-7.mp4"
    assert body["url"].startswith("https://") and (".cdninstagram.com/" in body["url"] or ".fbcdn.net/" in body["url"])
    probe = httpx.get(body["url"], headers={"Range": "bytes=0-2047"}, timeout=30)
    assert probe.status_code == 206 and probe.headers["content-type"] == "video/mp4" and b"ftyp" in probe.content[:64]
    assert sorted(p.name for p in settings.tmp_dir.rglob("*")) == before            # nothing stored by the download feature
    red = client.get(f"/api/transcripts/{tid}/video", follow_redirects=False)
    assert red.status_code == 303 and red.headers["location"] == body["url"] or red.headers["location"].startswith("https://")
    print("\nLIVE DIRECT VIDEO:", body["filename"], probe.headers.get("content-range"))


@pytest.mark.skipif(os.environ.get("LIVE_YOUTUBE") != "1", reason="set LIVE_YOUTUBE=1")
def test_live_youtube_public_video_and_channel_listing(client, monkeypatch, tmp_path):
    """Real public YouTube content through the real engine: a 19 s video is retrieved, transcribed with Whisper, and a
    channel listing returns newest-first video ids. No cookies, no login."""
    from app import youtube
    from app.config import settings
    from app.transcriber import transcriber

    monkeypatch.setattr(settings, "youtube_enabled", True)
    monkeypatch.setattr(settings, "youtube_min_gap_s", 0)
    monkeypatch.setattr(jobs, "ENGINE", transcriber)
    sign_in(client)
    r = client.post("/api/jobs", data={"mode": "youtube", "url": "https://www.youtube.com/watch?v=jNQXAC9IVRw", "max_videos": "1",
                                       "language": "auto", "model": "base"})
    assert r.status_code == 200, r.text
    for _ in range(5):
        if not jobs.worker.run_once():
            break
    j = job(client, r.json()["job"]["id"])
    print("\nLIVE YOUTUBE video:", j["status"], j.get("error_code"), (j["transcripts"] or [{}])[0].get("preview"))
    assert j["status"] == "completed", j
    tid = j["transcripts"][0]["id"]
    txt = client.get(f"/api/transcripts/{tid}/txt")
    assert txt.status_code == 200 and "jNQXAC9IVRw.txt" in txt.headers["content-disposition"]
    assert (client.get(f"/api/transcripts/{tid}").json()["text"] or "").strip()
    listing = youtube.list_channel("https://www.youtube.com/@Google/videos", 3)
    print("LIVE YOUTUBE channel:", listing)
    assert 1 <= len(listing) <= 3 and all(len(e["id"]) == 11 for e in listing)
