# SToT-SelfHosted

**Instagram speech-to-text and content intelligence that runs on your own computer.**

Paste an Instagram link (or upload a video), get the transcript in the original language, transcribe a profile's latest posts in one batch, and analyze hooks, topics and performance with the built-in **ILIE** engine. Whisper runs locally on your CPU. There is no cloud service, no subscription and no account with anyone: you own the database, the credentials and the Meta app.

<p align="center"><img src="docs/screenshots/01-main-interface.jpg" alt="SToT main interface" width="820"></p>

> **Honest scope.** SToT uses only access that Instagram and Meta allow. It does not use cookies, rotate IP addresses or scrape around restrictions. Some posts cannot be retrieved (rate limits, Meta withholding a video file, private accounts); SToT tells you exactly why and offers **Upload Video**. See [Known limitations](docs/KNOWN_LIMITATIONS.md).

## Important notes

- **Self-hosted.** SToT runs independently on your own computer or server. It does not need, and never contacts, any service operated by the author.
- **Your own Meta credentials.** To use Instagram features you create and configure your own Meta app and connect your own Instagram account ([guide](docs/META_SETUP.md)).
- **No private data included.** The author's Meta credentials, access tokens, private data and server infrastructure are not included or shared in this repository.
- **Instagram access has limits.** Which features work depends on Meta's permissions, your account type, App Review and Meta's API restrictions and rate limits.
- **YouTube is under development.** The integration is not finished and is planned for a future release; it is disabled by default and should be treated as experimental.

