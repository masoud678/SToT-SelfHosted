"""Mission 04 — encrypted backup / verify / restore."""
import base64
import io
import sys

import pytest

from app import research
from app.config import settings
from app.db import db
from conftest import ROOT, sign_in

sys.path.insert(0, str(ROOT / "tools"))
import backup  # noqa: E402

PASS = "backup passphrase 123"


def test_stream_roundtrip_large_and_tamper_detection():
    data = bytes(range(256)) * 20000            # ~5 MB: several chunks
    enc = io.BytesIO()
    backup.encrypt_stream(io.BytesIO(data), enc, PASS)
    blob = enc.getvalue()
    assert blob.startswith(b"ITBK1") and data[:4096] not in blob
    out = io.BytesIO()
    backup.decrypt_stream(io.BytesIO(blob), out, PASS)
    assert out.getvalue() == data
    with pytest.raises(Exception):
        backup.decrypt_stream(io.BytesIO(blob), io.BytesIO(), "wrong passphrase!!")
    tampered = bytearray(blob)
    tampered[len(blob) // 2] ^= 1
    with pytest.raises(Exception):
        backup.decrypt_stream(io.BytesIO(bytes(tampered)), io.BytesIO(), PASS)
    with pytest.raises(Exception):                                   # truncation detected
        backup.decrypt_stream(io.BytesIO(blob[: len(blob) - 100]), io.BytesIO(), PASS)


def test_create_verify_restore(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "research_dir", tmp_path / "research")
    monkeypatch.setattr(settings, "research_encryption_key", base64.urlsafe_b64encode(b"k" * 32).decode())
    sign_in(client, "keep.me@example.com")
    (settings.research_dir / "records" / "p1").mkdir(parents=True)
    (settings.research_dir / "records" / "p1" / "a.rec").write_bytes(b"encrypted-record")
    dest = tmp_path / "backups"
    path = backup.create(dest, PASS, keep=7)
    assert path.suffix == ".itbk" and b"keep.me@example.com" not in path.read_bytes()
    names = backup.verify(path, PASS)
    assert "data/instatranscribe.db" in names and "research_data/records/p1/a.rec" in names

    # damage the live data, then restore
    with db() as conn:
        conn.execute("DELETE FROM users")
    (settings.research_dir / "records" / "p1" / "a.rec").unlink()
    backup.restore(path, PASS)
    with db() as conn:
        assert conn.execute("SELECT email FROM users").fetchone()["email"] == "keep.me@example.com"
    assert (settings.research_dir / "records" / "p1" / "a.rec").read_bytes() == b"encrypted-record"


def test_backup_rotation(client, tmp_path):
    dest = tmp_path / "b"
    made = []
    for i in range(4):
        made.append(backup.create(dest, PASS, keep=2))
        (made[-1]).rename(made[-1].with_name(f"instatranscribe-2026010{i}T000000Z.itbk"))
    backup.create(dest, PASS, keep=2)
    assert len(list(dest.glob("*.itbk"))) == 2


def test_backup_includes_owner_credential_and_connections(client, tmp_path, monkeypatch):
    """Without owner_auth.json a restored server would have no owner login; ig_connections live in the DB."""
    import json
    from app import owner_auth
    from app.db import db

    owner_auth.provision("owner@example.com", "a-very-long-owner-password-1")
    sign_in(client, "someone@example.com")
    with db() as conn:
        uid = conn.execute("SELECT id FROM users").fetchone()[0]
        conn.execute("INSERT INTO ig_connections(user_id, ig_user_id, username, account_type, token_enc, expires_at, connected_at) VALUES(?,?,?,?,?,?,?)",
                     (uid, "1", "creator", "BUSINESS", b"ciphertext", "2030-01-01T00:00:00+00:00", "2026-12-19T00:00:00+00:00"))
    before = json.loads(owner_auth.credential_path().read_text())
    path = backup.create(tmp_path / "b", PASS, keep=7)
    names = backup.verify(path, PASS)
    assert "data/owner_auth.json" in names and b"a-very-long-owner-password-1" not in path.read_bytes()
    owner_auth.credential_path().unlink()
    with db() as conn:
        conn.execute("DELETE FROM ig_connections")
    backup.restore(path, PASS)
    assert json.loads(owner_auth.credential_path().read_text()) == before
    with db() as conn:
        assert conn.execute("SELECT username FROM ig_connections").fetchone()[0] == "creator"


def test_backup_restores_the_generated_secret_key(client, tmp_path):
    """A generated data/.secret_key encrypts stored tokens and 2FA secrets: a restore without it would lose them."""
    key = settings.data_dir / ".secret_key"
    key.write_text("generated-secret-value", encoding="utf-8")
    sign_in(client, "someone@example.com")
    path = backup.create(tmp_path / "b", PASS, keep=7)
    assert "data/.secret_key" in backup.verify(path, PASS)
    key.write_text("something-else", encoding="utf-8")
    backup.restore(path, PASS)
    assert key.read_text(encoding="utf-8") == "generated-secret-value"
