"""Phone access from the setup window (simple install 5): the Tailscale sidecar started with Tailscale's own sign-in
link, the tailnet settings it needs named, then Steward moved once to its address on the tailnet, and turned off again
without losing the sidecar's place there. Docker and compose are the fakes in tests/manager_fakes.py; the sidecar's
`tailscale status --json` answers are scripted on them."""
import contextlib
import json
import logging
from urllib.parse import urlsplit

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from steward_manager import adopt
from steward_manager.engine import ExecCmd
from steward_manager.phone import (ADMIN_DNS, ADMIN_MACHINES, ENDED_FILE, EXPIRY_FILE, LOGIN_RE, NAME_RE, NUMBERED,
                                   POLL_S, STATUS_WAIT_S, NotReported, Phone, Tailnet, address_of, device,
                                   kept_ended, kept_expiry, login_from_logs, parse_status)
from steward_manager.project import LABEL, TAILSCALE_VOLUME, manager_only, read_install
from steward_manager.runs import WAIT_ON_PERSON_S
from steward_manager.server import Idle
from steward_manager.start import HEALTH_WAIT_S
from tests.manager_fakes import (RESTORE_COMMANDS, TAILSCALE_DIGEST, TAILSCALE_ID, TAILSCALE_LOGIN, Crash,
                                 PhoneWorld, World, project_config, read_override, tailscale_status)
from tests.waiting import wait_until

TS_DIGEST = TAILSCALE_DIGEST
ADDRESS = "https://steward.tail1234.ts.net"
TAILNET = "alex@example.com"
NEEDS_LOGIN = tailscale_status("NeedsLogin", name="")
RUNNING_READY = tailscale_status()
RUNNING_HTTPS_OFF = HTTPS_OFF = tailscale_status(https=False)
MAGIC_DNS_OFF = tailscale_status(magic_dns=False, https=False)
NEEDS_APPROVAL = tailscale_status("NeedsMachineAuth")
RENAMED = tailscale_status(name="steward-1.tail1234.ts.net")


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = PhoneWorld(tmp_path)
    w.record_phone(monkeypatch)
    yield w
    w.docker.close()


@pytest.fixture
def world_factory(tmp_path_factory, monkeypatch):
    made = []

    def make() -> PhoneWorld:
        w = PhoneWorld(tmp_path_factory.mktemp("world"))
        w.record_phone(monkeypatch)
        made.append(w)
        return w
    yield make
    for w in made:
        w.docker.close()


def phone(world, seen: list | None = None) -> Phone:
    """A Phone on the world's clock. With `seen`, what the screen would read is kept at each wait."""
    def sleep(seconds: float) -> None:
        if seen is not None:
            seen.append(p.progress())
        world.sleep(seconds)
    p = Phone(world.deps, sleep=sleep, monotonic=world.clock)
    return p


def turned_on(world) -> Phone:
    world.ts_status = [RUNNING_READY]
    p = phone(world)
    p.run_on()
    assert p.progress()["phase"] == "on"
    world.calls.clear()
    return p


# Turning it on

def test_phone_access_starts_the_sidecar_waits_for_sign_in_then_moves_the_address_once(world):
    world.ts_status = [NEEDS_LOGIN, RUNNING_HTTPS_OFF, RUNNING_READY]
    world.ts_logs = "To authenticate, visit:\n\n\thttps://login.tailscale.com/a/1a2b3c4d5e\n"
    seen: list = []
    p = phone(world, seen)
    p.run_on()
    assert world.calls == ["pull:tailscale/tailscale@" + TS_DIGEST, "write_project:phone", "up", "ts_status", "logs",
                           "ts_status", "ts_status", "write_project:address", "up", "health"]
    assert world.steward_recreated == 1
    assert (p.progress()["phase"], p.progress()["address"]) == ("on", ADDRESS)
    assert [s["phase"] for s in seen] == ["sign_in", "settings"]
    assert seen[0]["login_url"] == TAILSCALE_LOGIN and seen[1]["missing"] == ["https"]
    assert seen[1]["tailnet"] == TAILNET
    assert read_install(world.state).phone.address == ADDRESS
    assert f"STEWARD_BASE_URL={ADDRESS}\n" in world.env_text()
    assert not (world.state / "steward" / "tailscale.env").exists()


def test_the_record_turns_the_profile_on_before_compose_starts_the_sidecar(world):
    world.ts_status = [RUNNING_READY]
    phone(world).run_on()
    first_up = world.effects.index("up")
    assert world.effects[:first_up] == ["pull:tailscale/tailscale@" + TS_DIGEST, "write_install",
                                        "write_project:phone"]
    assert world.sidecar()["State"] == "running"


def test_turning_phone_access_on_writes_the_inline_config_and_checks_before_up(world):
    """B1: the sidecar's serve config is in the override itself, with compose.yml's bind of the project's serve.json
    taken away, and the project is checked for a path only the window has before each start."""
    world.ts_status = [RUNNING_READY]
    p = phone(world)
    p.run_on()
    assert p.progress()["phase"] == "on"
    folder = world.state / "steward"
    over = read_override(folder / "compose.manager.yml")
    assert over["services"]["tailscale"] == {"labels": {LABEL: "1"}, "volumes": ["tailscale-state:/var/lib/tailscale"],
                                             "configs": [{"source": "steward-serve", "target": "/config/serve.json"}]}
    shipped = (folder / "tailscale/serve.json").read_text()
    assert over["configs"]["steward-serve"]["content"] == shipped.replace("$", "$$") and "${TS_CERT_DOMAIN}" in shipped
    assert manager_only(project_config(folder), str(folder)) == []
    assert world.calls.count("up") == 2 and world.compose.checks == [(), ()]


def test_a_project_that_asks_for_a_path_only_the_window_has_never_starts_the_sidecar(world):
    world.ts_status = [RUNNING_READY]
    world.compose.unsafe()
    p = phone(world)
    p.run_on()
    assert (p.progress()["phase"], p.progress()["error"]) == ("off", "compose")
    assert "up" not in world.calls and world.sidecar() is None and world.compose.checks
    assert read_install(world.state).phone is None


@pytest.mark.parametrize("logs", ["https://evil.example/a/1a2b3c4d", "https://login.tailscale.com.evil.example/a/1a2b3c4d",
                                  "http://login.tailscale.com/a/1a2b3c4d", "javascript:alert(1)",
                                  "https://login.tailscale.com/a/x"])
