"""Opt-in, short-lived media downloads. No external API or browser needed."""
from __future__ import annotations

import logging
import subprocess
import time
from datetime import timedelta
from pathlib import Path

from .db import db, iso, utcnow
from .errors import JobCancelled

log = logging.getLogger(__name__)
MAX_FILE = 50 * 1024 * 1024
MAX_TOTAL = 256 * 1024 * 1024
RETENTION_HOURS = 24


def _convert(source, output, args, cancelled, timeout=120):
    import imageio_ffmpeg
    command = [imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin', '-hide_banner', '-loglevel', 'error',
               '-y', '-threads', '1', '-filter_threads', '1', '-protocol_whitelist', 'file,pipe', '-i', str(source),
               *args, '-fs', str(MAX_FILE), str(output)]
    deadline = time.monotonic() + timeout
    proc = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        while proc.poll() is None:
            if cancelled():
                raise JobCancelled()
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.15)
        return proc.returncode == 0 and output.is_file() and 0 < output.stat().st_size < MAX_FILE - 1024*1024
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def prepare(source, target, duration, cancelled):
    target.mkdir(parents=True, exist_ok=True)
    output = target / "output.mp3"
    try:
        if _convert(source, output, ["-map","0:a:0","-vn","-c:a","libmp3lame","-b:a","128k","-threads","1"], cancelled):
            return {"mp3": output}
    except JobCancelled:
        raise
    except Exception:
        log.warning("Optional audio export failed")
    output.unlink(missing_ok=True)
    return {}

def purge(conn):
    conn.execute("DELETE FROM media_exports WHERE kind='mp4' OR expires_at <= ?", (iso(utcnow()),))


def store(conn, tid, exports):
    """Inside the transcript transaction. Files cascade with transcript deletion."""
    purge(conn)
    used = conn.execute('SELECT COALESCE(SUM(length(payload)),0) FROM media_exports').fetchone()[0]
    expiry = iso(utcnow() + timedelta(hours=RETENTION_HOURS))
    for kind, path in exports.items():
        size = path.stat().st_size
        if kind != 'mp3' or not 0 < size <= MAX_FILE or used + size > MAX_TOTAL:
            continue
        conn.execute('INSERT INTO media_exports(transcript_id,kind,expires_at,payload) VALUES(?,?,?,?)',
                     (tid, kind, expiry, path.read_bytes()))
        used += size


def available(conn, tid):
    return [r[0] for r in conn.execute("SELECT kind FROM media_exports WHERE kind='mp3' AND transcript_id=? AND expires_at>? ORDER BY kind",
                                      (tid, iso(utcnow())))]


VIDEO_SKIP_CODES = {"no_speech", "over_180s", "no_audio", "no_audio_track"}      # skipped, but the video itself exists


def annotate(conn, items):
    import json

    for item in items:
        item['media_formats'] = available(conn, item['id'])
        st = item.get('source_type') or ''
        meta = item.pop('meta_json', None)
        item['platform'] = 'youtube' if st.startswith('yt_') else ('upload' if st == 'upload' else 'instagram')
        # Instagram videos can be saved from the creator's CDN (resolved fresh on tap); uploads and YouTube never.
        # Availability of the video file is independent of the transcript: a post without speech can still be saved.
        ok_status = item.get('status') == 'completed' or (item.get('status') == 'skipped' and item.get('error_code') in VIDEO_SKIP_CODES)
        item['can_video'] = st in ('post', 'profile', 'own', 'discover') and ok_status
        try:
            m = json.loads(meta or '{}')
        except ValueError:
            m = {}
        item['published_at'] = m.get('timestamp') or m.get('upload_date') or None


def stream(tid, uid, kind):
    """Recheck identity and expiration before opening the BLOB; bounded streaming memory."""
    if kind != 'mp3':
        return
    with db() as conn:
        row = conn.execute('SELECT m.rowid FROM media_exports m JOIN transcripts t ON t.id=m.transcript_id '
                           'WHERE m.transcript_id=? AND t.user_id=? AND m.kind=? AND m.expires_at>?',
                           (tid, uid, kind, iso(utcnow()))).fetchone()
        if row is None:
            return
        with conn.blobopen('media_exports', 'payload', row[0], readonly=True) as blob:
            while chunk := blob.read(256 * 1024):
                yield chunk
