# Changelog

## 1.0.0 — self-hosted edition (unreleased until the owner approves publication)
- Standalone release derived from the SToT hosted build "r8 extraction-reliability".
- First-run `/setup` with a one-time token; one local password for sign-in and administration; `tools/stot_admin.py` for recovery.
- Bring-your-own Meta app (see `docs/META_SETUP.md`); no bundled credentials, accounts or analytics data.
- Removed: payments and plans, private collector sidecar, hosted-only operations tools.
- Added: Docker Compose, Windows/macOS/Linux scripts, backup and restore, synthetic demo data, secret scanner, CI workflow, full English documentation.
