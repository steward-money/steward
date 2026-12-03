"""An install made by 0.1.2 upgrades with nothing lost (simple-install spec 8.5, D25): its setting names, its compose
services in each way in, its compose.override.yml, and its data folder, key, books, sign-in and gateway pairing.

The fixture in tests/fixtures/upgrade_0_1_2 was made by 0.1.2's own code (make_data.py there says how). Its compose.yml,
env.example and tailscale.env.example are 0.1.2's deploy files, verbatim. A failure here is a backward-compatibility
break: fix the code, never this test."""
import json
import os
import re
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from steward.advisor.gateway import client_from_settings
from steward.app import create_app
from steward.auth import setup_link
from steward.books import guard
from steward.books.registry import open_books
from steward.cli import app
from steward.db.directory_models import User
from steward.db.models import Account, Transaction
from steward.settings import Settings
from tests.compose_env import resolved
from tests.factories import login

ROOT = Path(__file__).resolve().parents[1]
OLD = ROOT / "tests" / "fixtures" / "upgrade_0_1_2"
NEW_COMPOSE = ROOT / "deploy" / "compose.yml"
CONFIGURATION = ROOT / "docs" / "reference" / "configuration.md"

FIXTURE_KEY = "5e" * 32      # test-only and low entropy, written at test time, never committed as a file
FIXTURE_TOKEN = "7a" * 32
GATEWAY_URL = "http://gateway:8430"

VARIANTS = {   # COMPOSE_PROFILES and STEWARD_BASE_URL as each 0.1.2 way in had them
    "lan": ("lan", "https://steward.lan"), "domain": ("domain", "https://steward.example.com"),
    "tailscale": ("tailscale", "https://steward.tail1234.ts.net"),
    "gateway": ("tailscale,gateway,ollama", "https://steward.tail1234.ts.net")}

COMPARED = ("volumes", "ports", "env_file", "environment", "networks", "profiles", "user", "cap_drop", "cap_add",
            "security_opt", "healthcheck")
NAME = re.compile(r"\b(?:STEWARD_[A-Z0-9_]+|TS_[A-Z0-9_]+|COMPOSE_PROFILES)\b")
OVERRIDE_SERVICES = ("steward", "proxy", "proxy-lan", "gateway")   # 0.1.2's docs/guides/upgrade.md override

runner = CliRunner()


def _services(path: Path) -> dict:
    return yaml.safe_load(path.read_text())["services"]


def _env(variant: str) -> dict[str, str]:
    """The variant's .env as 0.1.2's env.example made it: its set lines, then the way in, and for the gateway the
    STEWARD_GATEWAY_URL line the example says to uncomment. No STEWARD_DATA_VOLUME and no STEWARD_VERSION."""
    env = {}
    for line in (OLD / "env.example").read_text().splitlines():
        if line and not line.startswith("#"):
            k, _, v = line.partition("=")
            env[k] = v
    profiles, base_url = VARIANTS[variant]
    env.update(COMPOSE_PROFILES=profiles, STEWARD_BASE_URL=base_url)
    if "gateway" in profiles.split(","):
        env["STEWARD_GATEWAY_URL"] = GATEWAY_URL
    assert "STEWARD_DATA_VOLUME" not in env and "STEWARD_VERSION" not in env
    return env


def _repository(image: str) -> str:
    return image.partition("@")[0].rsplit(":", 1)[0]


