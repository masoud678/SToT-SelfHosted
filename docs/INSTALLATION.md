# Installation guide

SToT runs on **Windows, macOS and Linux**. Pick one way: **Docker** (recommended, identical everywhere) or a **native Python install**. Both end at <http://localhost:8000>.

## Requirements

| | Minimum | Comfortable |
|---|---|---|
| CPU | 2 cores, 64-bit (x86-64 or ARM64) | 4+ cores |
| RAM | 2 GB free (Whisper `base`) | 8 GB (for `large-v3-turbo`) |
| Disk | 3 GB (image, dependencies, model) | 10 GB+ (larger models, history) |
| Internet | needed for the first model download and for Instagram | |
| Software | Docker Desktop / Docker Engine **or** Python 3.11 – 3.14 | |

FFmpeg does **not** need to be installed: PyAV and `imageio-ffmpeg` bundle it. No GPU is required; transcription runs on the CPU with `faster-whisper` (int8).

## A. Docker (Windows, macOS, Linux)

```bash
git clone https://github.com/masoud678/SToT-SelfHosted.git
cd SToT-SelfHosted
cp .env.example .env            # Windows PowerShell: Copy-Item .env.example .env
docker compose up -d --build
docker compose logs app         # prints the one-time setup token on first run
```

Open <http://localhost:8000>. It redirects to **/setup**: enter the administrator email, a password (12+ characters), the setup token from the log (or from the volume file `/app/data/SETUP_TOKEN.txt`) and accept the terms.

| Task | Command |
|---|---|
| Start | `docker compose up -d` |
| Stop (data is kept) | `docker compose down` |
| Logs | `docker compose logs -f app` |
| Update | `git pull && docker compose up -d --build` |
| Remove everything including data | `docker compose down -v` ⚠ deletes the database |
| Admin command line | `docker compose exec app python tools/stot_admin.py status` |

The port is published on `127.0.0.1` only. Data lives in the named volumes `stot_data` (database, secret key, telemetry), `stot_research`, `stot_backups` and `stot_models` (Whisper models, downloaded on first use).

## B. Native install

### Linux and macOS
```bash
git clone https://github.com/masoud678/SToT-SelfHosted.git && cd SToT-SelfHosted
./scripts/install.sh            # creates .venv, installs requirements, copies .env.example to .env
./scripts/start.sh              # foreground;  ./scripts/start.sh --background  and  ./scripts/stop.sh  also exist
```

### Windows (PowerShell or double-click)
1. Install Python 3.11+ from <https://www.python.org/downloads/> (tick "Add python.exe to PATH" or keep the `py` launcher).
2. Run `scripts\install.bat` (or `powershell -ExecutionPolicy Bypass -File scripts\install.ps1`).
3. Run `scripts\start.bat`. Stop with `Ctrl+C`.

Optional: download the speech model ahead of time so the first transcription is not delayed: `python tools/download_models.py` (inside the virtual environment: `.venv/bin/python` or `.venv\Scripts\python.exe`).

## First start

1. Open <http://localhost:8000>; the setup page appears only while no administrator exists.
2. The one-time token is printed in the console / `docker compose logs app` and stored in `data/SETUP_TOKEN.txt`. It is deleted when setup finishes.
3. After setup you are signed in. The same password opens the admin pages at <http://localhost:8000/admin/login>. On a private address two-factor is optional (`ADMIN_REQUIRE_2FA=auto`); it becomes mandatory automatically when `BASE_URL` is a public `https://` address.
4. Optional: connect your own Instagram account ([Meta setup](META_SETUP.md)).
5. Quick check: upload a short video with speech (Upload Video). The first run downloads the model (~140 MB for `base`).

## Configuration

Everything is in `.env` (see the commented `.env.example`): limits per day and per request, upload size, models, ports, admin rules, Meta credentials. Restart after editing.

## Local administration

```bash
python tools/stot_admin.py status
python tools/stot_admin.py set-password you@example.com   # forgotten password
python tools/stot_admin.py add-user friend@example.com    # an extra local account
python tools/stot_admin.py reset-2fa                      # forgotten authenticator
```

## Backup and restore

Backups are AES-256-GCM encrypted with a passphrase of your choice and contain the database, the administrator credential, the generated secret key, the research store and telemetry (not temporary media or models).

```bash
# create (keeps the newest 7)         Docker:  docker compose exec -e BACKUP_PASSPHRASE='<passphrase>' app python tools/backup.py create /backups
python tools/backup.py create ./backups
python tools/backup.py verify ./backups/<file>.itbk
# restore: stop SToT first
docker compose down && python tools/backup.py restore ./backups/<file>.itbk     # native
docker compose run --rm -e BACKUP_PASSPHRASE='<passphrase>' app python tools/backup.py restore /backups/<file>.itbk
```

With Docker the backups live in the volume `stot_backups` (mounted at `/backups`); copy them to your computer with `docker compose cp app:/backups/. ./backups/` (and back with `docker compose cp ./backups/. app:/backups/`). The restore command is run against that volume. The previous files are kept beside the restored ones with a `.pre-restore` suffix. Store the passphrase in a password manager: without it a backup cannot be opened. Copy backups off the machine regularly.

## Stop, update, uninstall

- Native: `Ctrl+C` (or `./scripts/stop.sh`). Update: `git pull` then `./scripts/install.sh` again.
- Docker: see the table above.
- Uninstall: delete the folder (native) or `docker compose down -v` (Docker). Export a backup first if you want to keep your data.
