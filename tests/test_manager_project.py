"""The compose project the manager writes for Steward (simple install 3a): the shipped compose.yml unchanged, an
override that pins Steward's image by digest and labels it as the manager's, an .env that holds no secret, and the
install record, written whole."""
import json
import os
import re
import stat
import subprocess

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

from steward_manager import project
from steward_manager.project import (LABEL, MODELS, VOLUME, AskSetting, Install, PhoneSetting, daemon_sources,
                                     manager_only, profiles, read_install, serve_content, write_install,
                                     write_override, write_project)
from tests.manager_fakes import read_override
from tests.test_compose_files import HEALTH, LOCKED, ROOT, TAILSCALE, _docker_compose_or_skip

DEPLOY_AS_SHIPPED = ROOT / "deploy"     # the Dockerfile copies compose.yml and tailscale/serve.json from here
DIGEST = "sha256:" + "d" * 64
FILES = ("compose.yml", "compose.manager.yml", ".env", "tailscale/serve.json")


class _Replaces(list):
    """A list the override tags `!override`: it takes the place of compose.yml's, where a plain list is added to it."""


class _TagLoader(yaml.SafeLoader):
    pass


_TagLoader.add_constructor("!override", lambda loader, node: _Replaces(loader.construct_sequence(node, deep=True)))


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        elif isinstance(v, list) and isinstance(out.get(k), list) and not isinstance(v, _Replaces):
            out[k] = out[k] + v
        else:
            out[k] = list(v) if isinstance(v, _Replaces) else v
    return out


def merged_steward(folder) -> dict:
    """compose.yml's steward service with the override laid over it, as Compose merges them."""
    base = yaml.safe_load((folder / "compose.yml").read_text())["services"]["steward"]
    over = yaml.load((folder / "compose.manager.yml").read_text(), Loader=_TagLoader)["services"]["steward"]
    return _merge(base, over)


def test_the_project_is_the_shipped_compose_plus_a_digest_pin_and_a_label(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST)
    assert d == tmp_path / "steward"
    assert (d / "compose.yml").read_bytes() == (ROOT / "deploy/compose.yml").read_bytes()
    assert (d / "tailscale/serve.json").read_bytes() == (ROOT / "deploy/tailscale/serve.json").read_bytes()
    assert json.loads((d / "compose.manager.yml").read_text()) == {"services": {"steward": {
        "image": f"ghcr.io/steward-money/steward@{DIGEST}", "labels": {LABEL: "1"}}}}
    assert (d / ".env").read_text() == ("# Written by Steward's setup window. It holds no secret.\n"
                                        "STEWARD_DATA_VOLUME=steward-data\nSTEWARD_VERSION=0.2.0\n"
                                        "STEWARD_SYNC_HOURS=6\nSTEWARD_SETUP_WINDOW=1\n")


def test_the_generated_steward_keeps_every_compose_rule(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST)
    s = merged_steward(d)
    assert s["ports"] == ["127.0.0.1:8420:8420"] and s["healthcheck"]["test"] == HEALTH
    assert {k: s[k] for k in LOCKED} == LOCKED and "docker.sock" not in json.dumps(s)
    # The override sets only the image and the label, so it can't loosen anything compose.yml holds.
    assert set(yaml.safe_load((d / "compose.manager.yml").read_text())["services"]["steward"]) == {"image", "labels"}


BACKUPS = ("/run/desktop/mnt/host/c/Users/alex/Documents/Steward backups", "C:\\Users\\alex\\Documents\\Steward backups")


def test_a_backup_folder_is_bound_at_backups_and_named_as_the_person_knows_it(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, backups=BACKUPS)
    over = json.loads((d / "compose.manager.yml").read_text())["services"]["steward"]
    assert over["volumes"] == [{"type": "bind", "source": BACKUPS[0], "target": "/backups"}]
    assert over["environment"] == {"STEWARD_BACKUP_DIR": "/backups", "STEWARD_BACKUP_DIR_SHOWN": BACKUPS[1]}
    s = merged_steward(d)
    assert s["ports"] == ["127.0.0.1:8420:8420"] and {k: s[k] for k in LOCKED} == LOCKED
    assert "docker.sock" not in json.dumps(over)
    assert BACKUPS[0] not in (d / ".env").read_text()     # the bind lives in the override alone


@pytest.mark.parametrize("backups", [("relative/x", "x"), ("/", "C:\\"), ("/home/alex/../kit", "x"),
                                     ("/home/alex/x", ""), ("/home/alex/x", "a\nb"), ("/home/alex/x", "a" * 401)])
def test_a_backup_folder_of_another_shape_writes_nothing(tmp_path, backups):
    with pytest.raises(ValueError):
        write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, backups=backups)
    assert list(tmp_path.iterdir()) == []


def test_the_releases_other_services_are_pinned_beside_steward(tmp_path):
    gateway = "sha256:" + "f" * 64
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, others={"gateway": gateway}, into="steward.next")
    assert d == tmp_path / "steward.next" and not (tmp_path / "steward").exists()
    services = json.loads((d / "compose.manager.yml").read_text())["services"]
    assert services["gateway"] == {"image": f"ghcr.io/steward-money/steward-gateway@{gateway}", "labels": {LABEL: "1"}}
    assert set(services) == {"steward", "gateway"}
    for others, into in (({"ollama": gateway}, "steward"), ({"gateway": "latest"}, "steward"), ({}, "elsewhere"),
                         ({}, "../steward")):
        with pytest.raises(ValueError):
            write_project(tmp_path / "x", DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, others=others, into=into)
    assert not (tmp_path / "x").exists()


def test_compose_config_binds_the_backup_folder(tmp_path):
    _docker_compose_or_skip()
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, backups=(str(tmp_path / "Steward backups"),
                                                                              "/home/alex/Steward backups"))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("STEWARD_", "COMPOSE_"))} | {"COMPOSE_PROFILES": ""}
    p = subprocess.run(["docker", "compose", "--project-name", "steward", "--project-directory", str(d),
                        "-f", "compose.yml", "-f", "compose.manager.yml", "config", "--format", "json"],
                       cwd=d, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    s = json.loads(p.stdout)["services"]["steward"]
    assert sorted((m["type"], m["target"]) for m in s["volumes"]) == [("bind", "/backups"), ("volume", "/data")]
    assert s["environment"]["STEWARD_BACKUP_DIR"] == "/backups"
    assert s["environment"]["STEWARD_BACKUP_DIR_SHOWN"] == "/home/alex/Steward backups"


def _compose_config(d, profiles: tuple[str, ...] = ()) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("STEWARD_", "COMPOSE_"))} | {"COMPOSE_PROFILES": ""}
    p = subprocess.run(["docker", "compose", "--project-name", "steward", "--project-directory", str(d),
                        "-f", "compose.yml", "-f", "compose.manager.yml",
                        *(arg for name in profiles for arg in ("--profile", name)), "config", "--format", "json"],
                       cwd=d, env=env | {"HOME": "/home/elsewhere", "X": "elsewhere"}, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


@pytest.mark.parametrize("name", ["Money $HOME y", "$2024", "Money $", "${HOME}", "${X:-a}", "a$$b", "$X/$", "a ${ b"])
def test_compose_binds_a_folder_with_a_dollar_exactly_as_named(tmp_path, name):
    """Compose fills in `$NAME` in the files it reads; the folder it binds is still the one the probe proved. `config`
    prints what it resolved as compose input again, a plain `$` as `$$`, so its output is read back the same way."""
    _docker_compose_or_skip()
    source, shown = f"{tmp_path}/{name}", f"C:\\Users\\alex\\{name}"
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, backups=(source, shown))
    s = _compose_config(d)["services"]["steward"]
    (bind,) = [m for m in s["volumes"] if m["type"] == "bind"]
    assert (_compose_reads(bind["source"]), bind["target"]) == (source, "/backups")
    assert _compose_reads(s["environment"]["STEWARD_BACKUP_DIR_SHOWN"]) == shown


