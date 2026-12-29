"""Instagram URL validation and link-type detection (backend + frontend parity)."""
import json
import shutil
import subprocess

import pytest

from app.instagram import LinkError, classify, classify_error
from conftest import ROOT

CASES = [
    ("https://www.instagram.com/natgeo/", "profile"),
    ("instagram.com/natgeo", "profile"),
    ("https://m.instagram.com/nat.geo_1/reels/", "profile"),
    ("https://www.instagram.com/natgeo/?igsh=abc123", "profile"),
    ("https://www.instagram.com/reel/C1a2B3c4D5e/", "post"),
    ("https://www.instagram.com/reels/C1a2B3c4D5e/", "post"),
    ("https://www.instagram.com/p/C1a2B3c4D5e/?utm_source=ig_web_copy_link", "post"),
    ("https://www.instagram.com/tv/C1a2B3c4D5e", "post"),
    ("https://www.instagram.com/natgeo/p/C1a2B3c4D5e/", "post"),
    ("https://www.instagram.com/natgeo/reel/C1a2B3c4D5e/", "post"),
    ("", None),
    ("https://www.youtube.com/watch?v=abc", None),
    ("https://instagram.com.evil.example/natgeo", None),
    ("https://www.instagram.com/stories/natgeo/123/", None),
    ("https://www.instagram.com/explore/tags/cats/", None),
    ("https://www.instagram.com/accounts/login/", None),
    ("https://www.instagram.com/", None),
    ("https://www.instagram.com/bad..name/", None),
    ("https://www.instagram.com/natgeo/followers/", None),
    ("not a url at all", None),
]


@pytest.mark.parametrize("url,kind", CASES)
def test_classify(url, kind):
    if kind is None:
        with pytest.raises(LinkError):
            classify(url)
    else:
        assert classify(url).kind == kind


def test_normalizes_tracking_params():
    assert classify("https://www.instagram.com/p/C1a2B3c4D5e/?igsh=xyz").url == "https://www.instagram.com/p/C1a2B3c4D5e/"
    assert classify("instagram.com/NatGeo").url == "https://www.instagram.com/natgeo/"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_frontend_parity():
    js = (ROOT / "static/js/linktype.js").read_text(encoding="utf-8")
    script = ("global.window = {};" + js +
              ";const cases=" + json.dumps([c[0] for c in CASES]) +
              ";console.log(JSON.stringify(cases.map(u=>window.InstaLink.classify(u).kind)));")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [c[1] for c in CASES]


@pytest.mark.parametrize("message,code", [
    ("ERROR: [Instagram] DAxKjFtyQ8c: Instagram sent an empty media response. Check if this post is accessible "
     "in your browser without being logged-in. If it is not, then use --cookies-from-browser", "instagram_restricted"),
    ("ERROR: [Instagram] natgeo: This account is private", "private_account"),
    ("ERROR: [instagram:user] x: This profile is private", "private_account"),
    # A bare "Private account" fragment is NOT an explicit confirmation: never label it private.
    ("ERROR: [instagram:user] x: Private account", "retrieval_failed"),
    ("ERROR: [Instagram] abc: Requested content is not available, rate-limit reached or login required", "instagram_restricted"),
    ("ERROR: [Instagram] abc: Instagram sent an empty media response", "instagram_restricted"),
    ("ERROR: HTTP Error 404: Not Found", "not_found"),
    ("ERROR: something odd happened", "retrieval_failed"),
])
def test_retrieval_error_classification(message, code):
    # Login walls and rate limits must never be reported as "private".
    assert classify_error(message).code == code


def test_broken_profile_extractor_is_not_reported_as_missing_or_private():
    # Real message observed on 2026-12-09 for https://www.instagram.com/instagram/
    msg = ("ERROR: [instagram:user] instagram: Unable to extract data; please report this issue on "
           "https://github.com/yt-dlp/yt-dlp/issues?q= , filling out the appropriate issue template.")
    assert classify_error(msg, "profile").code == "profile_unavailable"
