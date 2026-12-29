# Troubleshooting

## Setup and sign-in

| Problem | Fix |
|---|---|
| `/setup` asks for a token and I cannot find it | Native: `data/SETUP_TOKEN.txt` and the console output. Docker: `docker compose logs app \| grep "FIRST RUN"`. If the file is gone, setup is already done: sign in, or create the administrator with `python tools/stot_admin.py create-admin you@example.com`. |
| "The setup token is not correct" | Copy the token without spaces. A new token is generated every time the server starts while no administrator exists. |
| Forgot the password | `python tools/stot_admin.py set-password you@example.com` (Docker: `docker compose exec app python tools/stot_admin.py set-password you@example.com`). |
| Lost the authenticator device | `python tools/stot_admin.py reset-2fa`, then sign in to `/admin/login` and enrol again. |
| "Request rejected" / `invalid_origin` after sign-in | Open SToT at exactly the address in `BASE_URL`. `localhost` and `127.0.0.1` are both accepted for a local instance; other host names must be set as `BASE_URL`. |
| `/admin` gives "Not found" | The admin pages are only served on `localhost`/private addresses or over HTTPS. Fix `BASE_URL` ([Mobile and HTTPS](MOBILE_AND_HTTPS.md)). |
| Signed out all the time over http on a LAN address | Safari refuses `Secure` cookies on plain http. Use HTTPS or `localhost`. |

## Installation

| Problem | Fix |
|---|---|
| `pip install` fails building `av` or `ctranslate2` | Use Python 3.11–3.14 (64-bit) with a current `pip`: `python -m pip install --upgrade pip`. On ARM Linux install the system packages for your distribution's Python headers. |
| Docker: `port is already allocated` | Change `PORT` in `.env` (and `BASE_URL`), then `docker compose up -d`. |
| Docker: container restarts immediately | `docker compose logs app`. Typical causes: an invalid value in `.env` (for example a non-numeric limit). |
| Windows: scripts are blocked | Run through the `.bat` files, or `powershell -ExecutionPolicy Bypass -File scripts\install.ps1`. |
| Not enough memory | Lower `WHISPER_THREADS`, keep `ENABLED_MODELS=base`, close other programs. SToT refuses new work when free RAM/disk drop below `MIN_FREE_RAM_MB` / `MIN_FREE_DISK_MB`. |

## Transcription

| Problem | Fix |
|---|---|
| First job takes minutes to start | The model (~140 MB for `base`) is downloading from Hugging Face. Pre-download it: `python tools/download_models.py`. Offline machines: copy a `faster-whisper` model folder into the models directory. |
| "Unsupported or corrupted media" | Upload MP4, MOV, M4V, WebM, MKV, 3GP or AVI up to `MAX_UPLOAD_MB`. Re-encode with FFmpeg if the file is unusual. |
| "Daily limit reached" | Limits are yours to set: `MAX_REQUESTS_PER_DAY`, `MAX_AUDIO_MINUTES_PER_DAY`, `MAX_UPLOAD_MB` in `.env`. They reset at `QUOTA_RESET_HOUR` (UTC by default). |
| Job stuck "queued" | One job per user runs at a time. Cancel it in the UI or check `/healthz` (`worker_waiting` shows why the worker is paused, for example low disk). |

## Instagram

| Message | Meaning and fix |
|---|---|
| "Instagram is rate limiting" / HTTP 429 | Instagram refused anonymous access from your address. Wait, connect your own Meta app, or upload the video. SToT retries deferred posts a limited number of times only. |
| "The owner of this post cannot be determined" | Meta does not provide it without oEmbed permission. Use Upload Video. |
| "Video not available from Meta" | The account's posts are listed but Meta withheld the file. Upload the video. |
| Connect Instagram button missing | `INSTAGRAM_CONNECT_ENABLED=true`, `META_APP_ID`, `META_APP_SECRET` and `META_CONFIG_ID` must be set ([Meta setup](META_SETUP.md)). |
| "Invalid redirect URI" | The URI in Meta must be exactly `{BASE_URL}/auth/instagram/callback`. |

## Diagnostics

- Health: <http://localhost:8000/healthz>
- Logs: console (native) or `docker compose logs -f app`. Access logs are disabled on purpose; secrets and tokens are never logged.
- Database integrity: `sqlite3 data/instatranscribe.db "pragma integrity_check"`.
- Run the automated tests: `python -m pytest -q` (see `requirements-dev.txt`).
