# Test report — SToT Self-Hosted 1.0.0

Date of the runs: 2026-12-29. Machine: Windows 11, 16 GB RAM, CPU only, Python 3.14, no Docker, no WSL.
Everything below was observed in this working folder; nothing is copied from the earlier hosted edition's reports.

## 1. Clean-installation run (real, no mocks)

A fresh copy of the folder was installed with `scripts\install.ps1` into a new virtual environment with an empty `data/` directory,
and started with `python run.py` on `http://localhost:8010` through a launcher that records every outbound DNS lookup and TCP connection.
The Python code (`app/`) of that copy is identical to the release folder except the version constant (`APP_VERSION`, bumped to 1.0.0 afterwards); static files, tools and
tests changed afterwards (the label changes in section 5 were synced to it before the screenshots).

| Step | Result |
|---|---|
| Fresh instance redirects `/` to `/setup` | PASS |
| Wrong setup token refused (403); 5-character password refused (400) | PASS |
| Administrator created with the one-time token; token file deleted afterwards | PASS |
| Signed in; no premium models and no payments in `/api/config` | PASS |
| **Real upload of `samples/synthetic_demo_video.mp4` (26 s) transcribed by local faster-whisper "base"** | PASS, completed in 29 s |
| Transcript contains the spoken words (welcome, synthetic, whisper, hook, question) | PASS |
| TXT download, history entry, sign-out, wrong password refused, sign-in again, `/healthz` | PASS (11 of 11 checks) |
| Administrator sign-in with the same password; `/admin` reachable on localhost without 2FA | PASS |
| ILIE refresh on **synthetic** demo data (`tools/seed_demo_data.py`): 3 accounts, 42 posts, 84 observations, 42 classified, 42 ranked | PASS |
| JSON export, mode **master** (42 records, schema 6.0, validated) | PASS |
| JSON export, mode **single post** (1 record, schema 6.0, validated) | PASS |
| JSON export, mode **profile** (14 records, schema 6.0, validated) | PASS |
| JSON export, mode **batch** (14 records, schema 6.0, validated) | PASS |
| Admin/export API closed to anonymous visitors (404) | PASS |

Issues found and fixed during the run: the demo-data seeder gave posts of different accounts the same shortcode, so ILIE merged them
(fixed); the admin sign-in limiter (5 attempts per 15 minutes) blocked repeated scripted sign-ins, which is the limiter working as designed.

### Network egress and independence from the original server

Every outbound connection of the clean instance during the run (model download, real transcription, ILIE, exports):

```
dns huggingface.co            (3 lookups)
connect <huggingface CDN>:443    (3 connections)
```

Nothing else. No request left for the owner's hosted site, its server, Meta, Google or any other host.
The self-hosted test-suite additionally asserts that the source tree contains no owner-specific host names, addresses, credentials or e-mail
addresses, and only an allow-listed set of external hosts. The only instrumented instance was the one on port 8010; the short-lived second instance
used for the setup-page screenshot was not instrumented. The instance ran with the default `.env` generated from `.env.example` (no credentials of any kind).

## 2. Automated test suite

Run sequentially in small groups with the project virtual environment (`python -I -m pytest -q`). Results of the final runs:

| Group of files | Result |
|---|---|
| admin, admin events/ILIE, auth, backup, consent | 83 passed |
| final mission, final targeted fixes, IG connect, IG unified login | 99 passed |
| ILIE 2 preserved, ILIE content intelligence, ILIE export, ILIE learning | 91 passed |
| jobs/quota, links, milestone, Instagram batches (3 files) | 92 passed, 1 skipped |
| **self-hosted (new: setup, login, admin CLI, limits, no owner strings, scanner, Docker files)** | 16 passed |
| profile batch, r8 reliability, real pipeline | 44 passed, 14 skipped |
| research, security audit, security review 2, single-post routing | 96 passed |
| YouTube, static JS, profile batch, real pipeline | 79 passed, 14 skipped |
| `RUN_SLOW=1` real pipeline (local Whisper) | 2 passed, 11 skipped (live tests) |
| Final re-run after the last edits: self-hosted, static JS, jobs/quota, milestone, links, auth, backup, YouTube | 183 passed |

