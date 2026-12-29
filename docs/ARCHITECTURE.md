# Architecture

SToT is one Python process (FastAPI + a single in-process worker) with a SQLite database. There is no external service that SToT depends on; the only outbound traffic is to the providers you ask it to fetch from (Instagram / Meta, optionally Google sign-in) and a one-time model download from Hugging Face.

```mermaid
flowchart LR
  subgraph Browser["Your browser (desktop or phone)"]
    UI["SToT web app<br/>(static HTML/JS, PWA)"]
    ADM["Admin dashboard<br/>+ ILIE"]
  end
  subgraph Host["Your computer or server (Docker or Python)"]
    API["FastAPI app<br/>auth - quotas - jobs API"]
    LA["Local auth<br/>/setup, password, admin 2FA"]
    Q["Job queue + worker<br/>(one active job per user)"]
    IG["Instagram layer<br/>link classify - share resolve<br/>owner lookup - batch accounting"]
    TR["Transcriber<br/>PyAV + FFmpeg + faster-whisper (CPU)"]
    ILIE["ILIE engine<br/>classify - hooks - performance - export"]
    DB[("SQLite (WAL)<br/>data/")]
    MOD[("Whisper models<br/>models/")]
    BK["Encrypted backups<br/>tools/backup.py"]
  end
  subgraph Providers["Providers you choose"]
    META["Meta Graph API<br/>(your own Meta app)"]
    INS["instagram.com<br/>(anonymous, rate limited)"]
    HF["Hugging Face<br/>(model download once)"]
  end
  UI --> API
  ADM --> API
  API --> LA
  API --> Q
  Q --> IG
  IG --> META
  IG --> INS
  Q --> TR
  TR --> MOD
  MOD -. first run .-> HF
  Q --> DB
  Q --> ILIE
  ILIE --> DB
  DB --> BK
```

## Request flow

1. **Share → Copy Link → Paste → Start.** `POST /api/jobs` classifies the link (`/p/`, `/reel/`, `/share/`, profile). Share links are resolved with a dedicated cooldown. The post owner is found automatically from your own media, accounts you already looked up, or oEmbed if your app has it; otherwise the user gets the actual restriction and *Upload Video*.
2. The worker retrieves the media (Meta `media_url` from allow-listed CDNs, or anonymous retrieval within a rate-limit-safe budget), extracts audio with PyAV, and runs `faster-whisper`.
3. Every requested post ends in exactly one state: *completed*, *deferred* (rate limit, retried at most 3 times), *skipped with reason* (media unavailable, provider restricted, no speech, no audio track, audio failed, image/carousel, too long, cancelled) or *failed with code*. Failed requests are refunded against the daily quota.
4. Results: preview, TXT (single and combined), history. ILIE stores analysis rows (`ilx_*`) and exports JSON on request (admin only).

## Code map

| Path | Purpose |
|---|---|
| `app/main.py` | App factory, middleware (body limits, security headers), routes for pages |
| `app/local_auth.py`, `app/owner_auth.py`, `app/auth.py`, `app/security.py` | Local setup and sign-in, admin login, optional Google/e-mail sign-in, sessions, CSRF, rate limits |
| `app/api.py`, `app/jobs.py`, `app/quota.py` | Job API, queue and worker, per-post accounting, limits |
| `app/instagram.py`, `app/ig_connect.py`, `app/ig_discovery.py`, `app/meta_graph.py`, `app/post_owner.py` | Link handling, official Meta login, Business Discovery, owner resolution |
| `app/transcriber.py` | Audio decode and Whisper |
| `app/ilie_*.py`, `app/admin_ilie*.py` | ILIE engine, learning, exports, dashboard API |
| `app/research*.py` | Optional consent-based research store (encrypted, off by default) |
| `static/`, `admin_ui/` | Web interface (no build step, no external CDN or fonts) |
| `tools/` | Backup/restore, admin CLI, model download, schema and data-dictionary generators |
| `tests/` | Automated tests (pytest) |

## Storage

`data/instatranscribe.db` (SQLite, WAL), `data/.secret_key` (generated), `data/owner_auth.json` (administrator credential, scrypt hash), `models/` (Whisper), `research_data/` (encrypted, optional). Temporary media is deleted after processing.
