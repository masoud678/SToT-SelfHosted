"""Run SToT directly (no Docker):  python run.py   ->  http://localhost:8000

Settings come from the .env file in this folder (see .env.example). HOST defaults to 127.0.0.1 so the app is only
reachable from this computer; read docs/MOBILE_AND_HTTPS.md before changing it."""
import os

from app.config import settings  # noqa: F401  (loads .env into the environment before the values below are read)

import uvicorn

if __name__ == "__main__":
    uvicorn.run("app.main:app", host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", 8000)),
                workers=1,          # one process: the queue, worker and rate limiter are in-process
                access_log=False)   # access logs would record search terms and OAuth codes