def test_the_sign_in_link_comes_only_from_tailscale(world, logs):
    world.ts_status = [NEEDS_LOGIN, RUNNING_READY]
    world.ts_logs = f"To authenticate, visit:\n\n\t{logs}\n"
    seen: list = []
    phone(world, seen).run_on()
    assert seen[0]["phase"] == "sign_in" and seen[0]["login_url"] is None
    assert world.calls[-3:] == ["write_project:address", "up", "health"]


def test_the_sign_in_link_falls_back_to_the_status_only_when_it_is_tailscales(world):
    world.ts_logs = "nothing yet\n"
    world.ts_status = [tailscale_status("NeedsLogin", name="", auth_url=TAILSCALE_LOGIN), RUNNING_READY]
    seen: list = []
    phone(world, seen).run_on()
    assert seen[0]["login_url"] == TAILSCALE_LOGIN
    assert parse_status(tailscale_status("NeedsLogin", auth_url="https://evil.example/a/1a2b3c4d").encode()).auth_url \
        is None


def test_the_last_good_link_in_the_logs_is_the_one_shown():
    older, newer = "https://login.tailscale.com/a/aaaaaa1", "https://login.tailscale.com/a/bbbbbb2"
    text = f"visit:\n\t{older}\nexpired; visit:\n\t{newer}\nthen https://evil.example/a/cccccc3 and {newer}x/y\n"
    assert login_from_logs(text) == newer
    assert login_from_logs("To authenticate, visit: https://login.tailscale.com/a/1a2b3c4d5e.") is None
    assert login_from_logs("") is None
    assert LOGIN_RE.fullmatch(TAILSCALE_LOGIN)


@pytest.mark.parametrize("status, missing", [(MAGIC_DNS_OFF, ["magic_dns", "https"]), (HTTPS_OFF, ["https"]),
                                             (NEEDS_APPROVAL, ["approval"])])
def test_a_missing_setting_is_named_and_the_address_waits(world, status, missing):
    world.ts_status = [status] * 40 + [RUNNING_READY]
    seen: list = []
    phone(world, seen).run_on()
    assert {s["phase"] for s in seen} == {"settings"} and all(s["missing"] == missing for s in seen)
    assert len(seen) == 40 and world.clock.now - 1000 >= 40 * POLL_S > STATUS_WAIT_S   # waits; no time limit
    assert world.calls.count("ts_status") == 41 and world.calls[-3:] == ["write_project:address", "up", "health"]
    assert world.address_writes() == 1


def test_sign_in_waits_as_long_as_the_window_is_open(world):
    world.ts_status = [NEEDS_LOGIN] * 100 + [RUNNING_READY]
    seen: list = []
    p = phone(world, seen)
    p.run_on()
    assert {s["phase"] for s in seen} == {"sign_in"} and p.progress()["phase"] == "on"


# A run that waits on a person ends by itself once nobody has used the window for WAIT_ON_PERSON_S

def window_idle(world) -> Idle:
    """The window's own Idle, on the world's clock: what says when a request with the token last came."""
    world.deps.idle = Idle(busy=world.deps.runs.active, monotonic=world.clock, wall=world.clock)
    return world.deps.idle


NUMBERED_NAME = tailscale_status(name="steward-1.tail1234.ts.net")


@pytest.mark.parametrize("status, phase", [(NEEDS_LOGIN, "sign_in"), (HTTPS_OFF, "settings"),
                                           (NEEDS_APPROVAL, "settings"), (NUMBERED_NAME, "name_taken")])
def test_a_run_that_waits_on_a_person_ends_after_thirty_minutes_with_no_request(world, status, phase):
    """The tab was closed at Tailscale's sign-in, a setting, or the taken name. With no request that carries the
    token for 30 minutes the run ends as the person's own Not now would: the sidecar stopped, the record without
    phone access, its last line saying so. Nothing holds the window open then, and it closes as idle."""
    idle = window_idle(world)
    world.ts_status = [status]                  # for as long as it is asked
    seen: list = []
    p = phone(world, seen)
    p.run_on()                                  # returns: the run ended by itself
    assert WAIT_ON_PERSON_S == 30 * 60
    waited = world.clock.now - 1000
    assert WAIT_ON_PERSON_S <= waited <= WAIT_ON_PERSON_S + 2 * POLL_S
    assert seen[-1]["phase"] == phase and {s["phase"] for s in seen} <= {"starting", phase}
    got = p.progress()
    assert (got["phase"], got["error"], got["address"], got["login_url"]) == ("off", "waited", None, None)
    assert read_install(world.state).phone is None and world.sidecar()["State"] == "exited"
    assert world.calls[-2:] == ["stop_service", "write_project:off"] and world.address_writes() == 0
    assert not p.running and not world.deps.runs.active() and world.deps.runs.who() is None
    assert idle.due() and not idle.stays()
    # Turn it on again: the sidecar's place on the tailnet was kept, and the run goes on from there.
    world.ts_status = [RUNNING_READY]
    idle.touch()
    p.run_on()
    assert (p.progress()["phase"], p.progress()["error"]) == ("on", None)


def waited_out(world) -> Idle:
    """A sign-in waited on until the limit, with the tab closed: phone access turned itself off."""
    idle = window_idle(world)
    world.ts_status = [NEEDS_LOGIN]
    p = phone(world)
    p.run_on()
    assert (p.progress()["phase"], p.progress()["error"]) == ("off", "waited")
    return idle


def test_the_line_for_an_ended_wait_is_still_there_when_the_window_is_opened_again(world):
    """The limit comes only with the window unused for as long, so the window is due to close as the run ends, and
    its process goes. The next one, started with the play button, reads why phone access is off from the volume."""
    idle = waited_out(world)
    assert idle.due()
    assert json.loads((world.state / ENDED_FILE).read_text()) == {"ended": "waited"}
    assert kept_ended(world.state) == "waited"
    again = phone(world)                        # a new process: nothing of the old one's memory
    got = again.progress()
    assert (got["phase"], got["error"], got["address"]) == ("off", "waited", None)
    assert phone(world).progress()["error"] == "waited"       # and it stays, look after look


def test_turning_phone_access_on_again_clears_the_line_for_an_ended_wait(world):
    idle = waited_out(world)
    again = phone(world)
    world.ts_status = [RUNNING_READY]
    idle.touch()
    again.run_on()
    assert (again.progress()["phase"], again.progress()["error"]) == ("on", None)
    assert json.loads((world.state / ENDED_FILE).read_text()) == {"ended": None} and kept_ended(world.state) is None
    assert phone(world).progress()["error"] is None


