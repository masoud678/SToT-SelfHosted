"""Encrypted backup and restore for InstaTranscribe.

  create:  python tools/backup.py create /backups            (keeps the newest BACKUP_KEEP, default 7)
  restore: python tools/backup.py restore /backups/<file>.itbk  (server must be STOPPED)
  verify:  python tools/backup.py verify /backups/<file>.itbk

Contents: a consistent SQLite snapshot (online backup API), the research store (already encrypted
at rest) and telemetry. Not included: temporary media, Whisper models (re-downloaded) and the dev outbox.
The passphrase comes from BACKUP_PASSPHRASE or an interactive prompt.

Format: b"ITBK1" | salt(16) | repeated [len(4, big-endian) | nonce(12) | AES-256-GCM chunk];
key = scrypt(passphrase, salt, n=2**15, r=8, p=1); each chunk authenticates its index and a final
flag, so truncation, reordering or tampering is detected."""
from __future__ import annotations

import getpass
import io
import os
import shutil
import sqlite3
import struct
import sys
import tarfile
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings  # noqa: E402

MAGIC = b"ITBK1"
CHUNK = 1024 * 1024


def _key(passphrase: str, salt: bytes) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    return Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(passphrase.encode())


def _aad(index: int, final: bool) -> bytes:
    return MAGIC + struct.pack(">Q?", index, final)


def encrypt_stream(src, dst, passphrase: str) -> None:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = os.urandom(16)
    aes = AESGCM(_key(passphrase, salt))
    dst.write(MAGIC + salt)
    index, buf = 0, src.read(CHUNK)
    while True:
        nxt = src.read(CHUNK)
        final = not nxt
        nonce = os.urandom(12)
        ct = aes.encrypt(nonce, buf, _aad(index, final))
        dst.write(struct.pack(">I", len(ct)) + nonce + ct)
        if final:
            return
        index, buf = index + 1, nxt


def decrypt_stream(src, dst, passphrase: str) -> None:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if src.read(5) != MAGIC:
        raise ValueError("not an InstaTranscribe backup")
    aes = AESGCM(_key(passphrase, src.read(16)))
    index = 0
    while True:
        head = src.read(4)
        if len(head) < 4:
            raise ValueError("backup is truncated")
        (n,) = struct.unpack(">I", head)
        nonce, ct = src.read(12), src.read(n)
        peek = src.read(1)
        final = not peek
        dst.write(aes.decrypt(nonce, ct, _aad(index, final)))   # raises on tampering
        if final:
            return
        src.seek(-1, io.SEEK_CUR)
        index += 1


def _passphrase(confirm: bool) -> str:
    p = os.environ.get("BACKUP_PASSPHRASE")
    if p:
        return p
    p = getpass.getpass("Backup passphrase: ")
    if confirm and p != getpass.getpass("Repeat passphrase: "):
        sys.exit("Passphrases do not match.")
    if len(p) < 12:
        sys.exit("Use a passphrase of at least 12 characters.")
    return p


def create(dest_dir: Path, passphrase: str, keep: int | None = None) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / "instatranscribe.db"
        if settings.db_path.exists():
            src = sqlite3.connect(settings.db_path)
            out = sqlite3.connect(snap)
            src.backup(out)          # consistent online snapshot
            out.close()
            src.close()
        tar_path = Path(tmp) / "backup.tar"
        with tarfile.open(tar_path, "w") as tar:
            if snap.exists():
                tar.add(snap, arcname="data/instatranscribe.db")
            cred = settings.data_dir / "owner_auth.json"       # owner login credential (scrypt hash, no password)
            if cred.exists():
                tar.add(cred, arcname="data/owner_auth.json")
            key = settings.data_dir / ".secret_key"           # generated SECRET_KEY: needed to decrypt stored tokens and 2FA secrets
            if key.exists():
                tar.add(key, arcname="data/.secret_key")
            for d, arc in ((settings.research_dir, "research_data"), (settings.telemetry_dir, "data/telemetry")):
                if d.exists():
                    tar.add(d, arcname=arc)
        name = dest_dir / f"instatranscribe-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.itbk"
        with tar_path.open("rb") as src_f, name.open("wb") as dst_f:
            encrypt_stream(src_f, dst_f, passphrase)
    try:
        os.chmod(name, 0o600)
    except OSError:
        pass
    keep = keep if keep is not None else int(os.environ.get("BACKUP_KEEP", 7))
    backups = sorted(dest_dir.glob("instatranscribe-*.itbk"))
    for old in backups[:-keep] if keep > 0 else []:
        old.unlink()
    return name


def _decrypt_to_tar(backup: Path, passphrase: str, tmp: str) -> Path:
    tar_path = Path(tmp) / "restore.tar"
    with backup.open("rb") as src_f, tar_path.open("wb") as dst_f:
        decrypt_stream(src_f, dst_f, passphrase)
    return tar_path


def verify(backup: Path, passphrase: str) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(_decrypt_to_tar(backup, passphrase, tmp)) as tar:
            return tar.getnames()


def restore(backup: Path, passphrase: str) -> None:
    """Replace the current DB, research store and telemetry with the backup's contents.
    The previous files are kept next to them with a .pre-restore suffix."""
    with tempfile.TemporaryDirectory() as tmp:
        tar_path = _decrypt_to_tar(backup, passphrase, tmp)
        out = Path(tmp) / "x"
        with tarfile.open(tar_path) as tar:
            tar.extractall(out, filter="data")      # refuses absolute paths / traversal
        targets = ((out / "data" / "instatranscribe.db", settings.db_path),
                   (out / "data" / "owner_auth.json", settings.data_dir / "owner_auth.json"),
                   (out / "data" / ".secret_key", settings.data_dir / ".secret_key"),
                   (out / "research_data", settings.research_dir),
                   (out / "data" / "telemetry", settings.telemetry_dir))
        for src, dst in targets:
            if not src.exists():
                continue
            if dst.exists():
                aside = dst.with_name(dst.name + ".pre-restore")
                shutil.rmtree(aside, ignore_errors=True) if aside.is_dir() else aside.unlink(missing_ok=True)
                dst.rename(aside)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
        for suffix in ("-wal", "-shm"):    # stale WAL files from the old DB must not be replayed
            Path(str(settings.db_path) + suffix).unlink(missing_ok=True)


def main() -> None:
    if len(sys.argv) != 3 or sys.argv[1] not in ("create", "restore", "verify"):
        sys.exit(__doc__)
    cmd, arg = sys.argv[1], Path(sys.argv[2])
    if cmd == "create":
        print("Backup written:", create(arg, _passphrase(confirm=not os.environ.get("BACKUP_PASSPHRASE"))))
    elif cmd == "verify":
        names = verify(arg, _passphrase(confirm=False))
        print(f"OK — {len(names)} entries, includes DB: {'data/instatranscribe.db' in names}")
    else:
        restore(arg, _passphrase(confirm=False))
        print("Restored. Start the server again.")


if __name__ == "__main__":
    main()