## Contents
[Important notes](#important-notes) · [Features](#features) · [Screenshots](#screenshots) · [Architecture](#architecture) · [Quick start](#quick-start) · [Connect Instagram](#connect-your-own-instagram-account) · [ILIE](#ilie-content-intelligence) · [Platforms and hardware](#supported-platforms-and-hardware) · [Limitations](#known-limitations) · [Privacy and security](#privacy-and-security) · [License](#license) · [Acknowledgments](#dependency-acknowledgments)

## Features

- **Single post:** Share → Copy Link → Paste → Start → Result. `/p/`, `/reel/` and `/share/` links; no username field, no second link, ever.
- **Profile batch:** the latest 1–50 videos of an account through Meta's official Business Discovery API (your own Meta app). Every requested post ends in exactly one state: completed, deferred (rate limit, retried a bounded number of times), skipped with a stated reason, or failed. Per-post results and batch totals are shown; failed requests are refunded.
- **Upload Video:** MP4, MOV, M4V, WebM, MKV, 3GP, AVI. Works fully offline.
- **Local Whisper** (`faster-whisper`, CPU, int8): original-language text, automatic language detection, Persian, English and 90+ languages.
- **Outputs:** preview, copy, TXT per post and combined TXT, optional MP3, searchable history with a configurable retention period.
- **ILIE** analytics and learning pipeline, administrator dashboard and four **JSON export** modes (single post, batch, profile, master).
- **Self-hosted administration:** first-run setup wizard, local password sign-in, optional two-factor for the admin pages, configurable limits, encrypted backup and restore, command-line admin tool.
- **Private by default:** listens on `127.0.0.1`, no telemetry leaves the machine, research collection is off and consent-based.
- Responsive web app (works on phones through your own computer or server, installable as a PWA).

## Screenshots

> **All screenshots use synthetic demo data** and were taken from a clean local install of this release (`v1.0.0-beta`, Whisper "base" on CPU). They contain no personal information, no Meta credentials or tokens, and no real Instagram accounts or posts. Instagram features need **your own Meta API credentials and your own Instagram account** ([setup guide](docs/META_SETUP.md)). **YouTube integration is under development** and is not shown.

<table>
<tr>
<td width="50%"><img src="docs/screenshots/01-main-interface.jpg" alt="Main interface"><br><b>1. Main interface</b><br>Paste an Instagram link or upload a video, choose language and model, and start.</td>
<td width="50%"><img src="docs/screenshots/02-single-post.jpg" alt="Single-post transcription"><br><b>2. Single-post transcription</b><br>A real local Whisper run on the bundled <i>synthetic</i> sample video (<code>samples/synthetic_demo_video.mp4</code>).</td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/03-batch.jpg" alt="Batch transcription"><br><b>3. Batch transcription</b><br>A five-post profile batch. <i>Illustration:</i> the rows are fabricated and labelled "synthetic"; a live batch needs your own Meta app.</td>
<td width="50%"><img src="docs/screenshots/04-download-options.jpg" alt="Download options"><br><b>4. Download options</b><br>Per-post TXT, MP3 and video downloads, plus "Download All TXT" (same synthetic batch).</td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/05-ilie-analytics.jpg" alt="ILIE analytics"><br><b>5. ILIE analytics</b><br>Admin dashboard over <i>synthetic</i> data from <code>tools/seed_demo_data.py</code>: 3 demo accounts, 42 posts.</td>
<td width="50%"><img src="docs/screenshots/06-json-export.jpg" alt="JSON export"><br><b>6. JSON export</b><br>Master, single-post, profile and batch exports, validated against schema 6.0 before download (synthetic data).</td>
</tr>
</table>

How the screenshots were made: items 1, 2, 5 and 6 are the running application. Items 3 and 4 show the real batch screen rendered with a fabricated, clearly labelled response, because a live profile batch cannot be run without a user-owned Meta app. Live Meta, mobile-device and public-HTTPS behaviour is listed as not verified in the [verification status](#verification-status-v100-beta).

## Architecture

```mermaid
flowchart LR
  B["Browser<br/>(desktop / phone)"] --> A["SToT (FastAPI, one process)"]
  A --> Q["Job queue + worker"]
  Q --> I["Instagram layer<br/>Meta Graph API (your app)<br/>anonymous best effort"]
  Q --> W["Whisper (CPU)<br/>PyAV + FFmpeg"]
  Q --> L["ILIE engine"]
  A --> D[("SQLite + local files")]
  L --> D
  W -. "model downloaded once" .-> H["Hugging Face"]
```

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quick start

**Docker (Windows, macOS, Linux):**
```bash
git clone https://github.com/masoud678/SToT-SelfHosted.git && cd SToT-SelfHosted
cp .env.example .env
docker compose up -d --build
docker compose logs app          # shows the one-time setup token
```
**Without Docker:** `scripts/install.sh` then `scripts/start.sh` (Linux/macOS) or `scripts\install.bat` then `scripts\start.bat` (Windows). Needs Python 3.11 or newer.

Open **<http://localhost:8000>**, finish the setup page (administrator email, password, token) and you are in. First transcription downloads the Whisper `base` model (~140 MB). Full guide: [docs/INSTALLATION.md](docs/INSTALLATION.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Backup and restore](docs/INSTALLATION.md#backup-and-restore) · [Phone access and HTTPS](docs/MOBILE_AND_HTTPS.md).

| | |
|---|---|
| Start / stop (Docker) | `docker compose up -d` / `docker compose down` |
| Start / stop (native) | `scripts/start.sh` (`Ctrl+C`) · `scripts\start.bat` |
| Reset a password | `python tools/stot_admin.py set-password you@example.com` |

## Connect your own Instagram account

SToT ships with **no** Meta credentials. Create your own Meta developer app (free), add Instagram **Business/Creator** accounts as testers, put `META_APP_ID`, `META_APP_SECRET` and `META_CONFIG_ID` into `.env`, and press **Connect Instagram**. You log in on Meta's own page; SToT never sees your Instagram password and stores the token encrypted.

Required permission: `instagram_basic` only. Eligible accounts: Business or Creator. App Review, Live mode and Business Verification are required only if *other people* will connect their accounts to your instance; a personal instance works in Development mode. Step-by-step: **[docs/META_SETUP.md](docs/META_SETUP.md)**. Provider restrictions: [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md).

## ILIE content intelligence

Rule-based, local and explainable: topic classification (English/Persian), 20 hook types, script structure, caption/CTA, communication style, engagement and virality indicators with peer comparisons, strategy associations marked *evidence* or *exploratory*, a hold-out evaluated learning pipeline (a version is activated only when the gate passes) and four admin-only JSON export modes. Scores are indicators, not guarantees. See [docs/ILIE.md](docs/ILIE.md).

## Supported platforms and hardware

| | |
|---|---|
| OS | Windows 10/11, macOS 12+, Linux (x86-64 and ARM64) |
| Run with | Docker (Compose v2) or Python 3.11–3.14 |
| CPU / RAM / disk | 2 cores / 2 GB / 3 GB minimum; 4+ cores, 8 GB and 10 GB recommended for larger models |
| GPU | Not required |
| Network | First model download, Instagram access. Uploaded videos work offline |
| FFmpeg | Bundled through PyAV and `imageio-ffmpeg`; nothing to install |

## Verification status (v1.0.0-beta)

| Area | Status |
|---|---|
| Local transcription, upload, history, TXT, ILIE dashboard, four JSON exports | **Tested** on a clean install with real local Whisper (synthetic sample), and by the automated suite |
| Install scripts and clean start on Windows, Linux, macOS; Docker build and start; test suite on all three systems; secret scan; dependency audit | **Verified by GitHub Actions** (see the Actions tab) |
| Connect Instagram, single post, profile batch, Business Discovery (Meta) | **Not verified live.** Needs your own Meta app; covered by mocked tests only. Meta may withhold media, rate-limit or restrict accounts. |
| Mobile browsers (phone or tablet reaching your computer over the LAN or HTTPS) | **Not verified on real devices.** Documented in [docs/MOBILE_AND_HTTPS.md](docs/MOBILE_AND_HTTPS.md). |
| HTTPS on a public domain (reverse proxy, OAuth callbacks, 2FA for the admin area) | **Not verified live.** Documented; test it yourself before exposing anything to the internet. |
| YouTube | **Under development**, disabled by default; live tests are skipped |

## Known limitations

- Instagram frequently rate-limits anonymous access (HTTP 429); Meta does not return video files for some accounts; the owner of an arbitrary pasted post cannot be identified without Meta's oEmbed permission; private accounts, stories and carousels are not supported.
- Whisper accuracy depends on audio quality and language; no diarization or translation.
- YouTube support is under development (planned for a future release) and disabled by default. ILIE scores are heuristics.
- Docker deployment was built from the files in this repository; see the test report for exactly what was and was not run.

Full list: [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md).

## Privacy and security

Everything stays on your machine: database, transcripts, tokens (AES-GCM encrypted), models. No telemetry, analytics, ads or external CDN. Admin pages are served only on private addresses or HTTPS and need two-factor on public HTTPS. Hardened container (read-only filesystem, no capabilities). Details: [SECURITY.md](SECURITY.md), [legal/PRIVACY_POLICY.md](legal/PRIVACY_POLICY.md) (a template: edit it before letting others use your instance).

## Responsible use

Process only content you own or are allowed to process, and follow Instagram's, Meta's and YouTube's terms. SToT is not affiliated with or endorsed by Instagram or Meta.

## License

Original source code and documentation: **Apache License 2.0** ([LICENSE](LICENSE), [NOTICE](NOTICE)). Third-party packages keep their own licenses ([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md), [docs/LICENSE_AUDIT.md](docs/LICENSE_AUDIT.md)). The SToT name, logo and icons are branding and are not licensed for reuse in other products ([docs/BRAND_AND_ASSETS.md](docs/BRAND_AND_ASSETS.md); asset rights are still being verified). No prebuilt Docker images are published because the bundled FFmpeg build is GPL.

## Dependency acknowledgments

SToT is built on excellent open-source work: [FastAPI](https://fastapi.tiangolo.com/) / [Starlette](https://www.starlette.io/) / [Uvicorn](https://www.uvicorn.org/), [Pydantic](https://docs.pydantic.dev/), [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and [CTranslate2](https://github.com/OpenNMT/CTranslate2) with [OpenAI Whisper](https://github.com/openai/whisper) models, [PyAV](https://github.com/PyAV-Org/PyAV), [FFmpeg](https://ffmpeg.org/) (via imageio-ffmpeg), [yt-dlp](https://github.com/yt-dlp/yt-dlp), [HTTPX](https://www.python-httpx.org/), [cryptography](https://cryptography.io/), [NumPy](https://numpy.org/), [psutil](https://github.com/giampaolo/psutil), [joserfc](https://jose.authlib.org/), [itsdangerous](https://itsdangerous.palletsprojects.com/). Full list with licenses: [docs/LICENSE_AUDIT.md](docs/LICENSE_AUDIT.md).