def test_turning_phone_access_off_clears_the_line_for_an_ended_wait(world):
    waited_out(world)
    again = phone(world)
    again.run_off()
    assert (again.progress()["phase"], again.progress()["error"]) == ("off", None)
    assert kept_ended(world.state) is None and phone(world).progress()["error"] is None


def test_a_turn_on_that_fails_next_shows_its_own_line_and_not_the_ended_waits(world):
    waited_out(world)
    world.docker.exec_hook = lambda cid, cmd: (1, b"", b"no tailscaled") if cmd is ExecCmd.TS_STATUS else None
    again = phone(world)
    again.run_on()
    assert again.progress()["error"] == "no_status"
    assert kept_ended(world.state) is None and phone(world).progress()["error"] is None


def test_only_the_ended_wait_is_kept_and_never_another_failure(world):
    world.docker.exec_hook = lambda cid, cmd: (1, b"", b"no tailscaled") if cmd is ExecCmd.TS_STATUS else None
    p = phone(world)
    p.run_on()
    assert p.progress()["error"] == "no_status"
    assert kept_ended(world.state) is None and phone(world).progress()["error"] is None


@pytest.mark.parametrize("raw", [b"", b"{", b"[]", b'{"ended": "no_status"}', b'{"ended": "Waited"}',
                                 b'{"ended": ["waited"]}', b'{"ended": null}', b'{"ended": "waited "}',
                                 b'{"other": "waited"}', b"\xff"])
def test_a_kept_reason_that_is_not_the_one_code_is_none(tmp_path, raw):
    (tmp_path / ENDED_FILE).write_bytes(raw)
    assert kept_ended(tmp_path) is None
    assert kept_ended(tmp_path / "missing") is None


def test_requests_with_the_token_keep_a_waiting_run_going(world):
    """The tab is open on the sign-in and asks every two seconds: the run waits as long as it does."""
    idle = window_idle(world)
    world.ts_status = [NEEDS_LOGIN] * 2000 + [RUNNING_READY]
    seen: list = []

    def sleep(seconds: float) -> None:
        seen.append(p.progress())
        idle.touch()                            # the page's own poll
        world.sleep(seconds)
    p = Phone(world.deps, sleep=sleep, monotonic=world.clock)
    p.run_on()
    assert world.clock.now - 1000 >= 2000 * POLL_S > 2 * WAIT_ON_PERSON_S
    assert {s["phase"] for s in seen} >= {"sign_in"} and "stop_service" not in world.calls
    assert (p.progress()["phase"], p.progress()["error"]) == ("on", None)


def test_the_thirty_minutes_start_again_at_each_request(world):
    idle = window_idle(world)
    world.ts_status = [NEEDS_LOGIN]
    asked: list[float] = []

    def sleep(seconds: float) -> None:
        if world.clock.now - 1000 < 3000 and len(world.clock.slept) % 400 == 0:    # a look every 800 s, for a while
            idle.touch()
            asked.append(world.clock.now)
        world.sleep(seconds)
    p = Phone(world.deps, sleep=sleep, monotonic=world.clock)
    p.run_on()
    assert asked and asked[-1] > 1000 + WAIT_ON_PERSON_S
    assert asked[-1] + WAIT_ON_PERSON_S <= world.clock.now <= asked[-1] + WAIT_ON_PERSON_S + 2 * POLL_S
    assert (p.progress()["phase"], p.progress()["error"]) == ("off", "waited")


def test_the_wait_is_counted_from_when_it_began_not_from_a_request_long_before(world):
    """A download that took 25 minutes with the tab closed doesn't leave the sign-in five minutes."""
    idle = window_idle(world)
    world.sleep(25 * 60)                        # the last request was that long ago
    world.ts_status = [NEEDS_LOGIN]
    began = world.clock.now
    p = phone(world)
    p.run_on()
    assert world.clock.now - began >= WAIT_ON_PERSON_S and p.progress()["error"] == "waited"
    assert idle.unused_for() >= WAIT_ON_PERSON_S + 25 * 60


def test_a_sign_in_that_expired_stops_being_waited_on_and_phone_access_stays_as_it_was(world):
    """Phone access is on and Tailscale asks for the sign-in again. The run that waits for it ends after the limit;
    nothing is turned off, since nothing was half done: the address, the record and the sidecar stay."""
    p = turned_on(world)
    idle = window_idle(world)
    world.ts_status = [NEEDS_LOGIN]
    p.run_on()
    assert world.clock.now - 1000 >= WAIT_ON_PERSON_S
    got = p.progress()
    assert (got["phase"], got["error"], got["address"], got["login_url"]) == ("sign_in", None, ADDRESS, TAILSCALE_LOGIN)
    assert read_install(world.state).phone.address == ADDRESS and world.sidecar()["State"] == "running"
    assert "stop_service" not in world.calls and "write_project:off" not in world.calls
    assert world.address_writes() == 1          # the resume's rewrite of the same address, before it waited
    assert not p.running and not world.deps.runs.active() and idle.due()


def test_a_wait_that_ends_while_another_run_holds_the_claim_changes_nothing(world):
    """The run let the claim go to wait, and a start holds it when the limit comes: the wait ends, and the record
    stays half on for the screen to show as it is. Nothing is written without the claim."""
    window_idle(world)
    world.ts_status = [NEEDS_LOGIN]
    other: list = []

    def sleep(seconds: float) -> None:
        if not other:
            other.append(world.deps.runs.take("start"))
        world.sleep(seconds)
    p = Phone(world.deps, sleep=sleep, monotonic=world.clock)
    p.run_on()
    assert not p.running and world.deps.runs.who() == "start"
    assert read_install(world.state).phone is not None and read_install(world.state).phone.address is None
    assert "stop_service" not in world.calls and world.calls.count("write_project:off") == 0
    got = p.progress()
    assert (got["phase"], got["error"]) == ("sign_in", None)
    other[0].end()
    assert not world.deps.runs.active()