def _compose_reads(value: str) -> str:
    """`value` as compose reads it, for a value with no setting to fill in: `$$` is `$`; any other `$` is a setting."""
    assert re.fullmatch(r"(?:[^$]|\$\$)*", value), value
    return value.replace("$$", "$")


@settings(max_examples=300)
@given(names=st.lists(st.text(alphabet="ab $${}-:?", min_size=1, max_size=8).filter(lambda n: n.strip(". ") == n
                                                                                    and n not in (".", "..")),
                      min_size=1, max_size=4))
def test_every_folder_reaches_compose_as_named(names):
    source = "/run/desktop/mnt/host/c/" + "/".join(names)
    shown = "C:\\" + "\\".join(names)
    over = json.loads(project._override(DIGEST, {}, (source, shown)))["services"]["steward"]
    assert _compose_reads(over["volumes"][0]["source"]) == source
    assert _compose_reads(over["environment"]["STEWARD_BACKUP_DIR_SHOWN"]) == shown
    assert over["environment"]["STEWARD_BACKUP_DIR"] == "/backups"


def test_a_folder_with_a_dollar_is_recorded_as_typed(tmp_path):
    folder = "C:\\Users\\alex\\Money $HOME"
    write_install(tmp_path, Install(**{**INSTALL.__dict__, "backup_folder": folder}))
    assert read_install(tmp_path).backup_folder == folder
    assert "$$" not in (tmp_path / "install.json").read_text()


def test_the_override_alone_is_rewritten_and_the_releases_files_stay(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST)
    (d / "compose.yml").write_text("# another release's compose.yml\n")
    before = {rel: (d / rel).read_bytes() for rel in ("compose.yml", ".env", "tailscale/serve.json")}
    gateway = "sha256:" + "f" * 64
    assert project.write_override(tmp_path, DIGEST, others={"gateway": gateway}, backups=BACKUPS) == d
    assert {rel: (d / rel).read_bytes() for rel in before} == before
    services = json.loads((d / "compose.manager.yml").read_text())["services"]
    assert services["steward"]["volumes"][0]["source"] == BACKUPS[0] and set(services) == {"steward", "gateway"}


def test_with_no_project_the_override_is_not_written(tmp_path):
    with pytest.raises(FileNotFoundError):
        project.write_override(tmp_path, DIGEST, backups=BACKUPS)
    for into, digest in (("../x", DIGEST), ("steward", "latest")):
        with pytest.raises(ValueError):
            project.write_override(tmp_path, digest, into=into)
    assert list(tmp_path.iterdir()) == []


def test_compose_config_resolves_the_generated_project(tmp_path):
    _docker_compose_or_skip()
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("STEWARD_", "COMPOSE_"))} | {"COMPOSE_PROFILES": ""}
    p = subprocess.run(["docker", "compose", "--project-name", "steward", "--project-directory", str(d),
                        "-f", "compose.yml", "-f", "compose.manager.yml", "config", "--format", "json"],
                       cwd=d, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    config = json.loads(p.stdout)
    s = config["services"]["steward"]
    (mount,) = s["volumes"]
    assert mount["type"] == "volume" and mount["target"] == "/data"
    assert config["volumes"][mount["source"]]["name"] == VOLUME
    assert s["image"] == f"ghcr.io/steward-money/steward@{DIGEST}" and s["labels"] == {LABEL: "1"}
    assert [(p["host_ip"], str(p["published"]), p["target"]) for p in s["ports"]] == [("127.0.0.1", "8420", 8420)]
    assert set(config["services"]) == {"steward"}


def test_the_files_are_lf_and_the_env_holds_no_secret(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST)
    for rel in FILES:
        text = (d / rel).read_bytes().decode("utf-8")
        assert "\r" not in text and text.endswith("\n"), rel
    names = [line.split("=", 1)[0] for line in (d / ".env").read_text().splitlines() if not line.startswith("#")]
    assert names and not [n for n in names if any(w in n.upper() for w in ("KEY", "PASSWORD", "TOKEN", "SECRET"))]
    assert stat.S_IMODE((d / ".env").stat().st_mode) == 0o600
    assert sorted(p.name for p in d.rglob("*")) == sorted(["compose.yml", "compose.manager.yml", ".env", "tailscale",
                                                          "serve.json"])   # no temp file left behind


def test_writing_again_replaces_the_project(tmp_path):
    write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST)
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.1", "sha256:" + "e" * 64)
    assert "STEWARD_VERSION=0.2.1\n" in (d / ".env").read_text()
    assert "e" * 64 in (d / "compose.manager.yml").read_text()
    assert stat.S_IMODE((d / ".env").stat().st_mode) == 0o600


@pytest.mark.parametrize("tag, digest", [
    ("0.2.0", DIGEST), ("v0.2.0\nSTEWARD_ENV=demo", DIGEST), ("v0.2.0", "sha256:" + "d" * 63),
    ("v0.2.0", "latest"), ("v0.2.0", DIGEST + '"}}'), ("v0.2.0", DIGEST.upper())])
def test_a_tag_or_digest_that_isnt_one_writes_nothing(tmp_path, tag, digest):
    with pytest.raises(ValueError):
        write_project(tmp_path, DEPLOY_AS_SHIPPED, tag, digest)
    assert list(tmp_path.iterdir()) == []


INSTALL = Install(release_tag="v0.2.0", steward_digest=DIGEST, created_at="2026-11-24T10:00:00Z",
                  verified_at="2026-11-24T10:00:05Z")


def test_the_install_record_round_trips_and_is_written_whole(tmp_path, monkeypatch):
    assert read_install(tmp_path) is None
    write_install(tmp_path, INSTALL)
    assert read_install(tmp_path) == INSTALL

    def no_rename(*a, **k):
        raise OSError("disk full")
    with monkeypatch.context() as m:
        m.setattr(project.os, "replace", no_rename)
        with pytest.raises(OSError):
            write_install(tmp_path, Install("v0.3.0", "sha256:" + "e" * 64, "2026-12-01T00:00:00Z",
                                            "2026-12-01T00:00:00Z"))
    assert read_install(tmp_path) == INSTALL                     # the old record, whole
    assert [p.name for p in tmp_path.iterdir()] == ["install.json"]   # and no half-written temp file


