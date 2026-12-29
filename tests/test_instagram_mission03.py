"""Mission 03: Instagram feature switches and classification (no network)."""
from app.config import settings
from app.instagram import classify_error
from conftest import submit_link

PROFILE = "https://www.instagram.com/ted/"
REEL = "https://www.instagram.com/ted/reel/Dgi2Wm0hl-7/"


def test_profiles_disabled_by_default_and_not_charged(client, user):
    settings.instagram_profiles_enabled = False
    r = submit_link(client, PROFILE, max_videos=3)
    assert r.status_code == 400 and r.json()["error"] == "profiles_unavailable"
    assert client.get("/api/me").json()["quota"]["requests_remaining"] == 5
    assert submit_link(client, REEL).status_code == 200       # single reels still work


def test_config_exposes_instagram_switches(client):
    settings.instagram_profiles_enabled = False
    ig = client.get("/api/config").json()["instagram"]
    assert ig == {"links_enabled": True, "profiles_enabled": False, "profile_max_video_seconds": 180,
                  "profiles_message": "Profile transcription is currently unavailable. "
                                      "Please use individual video links."}


def test_owner_can_switch_off_link_retrieval(client, user):
    settings.instagram_links_enabled = False
    r = submit_link(client, REEL)
    assert r.status_code == 503 and r.json()["error"] == "links_disabled"
    assert client.get("/api/me").json()["quota"]["requests_remaining"] == 5


def test_default_profile_setting_is_off():
    from app.config import Settings
    assert Settings().instagram_profiles_enabled is False


def test_image_post_classified_as_not_a_video():
    assert classify_error("ERROR: [Instagram] abc: No video formats found!").code == "not_a_video"
    assert classify_error("ERROR: [Instagram] abc: There's no video in this post").code == "not_a_video"