@pytest.mark.parametrize("with_idle", [True, False])
def test_a_back_off_that_cant_have_the_claim_back_gives_up_at_the_same_limit(world, with_idle):
    """The run let the claim go for the sign-in, an update took it and waits for the person's Finish, and then the
    sidecar stopped answering: `no_status`, whose back-off needs the claim to stop the sidecar. It waits for it no
    longer than a run waits on a person, then leaves the record half on, for the screen to show as it is. Nothing
    is written without the claim, and nothing holds the window open with the tab closed."""
    idle = window_idle(world) if with_idle else None
    world.ts_status = [NEEDS_LOGIN, NEEDS_LOGIN, b"tailscaled is restarting"]
    other: list = []
    began = world.clock.now
    seen: list = []

    def sleep(seconds: float) -> None:
        if not other:
            other.append(world.deps.runs.take("update"))
        if world.clock.now - began > 3 * WAIT_ON_PERSON_S:
            raise AssertionError("the back-off still waits for the claim")
        seen.append(p.progress())
        world.sleep(seconds)
    p = Phone(world.deps, sleep=sleep, monotonic=world.clock)
    p.run_on()                                  # returns: the run ended by itself
    took = world.clock.now - began
    assert STATUS_WAIT_S + WAIT_ON_PERSON_S <= took <= STATUS_WAIT_S + WAIT_ON_PERSON_S + 4 * POLL_S
    assert (seen[-1]["phase"], seen[-1]["busy"]) == ("waiting", "update")
    assert not p.running and world.deps.runs.who() == "update"
    install = read_install(world.state)
    assert install.phone is not None and install.phone.address is None and world.sidecar()["State"] == "running"
    assert "stop_service" not in world.calls and world.calls.count("write_project:off") == 0
    assert p.progress()["error"] == "no_status"
    other[0].end()
    assert not world.deps.runs.active()
    if idle is not None:
        assert idle.due() and not idle.stays()


def test_a_back_off_takes_the_claim_back_as_soon_as_the_other_run_ends(world):
    world.ts_status = [NEEDS_LOGIN, NEEDS_LOGIN, b"tailscaled is restarting"]
    other: list = []
    began = world.clock.now

    def sleep(seconds: float) -> None:
        if not other:
            other.append(world.deps.runs.take("update"))
        elif world.clock.now - began >= STATUS_WAIT_S + 20 * 60:
            other[0].end()
        world.sleep(seconds)
    p = Phone(world.deps, sleep=sleep, monotonic=world.clock)
    p.run_on()
    assert STATUS_WAIT_S + 20 * 60 <= world.clock.now - began < STATUS_WAIT_S + WAIT_ON_PERSON_S
    assert (p.progress()["phase"], p.progress()["error"]) == ("off", "no_status")
    assert world.calls[-2:] == ["stop_service", "write_project:off"] and read_install(world.state).phone is None
    assert not world.deps.runs.active()


def test_without_the_windows_own_idle_nothing_ends_the_wait(world):
    """Under pytest and the e2e server there is no Idle: the window never closes, and a wait has no limit."""
    assert world.deps.idle is None
    world.ts_status = [NEEDS_LOGIN] * 2000 + [RUNNING_READY]
    p = phone(world)
    p.run_on()
    assert world.clock.now - 1000 > 2 * WAIT_ON_PERSON_S and p.progress()["phase"] == "on"


def test_a_sidecar_quiet_for_a_moment_after_a_long_sign_in_is_still_waited_on(world):
    world.ts_status = [NEEDS_LOGIN] * 40 + [b"tailscaled is restarting"] * 5 + [RUNNING_READY]
    p = phone(world)
    p.run_on()
    assert p.progress()["phase"] == "on"


def test_the_admin_pages_are_tailscales():
    assert ADMIN_DNS == "https://login.tailscale.com/admin/dns"
    assert ADMIN_MACHINES == "https://login.tailscale.com/admin/machines"


# The status, read as untrusted

def status_with_dns_name(name: str) -> bytes:
    d = json.loads(tailscale_status())
    d["Self"]["DNSName"] = name
    d["CertDomains"] = [name.rstrip(".").lower()]
    return json.dumps(d).encode()


@settings(max_examples=300)
@given(name=st.one_of(st.text(max_size=80), st.sampled_from([
    "steward.tail1234.ts.net.evil.example.", "steward.ts.net.", "x..ts.net.", "", "STEWARD.TAIL1234.TS.NET.",
    "steward.tail1234.ts.net:443", "steward.tail1234.ts.net/x", "steward.tail1234.ts.net@evil.example",
    "Keward.tail1234.ts.net.", "-steward.tail1234.ts.net.", "steward.tail1234.ts.net\n"])))
def test_an_odd_name_is_never_used_as_an_address(name):
    t = parse_status(status_with_dns_name(name))
    assert t.name is None or (NAME_RE.fullmatch(t.name) and urlsplit(address_of(t.name)).hostname == t.name)
    if t.name is None:
        assert "https" in t.missing


def test_the_name_is_tailscales_lowercased_without_its_dot():
    assert parse_status(status_with_dns_name("STEWARD.TAIL1234.TS.NET.")).name == "steward.tail1234.ts.net"
    assert parse_status(status_with_dns_name("Keward.tail1234.ts.net.")).name is None    # a Kelvin sign
    for bad in ("steward.tail1234.ts.net:443", "steward.ts.net", "a.b.c.ts.net"):
        with pytest.raises(ValueError):
            address_of(bad)


@pytest.mark.parametrize("raw", [b"", b"not json", b"[]", b'{"BackendState": 3}', b'{"Self": {}}',
                                 b'{"BackendState": "Running"}', b'{"BackendState": "Running", "Self": {"DNSName": 1}}',
                                 b'{"BackendState": "Somewhere else"}', b"\xff\xfe", b'{"a": ' * 5000])
def test_a_status_of_another_shape_is_no_answer(raw):
    assert parse_status(raw) == Tailnet("unknown", None, None, None, ())


def test_the_tailnets_name_is_plain_text():
    d = json.loads(tailscale_status())
    d["CurrentTailnet"]["Name"] = "alex\x1b[31m@example.com‮" + "x" * 200
    t = parse_status(json.dumps(d).encode())
    assert t.tailnet.startswith("alex[31m@example.com") and len(t.tailnet) == 120
    assert all(ch.isprintable() for ch in t.tailnet)


# Moving the address

def test_no_answer_at_the_new_address_puts_localhost_back(world):
    def health(container_id, cmd):
        moved = "STEWARD_BASE_URL" in world.env_text()
        return (1, b"", b"Connection refused") if cmd is ExecCmd.HEALTH and moved else None
    world.docker.exec_hook = health
    world.ts_status = [RUNNING_READY]
    p = phone(world)
    p.run_on()
    assert world.calls[-5:] == ["health", "write_project:phone", "up", "stop_service", "write_project:off"]
    assert world.clock.now - 1000 >= HEALTH_WAIT_S
    assert (p.progress()["phase"], p.progress()["error"]) == ("off", "no_answer")
    assert "STEWARD_BASE_URL" not in world.env_text() and read_install(world.state).phone is None
    assert world.steward_recreated == 2
    assert_off_is_off(world)