def test_a_record_from_before_the_backup_folder_still_reads(tmp_path):
    old = {"release_tag": "v0.2.0", "steward_digest": DIGEST, "created_at": "2026-11-24T10:00:00Z",
           "verified_at": "2026-11-24T10:00:05Z"}
    (tmp_path / "install.json").write_text(json.dumps(old))
    assert read_install(tmp_path) == INSTALL and INSTALL.backup_folder is None and INSTALL.others == {}
    full = Install(**old, backup_folder="C:\\Users\\alex\\Documents\\Steward backups",
                   others={"gateway": "sha256:" + "f" * 64})
    write_install(tmp_path, full)
    assert read_install(tmp_path) == full


@pytest.mark.parametrize("body", [b"", b"{", b"[]", b'{"release_tag": "v0.2.0"}',
                                  json.dumps({**INSTALL.__dict__, "backup_folder": 5}).encode(),
                                  json.dumps({**INSTALL.__dict__, "backup_folder": "a\nb"}).encode(),
                                  json.dumps({**INSTALL.__dict__, "others": {"gateway": "latest"}}).encode(),
                                  json.dumps({**INSTALL.__dict__, "others": ["gateway"]}).encode(),
                                  json.dumps({**INSTALL.__dict__, "release_tag": "latest"}).encode(),
                                  json.dumps({**INSTALL.__dict__, "steward_digest": "sha256:x"}).encode(),
                                  json.dumps({**INSTALL.__dict__, "created_at": 5}).encode(),
                                  b"\xff\xfe"])
def test_a_record_that_cant_be_read_is_no_record(tmp_path, body):
    (tmp_path / "install.json").write_bytes(body)
    assert read_install(tmp_path) is None


# Phone access (project 5): the sidecar compose.yml already holds, labelled as the manager's, and the address

AT = "2026-11-25T09:30:00Z"
ADDRESS = "https://steward.tail1234.ts.net"
TS_DIGEST = TAILSCALE.split("@")[1]


SERVE = (ROOT / "deploy/tailscale/serve.json").read_bytes()
# What the override gives the sidecar: the manager's label, compose.yml's volumes without its bind, the config inline.
SIDECAR = {"labels": {LABEL: "1"}, "volumes": ["tailscale-state:/var/lib/tailscale"],
           "configs": [{"source": "steward-serve", "target": "/config/serve.json"}]}


def merged_config(folder, profiles: tuple[str, ...] = ()) -> dict:
    """compose.yml with the override laid over it, as Compose merges them, keeping the services that run with
    `profiles` on: those behind no profile, and those behind one of them."""
    merged = _merge(yaml.safe_load((folder / "compose.yml").read_text()),
                    yaml.load((folder / "compose.manager.yml").read_text(), Loader=_TagLoader))
    merged["services"] = {name: s for name, s in merged["services"].items()
                          if not s.get("profiles") or set(s["profiles"]) & set(profiles)}
    return merged


def published_ports(config: dict) -> set[str]:
    return {p for s in config["services"].values() for p in s.get("ports", [])}


def test_phone_access_adds_the_sidecars_label_then_the_address(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, phone=PhoneSetting(None, AT))
    assert "STEWARD_BASE_URL" not in (d / ".env").read_text()
    assert read_override(d / "compose.manager.yml")["services"]["tailscale"] == SIDECAR
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, phone=PhoneSetting(ADDRESS, AT))
    assert "STEWARD_BASE_URL=https://steward.tail1234.ts.net\n" in (d / ".env").read_text()
    assert read_override(d / "compose.manager.yml")["services"]["tailscale"] == SIDECAR
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST)
    assert "STEWARD_BASE_URL" not in (d / ".env").read_text()
    assert set(json.loads((d / "compose.manager.yml").read_text())["services"]) == {"steward"}


def test_moving_the_backup_folder_keeps_the_sidecars_label(tmp_path):
    write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, phone=PhoneSetting(ADDRESS, AT))
    d = project.write_override(tmp_path, DIGEST, backups=BACKUPS, phone=PhoneSetting(ADDRESS, AT))
    assert read_override(d / "compose.manager.yml")["services"]["tailscale"] == SIDECAR
    assert "STEWARD_BASE_URL=https://steward.tail1234.ts.net\n" in (d / ".env").read_text()


def test_the_generated_project_publishes_nothing_new_with_phone_access_on(tmp_path):   # S13
    merged = merged_config(write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST,
                                         phone=PhoneSetting(ADDRESS, AT)), profiles=("tailscale",))
    assert set(merged["services"]) == {"steward", "tailscale"}
    assert published_ports(merged) == {"127.0.0.1:8420:8420"} and "docker.sock" not in json.dumps(merged)
    assert "ports" not in merged["services"]["tailscale"] and {k: merged["services"]["steward"][k] for k in LOCKED} == LOCKED
    assert merged["services"]["tailscale"]["image"] == TAILSCALE and "network_mode" not in json.dumps(merged)


def test_compose_reads_the_phone_project_as_publishing_only_steward_on_this_computer(tmp_path):   # S13
    _docker_compose_or_skip()
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, phone=PhoneSetting(ADDRESS, AT))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("STEWARD_", "COMPOSE_"))} | {
        "COMPOSE_PROFILES": "tailscale"}
    p = subprocess.run(["docker", "compose", "--project-name", "steward", "--project-directory", str(d),
                        "-f", "compose.yml", "-f", "compose.manager.yml", "config", "--format", "json"],
                       cwd=d, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    config = json.loads(p.stdout)
    assert set(config["services"]) == {"steward", "tailscale"}
    ports = [(x["host_ip"], str(x["published"]), x["target"]) for s in config["services"].values()
             for x in s.get("ports", [])]
    assert ports == [("127.0.0.1", "8420", 8420)]
    ts = config["services"]["tailscale"]
    assert ts["labels"] == {LABEL: "1"} and ts["image"] == TAILSCALE and ts["environment"]["TS_USERSPACE"] == "true"
    assert config["services"]["steward"]["environment"]["STEWARD_BASE_URL"] == ADDRESS
    assert "docker.sock" not in p.stdout and "TS_AUTHKEY" not in p.stdout


def test_no_auth_key_is_ever_written(tmp_path):
    for phone in (PhoneSetting(None, AT), PhoneSetting(ADDRESS, AT)):
        write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, phone=phone)
        project.write_override(tmp_path, DIGEST, backups=BACKUPS, phone=phone)
        write_install(tmp_path, Install(**{**INSTALL.__dict__, "phone": phone}))
        assert not list(tmp_path.rglob("tailscale.env"))
        for f in tmp_path.rglob("*"):
            if f.is_file():
                assert "TS_AUTHKEY" not in f.read_text() and "tskey-" not in f.read_text(), f


