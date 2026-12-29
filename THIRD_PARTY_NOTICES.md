# Third-party notices

SToT-SelfHosted does not copy third-party source code into this repository. Dependencies are installed from `requirements.txt` (pip) or pulled
by the Docker build, and keep their own licenses. The full, generated list with versions and licenses is in
[docs/LICENSE_AUDIT.md](docs/LICENSE_AUDIT.md).

Points that need attention when redistributing:

- **FFmpeg** is provided by the `imageio-ffmpeg` package as a prebuilt binary. That build is configured with `--enable-gpl`, so it is licensed under the GPL.
  This repository does not contain or modify it. **Do not publish prebuilt container images or archives that include it** unless you accept and
  fulfil the GPL obligations (source offer, license text). Users who install with pip or `docker compose build` fetch it themselves.
- **PyAV (`av`)** is BSD-3-Clause but wheels bundle LGPL libraries (FFmpeg libraries).
- **certifi** and **tqdm** are MPL-2.0 (used unmodified).
- **faster-whisper / CTranslate2** (MIT) and the **Whisper model weights** (MIT, OpenAI; converted weights from Hugging Face `Systran/*`) are downloaded on first use.
- **yt-dlp** is the Unlicense; it is used only for the supported public-link downloads and the user is responsible for complying with the source platform's terms.
- All other Python packages are MIT, BSD, Apache-2.0 or PSF licensed.