def assert_off_is_off(world) -> None:
    """Off: the sidecar stopped and the record without phone access, its container and tailnet identity kept."""
    assert world.sidecar()["State"] == "exited" and world.docker.removed_containers == []
    assert read_install(world.state).phone is None
    assert world.client.get("/api/state").json()["phone"] == {"on": False, "address": None}


def test_trying_again_after_no_answer_needs_no_sign_in(world):
    world.docker.exec_hook = lambda cid, cmd: (1, b"", b"refused") if cmd is ExecCmd.HEALTH and \
        "STEWARD_BASE_URL" in world.env_text() else None
    world.ts_status = [RUNNING_READY]
    phone(world).run_on()
    world.docker.exec_hook = None
    world.calls.clear()
    seen: list = []
    again = phone(world, seen)
    again.run_on()
    assert "sign_in" not in {s["phase"] for s in seen} and "logs" not in world.calls
    assert again.progress()["phase"] == "on" and world.sidecar()["State"] == "running"


def test_status_is_asked_only_of_this_windows_sidecar(world):
    world.docker.add_container("7" * 64, "tailscale/tailscale:v1.104.1", names=("other-tailscale-1",),
                               labels={"com.docker.compose.project": "other", "com.docker.compose.service": "tailscale"})
    world.ts_status = [NEEDS_LOGIN, RUNNING_READY]
    p = phone(world)
    p.run_on()
    p.progress()
    asked = [e["container"] for e in world.docker.execs if e["cmd"] is ExecCmd.TS_STATUS]
    assert asked and set(asked) == {TAILSCALE_ID}
    logs = [r.url.path for r in world.docker.requests if r.url.path.endswith("/logs")]
    assert logs and all(TAILSCALE_ID in path for path in logs)


def test_no_status_from_the_sidecar_ends_with_words(world):
    world.docker.exec_hook = lambda cid, cmd: (1, b"", b"no tailscaled") if cmd is ExecCmd.TS_STATUS else None
    p = phone(world)
    p.run_on()
    assert (p.progress()["phase"], p.progress()["error"]) == ("off", "no_status")
    assert world.clock.now - 1000 >= STATUS_WAIT_S and world.address_writes() == 0
    assert world.calls[-2:] == ["stop_service", "write_project:off"]
    assert_off_is_off(world)


@pytest.mark.parametrize("failing_up", [1, 2])     # the sidecar's start, then the move's (the sidecar runs)
def test_compose_failing_after_the_record_turned_the_profile_on_stops_the_sidecar(world, failing_up):
    world.ts_status = [RUNNING_READY]
    if failing_up == 1:
        world.docker.add_sidecar(log=world.ts_logs.encode())      # left from an earlier try, as up would start it
    ups = []

    def up(profiles=()):
        ups.append(profiles)
        world.compose.fail_up_with("Error response from daemon: port is already allocated"
                                   if len(ups) == failing_up else None)
        type(world.compose).up(world.compose, profiles)
    world.compose.up = up
    p = phone(world)
    p.run_on()
    assert (p.progress()["phase"], p.progress()["error"]) == ("off", "compose")
    assert "STEWARD_BASE_URL" not in world.env_text()
    assert_off_is_off(world)


# Left half on: the sidecar started, Steward's address not moved

def half_on(world) -> None:
    """The window closed while Tailscale waited for sign-in: the record turns the profile on, the sidecar runs, and no
    run is held by the manager that comes back."""
    world.ts_status = [NEEDS_LOGIN, RUNNING_READY]
    world.crash_on_side_effect(4)           # pull, record, project, up; the move's record write never happens
    with contextlib.suppress(Crash):
        phone(world).run_on()
    world.stop_crashing()
    install = read_install(world.state)
    assert install.phone is not None and install.phone.address is None and world.sidecar()["State"] == "running"
    world.calls.clear()


def test_a_sidecar_left_running_never_reads_as_off(world):
    half_on(world)
    p = phone(world)
    world.ts_status = [NEEDS_LOGIN]
    got = p.progress()
    assert (got["phase"], got["login_url"], got["address"]) == ("sign_in", TAILSCALE_LOGIN, None)
    world.ts_status = [RUNNING_HTTPS_OFF]
    got = p.progress()
    assert (got["phase"], got["missing"], got["tailnet"]) == ("settings", ["https"], TAILNET)
    world.ts_status = [b"tailscaled is restarting"]
    assert p.progress()["phase"] == "settings"
    assert world.client.get("/api/phone").json()["phase"] == "settings"
    world.ts_status = [RUNNING_READY]
    p.recheck()
    wait_until(lambda: not p.running, "the resumed run to finish")
    assert p.progress()["phase"] == "on" and read_install(world.state).phone.address == ADDRESS


def test_a_sidecar_left_running_can_be_turned_off(world):
    half_on(world)
    p = phone(world)
    p.run_off()
    assert world.calls[:2] == ["stop_service", "write_project:off"]
    assert p.progress()["phase"] == "off"
    assert_off_is_off(world)


def test_a_stop_that_fails_after_no_status_shows_the_sidecar_as_it_is(world):
    world.docker.exec_hook = lambda cid, cmd: (1, b"", b"no tailscaled") if cmd is ExecCmd.TS_STATUS else None
    world.compose.failures["stop_service"] = "Error response from daemon: busy"
    p = phone(world)
    p.run_on()
    got = p.progress()
    assert (got["phase"], got["error"]) == ("settings", "no_status")
    assert world.sidecar()["State"] == "running" and read_install(world.state).phone is not None


# Turning it off, and on again

def test_turning_off_keeps_the_tailnet_identity_and_restarts_steward_on_localhost(world):
    p = turned_on(world)
    p.run_off()
    assert world.calls == ["stop_service", "write_project:off", "up", "health"]
    assert world.compose.profiles[-2] == ("stop_service", ("tailscale",))
    assert "STEWARD_BASE_URL" not in world.env_text() and read_install(world.state).phone is None
    assert world.sidecar()["State"] == "exited" and world.docker.removed_containers == []
    assert any(v["Name"] == TAILSCALE_VOLUME for v in world.docker.volumes)
    assert not [r for r in world.docker.requests if r.method == "DELETE"]
    assert world.existing().foreign == () and world.steward_recreated == 2
    assert p.progress() == {"phase": "off", "error": None, "login_url": None, "tailnet": None, "missing": [],
                            "address": None, "name": None, "busy": None, "unfinished": None, "device": None,
                                "key_expiry": None}


