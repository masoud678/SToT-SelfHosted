# Final public-release checklist

Nothing has been published. Tick every box before making the repository public. Items marked **OWNER** need a decision or an action only the owner can take.

## A. Decisions (OWNER)
- [x] **License: Apache-2.0** (owner decision, 2026-12-29): `LICENSE`, `NOTICE` and `THIRD_PARTY_NOTICES.md` added. Replace the copyright holder line in `NOTICE` if you want your own name on it.
- [ ] **Logo, wordmark and icons** may be published (`static/img/stot-*.png`, `static/icons/v3/`); keep the brand carve-out in `docs/BRAND_AND_ASSETS.md`.
- [ ] **Icon set provenance** confirmed for `static/img/icons.svg` (original work or a permissive set).
- [ ] **Attribution text** in the footer ("SToT open source") and README is what you want (the earlier hosted edition carried the owner company name in its footer; it was removed from this edition).
- [ ] **Do not publish a prebuilt Docker image** unless you accept the GPL obligations of the FFmpeg binary inside `imageio-ffmpeg` (see license audit).
- [x] Repository: https://github.com/masoud678/SToT-SelfHosted (created **private**; `<you>` placeholders replaced).
- [ ] Enable GitHub *private vulnerability reporting* (Settings > Security; referenced by `SECURITY.md`) and *secret scanning + push protection*.

## B. Content already verified in this folder
- [x] No production database, user data, tokens, owner password or recovery data, ILIE research records, backups, logs or downloaded third-party media (see `docs/SECRET_SCAN_REPORT.md`).
- [x] No reference to the original hosted deployment or its server, the owner's Meta app/credentials/Instagram account or Google OAuth client; enforced by automated tests (`tests/test_selfhosted.py`).
- [x] Payments, plans, premium gating, the private collector sidecar and the unused `instaloader` scraper were removed.
- [x] Secret scan of the working tree and of the git history: clean.
- [x] Dependency and asset license audit (`docs/LICENSE_AUDIT.md`).
- [x] Clean-install test (fresh folder, fresh virtual environment, fresh data) with real local transcription and ILIE export (`docs/TEST_REPORT.md`).
- [x] Network egress during the clean-install run recorded: only the Hugging Face model download (`docs/TEST_REPORT.md`).

## C. Do before the first push
- [ ] Re-run `python tools/scan_secrets.py --history` and `python -m pytest -q` on the final commit.
- [ ] Confirm `git status` shows no `.env`, `data/`, `research_data/`, `backups/`, `.venv/`.
- [ ] Review `legal/PRIVACY_POLICY.md` and `legal/TERMS_OF_USE.md` (templates) for your own wording; they are served by every instance at `/legal`.
- [x] (done by CI, run 52663715783) Run the Docker path once on a machine with Docker (`docker compose up -d --build`, open `/setup`): it was **not** run on the development PC (no Docker there). The included GitHub Actions workflow (`.github/workflows/ci.yml`) does it on the first push; push to a **private** repository first and check that CI is green.
- [ ] Test **Meta-dependent features** with your own Meta app (Connect Instagram, single post, profile batch): they could not be tested live here because the owner's credentials are, by design, not part of this repository.
- [ ] Record the demo video ([package](video/VIDEO_DEMO_PACKAGE.md)) using only your own account/posts.

## CI evidence (private repository, commit `Fix CI: executable install scripts...`)
- [x] Tests on Ubuntu, Windows and macOS: 582 passed, 66 skipped on each (skips = live-credential tests).
- [x] Install scripts + clean start (`/healthz`, first-run `/setup`, token file, admin API closed to anonymous) on Ubuntu, Windows and macOS.
- [x] Docker image build and clean startup (health check, first-run page, setup token in the logs).
- [x] Secret scan of the full history and `pip-audit`.
- [ ] **Still unverified live:** Meta features with a real Meta app; mobile browsers on a real device; HTTPS on a public domain.

## D. Switching to public (OWNER approval required)
- [ ] Final owner approval given in writing.
- [ ] Logo/icon rights confirmed (or replace the assets), see `docs/BRAND_AND_ASSETS.md`.
- [ ] Optional: replace the copyright holder line in `NOTICE`.
- [ ] Re-run CI on the final commit; all jobs green.
- [ ] Settings > General > Change visibility > Public (only the owner does this).
- [ ] Add topics (`self-hosted`, `whisper`, `instagram`, `transcription`, `fastapi`), publish the release `v1.0.0-beta` (currently a **draft pre-release**) and add the demo-video link.
- [ ] Do not announce Instagram "unrestricted extraction": keep the *Known limitations* section.