def test_the_tailscale_image_is_the_one_compose_pins(tmp_path):
    assert project.pinned_tailscale(ROOT / "deploy/compose.yml") == ("tailscale/tailscale", TS_DIGEST)
    shipped = (ROOT / "deploy/compose.yml").read_text()
    for changed in (shipped.replace(TAILSCALE, "tailscale/tailscale:v1.104.1"),                 # a tag without a digest
                    shipped.replace(TAILSCALE, "tailscale/tailscale:latest"),
                    shipped.replace(TAILSCALE, "tailscale/tailscale@" + TS_DIGEST),
                    shipped.replace(TAILSCALE, "evil.example/tailscale/tailscale:v1.104.1@" + TS_DIGEST),
                    shipped.replace(TAILSCALE, TAILSCALE + "0"),
                    shipped.replace("\n  tailscale:\n", "\n  sidecar:\n"),                    # no tailscale service
                    shipped.replace("    image: " + TAILSCALE + "\n", "")):                     # none of its own image
        assert changed != shipped
        (tmp_path / "compose.yml").write_text(changed)
        with pytest.raises(ValueError):
            project.pinned_tailscale(tmp_path / "compose.yml")
    (tmp_path / "compose.yml").write_text(shipped.replace(TAILSCALE, f'"{TAILSCALE}"'))
    assert project.pinned_tailscale(tmp_path / "compose.yml") == ("tailscale/tailscale", TS_DIGEST)
    with pytest.raises(ValueError):
        project.pinned_tailscale(tmp_path / "missing.yml")


@pytest.mark.parametrize("address", [
    "http://steward.tail1234.ts.net", "https://steward.tail1234.ts.net/", "https://steward.tail1234.ts.net:443",
    "https://steward.ts.net", "https://steward.tail1234.ts.net.evil.example", "https://evil.example",
    "https://STEWARD.tail1234.ts.net", "https://steward.tail1234.ts.net\nSTEWARD_ENV=demo", "https://-x.tail1234.ts.net",
    "https://steward.tail1234.ts.net#x", "https://a@steward.tail1234.ts.net", "https://a.b.tail1234.ts.net", "",
    "localhost", 5])
def test_an_address_that_isnt_a_tailnet_origin_is_never_written(tmp_path, address):
    with pytest.raises(ValueError):
        write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, phone=PhoneSetting(address, AT))
    assert list(tmp_path.iterdir()) == []
    (tmp_path / "install.json").write_text(json.dumps({**INSTALL.__dict__,
                                                       "phone": {"address": address, "turned_on_at": AT}}))
    assert read_install(tmp_path) is None


def test_the_phone_setting_round_trips_and_turns_the_profile_on(tmp_path):
    assert project.profiles(None) == () and project.profiles(INSTALL) == ()
    for phone in (PhoneSetting(None, AT), PhoneSetting(ADDRESS, AT)):
        on = Install(**{**INSTALL.__dict__, "phone": phone})
        write_install(tmp_path, on)
        assert read_install(tmp_path) == on and project.profiles(read_install(tmp_path)) == ("tailscale",)
    write_install(tmp_path, INSTALL)
    assert read_install(tmp_path).phone is None


@pytest.mark.parametrize("phone", [5, [], {"address": None}, {"turned_on_at": AT}, {"address": 5, "turned_on_at": AT},
                                   {"address": None, "turned_on_at": 5},
                                   {"address": None, "turned_on_at": AT, "auth_key": "x"}])
def test_a_phone_setting_that_cant_be_read_is_no_record(tmp_path, phone):
    (tmp_path / "install.json").write_text(json.dumps({**INSTALL.__dict__, "phone": phone}))
    assert read_install(tmp_path) is None


# Ask (project 6): the gateway and Ollama compose.yml already holds, turned on by the record, and Steward told where
# the gateway is

GW_DIGEST = "sha256:" + "9" * 64
OLLAMA = "ollama/ollama:0.40.17@sha256:ccc42bcd3d5fcf7ab0d532b300382154e1a4da56fc666bdb313b78ebdd912754"
OLLAMA_DIGEST = OLLAMA.split("@")[1]
ASK_ON = AskSetting(True, None, AT)
ASK_DOCKER = AskSetting(True, "docker", AT)
ASK_APP = AskSetting(True, "app", AT)
GATEWAY_URL_LINE = "STEWARD_GATEWAY_URL=http://gateway:8430\n"


def _install(ask=None, **kw) -> Install:
    return Install(**{**INSTALL.__dict__, "others": {"gateway": GW_DIGEST}, **kw, "ask": ask})


def _override(folder) -> dict:
    return read_override(folder / "compose.manager.yml")["services"]


def test_ask_turns_on_the_gateways_profile_and_tells_steward_where_it_is(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, others={"gateway": GW_DIGEST}, ask=ASK_ON)
    assert GATEWAY_URL_LINE in (d / ".env").read_text()
    assert _override(d)["gateway"] == {"image": f"ghcr.io/steward-money/steward-gateway@{GW_DIGEST}",
                                       "labels": {LABEL: "1"}}
    assert profiles(_install(ASK_ON)) == ("gateway",)
    assert profiles(_install(ASK_DOCKER)) == ("gateway", "ollama-nvidia")
    assert profiles(_install(ASK_APP)) == ("gateway",)
    assert profiles(_install(ASK_DOCKER, phone=PhoneSetting(ADDRESS, AT))) == ("tailscale", "gateway", "ollama-nvidia")


def test_ask_off_or_absent_writes_no_gateway_address_and_turns_on_no_profile(tmp_path):
    for ask in (None, AskSetting(False, None, AT), AskSetting(False, "docker", AT), AskSetting(False, "app", AT)):
        d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, others={"gateway": GW_DIGEST}, ask=ask)
        assert "STEWARD_GATEWAY_URL" not in (d / ".env").read_text()
        assert set(_override(d)) == {"steward", "gateway"}                 # the pin stays, for Ask on again
        assert set(_override(d)["gateway"]) == {"image", "labels"}
        assert profiles(_install(ask)) == ()
        d = project.write_override(tmp_path, DIGEST, others={"gateway": GW_DIGEST}, ask=ask)
        assert set(_override(d)) == {"steward", "gateway"} and set(_override(d)["gateway"]) == {"image", "labels"}
    # Off with no gateway pinned (an update dropped it): nothing of the gateway at all.
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, ask=AskSetting(False, "docker", AT))
    assert set(_override(d)) == {"steward"} and "STEWARD_GATEWAY_URL" not in (d / ".env").read_text()


@pytest.mark.parametrize("ask", [ASK_ON, ASK_DOCKER, ASK_APP])
def test_ask_on_needs_the_gateway_pinned_and_writes_nothing_without_it(tmp_path, ask):
    with pytest.raises(ValueError):
        write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, ask=ask)
    with pytest.raises(ValueError):
        write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, others={"proxy": GW_DIGEST}, ask=ask)
    assert list(tmp_path.iterdir()) == []
    write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST)
    before = (tmp_path / "steward" / "compose.manager.yml").read_bytes()
    with pytest.raises(ValueError):
        project.write_override(tmp_path, DIGEST, ask=ask)
    assert (tmp_path / "steward" / "compose.manager.yml").read_bytes() == before


