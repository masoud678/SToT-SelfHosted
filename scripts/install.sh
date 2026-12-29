#!/usr/bin/env bash
# SToT self-hosted installer for Linux and macOS (no Docker): creates a virtual environment, installs the dependencies
# and prepares the local configuration. Needs Python 3.11 or newer (3.14 is what the Docker image uses).
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for c in python3.14 python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then PY="$c"; break; fi
  done
fi
[ -n "$PY" ] || { echo "Python 3.11 or newer is required. Install it from https://www.python.org/downloads/ and run this again."; exit 1; }
echo "Using $($PY --version)"

"$PY" -m venv .venv
.venv/bin/python -m pip install --upgrade pip >/dev/null
.venv/bin/python -m pip install -r requirements.txt
[ -f .env ] || cp .env.example .env
mkdir -p data backups
echo
echo "Installed. FFmpeg is bundled (imageio-ffmpeg and PyAV), so no system FFmpeg is needed."
echo "Optional: download the speech model now (otherwise it is fetched on first use):  .venv/bin/python tools/download_models.py"
echo "Start:  ./scripts/start.sh"
