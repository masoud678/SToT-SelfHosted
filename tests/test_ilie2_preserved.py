"""ILIE 2.0 research records and their consent/export code must stay exactly as in production.
The hashes are those of the files pulled from /opt/instatranscribe on 2026-12-19; changing any of these
files needs an explicit owner decision (and a deliberate update of this test)."""
import hashlib

import pytest

from conftest import ROOT

PRODUCTION_HASHES = {
    "research.py": "d8f794da2a4d3148b5cb102a7293c56097810798a5619be0a57fcefb87661d5b",
    "research_api.py": "0b1ea6345fc7ed378228c94f89022a2090c090009f883d456afc19b832ef505f",
    "ilie.py": "3d5ab3b634a481d9261ee7e7e890c376c32bb38cfbe5f2e57fa32210c7f1dfc1",
    "ilie_record.py": "fa969fe913714f3e5dd589f1d99c5d43873ba6a2669ad5a5a4e88952cb67ff13",
    "ilie_insights.py": "59cec2186bc6a28074dd38ba15709ea87e9efa6888bbd8ef1c1aa9766669fadd",
    "ilie_archive.py": "e182b18d3e55c128480974506e64af2d2eb7947f86abf8597f11539391edf9c6",
    "ilie_filters.py": "3ccee5963eb4ac30a85a3687de026e14da030a20f3baf239dd1b3d8cb1e6606d",
    "ilie_milestone.py": "f3a29ec401fd40eccc1c3a3fe34a85a7202dffec0e6631ff65f6962fd54fbfc0",   # 2026-12-19: only the dashboard link in the e-mail now follows BASE_URL (was a retired hard-coded domain)
    "ilie_preview.py": "02e2e527563d4dac71a08035e17c0a88cf4017f641ed7ae15ed5b9a4dece08d5",
    "quota.py": "30e77d2931e96b1c497f63663242077f99d0263d1bf98d923ef5762f3b487b07",
    "security.py": "cfd41fab5ff422a26b3e44019a325683481deeebcec3d8573fbb92542d8d8928",
}


@pytest.mark.parametrize("name,digest", sorted(PRODUCTION_HASHES.items()))
def test_production_module_unchanged(name, digest):
    data = (ROOT / "app" / name).read_bytes().replace(b"\r\n", b"\n")      # line-ending independent
    assert hashlib.sha256(data).hexdigest() == digest


def test_research_records_remain_ilie_2_0_and_v4_is_separate():
    from app import ilie_record, ilie_v4

    assert ilie_record.VERSION == "2.0"
    assert ilie_v4.SCHEMA_VERSION == "4.0"


def test_ilie_2_0_record_shape_is_unchanged():
    from app import ilie_record

    job = {"source_type": "upload", "model": "base"}
    rec = ilie_record.build(job, object(), text="hello world", language="en", duration=3.0, processing_seconds=1.0,
                            segments=[], full=True, purpose="research", consent_given=True, rights_confirmed=True)
    assert rec["schema_version"] == "2.0" and rec["engine"] == "ILIE" and rec["platform"] == "upload"
    assert set(rec) == {"schema_version", "engine", "platform", "source", "metadata", "account", "engagement",
                        "transcript", "analysis", "performance", "data_quality"}
