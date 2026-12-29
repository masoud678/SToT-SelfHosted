"""Every shipped JavaScript file must parse. A syntax error in app.js silently disables the whole UI, and only the
opt-in browser tests would notice, so this cheap check runs with the normal suite (skipped without Node)."""
import shutil
import subprocess

import pytest

from conftest import ROOT

NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node.js not installed")
@pytest.mark.parametrize("path", sorted((ROOT / "static").rglob("*.js")), ids=lambda p: p.name)
def test_javascript_parses(path):
    r = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[:500]
