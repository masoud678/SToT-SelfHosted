"""Model registry and Whisper transcription (faster-whisper / CTranslate2, CPU).

Premium models are listed for the UI but stay disabled until the owner approves
them. A disabled model is never downloaded or loaded."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .config import settings
from .errors import JobCancelled, RetrievalError


@dataclass(frozen=True)
class ModelInfo:
    id: str            # faster-whisper model name
    tier: str          # Standard | Advanced | Professional
    name: str          # technical name shown to the user
    premium: bool


MODELS: tuple[ModelInfo, ...] = (
    ModelInfo("base", "Standard", "Whisper Base", premium=False),
    ModelInfo("large-v3-turbo", "Advanced", "Whisper Large V3 Turbo", premium=True),
    ModelInfo("large-v3", "Professional", "Whisper Large V3", premium=True),
)
DEFAULT_MODEL = "base"


def model_enabled(model_id: str) -> bool:
    info = next((m for m in MODELS if m.id == model_id), None)
    if info is None:
        return False
    if info.premium and not settings.selfhosted:
        # Mission 02: premium models stay disabled until owner approval, even if
        # ENABLED_MODELS lists them.
        return False
    return model_id in settings.enabled_models


def model_catalog() -> list[dict]:
    return [
        {
            "id": m.id, "tier": m.tier, "name": m.name, "premium": m.premium and not settings.selfhosted,
            "enabled": model_enabled(m.id),
            "badge": ("Local" if settings.selfhosted else "Free") if not m.premium or settings.selfhosted else "Coming Soon",
            "default": m.id == DEFAULT_MODEL,
        }
        for m in MODELS
    ]


# Languages offered in the UI. Whisper detects many more when "auto" is chosen.
LANGUAGES = {
    "auto": "Auto-detect", "en": "English", "fa": "Persian", "fr": "French", "es": "Spanish",
    "de": "German", "it": "Italian", "pt": "Portuguese", "ar": "Arabic", "tr": "Turkish",
    "ru": "Russian", "hi": "Hindi", "zh": "Chinese", "ja": "Japanese", "ko": "Korean",
    "nl": "Dutch", "pl": "Polish", "uk": "Ukrainian", "ur": "Urdu", "id": "Indonesian",
}


def probe_duration(path: Path) -> float | None:
    """Media duration in seconds, or None when the container does not say."""
    import av

    try:
        with av.open(str(path)) as c:
            if c.duration:
                return c.duration / 1_000_000
            for s in c.streams.audio:
                if s.duration and s.time_base:
                    return float(s.duration * s.time_base)
    except Exception:
        return None
    return None


def has_audio(path: Path) -> bool:
    import av

    try:
        with av.open(str(path)) as c:
            return len(c.streams.audio) > 0
    except Exception:
        return False


@dataclass
class TranscriptResult:
    text: str
    language: str | None
    duration_s: float
    segments: tuple = ()


class Transcriber:
    """Loads one model lazily and keeps it in memory (single worker => one at a time)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._model = None
        self._model_id: str | None = None

    def _load(self, model_id: str):
        if not model_enabled(model_id):
            raise ValueError(f"Model {model_id} is not enabled")
        if self._model is None or self._model_id != model_id:
            from faster_whisper import WhisperModel

            self._model = None  # release the previous model first
            self._model = WhisperModel(
                model_id, device="cpu", compute_type="int8",
                cpu_threads=settings.whisper_threads, num_workers=1,
                download_root=str(settings.models_dir),
            )
            self._model_id = model_id
        return self._model

    def decode(self, media: Path):
        """Extract 16 kHz mono float32 audio from the media file with PyAV.
        (faster_whisper.audio.decode_audio 1.2.1 is incompatible with PyAV >= 15.)"""
        import av
        import numpy as np

        # Hard cap while decoding: container durations can be missing or false, so the
        # sample count is the only trustworthy length. Memory stays bounded (~38 MB).
        cap = settings.max_video_minutes * 60 * 16000
        out = np.empty(cap, dtype=np.float32)
        n = 0
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)

        def add(frames) -> None:
            nonlocal n
            for f in frames:
                pcm = f.to_ndarray().reshape(-1)
                if n + len(pcm) > cap:
                    raise RetrievalError("video_too_long",
                                         f"The video is longer than {settings.max_video_minutes} minutes.")
                out[n:n + len(pcm)] = pcm / 32768.0
                n += len(pcm)

        with av.open(str(media)) as container:
            if not container.streams.audio:
                raise RetrievalError("no_audio", "This video has no audio track.")
            for frame in container.decode(container.streams.audio[0]):
                add(resampler.resample(frame))
            add(resampler.resample(None))  # flush
        return out[:n].copy()

    def transcribe(self, audio, model_id: str, language: str | None,
                   on_progress: Callable[[float], None],
                   should_cancel: Callable[[], bool]) -> TranscriptResult:
        with self._lock:
            model = self._load(model_id)
            segments, info = model.transcribe(
                audio, language=language, task="transcribe",  # never translate
                beam_size=5, vad_filter=True, condition_on_previous_text=True,
            )
            duration = float(info.duration or 0.0)
            parts: list[str] = []
            timed = []
            for seg in segments:  # generator: transcription happens while iterating
                if should_cancel():
                    raise JobCancelled()
                parts.append(seg.text.strip())
                if seg.start < 3:
                    timed.append({"start": float(seg.start), "end": float(seg.end), "text": seg.text.strip()})
                if duration > 0:
                    on_progress(min(99.0, seg.end / duration * 100.0))
            text = "\n".join(p for p in parts if p)
            return TranscriptResult(text=text, language=info.language, duration_s=duration, segments=tuple(timed))


transcriber = Transcriber()
