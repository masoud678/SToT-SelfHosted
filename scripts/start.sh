#!/usr/bin/env bash
# Start SToT on this computer: http://localhost:8000  (Ctrl+C stops it; ./scripts/stop.sh stops a background run)
set -euo pipefail
cd "$(dirname "$0")/.."
[ -x .venv/bin/python ] || { echo "Run ./scripts/install.sh first."; exit 1; }
PORT_VALUE="$(grep -E '^PORT=' .env 2>/dev/null | tail -1 | cut -d= -f2 || true)"
export PORT="${PORT_VALUE:-8000}"
if [ "${1:-}" = "--background" ]; then
  nohup .venv/bin/python run.py > data/stot.log 2>&1 &
  echo $! > data/stot.pid
  sleep 3
  echo "Started in the background (log: data/stot.log). Open http://localhost:$PORT"
  grep -h "FIRST RUN" data/stot.log 2>/dev/null || true
else
  echo "Open http://localhost:$PORT  (first run: the setup token is printed below)"
  exec .venv/bin/python run.py
fi
