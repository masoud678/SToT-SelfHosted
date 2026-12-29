"""Download the Whisper speech model(s) in advance so the first transcription does not wait.

    python tools/download_models.py            # the models listed in ENABLED_MODELS (default: base, about 140 MB)
    python tools/download_models.py base large-v3-turbo

Models come from the Hugging Face hub (https://huggingface.co/Systran). After the download SToT runs fully offline
for uploaded videos."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings  # noqa: E402


def main() -> None:
    from faster_whisper.utils import download_model

    names = sys.argv[1:] or list(settings.enabled_models)
    settings.ensure_dirs()
    for name in names:
        print("Downloading", name, "->", settings.models_dir, flush=True)
        download_model(name, cache_dir=str(settings.models_dir))
    print("Done.")


if __name__ == "__main__":
    main()
