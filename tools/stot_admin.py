"""Local administration without a web page. Run it from the project folder (or inside the container):

    python tools/stot_admin.py status
    python tools/stot_admin.py create-admin you@example.com          # only when no administrator exists yet
    python tools/stot_admin.py set-password you@example.com          # resets a forgotten password (admin or user)
    python tools/stot_admin.py add-user friend@example.com           # an extra local account on this instance
    python tools/stot_admin.py list-users
    python tools/stot_admin.py reset-2fa                             # removes the administrator's two-factor enrolment

Passwords are read from the terminal without echo (never from the command line, so they stay out of shell history).
In Docker:  docker compose exec app python tools/stot_admin.py set-password you@example.com"""
from __future__ import annotations

import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import local_auth, owner_auth  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import db, init_db  # noqa: E402
from app.errors import ApiError  # noqa: E402


def _ask(prompt: str) -> str:
    """Hidden prompt on a terminal; plain stdin lines when piped (scripted setups, tests)."""
    if sys.stdin.isatty():
        return getpass.getpass(prompt)
    return sys.stdin.readline().rstrip("\r\n")


def _password() -> str:
    first = _ask(f"Password ({local_auth.MIN_PASSWORD}+ characters): ")
    if first != _ask("Repeat: "):
        sys.exit("The passwords do not match. Nothing was changed.")
    return first


def _admin_email() -> str:
    cred = owner_auth.credentials()
    return cred["email"] if cred else ""


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    cmd, args = sys.argv[1], sys.argv[2:]
    init_db()
    try:
        if cmd == "status":
            print("administrator:", _admin_email() or "(none yet: open /setup)")
            with db() as conn:
                n = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            print("accounts:", n, "| data dir:", settings.data_dir)
        elif cmd == "list-users":
            with db() as conn:
                for r in conn.execute("SELECT email, status, created_at FROM users ORDER BY created_at"):
                    print(r["email"], r["status"], r["created_at"])
        elif cmd == "create-admin" and len(args) == 1:
            if owner_auth.credentials():
                sys.exit("An administrator already exists. Use set-password to change the password.")
            local_auth.create_local_user(args[0], _password(), admin=True)
            print("Administrator created. Sign in at", settings.base_url)
        elif cmd == "add-user" and len(args) == 1:
            local_auth.create_local_user(args[0], _password(), admin=False)
            print("Account created.")
        elif cmd == "set-password" and len(args) == 1:
            email = args[0].strip().lower()
            with db() as conn:
                row = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
            if not row:
                sys.exit("No account with that email. Use add-user or create-admin.")
            pw = _password()
            local_auth.set_password(row["id"], pw)
            if email == _admin_email():
                owner_auth.provision(email, pw)       # also ends every administrator session
            print("Password changed.")
        elif cmd == "reset-2fa":
            with db() as conn:
                conn.execute("DELETE FROM owner_totp")
                conn.execute("DELETE FROM owner_sessions")
            print("Two-factor enrolment removed. It is enrolled again at the next administrator sign-in when required.")
        else:
            sys.exit(__doc__)
    except (ApiError, ValueError) as exc:
        sys.exit(f"Rejected: {getattr(exc, 'message', exc)}")


if __name__ == "__main__":
    main()