def _rows(section: str) -> set[str]:
    text = CONFIGURATION.read_text()
    body = text.split(f"\n## {section}\n", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\| `([A-Z0-9_]+)` \|", body, re.M))


def test_every_0_1_2_setting_name_still_has_a_row():
    # Compose's own environment keys for a container (TS_HOSTNAME, OLLAMA_NOPRUNE) are set by compose.yml, not by
    # anyone's .env, so a mapping key's name is dropped; a ${NAME} in its value, or a name in a comment, still counts.
    compose = re.sub(r"^(\s+)[A-Z0-9_]+:", r"\1", (OLD / "compose.yml").read_text(), flags=re.M)
    names = set(NAME.findall(compose))
    for f in ("env.example", "tailscale.env.example"):
        names |= set(NAME.findall((OLD / f).read_text()))
    assert {"STEWARD_BASE_URL", "COMPOSE_PROFILES", "STEWARD_PROXY_BIND", "TS_AUTHKEY", "STEWARD_TLS"} <= names
    rows = _rows("Steward's settings") | _rows("Set outside Steward's settings")
    assert names - rows == set()


@pytest.mark.parametrize("variant", VARIANTS)
def test_each_0_1_2_service_resolves_the_same_under_the_new_compose(variant):
    env = _env(variant)
    profiles = set(env["COMPOSE_PROFILES"].split(","))
    old, new = _services(OLD / "compose.yml"), _services(NEW_COMPOSE)
    enabled = [n for n, s in old.items() if not s.get("profiles") or profiles & set(s["profiles"])]
    assert "steward" in enabled and len(enabled) > 1
    for name in enabled:
        assert name in new, name
        o, n = resolved(old[name], env), resolved(new[name], env)
        for key in COMPARED:
            assert o.get(key) == n.get(key), (name, key)
        assert _repository(o["image"]) == _repository(n["image"]), name
    assert resolved(new["steward"], env)["volumes"] == ["./data:/data"]


def test_a_0_1_2_override_still_names_services_that_exist():
    new = _services(NEW_COMPOSE)
    assert [s for s in OVERRIDE_SERVICES if s not in new] == []


def _db_files(data: Path) -> set[Path]:
    return {p.relative_to(data) for p in data.rglob("*.db")}


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


@pytest.mark.parametrize("variant", VARIANTS)
def test_a_0_1_2_data_folder_upgrades_with_nothing_lost(variant, tmp_path, monkeypatch):
    import uvicorn
    data = tmp_path / "data"
    shutil.copytree(OLD / "data", data)
    _write_private(data / "steward.key", FIXTURE_KEY + "\n")
    profiles, base_url = VARIANTS[variant]
    gateway = "gateway" in profiles.split(",")
    if gateway:
        _write_private(data / "advisor.token", FIXTURE_TOKEN)
        monkeypatch.setenv("STEWARD_GATEWAY_URL", GATEWAY_URL)
    else:
        monkeypatch.delenv("STEWARD_GATEWAY_URL", raising=False)
    for k in ("STEWARD_KEY_FILE", "STEWARD_BACKUP_DIR"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("STEWARD_DATA_DIR", str(data))
    monkeypatch.setenv("STEWARD_BASE_URL", base_url)
    monkeypatch.setenv("STEWARD_ENV", "test")
    monkeypatch.setenv("STEWARD_WEB_DIR", str(tmp_path / "no-web-build"))
    key = (data / "steward.key").read_bytes()
    token = (data / "advisor.token").read_bytes() if gateway else None
    before = _db_files(data)

    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    r = runner.invoke(app, ["serve"])
    assert r.exit_code == 0, r.output
    assert guard.CREATED.partition(":")[0] not in r.output, r.output

    assert (data / "steward.key").read_bytes() == key
    after = _db_files(data)
    assert before <= after, before - after
    assert [p for p in after - before if p.parts[0] != "backups"] == []

    settings = Settings(_env_file=None)
    expected = json.loads((OLD / "expected.json").read_text())
    books = open_books(settings)
    try:
        with Session(books.directory) as ddb:
            assert sorted(ddb.scalars(select(User.username))) == expected["users"]
        for slug, counts in expected["books"].items():
            with Session(books.engine_for(books.book(slug))) as db:
                assert db.scalar(select(func.count()).select_from(Account)) == counts["accounts"]
                assert db.scalar(select(func.count()).select_from(Transaction)) == counts["transactions"]
    finally:
        books.dispose()

    r = runner.invoke(app, ["setup"])
    assert r.exit_code == 1 and setup_link.ALREADY_CLI in r.output, r.output

    with TestClient(create_app(settings), base_url=base_url) as client:
        login(client, "alex", "upgrade-pass-12")

    assert (data / "steward.key").read_bytes() == key
    if gateway:
        assert (data / "advisor.token").read_bytes() == token
        assert client_from_settings(settings) is not None


def test_the_upgrade_guide_gets_the_new_compose_yml_before_it_sets_steward_version():
    """0.1.2's compose.yml names the version in its image lines and never reads STEWARD_VERSION, so setting it alone
    pulls 0.1.2 again and reports healthy. Step 2 of docs/guides/upgrade.md says to get the new compose.yml (git pull)
    or edit the image lines before it sets STEWARD_VERSION, and uses a placeholder, not a real version."""
    assert "STEWARD_VERSION" not in (OLD / "compose.yml").read_text()
    guide = (ROOT / "docs" / "guides" / "upgrade.md").read_text()
    step = " ".join(guide[guide.index("\n2. "):guide.index("\n3. ")].split())
    setting = step.index("`STEWARD_VERSION=<new version>`")
    assert "0.1.2 or earlier" in step and "ignores `STEWARD_VERSION`" in step
    assert step.index("run `git pull` in the clone first, to get the new `compose.yml`") < setting
    assert step.index("edit the version in the `image:` lines") < setting
    assert "from a release after 0.1.2" in step
    assert not re.search(r"STEWARD_VERSION=\d", guide)
