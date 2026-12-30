# SToT-SelfHosted v1.0.0-beta — release notes

**Status: beta.** First public-ready build of the self-hosted edition. Core local features are tested; Meta-dependent and mobile paths are **not verified live** (see below).

## Important notes
- **Self-hosted:** SToT runs independently on your own system or server.
- **Meta API:** you must create and configure your own Meta API credentials and connect your own Instagram account.
- **Security:** the author's Meta credentials, access tokens, private data and server infrastructure are not included or shared.
- **Instagram access:** available features depend on Meta's permissions and API restrictions.
- **YouTube:** integration is under development and planned for a future release.

## What it is
A self-hosted web app that turns speech in videos into text with a local Whisper model (CPU), keeps a searchable history, and offers an admin-only
**ILIE Content Intelligence** dashboard (hook and content analysis, performance and virality analytics, four JSON export modes, a learning/evaluation
pipeline that never activates itself). Runs on your own computer at `http://localhost:8000`. No cloud account, no subscription, no telemetry to the author.

## Highlights
- First-run `/setup` with a one-time token; one local password for sign-in and the admin area; admin pages only on localhost, private networks or HTTPS.
- Local Whisper transcription (bundled FFmpeg; no system FFmpeg needed), video upload, supported public-link downloads, history, TXT export.
- Instagram through **your own Meta app** (single post and profile batch with bounded retries); YouTube is under development (planned for a future release) and disabled by default.
- ILIE dashboard and four JSON export modes (master, single post, profile, batch; schema 6.0).
- Docker Compose, Windows/macOS/Linux install scripts, backup and restore, configurable limits, synthetic demo data, secret scanner.

## Install in three lines
Windows `scripts\install.bat` then `scripts\start.bat` · macOS/Linux `./scripts/install.sh && ./scripts/start.sh` · Docker `cp .env.example .env && docker compose up -d --build`.
Repository: https://github.com/masoud678/SToT-SelfHosted (private until the owner approves publication).

Then open http://localhost:8000 and finish the setup with the token printed in the terminal (or `data/SETUP_TOKEN.txt`).

## Verified
- Clean install on Windows with real local transcription, history, TXT, ILIE refresh and all four JSON exports.
- Network egress during that run: only the Hugging Face model download.
- ~600 automated tests passed in groups, plus browser tests; skipped tests are live-credential tests only.
- Dependency audit: no known vulnerabilities. Secret scan of the tree and history: clean.
- GitHub Actions (see the repository's Actions tab) runs the tests on Ubuntu, Windows and macOS, the install scripts and a clean start on all three, the Docker build and start, the secret scan and `pip-audit`.

## NOT verified live (be honest with users)
- **Instagram via Meta**: Connect Instagram, single-post retrieval, profile batch and Business Discovery were never run against Meta, because no Meta credentials are shipped.
  Meta may withhold media URLs, rate-limit, or restrict app/account types; oEmbed needs its own App Review. See `docs/META_SETUP.md` and `docs/KNOWN_LIMITATIONS.md`.
- **Mobile browsers** reaching your computer over the LAN or HTTPS: documented in `docs/MOBILE_AND_HTTPS.md`, not tested on devices.
- **YouTube** (under development, disabled by default) and **public-domain HTTPS deployment**.

## Known limitations
Instagram extraction is not unrestricted: it depends on your Meta app, permissions, account type and Meta's rate limits. CPU transcription is slower than real time on weak machines.
Single process / single worker by design. See `docs/KNOWN_LIMITATIONS.md`.

## License and assets
Apache-2.0 for original code. SToT name/logo/icons: branding, not licensed for reuse; rights verification pending. No prebuilt Docker images (the bundled FFmpeg is GPL-built).
Third-party notices: `THIRD_PARTY_NOTICES.md`, `docs/LICENSE_AUDIT.md`.
