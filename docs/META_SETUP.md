# Connect your own Instagram account (Meta setup guide)

SToT never ships with Meta credentials. Every instance uses **your own** Meta developer app. Nothing below is shared with anybody: the App ID, App Secret and your Instagram token stay in your `.env` file and your local database (tokens are AES-GCM encrypted).

> **What you get.** Without any Meta setup SToT can transcribe uploaded videos and can *try* anonymous retrieval of public post links, which Instagram frequently rate-limits (HTTP 429). With your own Meta app and a connected Instagram **Business or Creator** account SToT can read your own posts and use Meta's official *Business Discovery* API to list recent posts of other public professional accounts. See [Known limitations](KNOWN_LIMITATIONS.md) for what Meta does not provide.

## 1. Requirements

| Item | Details |
|---|---|
| Instagram account | **Business** or **Creator** (professional). Personal accounts cannot use the API. |
| Meta developer account | Free: <https://developers.facebook.com/> |
| A reachable redirect URL | `{BASE_URL}/auth/instagram/callback`. Meta accepts `http://localhost` for apps in *Development mode* when the person signing in has a role on the app. Anything else needs HTTPS (see [Mobile access and HTTPS](MOBILE_AND_HTTPS.md)). |

## 2. Create the Meta app

1. Go to **My Apps → Create App**, type **Business**.
2. Add the use case **"Manage messaging & content on Instagram"** and open **API setup with Unified login**.
3. **Create new configuration** (Facebook Login for Business). In *Edit permissions* keep **only `instagram_basic`**. Remove messaging, comments, publishing and ads permissions: SToT only reads.
4. Under the configuration set the **Valid OAuth redirect URI** to `http://localhost:8000/auth/instagram/callback` (or your HTTPS address) and save. Copy the **Configuration ID**.
5. Under **App settings → Basic** copy the **App ID** and **App Secret**. Add the *Deauthorize callback* `{BASE_URL}/auth/instagram/deauthorize` and the *Data deletion request URL* `{BASE_URL}/auth/instagram/data-deletion` (required before the app can go Live; HTTPS only).
6. Under **App roles** add yourself as Administrator/Tester, and add your Instagram account as an **Instagram Tester** (accept the invitation in Instagram: *Settings → Apps and websites → Tester invites*).

## 3. Configure SToT

Edit `.env` (created from `.env.example`):

```ini
INSTAGRAM_CONNECT_ENABLED=true
META_APP_ID=<your app id>
META_APP_SECRET=<your app secret>
META_CONFIG_ID=<your configuration id>
BASE_URL=http://localhost:8000      # must match the redirect URI host and port
```

Restart SToT (`docker compose up -d` or restart `run.py`). Sign in and use **Connect Instagram** on the home screen. You are redirected to Instagram/Facebook's own login: SToT never sees your Instagram password. Disconnect at any time in the app (the stored token is deleted).

## 4. Profile batches (Business Discovery)

After connecting, paste a profile link such as `https://www.instagram.com/<username>/` and choose how many latest videos to transcribe. SToT calls Meta's Business Discovery API with **your** token. Meta only returns **public Business/Creator accounts**; personal and age-restricted accounts are refused. For some accounts Meta returns the post list but withholds the video file (`media_url`). SToT then reports those posts as *media unavailable* (or tries anonymous retrieval once, within a rate-limit-safe budget) and never counts them as "no speech". Upload the video instead.

## 5. App Review (only when other people will connect)

While the app is in **Development mode**, only people with a role on your app can sign in. To let other users connect their accounts Meta requires, for each permission in your configuration: **Advanced Access (App Review)**, **Live mode**, and for most business use **Business Verification**. Prepare:

- A privacy policy URL (your instance's `/legal` page, edit it first) and a terms URL.
- The data deletion callback above.
- A screencast: Connect Instagram → Latest posts → TXT → Disconnect.
- A truthful use-case description (read-only transcription of the user's own content).

For a **personal** instance used only by you, Development mode is enough and no review is needed.

## 6. Permissions and what SToT stores

| Item | Value |
|---|---|
| Permission requested | `instagram_basic` (read profile and media) |
| Token | Stored AES-GCM encrypted, bound to your user id; never logged, sent only in the `Authorization` header |
| Media hosts fetched | `cdninstagram.com`, `fbcdn.net` only (SSRF allow-list) |
| Deleted when | You press Disconnect, delete your account, or Meta calls the deauthorize / data-deletion callbacks |

## 7. oEmbed and shared links

Identifying the owner of an arbitrary pasted post (`/share/...`, `/reel/...`) is possible through Meta's *oEmbed Read* feature, which requires its own App Review. Without it SToT resolves what it can from your own media and accounts you looked up before, and otherwise tells you the restriction and offers **Upload Video**. SToT never asks you to type a username and never works around Meta's restrictions (no cookies, no IP rotation, no scraping).

## 8. Troubleshooting

| Message | Meaning |
|---|---|
| "Invalid redirect URI" | The value in Meta must equal `{BASE_URL}/auth/instagram/callback` exactly (scheme, host, port). |
| "App not active / Development mode" | Add the person as a tester, or complete review and go Live. |
| "This Instagram account can't be connected" | Personal account: switch it to Business/Creator. |
| Rate limit (code 4/17/32/613) | Meta throttled your app. SToT defers the remaining posts and retries a bounded number of times. |

Meta changes its products often. Check the current documentation at <https://developers.facebook.com/docs/instagram-platform/> before you start.