def test_a_stop_that_fails_leaves_phone_access_shown_on(world):
    p = turned_on(world)
    world.compose.failures["stop_service"] = "Error response from daemon: busy"
    p.run_off()
    got = p.progress()
    assert (got["phase"], got["error"], got["address"]) == ("on", "compose", ADDRESS)
    assert read_install(world.state).phone.address == ADDRESS and world.sidecar()["State"] == "running"


def test_a_check_that_fails_while_on_still_says_on(world):
    p = turned_on(world)
    world.docker.exec_hook = lambda cid, cmd: (1, b"", b"no tailscaled") if cmd is ExecCmd.TS_STATUS else None
    p.run_on()
    got = p.progress()
    assert (got["phase"], got["error"], got["address"]) == ("on", "no_status", ADDRESS)
    assert world.sidecar()["State"] == "running" and "stop_service" not in world.calls


def test_turning_on_again_needs_no_sign_in(world):
    p = turned_on(world)
    p.run_off()
    world.calls.clear()
    seen: list = []
    again = phone(world, seen)
    again.run_on()
    assert "sign_in" not in {s["phase"] for s in seen} and "logs" not in world.calls
    assert again.progress()["phase"] == "on" and world.sidecar()["State"] == "running"


def test_a_renamed_device_is_offered_never_moved_on_its_own(world):
    p = turned_on(world)
    world.ts_status = [RENAMED]
    assert p.progress() | {"tailnet": None} == {"phase": "renamed", "error": None, "login_url": None, "tailnet": None,
                                                "missing": [], "address": ADDRESS, "name": "steward-1.tail1234.ts.net",
                                                "busy": None, "unfinished": None, "device": "steward-1",
                                                "key_expiry": None}
    p.run_on()
    assert p.progress()["phase"] == "renamed" and read_install(world.state).phone.address == ADDRESS
    assert world.address_writes() == 1 and world.steward_recreated == 1       # the resume's rewrite of the same address
    with pytest.raises(NotReported):
        p.move_to("steward-2.tail1234.ts.net")
    with pytest.raises(NotReported):
        p.move_to("steward-1.tail1234.ts.net.evil.example")
    p.move_to("steward-1.tail1234.ts.net")
    wait_until(lambda: not p.running, "the move to finish")
    assert read_install(world.state).phone.address == "https://steward-1.tail1234.ts.net"
    assert p.progress()["phase"] == "on" and world.steward_recreated == 2


def test_an_expired_sign_in_asks_again(world):
    p = turned_on(world)
    world.ts_status = [NEEDS_LOGIN]
    got = p.progress()
    assert (got["phase"], got["login_url"], got["address"]) == ("sign_in", TAILSCALE_LOGIN, ADDRESS)
    world.ts_status = [RUNNING_READY]
    assert p.progress()["phase"] == "on" and world.address_writes() == 0


def test_an_adopted_install_keeps_its_own_way_in(tmp_path):
    w = World(tmp_path)
    try:
        w.docker.add_container("a" * 64, "ghcr.io/steward-money/steward:0.1.2", names=("steward-steward-1",),
                               labels={"com.docker.compose.project": "steward",
                                       "com.docker.compose.service": "steward"},
                               mounts=({"Type": "volume", "Name": "steward_steward-data", "Source": "",
                                        "Destination": "/data"},))
        w.leave_volume("steward_steward-data", project="steward")
        adopt.adopt(w.deps, "steward-steward-1")
        before = sorted(p.relative_to(w.state) for p in w.state.rglob("*"))
        p = Phone(w.deps, sleep=w.sleep, monotonic=w.clock)
        p.run_on()
        assert (p.progress()["phase"], p.progress()["error"]) == ("off", "not_own")
        assert "pull" not in w.calls and w.compose.calls == []
        assert sorted(p.relative_to(w.state) for p in w.state.rglob("*")) == before
    finally:
        w.docker.close()


def test_offline_writes_nothing(world):
    world.docker.pull_lines = [{"error": "Get https://registry-1.docker.io/v2/: dial tcp: no route to host"}]
    before = world.state_text()
    p = phone(world)
    p.run_on()
    assert (p.progress()["phase"], p.progress()["error"]) == ("off", "offline")
    assert world.calls == ["pull:tailscale/tailscale@" + TS_DIGEST] and world.state_text() == before


# Cut off at any step

@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(cut=st.integers(min_value=0, max_value=12))
def test_closing_the_window_at_any_step_resumes(world_factory, cut):
    w = world_factory()
    w.ts_status = [NEEDS_LOGIN, RUNNING_READY]
    w.crash_on_side_effect(cut)
    with contextlib.suppress(Crash):
        Phone(w.deps, sleep=w.sleep, monotonic=w.clock).run_on()
    w.stop_crashing()
    assert w.existing().foreign == ()
    p = Phone(w.deps, sleep=w.sleep, monotonic=w.clock)
    p.run_on()
    assert p.progress()["phase"] == "on" and w.address_writes() <= 2 and w.steward_recreated <= 2
    assert read_install(w.state).phone.address == ADDRESS and f"STEWARD_BASE_URL={ADDRESS}\n" in w.env_text()


def test_cut_offs_reach_the_end(world):
    """The property above cuts within the first 13 side effects: they reach the move's `up`."""
    world.ts_status = [NEEDS_LOGIN, RUNNING_READY]
    phone(world).run_on()
    assert len(world.effects) <= 12 and world.effects[-1] == "up"


# What it says, and to whom

