# Known limitations (please read)

SToT does not promise unrestricted Instagram extraction. What can be fetched is decided by Instagram and Meta, not by this software, and SToT deliberately does not work around their restrictions (no cookies, no account scraping, no IP rotation, no CAPTCHA solving).

## Instagram

| Situation | What happens | What to do |
|---|---|---|
| **Anonymous retrieval of a pasted public link** | Instagram frequently answers HTTP **429** (rate limit) or a login wall, especially from servers and VPNs. SToT classifies this as *rate limit* and does not retry in a tight loop. | Wait, or use **Upload Video**. |
| **Share links** (`/share/...`) | Resolved to the real post when Instagram allows it. The **owner account** of an arbitrary post cannot be identified without Meta's *oEmbed Read* permission (separate App Review). SToT never asks you to type a username. | If it cannot be resolved SToT says so and offers **Upload Video**. |
| **Profile batches** | Use Meta's official *Business Discovery* API with your own connected account. Only **public Business/Creator** accounts are returned; personal, private and age-restricted accounts are not. | Connect your own Meta app ([Meta setup](META_SETUP.md)). |
| **Video file withheld** | For some accounts Meta lists posts but returns **no `media_url`**. These posts are reported as *media unavailable* or *rate limited*, never as "no speech". | Upload the video yourself. |
| **Rate limits** | Posts hit by a 429 are *deferred* and retried at most 3 times with growing delays (10, 20, 40 minutes), one probe per round; afterwards they are reported as skipped for rate limit. Nothing is silently dropped and every requested post is accounted for. | Re-run later. |
| **Carousels, images, long videos** | Skipped with an explicit reason (`carousel_post`, `image_post`, `over_180s` for profile batches). | – |
| **Stories, private accounts, DMs** | Not supported. | – |
| **Meta review** | Letting other people connect their Instagram accounts to your instance needs App Review, Live mode and Business Verification. Development mode works for your own account and testers. | See [Meta setup](META_SETUP.md). |

Meta's APIs, permissions and limits change. The Instagram behaviour described here was observed in December 2026 and is not guaranteed for later.

## Transcription

- Local Whisper (`faster-whisper`, CPU, int8). Speed on a typical 4-core laptop with `base` is roughly real time or faster; larger models are slower and need more RAM.
- Accuracy depends on audio quality, accent and language; music-only or silent videos produce no text (reported as *no speech* or *no audio track*).
- No diarization, no translation, no summaries: SToT returns the text in the original language.

## YouTube

**Under development; planned for a future release.** Disabled by default (`YOUTUBE_ENABLED=false`); treat it as experimental. Automated retrieval from YouTube is restricted by YouTube's terms and is frequently blocked from server addresses. Enable it only if you have checked that your use complies.

## ILIE analytics

Heuristic, rule-based analysis (hooks, structure, communication style, performance and virality indicators). Scores are **indicators from the data you collected, not guarantees**. Learning versions are only activated when enough data and an evaluation gate allow it; with small data sets no version is activated and the app says so. Exports contain only data you collected yourself.

## Platform

- Single process by design (one worker, one active job per user) to keep memory predictable.
- Docker image: built for Python 3.14 on `linux/amd64` and `linux/arm64`; not tested on every distribution.
- The admin interface needs a modern browser; two-factor uses standard TOTP apps.
