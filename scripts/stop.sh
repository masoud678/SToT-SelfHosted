#!/usr/bin/env bash
# Stop a background SToT started with ./scripts/start.sh --background
cd "$(dirname "$0")/.."
if [ -f data/stot.pid ] && kill "$(cat data/stot.pid)" 2>/dev/null; then rm -f data/stot.pid; echo "Stopped."; else echo "No background SToT is running."; fi
