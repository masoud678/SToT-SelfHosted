"""Self-hosted edition: first-run setup, local password sign-in, admin access rules, no external ownership."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import local_auth, owner_auth
from app.config import ROOT, settings
from app.main import create_app

PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True)
def selfhosted_mode(monkeypatch):
    monkeypatch.setattr(settings, "selfhosted", True)
    monkeypatch.setattr(settings, "admin_require_2fa", "auto")
    monkeypatch.setattr(settings, "base_url", "http://localhost:8000")


@pytest.fixture
def fresh(tmp_path):
    """A brand-new instance: empty data directory, no administrator yet."""
    app = create_app(start_worker=False)
    with TestClient(app, base_url="http://localhost:8000") as c:
        c.headers["Origin"] = settings.base_url
        yield c


def _token() -> str:
    return local_auth.token_path().read_text().strip()


def _setup(c, email="admin@example.org", password=PASSWORD, token=None):
    return c.post("/api/local/setup", json={"email": email, "password": password,
                                            "setup_token": token or _token(), "accept_terms": True})


def test_fresh_instance_asks_for_setup(fresh):
    assert fresh.get("/api/local/state").json()["setup_needed"] is True
    r = fresh.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/setup"
    assert fresh.get("/setup").status_code == 200
    assert fresh.get("/api/me").json()["setup_needed"] is True


def test_setup_token_is_required_and_single_use(fresh):
    assert _setup(fresh, token="wrong").status_code == 403
    assert _setup(fresh, password="short").status_code == 400
    r = _setup(fresh)
    assert r.status_code == 200
    assert not local_auth.token_path().exists()          # one-time token is gone
    assert fresh.get("/api/me").json()["signed_in"] is True
    assert _setup(fresh, email="other@example.org", token="x").status_code == 409   # cannot be claimed twice
    assert fresh.get("/setup", follow_redirects=False).status_code == 303


def test_setup_needs_a_trusted_origin(fresh):
    r = fresh.post("/api/local/setup", headers={"Origin": "https://evil.example"},
                   json={"email": "a@example.org", "password": PASSWORD, "setup_token": _token(), "accept_terms": True})
    assert r.status_code == 403


def test_local_login(fresh):
    _setup(fresh)
    fresh.cookies.clear()
    assert fresh.get("/api/me").json()["signed_in"] is False
    bad = fresh.post("/api/local/login", json={"email": "admin@example.org", "password": "wrong password!!", "accept_terms": True})
    assert bad.status_code == 401
    unknown = fresh.post("/api/local/login", json={"email": "nobody@example.org", "password": PASSWORD, "accept_terms": True})
    assert unknown.status_code == 401 and unknown.json()["message"] == bad.json()["message"]   # no account enumeration
    ok = fresh.post("/api/local/login", json={"email": "ADMIN@example.org", "password": PASSWORD, "accept_terms": True})
    assert ok.status_code == 200
    me = fresh.get("/api/me").json()
    assert me["signed_in"] and me["selfhosted"] and me["user"]["email"] == "admin@example.org"


def test_login_is_rate_limited(fresh):
    _setup(fresh)
    codes = [fresh.post("/api/local/login", json={"email": "admin@example.org", "password": "wrong password!!",
                                                  "accept_terms": True}).status_code for _ in range(12)]
    assert 429 in codes


def test_admin_uses_the_same_password_without_2fa_on_localhost(fresh):
    _setup(fresh)
    assert settings.admin_2fa_required is False
    r = fresh.post("/api/admin/login", json={"email": "admin@example.org", "password": PASSWORD})
    assert r.status_code == 200
    assert fresh.get("/admin").status_code == 200       # dashboard page, no second factor needed on a private address
    assert fresh.get("/api/admin/session").status_code == 200


def test_admin_pages_are_off_on_plain_http_public_names(fresh, monkeypatch):
    _setup(fresh)
    fresh.post("/api/admin/login", json={"email": "admin@example.org", "password": PASSWORD})
    monkeypatch.setattr(settings, "base_url", "http://stot.example.com")
    assert settings.admin_available is False
    assert fresh.get("/admin", follow_redirects=False).status_code in (303, 404)
    assert fresh.get("/api/admin/session").status_code == 404


def test_two_factor_is_required_on_public_https(monkeypatch):
    monkeypatch.setattr(settings, "base_url", "https://stot.example.com")
    assert settings.admin_available and settings.admin_2fa_required
    monkeypatch.setattr(settings, "base_url", "http://192.168.1.20:8000")
    assert settings.admin_available and not settings.admin_2fa_required
    monkeypatch.setattr(settings, "admin_require_2fa", "true")
    assert settings.admin_2fa_required


def test_startup_creates_setup_token_only_when_needed(tmp_path):
    local_auth.startup_notice()
    assert local_auth.token_path().exists()
    local_auth.token_path().unlink()
    owner_auth.provision("admin@example.org", PASSWORD)
    local_auth.startup_notice()
    assert not local_auth.token_path().exists()


def test_every_limit_is_configurable_and_secret_key_is_generated(tmp_path, monkeypatch):
    for name in ("MAX_REQUESTS_PER_DAY", "MAX_AUDIO_MINUTES_PER_DAY", "MAX_UPLOAD_MB", "INSTAGRAM_BATCH_MAX",
                 "GLOBAL_MAX_QUEUE", "WHISPER_THREADS", "ENABLED_MODELS", "ADMIN_REQUIRE_2FA", "ADMIN_ALLOWED_IPS"):
        assert name in (ROOT / ".env.example").read_text(), name
    monkeypatch.setattr(settings, "secret_key", "")
    monkeypatch.setattr(settings, "data_dir", tmp_path / "d")
    first = settings.resolved_secret()
    monkeypatch.setattr(settings, "secret_key", "")
    assert settings.resolved_secret() == first and len(first) >= 40       # generated once, then stable


def test_no_plans_payments_or_premium_in_the_edition():
    assert not (ROOT / "app" / "payments.py").exists() and not (ROOT / "app" / "payments_api.py").exists()
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "view-subscription" not in html and "planList" not in html
    from app import transcriber
    assert all(not m["premium"] for m in transcriber.model_catalog())


def test_local_edition_has_no_owner_specific_dependencies():
    banned = re.compile("|".join(["diag" + "vance", "mas" + "oud", "agh" + "ighi", r"198\.50\.145", "instatranscribe-coll" + "ector"]), re.I)
    hits = []
    for folder in ("app", "static", "admin_ui", "schemas", "legal", "tools", "scripts"):
        for p in (ROOT / folder).rglob("*"):
            if p.is_file() and p.suffix in {".py", ".js", ".html", ".json", ".md", ".css", ".sh", ".ps1", ".bat", ".webmanifest", ".svg"}:
                if banned.search(p.read_text(encoding="utf-8", errors="ignore")):
                    hits.append(str(p.relative_to(ROOT)))
    assert not hits, hits


def test_only_expected_hosts_are_contacted():
    """Every hard-coded host in the runtime code belongs to a provider the user chooses (Meta, Google sign-in, YouTube)."""
    allowed = re.compile(r"(^|\.)(instagram\.com|facebook\.com|google\.com|googleapis\.com|youtube\.com|w3\.org|schema\.org|"
                         r"cdninstagram\.com|fbcdn\.net|huggingface\.co|localhost|example\.com)$")
    bad = set()
    for p in list((ROOT / "app").glob("*.py")) + list((ROOT / "static" / "js").glob("*.js")) + [ROOT / "static" / "index.html"]:
        for host in re.findall(r"https?://((?:[A-Za-z0-9-]+[.])+[A-Za-z]{2,})", p.read_text(encoding="utf-8", errors="ignore")):
            if not allowed.search(host) and host not in {"127.0.0.1"}:
                bad.add((p.name, host))
    assert not bad, bad


def test_secret_scanner_catches_secrets_and_ignores_placeholders():
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    import scan_secrets as S

    planted = "META_APP_SECRET=0123456789abcdef0123456789abcdef\nTOKEN = 'EAAB" + "x" * 60 + "'\n-----BEGIN PRIVATE " + "KEY-----\n"
    hits = S.scan_text("x.env", planted, [])
    assert any("assigned secret" in h for h in hits) and any("Meta" in h for h in hits) and any("private key" in h for h in hits)
    ok = "META_APP_SECRET=\nSMTP_PASSWORD=your-password-here\nAUTH_URL = 'https://example.com/x'\nBASE=http://localhost:8000\n"
    assert S.scan_text(".env.example", ok, []) == []
    assert S.scan_text("a.txt", "mail owner@example.org", ["owner@example.org"])      # deny list works


def test_compose_and_dockerfile_are_consistent():
    """Docker is not available on every development machine; at least check that the files agree with each other."""
    import yaml

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    svc = compose["services"]["app"]
    assert any(p.startswith("${STOT_BIND:-127.0.0.1}:") for p in svc["ports"]), "must publish on loopback by default"
    assert svc["read_only"] and "ALL" in svc["cap_drop"] and "no-new-privileges:true" in svc["security_opt"]
    assert {v.split(":")[0] for v in svc["volumes"]} <= set(compose["volumes"])
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    for src in re.findall(r"^COPY (\S+) ", dockerfile, re.M):
        assert (ROOT / src).exists(), src                      # every COPY source exists in the repository
    assert "SELFHOSTED=true" in dockerfile and "USER app" in dockerfile
    env_names = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", (ROOT / ".env.example").read_text(encoding="utf-8"), re.M))
    source = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "app").glob("*.py"))
    unknown = {n for n in env_names if n not in source}
    assert not unknown, f".env.example documents variables the code never reads: {unknown}"


def test_admin_cli_creates_admin_resets_password_and_adds_users(tmp_path):
    import os
    import subprocess
    import sys

    env = os.environ | {"DATA_DIR": str(tmp_path / "d"), "SECRET_KEY": "test-secret", "SELFHOSTED": "true"}

    def run(*args, stdin=""):
        # getpass falls back to stdin when no terminal is attached
        return subprocess.run([sys.executable, str(ROOT / "tools" / "stot_admin.py"), *args], input=stdin, env=env,
                              capture_output=True, text=True, cwd=ROOT)

    assert "(none yet" in run("status").stdout
    r = run("create-admin", "admin@example.org", stdin=PASSWORD + "\n" + PASSWORD + "\n")
    assert r.returncode == 0, r.stderr
    assert run("create-admin", "other@example.org", stdin=PASSWORD + "\n" + PASSWORD + "\n").returncode != 0   # only one administrator
    new = "another long passphrase 99"
    assert run("set-password", "admin@example.org", stdin=new + "\n" + new + "\n").returncode == 0
    assert run("add-user", "friend@example.org", stdin=new + "\n" + new + "\n").returncode == 0
    assert "friend@example.org" in run("list-users").stdout
    assert run("set-password", "admin@example.org", stdin="short\nshort\n").returncode != 0