@pytest.mark.parametrize("ask", [AskSetting("yes", None, AT), AskSetting(True, "cpu", AT), AskSetting(True, None, 5),
                                 AskSetting(1, None, AT), {"on": True, "ollama": None, "turned_on_at": AT}])
def test_an_ask_setting_of_another_shape_writes_nothing(tmp_path, ask):
    with pytest.raises(ValueError):
        write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, others={"gateway": GW_DIGEST}, ask=ask)
    assert list(tmp_path.iterdir()) == []


def test_the_generated_project_publishes_nothing_new_with_ask_on(tmp_path):      # S12, S13
    for ask, on in ((ASK_DOCKER, ("gateway", "ollama-nvidia")), (ASK_APP, ("gateway",)), (ASK_ON, ("gateway",))):
        d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, others={"gateway": GW_DIGEST}, ask=ask,
                          phone=PhoneSetting(ADDRESS, AT))
        merged = merged_config(d, profiles=(*on, "tailscale", "ollama-pull"))
        assert published_ports(merged) == {"127.0.0.1:8420:8420"} and "docker.sock" not in json.dumps(merged)
        assert all("ports" not in s for name, s in merged["services"].items() if name != "steward")
        assert {k: merged["services"]["steward"][k] for k in LOCKED} == LOCKED
        assert "network_mode" not in json.dumps(merged) and "privileged" not in json.dumps(merged)
    merged = merged_config(write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, others={"gateway": GW_DIGEST},
                                         ask=ASK_DOCKER), profiles=("gateway", "ollama-nvidia"))
    assert set(merged["services"]) == {"steward", "gateway", "ollama-gpu"}
    assert all("ports" not in merged["services"][s] for s in ("gateway", "ollama-gpu"))
    assert published_ports(merged) == {"127.0.0.1:8420:8420"} and "docker.sock" not in json.dumps(merged)


def test_only_the_gateway_mounts_the_volume_that_holds_the_key(tmp_path):
    plain = merged_steward(write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST))
    for ask in (ASK_DOCKER, ASK_APP):
        d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, others={"gateway": GW_DIGEST}, ask=ask)
        merged = merged_config(d, profiles=("gateway", "ollama-nvidia", "ollama-pull", "tailscale"))
        holders = {name for name, s in merged["services"].items()
                   if any(str(v).startswith("gateway-config:") for v in s.get("volumes", []))}
        assert holders == {"gateway"}
        assert merged_steward(d) == plain                                 # Steward's mounts, and all else, unchanged
        assert set(_override(d)["steward"]) == {"image", "labels"}


def test_ollama_in_docker_still_has_no_way_out(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, others={"gateway": GW_DIGEST}, ask=ASK_DOCKER)
    assert _override(d)["ollama-gpu"] == {"labels": {LABEL: "1"}}
    assert _override(d)["ollama-pull"] == {"labels": {LABEL: "1"}}
    merged = merged_config(d, profiles=("gateway", "ollama-nvidia", "ollama-pull"))
    gpu, pull = merged["services"]["ollama-gpu"], merged["services"]["ollama-pull"]
    assert gpu["networks"] == {"gateway-private": {"aliases": ["ollama"]}}
    assert merged["networks"]["gateway-private"] == {"internal": True}
    assert gpu["image"] == pull["image"] == OLLAMA and gpu["labels"] == pull["labels"] == {LABEL: "1"}
    assert pull["networks"] == ["gateway-egress"]          # the one-shot pull reaches the library, never Steward
    assert "extra_hosts" not in json.dumps(merged) and "STEWARD_GATEWAY_OLLAMA" not in json.dumps(merged)


def test_the_app_setting_is_one_environment_name_and_one_host_entry(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, others={"gateway": GW_DIGEST}, ask=ASK_APP)
    assert _override(d) == {
        "steward": {"image": f"ghcr.io/steward-money/steward@{DIGEST}", "labels": {LABEL: "1"}},
        "gateway": {"image": f"ghcr.io/steward-money/steward-gateway@{GW_DIGEST}", "labels": {LABEL: "1"},
                    "environment": {"STEWARD_GATEWAY_OLLAMA": "app"},
                    "extra_hosts": ["host.docker.internal:host-gateway"]}}
    merged = merged_config(d, profiles=("gateway",))
    assert set(merged["services"]) == {"steward", "gateway"}
    assert merged["services"]["gateway"]["environment"] == {"STEWARD_GATEWAY_OLLAMA": "app"}
    d = project.write_override(tmp_path, DIGEST, others={"gateway": GW_DIGEST}, backups=BACKUPS, ask=ASK_APP)
    assert _override(d)["gateway"]["extra_hosts"] == ["host.docker.internal:host-gateway"]
    assert GATEWAY_URL_LINE in (d / ".env").read_text()                     # .env as write_project left it


def test_compose_reads_the_ask_project_as_publishing_only_steward_on_this_computer(tmp_path):   # S12, S13
    _docker_compose_or_skip()
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, others={"gateway": GW_DIGEST}, ask=ASK_DOCKER)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("STEWARD_", "COMPOSE_"))} | {
        "COMPOSE_PROFILES": "gateway,ollama-nvidia"}
    p = subprocess.run(["docker", "compose", "--project-name", "steward", "--project-directory", str(d),
                        "-f", "compose.yml", "-f", "compose.manager.yml", "config", "--format", "json"],
                       cwd=d, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    config = json.loads(p.stdout)
    assert set(config["services"]) == {"steward", "gateway", "ollama-gpu"}
    ports = [(x["host_ip"], str(x["published"]), x["target"]) for s in config["services"].values()
             for x in s.get("ports", [])]
    assert ports == [("127.0.0.1", "8420", 8420)]
    assert config["services"]["steward"]["environment"]["STEWARD_GATEWAY_URL"] == "http://gateway:8430"
    assert config["services"]["gateway"]["image"] == f"ghcr.io/steward-money/steward-gateway@{GW_DIGEST}"
    assert config["services"]["ollama-gpu"]["labels"] == {LABEL: "1"} and "docker.sock" not in p.stdout


def test_the_ollama_image_is_the_one_compose_pins(tmp_path):
    assert project.pinned_ollama(ROOT / "deploy/compose.yml") == ("ollama/ollama", OLLAMA_DIGEST)
    shipped = (ROOT / "deploy/compose.yml").read_text()
    for changed in (shipped.replace(OLLAMA, "ollama/ollama:0.40.16"),                       # a tag without a digest
                    shipped.replace(OLLAMA, "ollama/ollama:latest"),
                    shipped.replace(OLLAMA, "ollama/ollama@" + OLLAMA_DIGEST),
                    shipped.replace(OLLAMA, "evil.example/ollama/ollama:0.40.16@" + OLLAMA_DIGEST),
                    shipped.replace(OLLAMA, "ollama/ollama:0.40.16-rocm@" + OLLAMA_DIGEST),
                    shipped.replace(OLLAMA, OLLAMA + "0"),
                    shipped.replace("\nx-ollama: &ollama\n", "\nx-local: &ollama\n"),          # no x-ollama block
                    shipped.replace("  image: " + OLLAMA + "\n", "")):                         # none of its own image
        assert changed != shipped
        (tmp_path / "compose.yml").write_text(changed)
        with pytest.raises(ValueError):
            project.pinned_ollama(tmp_path / "compose.yml")
    (tmp_path / "compose.yml").write_text(shipped.replace(OLLAMA, f'"{OLLAMA}"'))
    assert project.pinned_ollama(tmp_path / "compose.yml") == ("ollama/ollama", OLLAMA_DIGEST)
    with pytest.raises(ValueError):
        project.pinned_ollama(tmp_path / "missing.yml")


def test_the_model_names_are_the_gateways_defaults():
    from steward_gateway.config import GatewayConfig
    assert dict(MODELS) == {"sorting": GatewayConfig.categorizer_model, "scans": GatewayConfig.statement_vision_model}
    with pytest.raises(TypeError):
        MODELS["sorting"] = "llama3"                                       # fixed for this release


def test_the_env_says_the_window_made_it_and_still_holds_no_secret(tmp_path):
    for ask in (None, ASK_ON, ASK_DOCKER, ASK_APP):
        d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, others={"gateway": GW_DIGEST}, ask=ask)
        text = (d / ".env").read_text()
        assert "STEWARD_SETUP_WINDOW=1\n" in text and stat.S_IMODE((d / ".env").stat().st_mode) == 0o600
        names = [line.split("=", 1)[0] for line in text.splitlines() if not line.startswith("#")]
        assert not [n for n in names if any(w in n.upper() for w in ("KEY", "PASSWORD", "TOKEN", "SECRET"))]
        assert len(names) == len(set(names))
        for f in tmp_path.rglob("*"):
            if f.is_file():
                assert "ANTHROPIC" not in f.read_text() and "sk-ant" not in f.read_text(), f


