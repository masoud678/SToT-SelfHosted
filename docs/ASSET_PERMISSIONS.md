# Asset permissions and provenance

Status date: 2026-12-30. **No file in this repository carries provenance metadata** (the PNG files have no author, tool or license chunks and the SVG files have no
headers), so rights cannot be proven from the files themselves. The table records what each asset is, who must confirm it, and the recommended handling.

| Asset | What it is | Rights status | Action before going public |
|---|---|---|---|
| `static/img/stot-logo.png`, `stot-wordmark.png`, `favicon.png`, `static/icons/v3/*` (logo, wordmark, app and PWA icons) | The SToT brand identity | Approved by the owner as the SToT identity during development; **creator, tool and license not recorded in the files** | **OWNER:** confirm that you created or hold the rights to these images (including any AI-generation terms if a generator was used). If not sure, replace them using the rebrand steps in `docs/BRAND_AND_ASSETS.md`. |
| `static/img/logo.svg`, `diamond.svg`, `diamond-gold.svg`, `hero.svg` (hero illustration), UI icons in `icons.svg` (home, clock, gear, search, copy, ...) | Simple vector artwork written for this project (generic 24-pixel line icons and gradients); no third-party icon-set license text or attribution found | Believed original to the project; **not independently verified** | **OWNER:** confirm they are your own work. The icon paths do not match Feather or Lucide, but no one has compared them with every icon set. |
| `icons.svg` symbols `instagram` and `youtube`; the Instagram-style gradient glyph in `hero.svg` | Imitations of the Instagram and YouTube marks, used to label the "Instagram" and "YouTube" tabs and buttons | **Third-party trademarks** (Meta, Google). Nominative, interoperability use only; not licensed by this repository. | Keep them small and unmodified in meaning, never as the project logo. Optional: replace the hero glyph with a neutral graphic if you want to avoid any suggestion of affiliation. |
| `static/img/google-g.svg` | Google "G" mark on the optional "Continue with Google" button | **Google trademark**, subject to the Google Sign-In branding guidelines. The button is hidden in the default local mode and only appears when an operator configures their own Google OAuth client. | Keep only if you accept the guidelines. Easiest option: delete the file and the button if you do not want Google sign-in at all. |
| `samples/synthetic_demo_video.mp4` | Video generated on a local PC with text-to-speech and a plain background; says so in its speech | Created for this project; no third-party media | None |
| `docs/screenshots/*` | Screenshots of this app running locally, with synthetic demo data (labelled in the README) | Own work; contain no real user data | None |
| Fonts, scripts, stylesheets from CDNs | **None.** The front end loads nothing from external hosts (strict CSP `script-src 'self'`) | n/a | None |
| Python packages and the FFmpeg binary | Installed at build or run time, not stored in the repository | See `THIRD_PARTY_NOTICES.md` and `docs/LICENSE_AUDIT.md` | Do not publish prebuilt images (GPL-built FFmpeg) |
| Whisper model weights | Downloaded from Hugging Face on first use | MIT (OpenAI); converted weights from `Systran/*` | None |

## What the Apache-2.0 license covers
The original code and documentation. The brand assets above (`NOTICE`) are **not** licensed for reuse in other products, and third-party marks stay with their owners.

## Decision needed
The repository can be made public safely with this table as-is **only after the owner confirms the first two rows** (brand identity and project vector artwork).
If that cannot be confirmed, replace the assets; nothing in the application depends on them being these exact files.
