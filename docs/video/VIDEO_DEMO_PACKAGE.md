# SToT self-hosted — 45–60 second demonstration package (for MasoudInnovates)

Goal: show that SToT is a real, independent, self-hosted tool: install it, connect **your own** Instagram account, transcribe, analyze and export, all on your own computer.

**Rules for the recording**
- Use only your **own** Instagram account and posts, or the synthetic sample `samples/synthetic_demo_video.mp4` (a computer-generated voice, labelled synthetic). Never show other people's private data.
- **Do not fabricate results.** Record real runs. If Instagram rate-limits or Meta withholds a file, show the real message (it is part of the honest story) and cut to Upload Video.
- Hide secrets: blur or avoid the Meta App Secret, the setup token after use, your email if you prefer, and any access token. The `.env` file must not be on screen.
- Screen: 1920×1080 (or 1080×1920 for Reels/Shorts, using the phone-width browser window), browser zoom 110–125%, light theme, no bookmarks bar, notifications off.

## Shot list and timing (target 56 s)

| # | Time | On screen | Voiceover (English) | Notes |
|---|---|---|---|---|
| 1 | 0:00–0:05 | Title card: SToT logo + "Your own Instagram speech-to-text. Private. Local." Then the terminal. | "Meet SToT: Instagram speech-to-text that runs on your own computer." | Logo from `static/img/stot-wordmark.png`. |
| 2 | 0:05–0:13 | Terminal: `docker compose up -d --build` (time-lapse ×8), then browser opens `localhost:8000/setup`; fill email and password, paste the setup token, **Create administrator**. | "Install with one command, create your local administrator, and you're in. No account with anyone." | Cut the build wait; keep the final "Started" line. Blur the token. |
| 3 | 0:13–0:21 | Home → **Connect Instagram** → Meta's official login → back in SToT with "Connected as @your_account". | "Connect your own Instagram professional account through Meta's official login, with your own Meta app." | Real run with your own app. The password screen is Meta's page: do not type in it on camera. |
| 4 | 0:21–0:29 | Share → Copy Link on your phone (insert 1 s clip), Paste in SToT → Start → progress → transcript appears. | "Copy a link, paste it, press Start. The transcript comes back in the original language." | Use your own reel. |
| 5 | 0:29–0:36 | Profile tab: paste your profile, choose **Latest 5**, show per-post results: ✓ completed, others with honest reasons if any. | "Batches show every post's result, and explain anything Instagram won't provide." | Keep a real "media unavailable" line if it occurs. |
| 6 | 0:36–0:41 | Result card → **TXT** download and **Copy**. | "Copy it or download clean TXT." | |
| 7 | 0:41–0:50 | Admin → ILIE dashboard: hooks, topics, performance tiles → **Export JSON** (master) → file opens. | "ILIE analyzes hooks, topics and performance, and exports everything as JSON." | If the data is demo data, label it: lower-third "synthetic demo data". |
| 8 | 0:50–0:56 | Turn Wi-Fi off (airplane mode icon visible) → **Upload Video** with the synthetic sample → transcript appears. End card: repo URL + "Self-hosted · Open source". | "And it still works offline, because Whisper runs locally. Your data never leaves your machine." | Offline shot proves independence. |

## Voiceover script (≈ 125 words, calm pace, ≈ 52 s)

> Meet SToT: Instagram speech-to-text that runs on your own computer.
> Install it with one command, create your local administrator, and you're in. No account with anyone.
> Connect your own Instagram professional account through Meta's official login, using your own Meta app.
> Copy a link, paste it, press Start. The transcript comes back in the original language.
> Batches show every post's result, and explain anything Instagram won't provide.
> Copy the text or download a clean TXT.
> ILIE analyzes hooks, topics and performance, and exports it all as JSON.
> And it still works offline, because Whisper runs locally. Your data never leaves your machine.
> SToT, self-hosted. Find it on GitHub: MasoudInnovates.

## Recording checklist

1. Fresh install in a new folder / new Docker volumes (`docker compose down -v` first) so the setup page appears.
2. Meta app in Development mode, you as Administrator and Instagram Tester ([Meta setup](../META_SETUP.md)); connect once off-camera to confirm it works.
3. Prepare: one own reel link, your own profile, the synthetic sample video, a prepared setup email/password (disposable).
4. Pre-download the model (`python tools/download_models.py`) so the first transcription is quick on camera.
5. Record in segments, one per row of the shot list, 2–3 takes each. Keep the cursor slow and deliberate.
6. Record the voiceover separately (quiet room, pop filter, 48 kHz WAV) and read at 140 words/minute.
7. Capture screenshots listed below at 1920×1080 for the README and thumbnails.
8. Review frame by frame for leaked secrets (token, App Secret, e-mail, `.env`).

## Editing sequence

1. Assemble segments 1–8 on one timeline; ripple-delete waiting time (installation build, model loading, long progress bars) but keep one real progress shot so nothing looks faked.
2. Add subtle speed ramps ×4–×8 on installation only; keep all result screens at normal speed for at least 1.5 s.
3. Lower-thirds: "Local installation", "Your own Meta app", "Single post", "Profile batch", "ILIE export", "Offline". Lower-third "Synthetic demo data" whenever demo data is shown.
4. Music: royalty-free, −20 dB under voice; duck during voiceover.
5. Captions: burn in English subtitles (the script above).
6. Export: H.264, 1080p30, 12 Mbps (and a 1080×1920 cut for Reels/Shorts). Total length 52–58 s.
7. Final check against the rules at the top: no fabricated result, no secret on screen, no third-party private content.

## Screenshots (generated from this release)

`docs/screenshots/` contains six captures of this build (`01-main-interface`, `02-single-post`, `03-batch`, `04-download-options`, `05-ilie-analytics`, `06-json-export`; the batch screens use fabricated, labelled data). Live Instagram connection, single-post and batch screens must be recorded with **your** Meta app; they are not included because they need live Meta access.

## Thumbnail / title ideas
"Self-hosted Instagram transcription + analytics (Whisper, no cloud)" · "I built my own Instagram speech-to-text. It runs offline."
