import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("SMTP_HOST", "")

from fastapi.testclient import TestClient  # noqa: E402

from app import jobs  # noqa: E402
from app.config import settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.security import limiter  # noqa: E402
from app.transcriber import TranscriptResult  # noqa: E402


class FakeEngine:
    """Stands in for Whisper: 'decodes' to N seconds of silence, reports real
    per-segment progress, and returns a fixed transcript."""

    def __init__(self, seconds: float = 20.0):
        self.seconds = seconds
        self.progress: list[float] = []
        self.on_segment = None

    def decode(self, media):
        return np.zeros(int(self.seconds * 16000), dtype=np.float32)

    def transcribe(self, audio, model_id, language, on_progress, should_cancel):
        dur = len(audio) / 16000
        for i in range(1, 5):
            if self.on_segment:
                self.on_segment(i)
            if should_cancel():
                from app.errors import JobCancelled
                raise JobCancelled()
            on_progress(i * dur / 4 / dur * 100)
            self.progress.append(i * 25.0)
        return TranscriptResult(text=f"سلام hello transcript ({model_id})", language=language or "en", duration_s=dur)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    # Fresh data directory, defaults and rate limiter for every test.
    defaults = {k: getattr(settings, k) for k in (
        "data_dir", "secret_key", "google_client_id", "google_client_secret", "max_requests_per_day",
        "max_audio_minutes_per_day", "global_max_requests_per_day", "global_max_audio_minutes_per_day",
        "global_max_queue", "emergency_stop", "min_free_disk_mb", "min_free_ram_mb", "max_cpu_percent",
        "max_upload_mb", "max_video_minutes", "email_resend_cooldown_s", "base_url",
        "instagram_links_enabled", "instagram_profiles_enabled", "meta_graph_token", "meta_ig_user_id",
        "profile_max_video_seconds", "selfhosted", "admin_require_2fa", "instagram_batch_free", "instagram_batch_max",
        "max_videos_per_request", "enabled_models", "whisper_threads")}
    # The long-standing suite exercises the limit machinery with small, hosted-style limits and the hosted rules
    # (two-factor for admins, premium gating, e-mail/Google sign-in). The self-hosted edition ships generous
    # defaults and local sign-in; tests/test_selfhosted.py switches `selfhosted` on explicitly.
    settings.selfhosted = False
    settings.admin_require_2fa = "true"
    settings.max_requests_per_day = 5
    settings.max_audio_minutes_per_day = 30
    settings.max_video_minutes = 10
    settings.max_upload_mb = 50
    settings.max_videos_per_request = 10
    settings.instagram_batch_free = 5
    settings.instagram_batch_max = 50
    settings.global_max_requests_per_day = 200
    settings.global_max_audio_minutes_per_day = 600
    settings.data_dir = tmp_path / "data"
    settings.secret_key = "test-secret"
    settings.min_free_ram_mb = 0
    settings.max_cpu_percent = 101
    settings.min_free_disk_mb = 0
    settings.instagram_profiles_enabled = True   # batch machinery is tested; production default is off
    settings.meta_graph_token = "test-token"     # placeholder so profile batches count as configured;
    settings.meta_ig_user_id = "1784"            # listings are faked in unit tests, never sent to Meta
    limiter.reset()
    engine = FakeEngine()
    monkeypatch.setattr(jobs, "ENGINE", engine)
    yield engine
    for k, v in defaults.items():
        setattr(settings, k, v)


@pytest.fixture
def engine(isolated):
    return isolated


@pytest.fixture
def client():
    with TestClient(create_app(start_worker=False)) as c:
        yield c


def outbox_token() -> str:
    files = sorted(settings.outbox_dir.glob("*.eml"))
    assert files, "no email in dev outbox"
    m = re.search(r"#token=([A-Za-z0-9_\-]+)", files[-1].read_text(encoding="utf-8"))
    return m.group(1)


def sign_in(client: TestClient, email: str = "user@example.com", telemetry: bool = False) -> dict:
    r = client.post("/api/auth/email/start", json={"email": email, "accept_terms": True, "telemetry": telemetry})
    assert r.status_code == 200, r.text
    r = client.post("/api/auth/email/verify", json={"token": outbox_token()})
    assert r.status_code == 200, r.text
    me = client.get("/api/me").json()
    client.headers["X-CSRF-Token"] = me["csrf_token"]
    return me


@pytest.fixture
def user(client):
    return sign_in(client)


def make_video(path: Path, seconds: float = 2.0, audio: bool = True) -> Path:
    """Generate a small real MP4 (test pattern + sine tone) with the bundled ffmpeg."""
    import imageio_ffmpeg

    ff = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=size=160x120:rate=10:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True)
    return path


def submit_link(client, url="https://www.instagram.com/reel/ABCdef123/", max_videos=1):
    return client.post("/api/jobs", data={"mode": "link", "url": url, "max_videos": str(max_videos),
                                          "language": "auto", "model": "base"})


def job(client, job_id):
    return client.get(f"/api/jobs/{job_id}").json()["job"]