def test_the_ask_setting_round_trips_and_a_record_without_it_still_reads(tmp_path):
    for ask in (ASK_ON, ASK_DOCKER, ASK_APP, AskSetting(False, "docker", AT)):
        write_install(tmp_path, _install(ask))
        assert read_install(tmp_path) == _install(ask)
    old = {k: v for k, v in json.loads((tmp_path / "install.json").read_text()).items() if k != "ask"}
    (tmp_path / "install.json").write_text(json.dumps(old))
    assert read_install(tmp_path) == _install(None) and read_install(tmp_path).ask is None


@pytest.mark.parametrize("ask", [5, [], {"on": True}, {"on": "yes", "ollama": None, "turned_on_at": AT},
                                 {"on": True, "ollama": "cpu", "turned_on_at": AT},
                                 {"on": True, "ollama": None, "turned_on_at": 5},
                                 {"on": True, "ollama": None, "turned_on_at": AT, "key": "x"}])
def test_an_ask_setting_that_cant_be_read_is_no_record(tmp_path, ask):
    (tmp_path / "install.json").write_text(json.dumps({**INSTALL.__dict__, "ask": ask}))
    assert read_install(tmp_path) is None


# 3c: the restore folder

RESTORE = ("/run/desktop/mnt/host/c/Users/alex/OneDrive/Steward backups", "C:\\Users\\alex\\OneDrive\\Steward backups")


def test_the_restore_folder_is_bound_read_only_beside_the_backup_folder(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, backups=BACKUPS, restore_from=RESTORE)
    over = json.loads((d / "compose.manager.yml").read_text())["services"]["steward"]
    assert over["volumes"] == [{"type": "bind", "source": BACKUPS[0], "target": "/backups"},
                               {"type": "bind", "source": RESTORE[0], "target": "/restore-from", "read_only": True}]
    assert over["environment"] == {"STEWARD_BACKUP_DIR": "/backups", "STEWARD_BACKUP_DIR_SHOWN": BACKUPS[1],
                                   "STEWARD_RESTORE_FROM": "/restore-from", "STEWARD_RESTORE_FROM_SHOWN": RESTORE[1]}
    s = merged_steward(d)
    assert s["ports"] == ["127.0.0.1:8420:8420"] and {k: s[k] for k in LOCKED} == LOCKED
    assert "docker.sock" not in json.dumps(over) and RESTORE[0] not in (d / ".env").read_text()


def test_the_restore_folder_alone_is_bound_with_nothing_of_the_backup_folder(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, restore_from=RESTORE)
    over = json.loads((d / "compose.manager.yml").read_text())["services"]["steward"]
    assert over["volumes"] == [{"type": "bind", "source": RESTORE[0], "target": "/restore-from", "read_only": True}]
    assert set(over["environment"]) == {"STEWARD_RESTORE_FROM", "STEWARD_RESTORE_FROM_SHOWN"}
    write_override(tmp_path, DIGEST)
    plain = json.loads((d / "compose.manager.yml").read_text())["services"]["steward"]
    assert set(plain) == {"image", "labels"}


def test_the_override_alone_is_rewritten_with_the_restore_folder(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST)
    before = {rel: (d / rel).read_bytes() for rel in ("compose.yml", ".env", "tailscale/serve.json")}
    write_override(tmp_path, DIGEST, restore_from=RESTORE)
    assert {rel: (d / rel).read_bytes() for rel in before} == before
    volumes = json.loads((d / "compose.manager.yml").read_text())["services"]["steward"]["volumes"]
    assert [v["target"] for v in volumes] == ["/restore-from"]


def test_a_dollar_in_the_restore_folder_is_written_literally(tmp_path):
    folder = "/home/alex/Money $HOME"
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, restore_from=(folder, folder))
    over = json.loads((d / "compose.manager.yml").read_text())["services"]["steward"]
    assert over["volumes"][0]["source"] == "/home/alex/Money $$HOME"
    assert over["environment"]["STEWARD_RESTORE_FROM_SHOWN"] == "/home/alex/Money $$HOME"


@pytest.mark.parametrize("restore", [("relative/x", "x"), ("/", "C:\\"), ("/home/alex/../kit", "x"),
                                     ("/home/alex/x", ""), ("/home/alex/x", "a\nb"), ("/home/alex/x", "a" * 401)])
def test_a_restore_folder_of_another_shape_writes_nothing(tmp_path, restore):
    with pytest.raises(ValueError):
        write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, restore_from=restore)
    assert list(tmp_path.iterdir()) == []


def test_a_record_from_before_the_restore_folder_reads_with_none(tmp_path):
    old = {"release_tag": "v0.2.0", "steward_digest": DIGEST, "created_at": "2026-11-24T10:00:00Z",
           "verified_at": "2026-11-24T10:00:05Z", "backup_folder": "/home/alex/Steward backups"}
    (tmp_path / "install.json").write_text(json.dumps(old))
    assert read_install(tmp_path).restore_from is None
    full = Install(**old, restore_from=RESTORE[1])
    write_install(tmp_path, full)
    assert read_install(tmp_path) == full


@pytest.mark.parametrize("restore", [5, "", "a\nb", "a" * 401, ["x"]])
def test_a_restore_folder_that_cant_be_read_is_no_record(tmp_path, restore):
    (tmp_path / "install.json").write_text(json.dumps({**INSTALL.__dict__, "restore_from": restore}))
    assert read_install(tmp_path) is None


