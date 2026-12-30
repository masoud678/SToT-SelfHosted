# Final public-release checklist

Nothing has been published. Tick every box before making the repository public. Items marked **OWNER** need a decision or an action only the owner can take.

## A. Decisions (OWNER)
- [x] **License: Apache-2.0** (owner decision, 2026-12-29): `LICENSE`, `NOTICE` and `THIRD_PARTY_NOTICES.md` added. Replace the copyright holder line in `NOTICE` if you want your own name on it.
- [ ] **Brand images and icon artwork**: rights confirmation, see *Asset permissions* below and `docs/ASSET_PERMISSIONS.md`.
- [ ] **Attribution text** in the footer ("SToT open source") and README is what you want (the earlier hosted edition carried the owner company name in its footer; it was removed from this edition).
- [ ] **Do not publish a prebuilt Docker image** unless you accept the GPL obligations of the FFmpeg binary inside `imageio-ffmpeg` (see license audit).
- [x] Repository: https://github.com/masoud678/SToT-SelfHosted (created **private**; `<you>` placeholders replaced).
- [ ] Enable private vulnerability reporting right after going public (not possible while private; see *GitHub security features*).

## B. Content already verified in this folder
- [x] No production database, user data, tokens, owner password or recovery data, ILIE research records, backups, logs or downloaded third-party media (see `docs/SECRET_SCAN_REPORT.md`).
- [x] No reference to the original hosted deployment or its server, the owner's Meta app/credentials/Instagram account or Google OAuth client; enforced by automated tests (`tests/test_selfhosted.py`).
- [x] Payments, plans, premium gating, the private collector sidecar and the unused `instaloader` scraper were removed.
- [x] Secret scan of the working tree and of the git history: clean.
- [x] Dependency and asset license audit (`docs/LICENSE_AUDIT.md`).
- [x] Clean-install test (fresh folder, fresh virtual environment, fresh data) with real local transcription and ILIE export (`docs/TEST_REPORT.md`).
- [x] Network egress during the clean-install run recorded: only the Hugging Face model download (`docs/TEST_REPORT.md`).

## C. Before going public (status)
- [x] Secret scan (history) and the full test suite run in CI on the pushed commits; re-run if anything changes.
- [x] Confirmed: `git status` shows no `.env`, `data/`, `research_data/`, `backups/`, `.venv/`.
- [ ] Review `legal/PRIVACY_POLICY.md` and `legal/TERMS_OF_USE.md` (templates) for your own wording; they are served by every instance at `/legal`.
- [x] (done by CI, run 52663715783) Run the Docker path once on a machine with Docker (`docker compose up -d --build`, open `/setup`): it passes in CI.
- [ ] Test **Meta-dependent features** with your own Meta app (Connect Instagram, single post, profile batch): they could not be tested live here because the owner's credentials are, by design, not part of this repository.
- [ ] Record the demo video ([package](video/VIDEO_DEMO_PACKAGE.md)) using only your own account/posts.

## CI evidence (private repository)
- [x] Latest run on `main` is green (all 8 jobs, commit "Docs: CI evidence, repository URL, publication checklist"; re-check after any later push).
- [x] Tests on Ubuntu, Windows and macOS: 582 passed, 66 skipped on each (skips = live-credential tests).
- [x] Install scripts + clean start (`/healthz`, first-run `/setup`, token file, admin API closed to anonymous) on Ubuntu, Windows and macOS.
- [x] Docker image build and clean startup (health check, first-run page, setup token in the logs).
- [x] Secret scan of the full history and `pip-audit`.

## Independence from the owner's infrastructure (verified 2026-12-30)
- [x] Tree and full git history scanned for the production server's IP address, host names, provider ID, the owner's name/e-mail and hosted-site strings: none.
- [x] Clean-install run: the only outbound connections were the Hugging Face model download.
- [x] Git author of every commit is `SToT Release <release@example.invalid>`; no personal e-mail in history.
- [x] CI runs on GitHub-hosted runners with no secrets configured, and passes.

## GitHub security features (state on 2026-12-30)
- [x] Dependabot alerts: enabled. Dependabot security updates: enabled. `.github/dependabot.yml` keeps pip, Docker and Actions up to date.
- [ ] **Private vulnerability reporting:** not available while the repository is private (GitHub returns 404). Turn it on right after going public: Settings > Advanced Security > Private vulnerability reporting > Enable. `SECURITY.md` points to it.
- [ ] **Secret scanning and push protection:** not available for a private personal repository ("not available for this repository"). They are free and on by default for public repositories; verify under Settings > Advanced Security right after going public.

## Asset permissions
- [ ] **OWNER:** confirm rights for the brand images and the project vector artwork (`docs/ASSET_PERMISSIONS.md`, first two rows). Replace them if unsure.
- [ ] **OWNER:** decide about the Google "G" mark and the Instagram/YouTube glyphs (third-party trademarks, nominative use; see the same table).

## Documented as NOT verified (README "Verification status", release notes, `docs/KNOWN_LIMITATIONS.md`)
- [x] Live Meta integration (Connect Instagram, single post, profile batch, Business Discovery).
- [x] Mobile browsers on real devices.
- [x] HTTPS on a public domain.
- [x] YouTube: under development, planned for a future release, disabled by default.

## D. Switching to public (OWNER approval required; nothing below has been done)
- [ ] Written owner approval.
- [ ] Asset rights confirmed (above).
- [ ] Optional: replace the copyright holder line in `NOTICE`.
- [ ] Re-run CI on the final commit; all jobs green; `python tools/scan_secrets.py --history` clean.
- [ ] Settings > General > Change visibility > **Public** (only the owner does this).
- [ ] Immediately enable Private vulnerability reporting; confirm secret scanning and push protection are on.
- [ ] Publish the draft pre-release `v1.0.0-beta` (it creates the tag).
- [ ] Add topics (`self-hosted`, `whisper`, `instagram`, `transcription`, `fastapi`) and, when recorded, the demo-video link.
- [ ] Do not announce Instagram "unrestricted extraction"; keep the *Known limitations* and *Verification status* sections.
