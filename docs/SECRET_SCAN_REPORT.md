# Secret and privacy scan report

Tool: `tools/scan_secrets.py` (included in the repository; run it yourself before every push).

```
python tools/scan_secrets.py --history --deny <your-private-host> --deny <your-private-email>
```

## What it checks
Private-key blocks; Meta/Facebook and Instagram access tokens; Google OAuth client secrets and API keys; AWS, GitHub and Slack tokens; JSON Web Tokens;
credentials inside URLs; assigned `*SECRET*/*PASSWORD*/*TOKEN*/*API_KEY*` values; hard-coded secret literals; public IPv4 addresses; committed `.env`, `.db`, `.pem`
and `.key` files; and any extra "deny" strings you pass (the release was scanned for the previous owner's name, e-mail address, host name and server address).
Findings print only the file, line and rule, never the secret.

## Results (release preparation, 2026-12-29)
| Scan | Result |
|---|---|
| Working tree, 189 text files, with deny-strings for the previous owner's name, e-mail, host name and server address | **CLEAN** |
| Git history of the release repository (a single local commit, never pushed) | **CLEAN** (1 commit; re-run on the final commit before every push) |
| `pip-audit -r requirements.txt` | No known vulnerabilities |

Earlier passes found and removed: an owner e-mail address in one test fixture (replaced by `owner@example.org`), a hosted-edition brand string in schemas
and templates, and three leftover working folders. The scanner's false positives (URLs and function calls in assignments) were fixed in the rules.

## Excluded from the repository by construction
Production databases, user accounts, Instagram or Meta tokens, owner password and recovery data, ILIE research and analytics records, backups, logs, downloaded
third-party media, the owner's `.env`, private server configuration and deployment scripts. `.gitignore` and `.dockerignore` keep `data/`, `research_data/`,
`backups/`, `.env`, `models/` and virtual environments out. The only data files are `samples/synthetic_demo_video.mp4` (text-to-speech, generated on a local PC) and
rows that `tools/seed_demo_data.py` creates on demand (fabricated, labelled synthetic).

## Limits of this scan
Pattern scanners cannot prove absence. Before publishing, also search the repository for your own personal details, and keep GitHub secret scanning and push
protection enabled.
