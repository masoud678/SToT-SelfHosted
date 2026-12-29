"""Build identifier derived from the files the browser actually runs. It changes whenever any of them changes, so a release
invalidates stale caches by itself: asset URLs and the service-worker cache name both carry it."""
from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"
_PARTS = ("index.html", "sw.js", "manifest.webmanifest")


@lru_cache(maxsize=1)
def build_id() -> str:
    h = hashlib.sha256()
    files = [STATIC / p for p in _PARTS] + sorted((STATIC / "js").glob("*.js")) + sorted((STATIC / "css").glob("*.css"))
    for f in files:
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()[:10]
