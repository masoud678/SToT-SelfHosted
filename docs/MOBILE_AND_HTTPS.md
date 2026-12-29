# Mobile access, HTTPS and exposing SToT safely

By default SToT listens on **this computer only** (`127.0.0.1:8000`). Nothing on your network or the internet can reach it. Choose the least exposure that does what you need.

## 1. Use it on a phone through your own computer (home network)

1. Find your computer's LAN address, e.g. `192.168.1.20` (`ipconfig` / `ip addr`).
2. Docker: in `.env` set `STOT_BIND=0.0.0.0` (or your LAN IP) and `BASE_URL=http://192.168.1.20:8000`; native: `HOST=0.0.0.0` and the same `BASE_URL`. Restart.
3. Allow inbound TCP 8000 in the computer's firewall **for your private network only**.
4. On the phone, on the same Wi-Fi, open `http://192.168.1.20:8000` and sign in.

Notes:
- `BASE_URL` must be the address you actually type; it is used for cookies, origin checks and OAuth redirects.
- The admin pages are served on private addresses (`192.168.x.x`, `10.x.x.x`, `172.16-31.x.x`, `localhost`) but **never over plain `http` on a public name**. Use `ADMIN_ALLOWED_IPS=192.168.1.20` to limit them further (with Docker the client address seen by the app is the Docker gateway; prefer a reverse proxy rule there).
- Plain `http` on a LAN means anyone on that network could observe the traffic. Use it only on networks you trust, or use HTTPS below.
- Instagram sign-in (Connect Instagram) needs an HTTPS redirect URI unless you are signing in on the same computer through `http://localhost` with a developer role.

## 2. HTTPS for a self-hosted server (recommended whenever it is reachable from outside)

Put a reverse proxy with a real certificate in front of SToT and keep SToT itself on `127.0.0.1`.

**Caddy** (automatic Let's Encrypt certificate), `Caddyfile`:
```
stot.example.com {
    reverse_proxy 127.0.0.1:8000
}
```
Then in `.env`: `BASE_URL=https://stot.example.com`, `TRUST_PROXY=true`. Restart SToT. Cookies become `Secure`, and **two-factor authentication for the admin pages becomes mandatory** (`ADMIN_REQUIRE_2FA=auto`).

**nginx**: proxy to `http://127.0.0.1:8000`, forward `Host`, `X-Forwarded-For` and `X-Forwarded-Proto`, set `client_max_body_size` to your `MAX_UPLOAD_MB` + 1, and obtain a certificate with certbot.

**No open ports needed**: a private tunnel (for example Tailscale, or a Cloudflare Tunnel) gives you an HTTPS address that only your devices can reach. Set `BASE_URL` to that address.

## 3. Checklist before exposing it to the internet

- [ ] `BASE_URL` is an `https://` address and matches the certificate.
- [ ] Administrator password is long and unique; two-factor is enrolled.
- [ ] Only the reverse proxy is exposed; SToT stays bound to `127.0.0.1`.
- [ ] You edited `legal/PRIVACY_POLICY.md` and `legal/TERMS_OF_USE.md` for your instance.
- [ ] Daily limits in `.env` fit the machine (`MAX_REQUESTS_PER_DAY`, `MAX_AUDIO_MINUTES_PER_DAY`, `GLOBAL_MAX_QUEUE`).
- [ ] Regular encrypted backups are copied off the machine.
- [ ] You keep the host and Docker image updated.

Never open the admin interface to the internet over plain `http`; SToT refuses to serve it in that case.