def test_the_login_link_and_the_tailnet_never_reach_a_log(world, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    world.ts_status = [NEEDS_LOGIN, RUNNING_HTTPS_OFF, RUNNING_READY]
    world.docker.pull_lines = [{"error": f"denied {TAILSCALE_LOGIN} {TAILNET}"}]
    p = phone(world)
    p.run_on()
    world.docker.pull_lines = [{"status": "Pull complete"}]
    p.run_on()
    p.run_off()
    world.client.post("/api/phone/on", headers=world.write_headers)
    wait_until(lambda: not world.client.app.state.phone.running, "the window's run to finish")
    got = world.client.get("/api/phone").json()
    assert got["phase"] == "on" and got["tailnet"] == TAILNET
    out = capsys.readouterr()
    logged = out.out + out.err + caplog.text
    assert TAILSCALE_LOGIN not in logged and TAILNET not in logged and "tail1234" not in logged


def test_the_phone_routes(world):
    world.ts_status = [RUNNING_READY]
    assert world.client.get("/api/phone").json()["phase"] == "off"
    assert world.client.get("/api/state").json()["phone"] == {"on": False, "address": None}
    assert world.client.post("/api/phone/on", headers=world.write_headers).status_code == 202
    app_phone = world.client.app.state.phone
    wait_until(lambda: not app_phone.running, "phone access to turn on")
    assert world.client.get("/api/state").json()["phone"] == {"on": True, "address": ADDRESS}
    world.ts_status = [RENAMED]
    r = world.client.post("/api/phone/move", json={"name": "steward-2.tail1234.ts.net"}, headers=world.write_headers)
    assert (r.status_code, r.json()) == (409, {"error": "not_reported"})
    assert world.client.post("/api/phone/check", headers=world.write_headers).status_code == 202
    wait_until(lambda: not app_phone.running, "the check to finish")
    r = world.client.post("/api/phone/move", json={"name": "steward-1.tail1234.ts.net"}, headers=world.write_headers)
    assert r.status_code == 202
    wait_until(lambda: not app_phone.running, "the move to finish")
    assert world.client.get("/api/phone").json()["address"] == "https://steward-1.tail1234.ts.net"
    assert world.client.post("/api/phone/off", json={}, headers=world.write_headers).status_code == 202
    wait_until(lambda: world.client.get("/api/phone").json()["phase"] == "off", "phone access to turn off")
    assert world.client.get("/api/state").json()["phone"] == {"on": False, "address": None}


def test_the_state_says_phone_access_without_docker(world):
    turned_on(world)
    world.docker_down = True
    assert world.client.get("/api/state").json()["phone"] == {"on": True, "address": ADDRESS}


@pytest.mark.parametrize("path", ["/api/phone/on", "/api/phone/check", "/api/phone/off", "/api/phone/move"])
@pytest.mark.parametrize("body", [{"auth_key": "tskey-auth-k123"}, {"authkey": "tskey-auth-k123"},
                                  {"name": "steward.tail1234.ts.net", "auth_key": "tskey-auth-k123"}])
def test_no_route_takes_an_auth_key(world, path, body):
    r = world.client.post(path, json=body, headers=world.write_headers)
    assert (r.status_code, r.json()) == (422, {"error": "bad_body"})
    assert world.calls == [] and "tskey" not in world.state_text()


def test_the_phone_routes_need_the_windows_token(world):
    for path in ("/api/phone/on", "/api/phone/check", "/api/phone/off"):
        assert world.client.post(path, headers={"X-Steward-Setup-Token": "x" * 43}).status_code in (401, 403)
    assert world.calls == []


# Project 8: a full disk

def test_a_tailscale_download_that_runs_out_of_disk_says_so_and_not_offline(world):
    world.docker.full_disk()
    before = world.state_text()
    p = phone(world)
    p.run_on()
    assert (p.progress()["phase"], p.progress()["error"]) == ("off", "disk_full")
    assert world.calls == ["pull:tailscale/tailscale@" + TS_DIGEST] and world.state_text() == before


# The device's name, and Tailscale's sign-out date (simple install 8)

NUMBERED_NAME = tailscale_status(name="steward-1.tail1234.ts.net")
NUMBERED_URL = "https://steward-1.tail1234.ts.net"


@pytest.mark.parametrize("value, want", [("2027-05-20T08:00:00Z", "2027-05-20"), ("2027-05-20T23:30:00-05:00", "2027-05-21"),
    ("2027-05-20T08:00:00.123456789Z", "2027-05-20"), (None, None), ("", None), ("soon", None), (5, None),
    ("1999-01-01T00:00:00Z", None), ("2099-01-01T00:00:00Z", None), ("2027-05-20T08:00:00Z<b>", None)])
def test_the_sign_out_date_is_read_only_in_its_shape(value, want):
    t = parse_status(tailscale_status(key_expiry=value).encode())
    assert t.key_expiry == want and t.backend == "Running" and t.name == "steward.tail1234.ts.net"


def test_a_status_without_a_sign_out_date_is_still_a_status():
    t = parse_status(tailscale_status().encode())
    assert t.key_expiry is None and t.backend == "Running"


def test_the_device_is_the_first_part_of_the_name():
    assert device("steward-1.tail1234.ts.net") == "steward-1"
    assert device("steward.tail1234.ts.net") == "steward"


def kept(world) -> str | None:
    return kept_expiry(world.state)


def notices(world) -> list:
    return [e for e in world.docker.execs if e["cmd"] is ExecCmd.NOTICE]


def can_be_told(world) -> None:
    world.exec_answers[ExecCmd.CAPABILITIES] = (0, json.dumps({"commands": [*RESTORE_COMMANDS, "window-notice"]}) + "\n")


def waiting_phone(world, acts) -> tuple[Phone, list]:
    """A phone whose every wait reads the screen, then calls acts(p, n) with n the number of waits so far. A Crash
    ends the run where it waits."""
    seen: list = []

    def sleep(seconds: float) -> None:
        seen.append(p.progress())
        acts(p, len(seen))
        world.sleep(seconds)
    p = Phone(world.deps, sleep=sleep, monotonic=world.clock)
    return p, seen


def test_a_numbered_name_stops_before_the_move_and_says_which_name_it_got(world):
    world.ts_status = [NUMBERED_NAME]
    holders: list = []

    def act(p, n):
        holders.append(world.deps.runs.holder())
        raise Crash("the window closed")
    p, seen = waiting_phone(world, act)
    with pytest.raises(Crash):
        p.run_on()
    assert (seen[0]["phase"], seen[0]["device"]) == ("name_taken", "steward-1")
    assert read_install(world.state).phone.address is None
    assert world.steward_recreated == 0 and world.address_writes() == 0
    assert holders == [None]                                   # waiting on the person, the claim let go


def test_check_again_goes_on_once_the_name_is_steward(world):
    world.ts_status = [NUMBERED_NAME] * 3 + [RUNNING_READY]
    p, seen = waiting_phone(world, lambda p, n: None)
    p.run_on()
    assert {s["phase"] for s in seen} == {"name_taken"} and len(seen) == 3
    assert (p.progress()["phase"], p.progress()["device"]) == ("on", "steward")
    assert read_install(world.state).phone.address == ADDRESS


def test_check_again_stays_while_the_name_is_numbered(world):
    world.ts_status = [NUMBERED_NAME]
    p, seen = waiting_phone(world, lambda p, n: p.recheck() if n < 40 else (_ for _ in ()).throw(Crash("closed")))
    with pytest.raises(Crash):
        p.run_on()
    assert len(seen) == 40 and {s["phase"] for s in seen} == {"name_taken"}
    assert read_install(world.state).phone.address is None and world.steward_recreated == 0


def test_use_this_name_moves_to_the_numbered_address(world):
    world.ts_status = [NUMBERED_NAME]
    p, seen = waiting_phone(world, lambda p, n: p.use_name() if n == 2 else None)
    p.run_on()
    assert [s["phase"] for s in seen] == ["name_taken", "name_taken"]
    assert read_install(world.state).phone.address == NUMBERED_URL
    assert p.progress()["phase"] == "on" and world.steward_recreated == 1


@pytest.mark.parametrize("name", ["steward.tail1234.ts.net", "stewardess.tail1234.ts.net", "my-steward-1.tail1234.ts.net",
                                  "steward-1234.tail1234.ts.net"])
def test_only_a_numbered_steward_counts_as_taken(world, name):
    world.ts_status = [tailscale_status(name=name)]
    p, seen = waiting_phone(world, lambda p, n: None)
    p.run_on()
    assert not seen and read_install(world.state).phone.address == "https://" + name


def test_numbered_is_one_to_three_digits():
    assert NUMBERED.fullmatch("steward-1") and NUMBERED.fullmatch("steward-123")
    assert not NUMBERED.fullmatch("steward-1234") and not NUMBERED.fullmatch("steward-")
    assert not NUMBERED.fullmatch("steward")


def test_an_install_already_at_a_numbered_address_is_not_asked_again(world):
    world.ts_status = [NUMBERED_NAME]
    p, seen = waiting_phone(world, lambda p, n: p.use_name() if n == 1 else None)
    p.run_on()
    seen.clear()
    p.run_on()                                  # a later run resumes on the record's address and never asks
    assert not seen and read_install(world.state).phone.address == NUMBERED_URL and p.progress()["phase"] == "on"


def test_use_name_in_any_other_phase_is_refused(world):
    with pytest.raises(NotReported):
        phone(world).use_name()
    r = world.client.post("/api/phone/use-name", json={}, headers=world.write_headers)
    assert (r.status_code, r.json()) == (409, {"error": "not_reported"})
    turned_on(world)
    r = world.client.post("/api/phone/use-name", headers=world.write_headers)
    assert (r.status_code, r.json()) == (409, {"error": "not_reported"})


def test_use_name_route_goes_on_with_the_numbered_name(world):
    world.ts_status = [NUMBERED_NAME]
    app_phone = world.client.app.state.phone
    assert world.client.post("/api/phone/on", headers=world.write_headers).status_code == 202
    wait_until(lambda: world.client.get("/api/phone").json()["phase"] == "name_taken", "the run to wait on the name")
    assert world.client.get("/api/phone").json()["device"] == "steward-1"
    assert world.client.post("/api/phone/use-name", json={}, headers=world.write_headers).status_code == 202
    wait_until(lambda: not app_phone.running, "the move to finish")
    assert world.client.get("/api/phone").json()["address"] == NUMBERED_URL


def test_the_sign_out_date_is_kept_and_told_to_steward_when_it_changes(world):
    can_be_told(world)
    world.ts_status = [tailscale_status(key_expiry="2027-05-20T08:00:00Z")]
    p = phone(world)
    p.run_on()
    assert json.loads((world.state / EXPIRY_FILE).read_text()) == {"expires": "2027-05-20"}
    assert len(notices(world)) == 1 and '"phone_expires":"2027-05-20"' in notices(world)[0]["env"][0]
    assert p.progress()["key_expiry"] == "2027-05-20"
    p.progress()
    assert len(notices(world)) == 1                                  # unchanged: nothing more is sent
    world.ts_status = [tailscale_status(key_expiry="2027-06-01T08:00:00Z")]
    assert p.progress()["key_expiry"] == "2027-06-01"
    assert kept(world) == "2027-06-01" and len(notices(world)) == 2


def test_a_failed_turn_on_after_sign_in_clears_the_date_and_tells_steward(world):
    can_be_told(world)
    signed_in = tailscale_status(https=False, key_expiry="2027-05-20T08:00:00Z").encode()
    asked = []

    def hook(cid, cmd):
        if cmd is not ExecCmd.TS_STATUS:
            return None
        asked.append(1)
        return (0, signed_in, b"") if len(asked) == 1 else (1, b"", b"no tailscaled")
    world.docker.exec_hook = hook
    p = phone(world)
    p.run_on()
    assert (p.progress()["phase"], p.progress()["error"]) == ("off", "no_status")
    assert json.loads((world.state / EXPIRY_FILE).read_text()) == {"expires": None} and kept(world) is None
    assert '"phone_expires":null' in notices(world)[-1]["env"][0]
    world.docker.exec_hook = None
    world.ts_status = [tailscale_status(key_expiry="2027-05-20T08:00:00Z")]
    p.run_on()
    assert kept(world) == "2027-05-20" and '"phone_expires":"2027-05-20"' in notices(world)[-1]["env"][0]


def test_a_status_that_is_not_signed_in_never_changes_the_date(world):
    can_be_told(world)
    world.ts_status = [tailscale_status(key_expiry="2027-05-20T08:00:00Z")]
    p = phone(world)
    p.run_on()
    world.ts_status = [NEEDS_LOGIN]
    assert p.progress()["phase"] == "sign_in"
    assert kept(world) == "2027-05-20"


def test_turning_phone_access_off_clears_the_date(world):
    can_be_told(world)
    world.ts_status = [tailscale_status(key_expiry="2027-05-20T08:00:00Z")]
    p = phone(world)
    p.run_on()
    p.run_off()
    assert json.loads((world.state / EXPIRY_FILE).read_text()) == {"expires": None} and kept(world) is None
    assert '"phone_expires":null' in notices(world)[-1]["env"][0]
    assert (p.progress()["key_expiry"], p.progress()["device"]) == (None, None)


@pytest.mark.parametrize("raw", [b"", b"{", b'{"expires": 5}', b'{"expires": "tomorrow"}', b'{"expires": "2027-13-45"}',
                                 b'{"expires": "2027-05-20<b>"}', b"[]"])
def test_a_kept_date_that_is_not_a_date_is_none(tmp_path, raw):
    (tmp_path / EXPIRY_FILE).write_bytes(raw)
    assert kept_expiry(tmp_path) is None
    assert kept_expiry(tmp_path / "none") is None
