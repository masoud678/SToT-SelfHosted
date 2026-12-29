"""Email delivery. Uses SMTP when configured. In development without SMTP, messages
are written to data/dev_outbox/ so the sign-in flow can be tested locally; nothing is
actually sent in that mode."""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage

from .config import settings
from .db import utcnow

log = logging.getLogger("instatranscribe.mail")


class MailNotConfigured(RuntimeError):
    pass


def send_sign_in_link(to: str, link: str) -> str:
    """Send the sign-in email. Returns "smtp" or "dev_outbox"."""
    msg = EmailMessage()
    msg["Subject"] = "Your SToT sign-in link"
    msg["From"] = settings.smtp_from
    msg["To"] = to
    minutes = settings.magic_link_minutes
    msg.set_content(
        "Use this link to sign in to SToT:\n\n"
        f"{link}\n\n"
        f"The link works once and expires in {minutes} minutes.\n"
        "If you did not ask for it, you can ignore this email. No account is created unless the link is used.\n\n"
        "SToT",
        cte="7bit",  # keep the link on one unbroken line
    )
    if settings.smtp_configured:
        deliver(msg, "sign_in", to)
        return "smtp"
    if settings.is_dev:
        settings.outbox_dir.mkdir(parents=True, exist_ok=True)
        path = settings.outbox_dir / f"{utcnow():%Y%m%dT%H%M%S%f}.eml"
        path.write_bytes(bytes(msg))
        log.warning("DEV MODE: email not sent; written to %s", path)
        return "dev_outbox"
    raise MailNotConfigured("SMTP is not configured")



# ------------------------------------------------------------------ delivery with bounded retries, delivery log, admin notification
class MailDeliveryError(RuntimeError):
    def __init__(self, reason: str, permanent: bool):
        super().__init__(reason)
        self.reason, self.permanent = reason, permanent


def _classify(exc: Exception) -> tuple[str, bool]:
    """(sanitised reason, permanent?) Only network problems and 4xx replies are worth retrying; credentials/recipient/policy errors are not."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "authentication rejected by the SMTP server (check SMTP_USER/SMTP_PASSWORD)", True
    if isinstance(exc, (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused)):
        return "recipient or sender refused by the SMTP server", True
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"SMTP error {exc.smtp_code}", not (400 <= exc.smtp_code < 500)
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return "the server does not support the required feature (STARTTLS/AUTH)", True
    if isinstance(exc, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, TimeoutError, ConnectionError, OSError, ssl.SSLError)):
        return f"network problem ({type(exc).__name__})", False
    return f"unexpected error ({type(exc).__name__})", True


def _log(kind: str, rcpt: str, status: str, attempts: int, error: str | None) -> None:
    import hashlib

    from .db import iso, transaction

    try:
        with transaction() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS email_log (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, kind TEXT NOT NULL, "
                         "rcpt_hash TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL, error TEXT)")
            conn.execute("INSERT INTO email_log(created_at, kind, rcpt_hash, status, attempts, error) VALUES(?,?,?,?,?,?)",
                         (iso(utcnow()), kind, hashlib.sha256(rcpt.lower().encode()).hexdigest()[:12], status, attempts, error))
    except Exception:
        log.exception("could not write the e-mail delivery log")


def deliver(msg: EmailMessage, kind: str, rcpt: str) -> None:
    """Send through SMTP with at most `smtp_retry_tries` attempts (transient failures only). Records the outcome (recipient hashed, no secrets)
    and raises MailDeliveryError with a sanitised reason on failure. Repeated failures raise an administrator alert."""
    import time

    tries = max(1, settings.smtp_retry_tries)
    reason, permanent, attempt = "", True, 0
    for attempt in range(1, tries + 1):
        try:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as s:
                if settings.smtp_starttls:
                    s.starttls(context=ssl.create_default_context())
                if settings.smtp_user:
                    s.login(settings.smtp_user, settings.smtp_password)
                s.send_message(msg)
            _log(kind, rcpt, "sent", attempt, None)
            return
        except Exception as exc:
            reason, permanent = _classify(exc)
            log.warning("mail attempt %s/%s failed: %s", attempt, tries, reason)
            if permanent or attempt == tries:
                break
            time.sleep(settings.smtp_retry_delay_s * attempt)
    _log(kind, rcpt, "failed", attempt, reason)
    _alert_on_repeated_failures(reason)
    raise MailDeliveryError(reason, permanent)


def _alert_on_repeated_failures(reason: str) -> None:
    from datetime import timedelta

    from . import admin_events
    from .db import db, iso

    try:
        with db() as conn:
            n = conn.execute("SELECT COUNT(*) FROM email_log WHERE status='failed' AND created_at > ?", (iso(utcnow() - timedelta(hours=1)),)).fetchone()[0]
        if n >= 3:
            admin_events.emit("email_delivery", f"{n} e-mail deliveries failed in the last hour. Last reason: {reason}.", "critical",
                              dedupe_key=f"email-failures-{utcnow():%Y%m%d%H}", notify=False)
    except Exception:
        log.exception("email failure alert failed")


def delivery_stats() -> dict:
    from datetime import timedelta

    from .db import db, iso

    with db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS email_log (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, kind TEXT NOT NULL, "
                     "rcpt_hash TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL, error TEXT)")
        since = iso(utcnow() - timedelta(hours=24))
        rows = conn.execute("SELECT kind, status, COUNT(*) n, SUM(attempts) att FROM email_log WHERE created_at > ? GROUP BY kind, status", (since,)).fetchall()
        last_fail = conn.execute("SELECT created_at, kind, error FROM email_log WHERE status='failed' ORDER BY id DESC LIMIT 1").fetchone()
        last_ok = conn.execute("SELECT created_at FROM email_log WHERE status='sent' ORDER BY id DESC LIMIT 1").fetchone()
    return {"configured": settings.smtp_configured, "problems": settings.smtp_problems(), "last_24h": [dict(r) for r in rows],
            "last_failure": dict(last_fail) if last_fail else None, "last_success": last_ok["created_at"] if last_ok else None,
            "admin_notifications": bool(settings.admin_notify_email and settings.smtp_configured)}


def notify_admin(subject: str, body: str, kind: str = "admin_alert") -> bool:
    """E-mail the administrator (ADMIN_NOTIFY_EMAIL). False when e-mail or the address is not configured; never raises."""
    to = settings.admin_notify_email
    if not (to and settings.smtp_configured):
        return False
    msg = EmailMessage()
    msg["Subject"] = f"[SToT] {subject}"[:150]
    msg["From"] = settings.smtp_from
    msg["To"] = to
    msg.set_content(f"{body}\n\nThis is an automatic alert from the SToT administrator dashboard. No user data is included.", cte="7bit")
    try:
        deliver(msg, kind, to)
        return True
    except Exception:
        return False