# No path only the setup window has (B1)

def test_with_phone_access_the_sidecar_gets_its_serve_config_inline_and_no_bind(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, phone=PhoneSetting(None, AT))
    over = read_override(d / "compose.manager.yml")
    assert over["services"]["tailscale"] == {"labels": {LABEL: "1"}, "volumes": ["tailscale-state:/var/lib/tailscale"],
                                             "configs": [{"source": "steward-serve", "target": "/config/serve.json"}]}
    assert "!override [" in (d / "compose.manager.yml").read_text()
    content = over["configs"]["steward-serve"]["content"]
    assert content.replace("$$", "$") == SERVE.decode() and "${" not in content.replace("$${", "")


def test_without_phone_access_the_override_is_plain_json_with_no_config(tmp_path):
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST)
    assert set(json.loads((d / "compose.manager.yml").read_text())) == {"services"}


def test_the_sidecars_volumes_and_config_target_are_compose_ymls_own():
    """The override names them again, so they are kept equal to compose.yml's: its volumes less the relative bind."""
    ts = yaml.safe_load((ROOT / "deploy/compose.yml").read_text())["services"]["tailscale"]
    assert ts["volumes"] == [*project.SIDECAR_VOLUMES, f"./tailscale/serve.json:{project.SERVE_TARGET}:ro"]
    assert ts["environment"]["TS_SERVE_CONFIG"] == project.SERVE_TARGET and "configs" not in ts


def _shipped_with(tmp_path, serve: bytes):
    shipped = tmp_path / "shipped"
    (shipped / "tailscale").mkdir(parents=True)
    (shipped / "compose.yml").write_bytes((ROOT / "deploy/compose.yml").read_bytes())
    (shipped / "tailscale/serve.json").write_bytes(serve)
    return shipped


@pytest.mark.parametrize("serve", [b"", b"[]", b"not json", b"\xff", b"{" + b'"a": 1,' * 2000 + b'"b": 2}'])
def test_a_serve_config_of_another_shape_writes_nothing(tmp_path, serve):
    with pytest.raises(ValueError):
        serve_content(serve)
    shipped, state = _shipped_with(tmp_path, serve), tmp_path / "state"
    with pytest.raises(ValueError):
        write_project(state, shipped, "v0.2.0", DIGEST, phone=PhoneSetting(None, AT))
    assert not state.exists()
    write_project(state, shipped, "v0.2.0", DIGEST)                    # phone access off: the file is only copied
    before = (state / "steward/compose.manager.yml").read_bytes()
    with pytest.raises(ValueError):
        write_override(state, DIGEST, phone=PhoneSetting(None, AT))
    assert (state / "steward/compose.manager.yml").read_bytes() == before


def test_the_override_alone_reads_the_serve_config_the_install_has(tmp_path):
    """Rewriting the override pairs it with the project's own serve.json, not this manager's."""
    mine = b'{"TCP": {"443": {"HTTPS": true}}, "Web": {"${TS_CERT_DOMAIN}:443": {}}}'
    d = write_project(tmp_path / "state", _shipped_with(tmp_path, mine), "v0.2.0", DIGEST)
    write_override(tmp_path / "state", DIGEST, phone=PhoneSetting(ADDRESS, AT))
    over = read_override(d / "compose.manager.yml")
    assert over["configs"]["steward-serve"]["content"] == mine.decode().replace("$", "$$")
    assert over["services"]["tailscale"] == SIDECAR
    os.rename(d / "tailscale/serve.json", d / "tailscale/serve.json.gone")
    with pytest.raises(OSError):
        write_override(tmp_path / "state", DIGEST, phone=PhoneSetting(ADDRESS, AT))
    write_override(tmp_path / "state", DIGEST)                         # off: nothing of the sidecar's is read


def test_a_folder_named_like_the_mark_never_takes_the_tags_place():
    mark = project.OVERRIDE_MARK
    for shown in (f'a"{mark}"b', f"{mark}{mark}", f" {mark}"):
        raw = project._override(DIGEST, {}, ("/home/alex/x", shown), PhoneSetting(None, AT), serve=SERVE)
        over = yaml.load(raw, Loader=_TagLoader)["services"]
        assert over["steward"]["environment"]["STEWARD_BACKUP_DIR_SHOWN"] == shown and raw.count(b"!override") == 1
        assert over["tailscale"] == SIDECAR
    for shown in (mark, f'x"{mark}'):                  # a second quoted mark: refused, nothing written
        with pytest.raises(ValueError):
            project._override(DIGEST, {}, ("/home/alex/x", shown), PhoneSetting(None, AT), serve=SERVE)
        assert b"!override" not in project._override(DIGEST, {}, ("/home/alex/x", shown))     # off: a name like any
    with pytest.raises(ValueError):
        project._override(DIGEST, {}, None, PhoneSetting(None, AT))    # phone access without a serve config


MANAGER_STARTS = [((), {}), (("tailscale",), {"phone": PhoneSetting(None, AT)}),
                  (("tailscale",), {"phone": PhoneSetting("https://steward.tail1234.ts.net", AT)}),
                  (("gateway",), {"others": {"gateway": GW_DIGEST}, "ask": AskSetting(True, None, AT)}),
                  (("gateway", "ollama-nvidia"), {"others": {"gateway": GW_DIGEST}, "ask": AskSetting(True, "docker", AT)}),
                  (("gateway", "ollama-pull"), {"others": {"gateway": GW_DIGEST}, "ask": AskSetting(True, "docker", AT)}),
                  ((), {"backups": ("/run/desktop/mnt/host/c/Users/alex/Documents/Steward backups",
                                    "C:\\Users\\alex\\Documents\\Steward backups")})]


@pytest.mark.parametrize("profiles, kw", MANAGER_STARTS)
def test_compose_resolves_no_path_only_the_manager_has(tmp_path, profiles, kw):
    """B1's class, on what Compose itself resolves. The project folder stands in for /state/steward: it exists for
    Compose and not for Docker, so no bind may name it and no config may be read from a file in it."""
    _docker_compose_or_skip()
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST, **kw)
    config = _compose_config(d, profiles)
    assert manager_only(config, str(d)) == []
    for service, source in daemon_sources(config):
        assert source.startswith("/run/desktop/mnt/host/"), (service, source)     # only the person's own folder
    if "tailscale" in profiles:
        assert config["services"]["tailscale"]["configs"] == [{"source": "steward-serve", "target": "/config/serve.json"}]
        assert "file" not in config["configs"]["steward-serve"]
        assert _compose_reads(config["configs"]["steward-serve"]["content"]) == SERVE.decode()
        assert [(m["type"], m["source"], m["target"]) for m in config["services"]["tailscale"]["volumes"]] == [
            ("volume", "tailscale-state", "/var/lib/tailscale")]


