# Security

## Reporting a vulnerability
Please report security problems privately through GitHub's *Security → Report a vulnerability* feature for this repository (owner: enable it before publishing). Do not open a public issue for an unfixed vulnerability.

## Model

SToT is designed for one person or a small trusted group running it on their own computer or server.

| Area | Control |
|---|---|
| Network exposure | Docker publishes on `127.0.0.1` by default. LAN/internet exposure is an explicit choice ([Mobile and HTTPS](docs/MOBILE_AND_HTTPS.md)). |
| First run | The administrator is created through `/setup`, which requires a one-time token printed on the server console (not guessable, deleted after use, rate limited). |
| Passwords | scrypt (N=32768), constant-work verification, no account enumeration, login rate limits per IP and global. |
| Sessions | Random tokens stored hashed, `HttpOnly`, `SameSite`, `Secure` when `BASE_URL` is https; CSRF token on every state-changing call; origin check on login/setup/admin. |
| Admin pages | Separate admin session; served only on https or private addresses; two-factor (TOTP, recovery codes) mandatory on public https (`ADMIN_REQUIRE_2FA=auto`); optional IP allow-list; audit log. |
| Secrets | `META_APP_SECRET`, SMTP and OAuth secrets live only in `.env` (git-ignored). Instagram tokens and TOTP secrets are AES-GCM encrypted with a key derived from `SECRET_KEY` (generated into `data/.secret_key` if you do not set one). Nothing secret is logged. |
| Web hardening | Strict CSP (`script-src 'self'`), `X-Frame-Options: DENY`, `nosniff`, no external scripts, fonts or CDNs, `Referrer-Policy: no-referrer`. |
| Input | Upload size and type limits, media host allow-list (Meta CDNs only) against SSRF, redirects from Instagram validated, request body limits. |
| Container | Read-only root filesystem, `no-new-privileges`, all capabilities dropped, non-root user, PID and memory limits. |
| Privacy | No telemetry leaves the machine. Research collection is off by default and consent based (separate encrypted store). Admin JSON export is administrator-only and never includes research records. |

## What you must do

- Keep `.env`, `data/` and backups private. Back up `data/.secret_key` (included in `tools/backup.py` backups).
- Use HTTPS before exposing SToT beyond your own network.
- Keep Python, Docker and the dependencies updated (`pip-audit -r requirements.txt`).
- Respect Meta's and Instagram's terms; SToT does not bypass their access controls.

## Out of scope
The Instagram, Meta, Google, YouTube and Hugging Face services, and the host operating system.
