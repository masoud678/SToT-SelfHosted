# Dependency, asset and license audit

Audit date: 2026-12-29. Scope: everything in this repository and everything `pip install -r requirements.txt` / the Docker build pulls in at runtime.

## 1. Recommendation for the project license (owner decision required)

The repository ships **without a `LICENSE` file on purpose**: without one the code is "all rights reserved" and nobody may reuse it. Pick one before publishing; the candidate text is in `docs/license-candidates/`.

| Option | Why choose it | Trade-off |
|---|---|---|
| **Apache-2.0 (recommended)** | Permissive, widely accepted by companies and contributors, includes an explicit patent grant and a trademark carve-out. Compatible with every dependency below. Best for a public portfolio project that should be easy to adopt and contribute to. | Anyone may build a closed or hosted product from it. |
| AGPL-3.0-or-later | Network copyleft: anyone who runs a modified SToT as a service must publish their changes. Good if you want to prevent closed hosted forks. | Many companies avoid AGPL code; fewer contributors. Text not bundled here (obtain from gnu.org). |
| MIT | Shortest and most permissive. | No patent grant, no trademark language. |

Whichever you choose: add `LICENSE` (exact text), keep `NOTICE`, and keep the **brand carve-out** in `docs/BRAND_AND_ASSETS.md` (code licensed; the SToT name and logo are not).

## 2. Python dependencies (runtime)

All are permissive licenses (MIT, BSD, Apache-2.0, Unlicense, PSF). Two are file-level copyleft (MPL-2.0: `certifi`, `tqdm`), used unmodified as installed packages, which is permitted. No GPL/AGPL Python package is a dependency. Development-only tools (`pytest`, `playwright`, `pip-audit`, `aiosmtpd`) are not part of the runtime or the Docker image.

| Package | Version | License | Kind |
|---|---|---|---|
| annotated-doc | 0.0.7 | MIT | transitive |
| annotated-types | 0.9.0 | MIT | transitive |
| anyio | 4.16.0 | MIT | transitive |
| av | 19.0.2 | BSD-3-Clause | direct |
| certifi | 2026.11.20 | Mozilla Public License 2.0 (MPL 2.0) | transitive |
| cffi | 2.1.1 | MIT-0 | transitive |
| click | 8.5.1 | BSD-3-Clause | transitive |
| colorama | 0.4.6 | BSD License | transitive |
| cryptography | 51.0.1 | Apache-2.0 OR BSD-3-Clause | direct |
| ctranslate2 | 4.9.2 | MIT | direct |
| fastapi | 0.166.0 | MIT | direct |
| faster-whisper | 1.2.1 | MIT License | direct |
| filelock | 4.7.0 | MIT | transitive |
| flatbuffers | 26.12.11 | Apache 2.0 | transitive |
| fsspec | 2026.9.0 | BSD-3-Clause | transitive |
| h11 | 0.16.0 | MIT License | transitive |
| hf-xet | 1.8.2 | Apache-2.0 | transitive |
| httpcore | 1.0.9 | BSD-3-Clause | transitive |
| httpcore2 | 2.18.4 | BSD-3-Clause | transitive |
| httpx | 0.29.0 | BSD-3-Clause | direct |
| httpx2 | 2.18.4 | BSD-3-Clause AND MIT | transitive |
| huggingface_hub | 2.8.0 | Apache Software License | transitive |
| idna | 3.22 | BSD-3-Clause | transitive |
| imageio-ffmpeg | 0.8.2 | BSD License | direct |
| itsdangerous | 2.2.0 | BSD License | direct |
| joserfc | 1.8.0 | BSD License | direct |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | direct |
| onnxruntime | 1.32.0 | MIT License | transitive |
| opentelemetry-api | 1.46.2 | Apache-2.0 | transitive |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | transitive |
| protobuf | 7.37.1 | BSD-3-Clause | transitive |
| psutil | 7.2.2 | BSD-3-Clause | direct |
| pycparser | 3.12 | BSD-3-Clause | transitive |
| pydantic | 2.14.4 | MIT | direct |
| pydantic_core | 2.50.5 | MIT | transitive |
| python-multipart | 0.0.34 | Apache-2.0 | direct |
| PyYAML | 6.0.5 | MIT License | transitive |
| starlette | 1.10.0 | BSD-3-Clause | direct |
| tokenizers | 0.23.3 | Apache Software License | transitive |
| tomli | 2.5.0 | MIT | transitive |
| tqdm | 4.70.2 | MPL-2.0 AND MIT | transitive |
| truststore | 0.10.5 | MIT | transitive |
| typing_extensions | 4.16.0 | PSF-2.0 | transitive |
| typing-inspection | 0.4.5 | MIT | transitive |
| tzdata | 2026.6 | Apache-2.0 | direct |
| uvicorn | 0.56.0 | BSD-3-Clause | direct |
| yt-dlp | 2026.12.06 | Unlicense | direct |