**Skipped tests (all by design):** live Instagram (`LIVE_INSTAGRAM=1`), live YouTube (`LIVE_YOUTUBE=1`) and live Meta Business Discovery
(`META_GRAPH_TOKEN`, `META_IG_USER_ID`, `LIVE_PROFILE`). They need credentials that are, by design, not part of this repository.

### Browser (Playwright) tests, `RUN_UI=1`

These tests drive a real browser against a throw-away server. They were written for the hosted sign-in flow (e-mail link), so they are run with the
legacy settings that `tests/conftest.py` also pins for the API tests (`SELFHOSTED=false`, 2FA required, small limits). The self-hosted sign-in flow
is covered by `tests/test_selfhosted.py` and by the real run in section 1.

| File | Result |
|---|---|
| test_ui_admin, test_ui_final_fixes, test_ui_ilie_cx | 1 + 18 + 1 passed |
| test_ui_connect_button, test_ui_research | 4 passed |
| test_ui_mobile, test_ui_youtube, test_ui_multilingual | 1 + 8 passed (youtube and multilingual together) |
| test_ui_browsers (cross-browser) | 18 passed |

Tests changed for the self-hosted edition (intentional behaviour changes, not weakened checks): the "free user is sent to the Plans page" steps were
removed because plans no longer exist; the admin cookie assertion no longer demands `Secure` over plain `http://` (it is set when `BASE_URL` is
`https`); model badges read "Local" / "Not enabled" instead of "Free" / "Coming Soon"; the quota line reads "Limits:" instead of "Free:". Freeze-hash tests that pinned
the hosted build, and tests of removed features (payments sandbox, SMTP engineering, production-only tools), were deleted with those features.

An earlier full-suite run was stopped twice by the operating system for low memory (not a test failure); the suite was then run in the small groups above.

## 3. Dependency security

`pip-audit -r requirements.txt` → **No known vulnerabilities found** (2026-12-29). License review: `docs/LICENSE_AUDIT.md`.

## 4. Not tested live (honest list)

- **Docker build and run**: Docker is not installed on the development PC. `Dockerfile` and `docker-compose.yml` are checked for consistency by tests only.
  The GitHub Actions workflow (`.github/workflows/ci.yml`) builds the image and checks `/healthz` on the first push; run it in a **private** repository first.
- **macOS and Linux scripts** (`scripts/install.sh`, `start.sh`, `stop.sh`): not executed here (Windows PC); the Windows scripts were executed.
- **Everything that needs the owner's own Meta app**: Connect Instagram, single-post retrieval, profile batch, Business Discovery, webhooks.
  Their code paths are covered by mocked/unit tests only. Instagram can refuse, rate-limit or withhold media (see `docs/KNOWN_LIMITATIONS.md`).
- **HTTPS / public-domain operation** and the mobile-browser access path (documented in `docs/MOBILE_AND_HTTPS.md`).
- **YouTube downloads** (off by default; live test skipped).

## 5. Changes made while testing

- Seeder shortcode collision fixed (`tools/seed_demo_data.py`).
- `tools/stot_admin.py` now reads passwords from stdin when it is not attached to a terminal (hang on Windows when piped); `getpass` is still used on a terminal.
- About/Home wording for a local install: "Limits", "Local, free", "Not enabled (see ENABLED_MODELS)"; app version 1.0.0.
- Removed stray folders from the release copy (`PREVIEW`, `screenshots`, `research_data.pre-restore`).

## 6. GitHub Actions (private repository https://github.com/masoud678/SToT-SelfHosted)

First run (52662291290) found three real problems, all fixed: the `.sh` scripts were not executable in git (exit 126 on Linux and macOS), and one
pinned module hash was computed on Windows line endings (failed on all three systems). Second run (52663715783), **all 8 jobs green**:

| Job | Ubuntu | Windows | macOS |
|---|---|---|---|
| Regression tests (Python 3.14) | 582 passed, 66 skipped | 582 passed, 66 skipped | 582 passed, 66 skipped |
| Install script + clean start (health, `/setup`, token file, admin API closed) | pass | pass | pass |

| Job | Result |
|---|---|
| Docker build and clean startup (health, `/setup`, setup token in the log) | pass |
| Secret scan (full history) and `pip-audit` | pass |

The browser (Playwright) tests are not part of CI (they need `RUN_UI=1`); they were run locally as described in section 2.
