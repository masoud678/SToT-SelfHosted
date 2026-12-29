"""Runtime configuration. Every value can be overridden with an environment variable
(or a `.env` file in the project root). Defaults are safe for local development."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

APP_VERSION = "1.0.0-beta"
# Backend-only revision (the frontend has its own content-derived build id). Bump with every backend release.
BACKEND_VERSION = "1.0.0-beta-selfhosted (based on r8 extraction-reliability)"
ROOT = Path(__file__).resolve().parent.parent

# Legal document versions. Bump these when the documents change; users are then
# asked to accept again before they can start new jobs.
PRIVACY_POLICY_VERSION = "2026-12-09-draft"
TERMS_VERSION = "2026-12-09-draft"
TELEMETRY_NOTICE_VERSION = "2026-12-09-draft"
RESEARCH_POLICY_VERSION = "2026-12-12-education-v1"


def _load_dotenv() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    env: str = field(default_factory=lambda: _env("APP_ENV", "production"))
    # Self-hosted edition: local administrator account, no Google/e-mail sign-in required, no plans or payments.
    selfhosted: bool = field(default_factory=lambda: _bool("SELFHOSTED", True))
    admin_require_2fa: str = field(default_factory=lambda: _env("ADMIN_REQUIRE_2FA", "auto").strip().lower())   # auto | true | false
    base_url: str = field(default_factory=lambda: _env("BASE_URL", "http://localhost:8000").rstrip("/"))
    secret_key: str = field(default_factory=lambda: _env("SECRET_KEY", ""))
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", str(ROOT / "data"))))
    trust_proxy: bool = field(default_factory=lambda: _bool("TRUST_PROXY", False))

    # Sessions
    session_days: int = field(default_factory=lambda: _int("SESSION_DAYS", 30))

    # Google OAuth / OpenID Connect
    google_client_id: str = field(default_factory=lambda: _env("GOOGLE_CLIENT_ID"))
    google_client_secret: str = field(default_factory=lambda: _env("GOOGLE_CLIENT_SECRET"))

    # Email delivery (SMTP). Without SMTP, development mode writes emails to data/dev_outbox.
    smtp_host: str = field(default_factory=lambda: _env("SMTP_HOST"))
    smtp_port: int = field(default_factory=lambda: _int("SMTP_PORT", 587))
    smtp_user: str = field(default_factory=lambda: _env("SMTP_USER"))
    smtp_password: str = field(default_factory=lambda: _env("SMTP_PASSWORD"))
    smtp_from: str = field(default_factory=lambda: _env("SMTP_FROM", "SToT <no-reply@localhost>"))
    smtp_starttls: bool = field(default_factory=lambda: _bool("SMTP_STARTTLS", True))
    smtp_retry_tries: int = field(default_factory=lambda: _int("SMTP_RETRY_TRIES", 3))                # transient failures only
    smtp_retry_delay_s: float = field(default_factory=lambda: float(os.environ.get("SMTP_RETRY_DELAY_S", "1.5")))
    admin_notify_email: str = field(default_factory=lambda: _env("ADMIN_NOTIFY_EMAIL").strip().lower())   # critical admin alerts are e-mailed here
    magic_link_minutes: int = field(default_factory=lambda: _int("MAGIC_LINK_MINUTES", 15))
    email_resend_cooldown_s: int = field(default_factory=lambda: _int("EMAIL_RESEND_COOLDOWN_S", 60))
    email_max_per_hour: int = field(default_factory=lambda: _int("EMAIL_MAX_PER_HOUR", 5))
    ip_auth_max_per_hour: int = field(default_factory=lambda: _int("IP_AUTH_MAX_PER_HOUR", 30))

    # Per-user quotas
    max_requests_per_day: int = field(default_factory=lambda: _int("MAX_REQUESTS_PER_DAY", 500))
    # Instagram profile batches: any count from 1 to the hard cap; up to the free count needs no plan. The cap does NOT apply to YouTube packages.
    instagram_batch_max: int = field(default_factory=lambda: _int("INSTAGRAM_BATCH_MAX", 50))
    instagram_batch_free: int = field(default_factory=lambda: _int("INSTAGRAM_BATCH_FREE", 50))
    instagram_batch_interval_s: float = field(default_factory=lambda: float(os.environ.get("INSTAGRAM_BATCH_INTERVAL_S", "2")))   # pause between sequential items
    instagram_scan_pages: int = field(default_factory=lambda: _int("INSTAGRAM_SCAN_PAGES", 3))          # bounded pagination per lookup
    instagram_scan_max: int = field(default_factory=lambda: _int("INSTAGRAM_SCAN_MAX", 300))           # never scan more posts than this
    instagram_page_delay_s: float = field(default_factory=lambda: float(os.environ.get("INSTAGRAM_PAGE_DELAY_S", "0.5")))
    instagram_retry_tries: int = field(default_factory=lambda: _int("INSTAGRAM_RETRY_TRIES", 3))       # transient provider errors only
    instagram_discovery_cache_s: int = field(default_factory=lambda: _int("INSTAGRAM_DISCOVERY_CACHE_S", 300))
    max_videos_per_request: int = field(default_factory=lambda: _int("MAX_VIDEOS_PER_REQUEST", 50))
    max_audio_minutes_per_day: int = field(default_factory=lambda: _int("MAX_AUDIO_MINUTES_PER_DAY", 600))
    max_video_minutes: int = field(default_factory=lambda: _int("MAX_VIDEO_MINUTES", 30))
    max_upload_mb: int = field(default_factory=lambda: _int("MAX_UPLOAD_MB", 200))
    max_active_jobs_per_user: int = 1  # Fixed by Mission 02; enforced by a unique index.

    # Quota reset schedule (UTC by default)
    reset_timezone: str = field(default_factory=lambda: _env("QUOTA_RESET_TIMEZONE", "UTC"))
    reset_hour: int = field(default_factory=lambda: _int("QUOTA_RESET_HOUR", 0))

    # Global protection
    global_workers: int = 1  # Fixed by Mission 02.
    global_max_requests_per_day: int = field(default_factory=lambda: _int("GLOBAL_MAX_REQUESTS_PER_DAY", 5000))
    global_max_audio_minutes_per_day: int = field(default_factory=lambda: _int("GLOBAL_MAX_AUDIO_MINUTES_PER_DAY", 6000))
    global_max_queue: int = field(default_factory=lambda: _int("GLOBAL_MAX_QUEUE", 20))
    min_free_disk_mb: int = field(default_factory=lambda: _int("MIN_FREE_DISK_MB", 512))
    min_free_ram_mb: int = field(default_factory=lambda: _int("MIN_FREE_RAM_MB", 512))
    max_cpu_percent: int = field(default_factory=lambda: _int("MAX_CPU_PERCENT", 95))
    emergency_stop: bool = field(default_factory=lambda: _bool("EMERGENCY_STOP", False))

    # Transcription
    whisper_threads: int = field(default_factory=lambda: _int("WHISPER_THREADS", max(1, (os.cpu_count() or 2) // 2)))
    enabled_models: tuple[str, ...] = field(
        default_factory=lambda: tuple(m.strip() for m in _env("ENABLED_MODELS", "base").split(",") if m.strip())
    )

    # Instagram (Mission 03). Anonymous retrieval of public posts/reels works technically but is
    # not an officially supported Meta API; the owner decides whether it is enabled in production.
    instagram_links_enabled: bool = field(default_factory=lambda: _bool("INSTAGRAM_LINKS_ENABLED", True))
    # Profile batches: yt-dlp's profile extractor is marked broken and no official API exposes
    # other accounts' media files, so this stays off until a working, permitted method exists.
    instagram_profiles_enabled: bool = field(default_factory=lambda: _bool("INSTAGRAM_PROFILES_ENABLED", False))
    # Official Meta Graph API (Business Discovery) used to list a profile's recent posts.
    meta_graph_token: str = field(default_factory=lambda: _env("META_GRAPH_TOKEN"))
    meta_ig_user_id: str = field(default_factory=lambda: _env("META_IG_USER_ID"))
    meta_graph_version: str = field(default_factory=lambda: _env("META_GRAPH_VERSION", "v27.0"))
    # Optional "Connect Instagram" (official Instagram API with Instagram Login). Disabled until
    # the owner creates a Meta app and sets the three values below.
    instagram_connect_enabled: bool = field(default_factory=lambda: _bool("INSTAGRAM_CONNECT_ENABLED", False))
    meta_app_id: str = field(default_factory=lambda: _env("META_APP_ID"))
    meta_app_secret: str = field(default_factory=lambda: _env("META_APP_SECRET"))
    # Unified Login (Facebook Login for Business): set the configuration ID to use it. Without it the
    # legacy "Instagram API with Instagram Login" flow is used (older Meta apps only).
    instagram_connect_owner_only: bool = field(default_factory=lambda: _bool("INSTAGRAM_CONNECT_OWNER_ONLY", False))  # authorized owner testing
    meta_config_id: str = field(default_factory=lambda: _env("META_CONFIG_ID"))
    # YouTube (public videos only). OFF by default: automated retrieval is limited by YouTube's Terms (docs/YOUTUBE.md).
    youtube_enabled: bool = field(default_factory=lambda: _bool("YOUTUBE_ENABLED", False))
    youtube_retrieval_verified: bool = field(default_factory=lambda: _bool("YOUTUBE_RETRIEVAL_VERIFIED", False))   # set true only after a real production retrieval succeeded
    youtube_owner_only: bool = field(default_factory=lambda: _bool("YOUTUBE_OWNER_ONLY", False))   # acceptance phase: only the owner may use YouTube
    youtube_proxy: str = field(default_factory=lambda: _env("YOUTUBE_PROXY"))   # optional egress (e.g. an ISP proxy); empty = direct
    youtube_block_minutes: int = field(default_factory=lambda: _int("YOUTUBE_BLOCK_MINUTES", 15))
    youtube_batch_interval_s: int = field(default_factory=lambda: _int("YOUTUBE_BATCH_INTERVAL_S", 45))
    youtube_min_gap_s: int = field(default_factory=lambda: _int("YOUTUBE_MIN_GAP_S", 10))
    youtube_cooldown_base_s: int = field(default_factory=lambda: _int("YOUTUBE_COOLDOWN_BASE_S", 300))
    youtube_premium_max_minutes: int = field(default_factory=lambda: _int("YOUTUBE_PREMIUM_MAX_MINUTES", 30))
    payments_mode: str = field(default_factory=lambda: _env("PAYMENTS_MODE", "off"))                 # off | sandbox (sandbox is ignored in production)
    payments_webhook_secret: str = field(default_factory=lambda: _env("PAYMENTS_WEBHOOK_SECRET"))
    payments_enabled: bool = False   # fixed: no payment processing until the owner approves it
    # Mission 03.1: profile batches only process videos up to this length.
    profile_max_video_seconds: int = field(default_factory=lambda: _int("PROFILE_MAX_VIDEO_SECONDS", 180))

    # Owner-only administration (Mission 03.3). Admin = a signed-in account whose VERIFIED
    # email is listed here. There is no admin registration and no UI to grant admin rights.
    admin_emails: tuple[str, ...] = field(default_factory=lambda: tuple(
        e.strip().lower() for e in _env("ADMIN_EMAILS").split(",") if e.strip()))
    admin_allowed_ips: tuple[str, ...] = field(default_factory=lambda: tuple(
        i.strip() for i in _env("ADMIN_ALLOWED_IPS").split(",") if i.strip()))  # empty = any IP

    # Retention
    transcript_retention_days: int = field(default_factory=lambda: _int("TRANSCRIPT_RETENTION_DAYS", 30))

    # Research participation (Mission 03.2). Two independent switches, both off by default:
    #  - RESEARCH_PROGRAM_ENABLED shows the consent popup and the Settings section;
    #  - RESEARCH_COLLECTION_ENABLED lets the app actually write research records.
    # Records are only written when both are on AND the user consented to that category.
    research_program_enabled: bool = field(default_factory=lambda: _bool("RESEARCH_PROGRAM_ENABLED", False))
    research_collection_enabled: bool = field(default_factory=lambda: _bool("RESEARCH_COLLECTION_ENABLED", False))
    research_prompt_after: int = field(default_factory=lambda: _int("RESEARCH_PROMPT_AFTER", 3))
    research_dir: Path = field(default_factory=lambda: Path(_env("RESEARCH_DATA_DIR", str(ROOT / "research_data"))))
    research_encryption_key: str = field(default_factory=lambda: _env("RESEARCH_ENCRYPTION_KEY"))
    research_retention_days: int = field(default_factory=lambda: _int("RESEARCH_RETENTION_DAYS", 365))
    research_max_mb: int = field(default_factory=lambda: _int("RESEARCH_MAX_MB", 2048))  # 2 GB (Mission 03.3)
    research_max_records_per_participant: int = field(
        default_factory=lambda: _int("RESEARCH_MAX_RECORDS_PER_PARTICIPANT", 500))
    research_enabled_categories: tuple[str, ...] = field(default_factory=lambda: tuple(
        c.strip() for c in _env("RESEARCH_ENABLED_CATEGORIES",
                                "request_inputs,instagram_url,detected_language,transcript_text,model_performance,content_topics,publication_metadata,content_keywords"
                                ).split(",") if c.strip()))

    @property
    def is_dev(self) -> bool:
        return self.env == "development"

    @property
    def base_host(self) -> str:
        from urllib.parse import urlsplit

        return (urlsplit(self.base_url).hostname or "").lower()

    @property
    def base_is_private(self) -> bool:
        """BASE_URL points at this computer or a private/LAN address (http is acceptable there)."""
        import ipaddress

        host = self.base_host
        if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".localhost") or host.endswith(".local"):
            return True
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return False
        return ip.is_private or ip.is_loopback

    @property
    def admin_available(self) -> bool:
        """The administrator pages are served only over HTTPS or on a private address (never plain http on the internet)."""
        return self.base_url.startswith("https://") or self.base_is_private

    @property
    def admin_2fa_required(self) -> bool:
        if self.admin_require_2fa in {"1", "true", "yes", "on"}:
            return True
        if self.admin_require_2fa in {"0", "false", "no", "off"}:
            return False
        return not self.base_is_private          # auto: required whenever the instance is reachable through a public https name

    @property
    def allowed_origins(self) -> tuple[str, ...]:
        """Origins accepted for state-changing admin requests: BASE_URL plus the usual local aliases of a local instance."""
        from urllib.parse import urlsplit

        parts = urlsplit(self.base_url)
        out = {self.base_url}
        if self.base_is_private and parts.hostname in {"localhost", "127.0.0.1"}:
            port = f":{parts.port}" if parts.port else ""
            out |= {f"{parts.scheme}://localhost{port}", f"{parts.scheme}://127.0.0.1{port}"}
        return tuple(sorted(out))

    @property
    def cookie_secure(self) -> bool:
        return self.base_url.startswith("https://")

    @property
    def instagram_login_mode(self) -> str:
        return "unified" if self.meta_config_id else "instagram_login"

    @property
    def instagram_connect_available(self) -> bool:
        return self.instagram_connect_enabled and bool(self.meta_app_id and self.meta_app_secret)

    @property
    def google_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    def smtp_problems(self) -> list[str]:
        """Human-readable problems with the e-mail configuration (empty list = consistent). Never contains a secret."""
        import re as _re

        out = []
        if not self.smtp_host:
            return ["SMTP_HOST is not set (e-mail sign-in and alerts are switched off)"]
        if not 1 <= int(self.smtp_port) <= 65535:
            out.append("SMTP_PORT is not a valid port")
        if int(self.smtp_port) == 465 and self.smtp_starttls:
            out.append("port 465 is implicit TLS; this mailer uses STARTTLS (use 587)")
        if int(self.smtp_port) in (25, 587) and not self.smtp_starttls:
            out.append("SMTP_STARTTLS is off: credentials would travel unencrypted")
        if bool(self.smtp_user) != bool(self.smtp_password):
            out.append("SMTP_USER and SMTP_PASSWORD must both be set (or both empty)")
        if not _re.search(r"<?[^<>@\s]+@[^<>@\s]+\.[^<>@\s]+>?\s*$", self.smtp_from or ""):
            out.append("SMTP_FROM is not a valid sender address")
        elif "example.com" in self.smtp_from or "localhost" in self.smtp_from:
            out.append("SMTP_FROM still uses a placeholder domain (SPF/DKIM cannot match)")
        return out

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_host)

    @property
    def email_available(self) -> bool:
        return self.smtp_configured or self.is_dev

    @property
    def db_path(self) -> Path:
        return self.data_dir / "instatranscribe.db"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def models_dir(self) -> Path:
        return Path(_env("MODELS_DIR")) if _env("MODELS_DIR") else self.data_dir / "models"

    @property
    def telemetry_dir(self) -> Path:
        return self.data_dir / "telemetry"

    @property
    def outbox_dir(self) -> Path:
        return self.data_dir / "dev_outbox"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.tmp_dir, self.models_dir, self.telemetry_dir, self.outbox_dir):
            d.mkdir(parents=True, exist_ok=True)

    def resolved_secret(self) -> str:
        """SECRET_KEY is required outside development. In development a random key is
        generated once and kept in data/.dev_secret so sessions survive restarts."""
        if self.secret_key:
            return self.secret_key
        if not self.is_dev and not self.selfhosted:
            raise RuntimeError("SECRET_KEY must be set when APP_ENV is not 'development'.")
        self.ensure_dirs()
        f = self.data_dir / ".secret_key"
        if not f.exists():
            import secrets

            f.write_text(secrets.token_urlsafe(48), encoding="utf-8")
            try:
                f.chmod(0o600)
            except OSError:
                pass
        self.secret_key = f.read_text(encoding="utf-8").strip()
        return self.secret_key


settings = Settings()