def test_the_shipped_compose_alone_would_fail_this_check(tmp_path):
    """The test that would have caught B1: compose.yml's own sidecar, with the 3a override, asks for a project path."""
    _docker_compose_or_skip()
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST)
    (d / "compose.manager.yml").write_text(json.dumps({"services": {"tailscale": {"labels": {LABEL: "1"}}}}))
    assert manager_only(_compose_config(d, ("tailscale",)), str(d)) == [("tailscale", str(d / "tailscale/serve.json"))]


def test_the_override_written_again_over_a_3a_project_passes_this_check(tmp_path):
    """What a start and a rollback do first for an install from before the inline config (runs.refresh_override)."""
    _docker_compose_or_skip()
    d = write_project(tmp_path, DEPLOY_AS_SHIPPED, "v0.2.0", DIGEST)
    (d / "compose.manager.yml").write_text(json.dumps({"services": {"tailscale": {"labels": {LABEL: "1"}}}}))
    write_override(tmp_path, DIGEST, phone=PhoneSetting(None, AT))
    assert manager_only(_compose_config(d, ("tailscale",)), str(d)) == []


@pytest.mark.parametrize("config, bad", [
    ({"services": {"a": {"volumes": [{"type": "bind", "source": "/state/steward/x", "target": "/x"}]}}}, [("a", "/state/steward/x")]),
    ({"services": {"a": {"volumes": [{"type": "bind", "source": "./x", "target": "/x"}]}}}, [("a", "./x")]),
    ({"services": {}, "configs": {"c": {"file": "/proj/c.json"}}}, [("configs", "/proj/c.json")]),
    ({"services": {}, "secrets": {"s": {"file": "/proj/s"}}}, [("secrets", "/proj/s")]),
    ({"services": {"a": {"volumes": [{"type": "bind", "source": "/proj", "target": "/x"}]}}}, [("a", "/proj")]),
    ({"services": {"a": {"volumes": [{"type": "bind", "source": "/elsewhere/../proj/x", "target": "/x"}]}}},
     [("a", "/elsewhere/../proj/x")]),
    ({"services": {"a": {"volumes": [{"type": "bind", "source": "/state", "target": "/x"}]}}}, [("a", "/state")]),
    ({"services": {"a": {"volumes": [{"type": "bind", "target": "/x"}]}}}, [("a", "")]),
    ({"services": {"a": {"volumes": [{"type": "bind", "source": "/project-two/x", "target": "/x"},
                                      {"type": "bind", "source": "/stateful/x", "target": "/y"}]}}}, []),
    ({"services": {"a": {"volumes": [{"type": "volume", "source": "v", "target": "/x"},
                                      {"type": "bind", "source": "/run/desktop/mnt/host/c/b", "target": "/backups"}]}},
      "configs": {"c": {"content": "{}"}}}, [])])
def test_a_manager_only_path_is_found_wherever_compose_puts_one(config, bad):
    assert manager_only(config, "/proj") == bad


def _bind_volume(device, **opts) -> dict:
    return {"services": {"a": {"volumes": [{"type": "volume", "source": "v", "target": "/x"}]}},
            "volumes": {"v": {"name": "p_v", "driver": "local", "driver_opts": {"type": "none", "o": "bind",
                                                                                "device": device} | opts}}}


@pytest.mark.parametrize("config, sources, bad", [
    # A named volume that is a bind in all but name: Docker is asked for its device as it is for a bind's source.
    (_bind_volume("/state/steward/keys"), [("volumes", "/state/steward/keys")], [("volumes", "/state/steward/keys")]),
    (_bind_volume("/proj/x"), [("volumes", "/proj/x")], [("volumes", "/proj/x")]),
    (_bind_volume("./x"), [("volumes", "./x")], [("volumes", "./x")]),
    (_bind_volume("/state"), [("volumes", "/state")], [("volumes", "/state")]),
    (_bind_volume("/state/x", o="ro,bind"), [("volumes", "/state/x")], [("volumes", "/state/x")]),
    (_bind_volume("/state/x", o="rbind"), [("volumes", "/state/x")], [("volumes", "/state/x")]),
    (_bind_volume("/state/x", o=" bind , ro "), [("volumes", "/state/x")], [("volumes", "/state/x")]),
    (_bind_volume(7), [("volumes", "")], [("volumes", "")]),
    (_bind_volume("/home/alex/steward-data"), [("volumes", "/home/alex/steward-data")], []),
    # Not a bind: an NFS export, a tmpfs, a volume with no options. Their device is no path of this computer's.
    (_bind_volume(":/state/x", type="nfs", o="addr=10.0.0.2,rw"), [], []),
    (_bind_volume("tmpfs", type="tmpfs", o="size=100m"), [], []),
    ({"services": {}, "volumes": {"v": {"name": "p_v"}, "w": {"driver_opts": {}}, "x": None, "y": {"driver_opts": 3}}},
     [], []),
    ({"services": {}, "volumes": ["v"]}, [], [])])
def test_a_volume_that_binds_a_folder_is_a_path_docker_is_asked_for(config, sources, bad):
    assert daemon_sources(config) == sources
    assert manager_only(config, "/proj") == bad


@pytest.mark.parametrize("source", ["//state/steward/x", "///state/steward/x", "//state", "//proj/x", "//proj",
                                    "/state//steward/x", "/state/./x", "/x/..//state/y", "//state/../state/x"])
def test_leading_slashes_dont_hide_a_manager_only_path(source):
    """posixpath.normpath keeps exactly two leading slashes, so //state/x is not under /state to it. To Docker, and
    to the kernel, it is."""
    for config in ({"services": {"a": {"volumes": [{"type": "bind", "source": source, "target": "/x"}]}}},
                   {"services": {}, "configs": {"c": {"file": source}}},
                   {"services": {}, "secrets": {"s": {"file": source}}},
                   _bind_volume(source)):
        (found,) = manager_only(config, "/proj")
        assert found[1] == source
    assert manager_only({"services": {"a": {"volumes": [{"type": "bind", "source": "//home/alex/x", "target": "/x"},
                                                        {"type": "bind", "source": "//stateful", "target": "/y"}]}}},
                        "//proj") == []
    assert manager_only({"services": {"a": {"volumes": [{"type": "bind", "source": "/proj/x", "target": "/x"}]}}},
                        "//proj/") == [("a", "/proj/x")]


def test_a_record_from_before_the_drive_root_still_reads_and_one_with_another_root_is_no_record(tmp_path):
    old = {**INSTALL.__dict__, "backup_folder": "C:\\Users\\alex\\Documents\\Steward backups"}
    del old["drive_root"]
    (tmp_path / "install.json").write_text(json.dumps(old))
    assert "drive_root" not in old and read_install(tmp_path).drive_root is None
    for root in ("/run/desktop/mnt/host", "/host_mnt", None):
        kept = Install(**{**old, "drive_root": root})
        write_install(tmp_path, kept)
        assert read_install(tmp_path) == kept and read_install(tmp_path).drive_root == root
    for root in ("/", "/state", "/var/run", "/host_mnt/", "/host_mnt/..", "", 5, ["/host_mnt"]):
        (tmp_path / "install.json").write_text(json.dumps({**old, "drive_root": root}))
        assert read_install(tmp_path) is None, root
