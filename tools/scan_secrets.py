"""Scan the working tree (and optionally the whole git history) for secrets and owner-specific data.

    python tools/scan_secrets.py                 # working tree
    python tools/scan_secrets.py --history       # also every commit (git log -p --all)
    python tools/scan_secrets.py --deny "my.private.host" --deny "me@example.org"   # extra strings that must never appear

Exit code 1 when anything is found. Findings never print the secret itself, only the file, line and rule.
Allowed placeholders: values containing "example", "your", "changeme", "xxxx" or an empty value."""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", "data", "research_data", "backups", "models"}
SKIP_SUFFIX = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".mp4", ".wav", ".mp3", ".woff", ".woff2", ".gz", ".zip", ".itbk"}

RULES = {
    "private key block": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY"),
    "Meta/Facebook access token": re.compile(r"\bEA[A-Za-z0-9]{40,}\b"),
    "Instagram access token": re.compile(r"\bIG[A-Za-z0-9]{50,}\b"),
    "Google OAuth client secret": re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    "Slack token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "JSON Web Token": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "credentials in URL": re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s:@]{3,}@[^/\s]+"),
    "assigned secret": re.compile(
        r"(?m)^\s*(?:export\s+)?[A-Z0-9_]*(?:SECRET|PASSWORD|TOKEN|PASSPHRASE|API_KEY|PRIVATE_KEY)[A-Z0-9_]*[ 	]*[=:][ 	]*['\"]?([^\s'\"#]{8,})"),
    "hard-coded secret literal": re.compile(
        r"(?i)\w*(?:secret|password|passphrase|api_?key|token)\w*\s*[=:]\s*[\"']([A-Za-z0-9+/_=-]{20,})[\"']"),
    "public IPv4 address": re.compile(r"\b(?!(?:127|10|0)\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|255\.|169\.254\.)(?:\d{1,3}\.){3}\d{1,3}\b"),
}
PLACEHOLDER = re.compile(r"^https?://|^[A-Za-z_]\w*(?:\.\w+)+(?:\(|[,)]|$)|^[A-Za-z_]\w*\(|example|your|changeme|xxxx|placeholder|<[^>]+>|\$\{|%\(|test-|dummy|secret-key-for|not-a-real", re.I)
DOC_IP_OK = {"1.1.1.1", "8.8.8.8", "1.2.3.4", "6.6.6.6"}      # well-known examples and obviously fake test addresses
DOC_IP_PREFIX = ("192.0.2.", "198.51.100.", "203.0.113.")      # RFC 5737 documentation ranges
VERSION_LIKE = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$")


def tracked_files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                             capture_output=True, check=True).stdout.decode().split("\0")
        files = [ROOT / f for f in out if f]
        if files:
            return files
    except (OSError, subprocess.CalledProcessError):
        pass
    return [p for p in ROOT.rglob("*") if p.is_file() and not (set(p.relative_to(ROOT).parts) & SKIP_DIRS)]


LENIENT = ("tests/",)       # fake passwords and documentation addresses in test fixtures: token patterns and the deny list still apply


def scan_text(label: str, text: str, deny: list[str]) -> list[str]:
    hits = []
    lenient = label.startswith(LENIENT)
    low = text.lower()
    for d in deny:
        if d.lower() in low:
            hits.append(f"{label}: denied string present ({d[:3]}…)")
    for name, rx in RULES.items():
        if lenient and name in {"assigned secret", "hard-coded secret literal", "public IPv4 address", "credentials in URL"}:
            continue
        for m in rx.finditer(text):
            value = m.group(1) if m.groups() else m.group(0)
            if name in {"assigned secret", "hard-coded secret literal"} and PLACEHOLDER.search(value):
                continue
            if name == "public IPv4 address" and (m.group(0) in DOC_IP_OK or m.group(0).startswith(DOC_IP_PREFIX) or _inside_version(text, m)):
                continue
            if name == "credentials in URL" and PLACEHOLDER.search(m.group(0)):
                continue
            line = text.count("\n", 0, m.start()) + 1
            hits.append(f"{label}:{line}: {name}")
    return hits


def _inside_version(text: str, m: re.Match) -> bool:
    ctx = text[max(0, m.start() - 12):m.start()].lower()
    return any(w in ctx for w in ("version", "v=", "==", ">=", "~=", "py", "tzdata", "rev"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--deny", action="append", default=[])
    args = ap.parse_args()
    findings: list[str] = []
    files = 0
    for p in tracked_files():
        if p.suffix.lower() in SKIP_SUFFIX or not p.is_file() or p.name == "scan_secrets.py":
            continue
        rel = p.relative_to(ROOT).as_posix()
        if rel in {".env"} or p.suffix in {".db", ".sqlite", ".pem", ".key"} or p.name.startswith(".env.") and p.name != ".env.example":
            findings.append(f"{rel}: file type must not be committed")
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        files += 1
        findings += scan_text(rel, text, args.deny)
    commits = 0
    if args.history:
        try:
            log = subprocess.run(["git", "log", "-p", "--all", "--no-color", "--format=commit %H"], cwd=ROOT, capture_output=True,
                                 check=True).stdout.decode("utf-8", "ignore")
            commits = log.count("\ncommit ") + (1 if log.startswith("commit ") else 0)
            findings += [h.replace(":", " (history):", 1) for h in scan_text("git-history", log, args.deny)]
        except (OSError, subprocess.CalledProcessError) as exc:
            print("history scan skipped:", exc)
    print(f"scanned {files} files" + (f" and {commits} commit(s) of history" if args.history else ""))
    for f in findings:
        print("FOUND", f)
    print("RESULT:", "CLEAN" if not findings else f"{len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