Licenses were read from each package's installed metadata on 2026-12-29 (`importlib.metadata`). A `pip-audit` vulnerability scan is recorded in `docs/TEST_REPORT.md`.

## 3. Bundled binaries and models

| Item | License | Redistribution note |
|---|---|---|
| FFmpeg executable inside `imageio-ffmpeg` (v9.0.2, gyan.dev "essentials" build, configured with `--enable-gpl`) | **GPL** (FFmpeg) | SToT does **not** redistribute it: `pip install` downloads it from PyPI onto the user's machine, and the Docker image is built locally by the user. **If you publish a prebuilt Docker image or an installer that contains it, GPL source-offer obligations apply to you.** Recommended: publish source only, or replace it with a distribution's FFmpeg. |
| FFmpeg libraries inside the `av` (PyAV) wheel | LGPL-2.1+ (as built by PyAV) | Dynamically linked shared libraries shipped by PyAV; same note as above. |
| Whisper model weights (`Systran/faster-whisper-*`, converted from OpenAI Whisper) | MIT | Downloaded on first use from Hugging Face, not stored in this repository. |
| `ctranslate2`, `onnxruntime` (VAD) | MIT | Pulled by pip. |

## 4. Non-code assets in the repository

| Asset | Status | Action |
|---|---|---|
| `static/img/stot-logo.png`, `stot-wordmark.png`, `static/icons/v3/*` (SToT logo and derived icons) | Created for the owner's SToT brand | **Owner confirms** these may be published and under which terms (recommended: code license does not grant trademark/logo rights; see `docs/BRAND_AND_ASSETS.md`). |
| `static/img/icons.svg` (UI line icons), `hero.svg`, `logo.svg`, `diamond*.svg` | Simple vector files in the repository | **Owner confirms** they are original work or derived from a permissively licensed set (the line-icon style resembles common open icon sets; provenance is not recorded in the repository). Replace with a documented set (e.g. Lucide, ISC) if in doubt. |
| `static/img/google-g.svg` | Google "G" mark | Used only on the optional Google sign-in button, which is hidden unless Google sign-in is configured. Google's branding guidelines permit its use for sign-in; remove it if you do not want any third-party mark in the repository. |
| Fonts | None bundled (system font stack) | – |
| Screenshots in `docs/screenshots/` | Generated from this application with synthetic data | – |

## 5. Third-party services (not redistributed, used only if the user configures them)

Meta Graph API / Instagram (user's own app; Meta Platform Terms apply), Google OpenID Connect (optional sign-in), Hugging Face (model download), YouTube (disabled by default). No analytics, advertising or tracking service is used.

## 6. Conclusion

No license conflict with Apache-2.0, MIT or AGPL-3.0 for the project code. Open items for the owner: choose the license; confirm logo/icon rights; decide whether to publish a prebuilt image (not recommended because of the GPL FFmpeg build).
