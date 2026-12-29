"""Decrypt an InstaTranscribe research export (.itrx) offline.

Usage:  .venv/Scripts/python tools/decrypt_research_export.py export.itrx output.json
The passphrase is read from the terminal (not echoed, never passed on the command line)."""
import getpass
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.research import decrypt_export  # noqa: E402


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    blob = Path(sys.argv[1]).read_bytes()
    data = decrypt_export(blob, getpass.getpass("Export passphrase: "))
    Path(sys.argv[2]).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{data['record_count']} records written to {sys.argv[2]}")


if __name__ == "__main__":
    main()
