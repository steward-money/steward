"""Ask from the setup window (simple install 6): the gateway of the install's own release resolved, pulled by digest,
cosign-checked and started beside Steward with one restart, then read from the gateway itself; and turned off again
with its key, pairing, models, volumes and containers kept. Docker, compose, ghcr.io and cosign are the fakes in
tests/manager_fakes.py; the gateway's answers are scripted on them."""
import contextlib
import json
import logging
from dataclasses import replace

import httpx2
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from steward_manager import adopt
from steward_manager.ask import Ask
from steward_manager.engine import ExecCmd
from steward_manager.paces import NAMES_MEMORY_GB
from steward_manager.project import GATEWAY_VOLUMES, AskSetting, read_install, write_install, write_project
from steward_manager.start import HEALTH_WAIT_S
from tests.manager_fakes import GATEWAY_ID, GIB, OLLAMA_ID, AskWorld, Crash, FakeRegistry, World
from tests.waiting import wait_until

GW_DIGEST = FakeRegistry().index_digest("steward-gateway", "0.2.0")
GW_PULL = "pull:ghcr.io/steward-money/steward-gateway@" + GW_DIGEST
KEY = "test-key-" + "A1b2" * 12
DOWNLOAD = ["resolve:steward-gateway:0.2.0", GW_PULL, "verify:steward-gateway:v0.2.0"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = AskWorld(tmp_path)
    w.record_ask(monkeypatch)
    yield w
    w.docker.close()


@pytest.fixture
def world_factory(tmp_path_factory, monkeypatch):
    made = []

    def make() -> AskWorld:
        w = AskWorld(tmp_path_factory.mktemp("world"))
        w.record_ask(monkeypatch)
        made.append(w)
        return w
    yield make
    for w in made:
        w.docker.close()


def ask(world, seen: list | None = None) -> Ask:
    """An Ask on the world's clock. With `seen`, what the screen would read is kept at each wait."""
    def sleep(seconds: float) -> None:
        if seen is not None:
            seen.append(a.progress())
        world.sleep(seconds)
    a = Ask(world.deps, sleep=sleep, monotonic=world.clock)
    return a


def turned_on(world) -> Ask:
    a = ask(world)
    a.run_on()
    assert a.progress()["phase"] == "key"
    world.calls.clear()
    world.effects.clear()
    return a


def env_text(world) -> str:
    return (world.state / "steward" / ".env").read_text()


# Turning it on

def test_adding_ask_downloads_checks_and_starts_the_gateway_with_one_restart(world):
    a = Ask(world.deps, sleep=world.sleep, monotonic=world.clock)
    a.run_on()
    assert world.calls == [*DOWNLOAD, "write_project:ask", "up", "health"]
    assert world.steward_recreated == 1 and world.compose_profiles() == "gateway"
    got = a.progress()
    assert (got["phase"], got["error"], got["key"], got["paired"], got["kept"]) == ("key", None, False, False, False)
    install = read_install(world.state)
    assert install.others == {"gateway": GW_DIGEST} and install.ask == AskSetting(True, None, "2026-11-25T09:30:00Z")
    assert "STEWARD_GATEWAY_URL=http://gateway:8430\n" in env_text(world)
    override = json.loads((world.state / "steward" / "compose.manager.yml").read_text())["services"]
    assert override["gateway"]["image"] == "ghcr.io/steward-money/steward-gateway@" + GW_DIGEST


def test_the_record_turns_the_profile_on_before_compose_starts_the_gateway(world):
    ask(world).run_on()
    first_up = world.effects.index("up")
    assert world.effects[:first_up] == [*DOWNLOAD, "write_install", "write_project:ask"]
    assert world.gateway()["State"] == "running"


def test_the_screen_follows_the_download_the_check_and_the_start(world, monkeypatch):
    seen: list = []
    a = ask(world, seen)
    real_pull = world.deps.engine.pull

    def pull(repo, digest, on_progress):
        on_progress(100, 300)
        seen.append(a.progress())
        real_pull(repo, digest, on_progress)
    monkeypatch.setattr(world.deps.engine, "pull", pull)
    real_verify = world.deps.verify

    def verify(*args):
        seen.append(a.progress())
        real_verify(*args)
    world.deps.verify = verify
    world.exec_answers[ExecCmd.HEALTH] = (1, b"", b"Connection refused")
    world.docker.exec_hook = lambda _id, cmd: (0, b"") if cmd is ExecCmd.HEALTH and len(seen) > 2 else None
    a.run_on()
    assert [s["phase"] for s in seen] == ["downloading", "checking", "starting"]
    assert seen[0]["download"] == [100, 300]
    assert a.progress()["phase"] == "key"


def test_the_gateway_is_the_installs_release_not_the_windows(world):
    world.deps.release_tag = "v0.3.0"
    ask(world).run_on()
    assert world.calls[:3] == DOWNLOAD
    assert [(tag, image.rsplit("/", 1)[1]) for image, _, tag in world.verified] == [("v0.2.0", "steward-gateway")]


def test_a_gateway_that_isnt_signed_is_removed_and_nothing_starts(world):
    world.verify_ok = False
    before = world.state_text()
    a = ask(world)
    a.run_on()
    assert (a.progress()["phase"], a.progress()["error"]) == ("off", "not_signed")
    assert world.calls == [*DOWNLOAD, "remove_image:ghcr.io/steward-money/steward-gateway"]
    assert world.removed_images == ["ghcr.io/steward-money/steward-gateway@" + GW_DIGEST]
    assert world.state_text() == before and world.gateway() is None


def test_too_little_memory_downloads_nothing(world):
    world.docker.info["MemTotal"] = 4 * GIB
    before = world.state_text()
    a = ask(world)
    a.run_on()
    assert (a.progress()["phase"], a.progress()["error"]) == ("off", "needs_memory")
    assert world.calls == [] and world.registry.requests == [] and world.state_text() == before
    world.docker.info["MemTotal"] = NAMES_MEMORY_GB * GIB
    a.run_on()
    assert a.progress()["phase"] == "key"


def test_too_little_memory_says_how_much_docker_has(world):
    world.docker.info |= {"MemTotal": int(3.84 * GIB), "KernelVersion": "5.15.167.4-microsoft-standard-WSL2",
                          "OperatingSystem": "Docker Desktop"}
    a = ask(world)
    a.run_on()
    p = a.progress()
    assert (p["error"], p["memory_gb"], p["host"]) == ("needs_memory", 3.8, "windows")


@pytest.mark.parametrize("how", ["registry", "pull"])
def test_offline_writes_nothing(world, how):
    if how == "registry":
        world.offline = True
    else:
        world.docker.pull_lines = [{"error": "Get https://ghcr.io/v2/: dial tcp: no route to host"}]
    before = world.state_text()
    a = ask(world)
    a.run_on()
    assert (a.progress()["phase"], a.progress()["error"]) == ("off", "offline")
    assert world.calls == DOWNLOAD[:1 if how == "registry" else 2] and world.state_text() == before
    assert world.compose.calls == []


def test_steward_not_answering_puts_ask_off_again(world):
    world.exec_answers[ExecCmd.HEALTH] = (1, b"", b"Connection refused")
    a = ask(world)
    a.run_on()
    assert (a.progress()["phase"], a.progress()["error"]) == ("off", "no_answer")
    assert world.calls[:6] == [*DOWNLOAD, "write_project:ask", "up", "health"]
    assert world.calls[-3:] == ["stop_service", "write_project:off", "up"]
    assert world.clock.now >= 1000 + HEALTH_WAIT_S
    install = read_install(world.state)
    assert install.ask.on is False and install.others == {"gateway": GW_DIGEST}
    assert "STEWARD_GATEWAY_URL" not in env_text(world) and world.compose_profiles() == ""
    assert world.gateway()["State"] == "exited"
    assert a.progress()["kept"] is True


def test_trying_again_after_no_answer_downloads_nothing(world):
    world.exec_answers[ExecCmd.HEALTH] = (1, b"", b"Connection refused")
    a = ask(world)
    a.run_on()
    world.exec_answers.pop(ExecCmd.HEALTH)
    world.calls.clear()
    a.run_on()
    assert world.calls == ["write_project:ask", "up", "health"] and a.progress()["phase"] == "key"


def test_compose_failing_puts_ask_off_again(world):
    world.compose.fail_up_with("Error response from daemon: no space left on device")
    a = ask(world)
    a.run_on()
    assert (a.progress()["phase"], a.progress()["error"]) == ("off", "compose")
    install = read_install(world.state)
    assert install.ask.on is False and "STEWARD_GATEWAY_URL" not in env_text(world)
    assert "no space" not in json.dumps(a.progress())


def test_an_adopted_install_keeps_its_own_gateway(tmp_path):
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
        a = Ask(w.deps, sleep=w.sleep, monotonic=w.clock)
        a.run_on()
        assert (a.progress()["phase"], a.progress()["error"]) == ("off", "not_own")
        assert w.registry.requests == [] and "pull" not in w.calls and w.compose.calls == []
        assert sorted(p.relative_to(w.state) for p in w.state.rglob("*")) == before
        assert w.client.get("/api/state").json()["ask"] == {"on": False, "kept": False, "ready": False}
    finally:
        w.docker.close()


# Where Ask is: the gateway itself says

def _ask_on_record(world, ollama=None) -> None:
    install = read_install(world.state)
    setting = AskSetting(True, ollama, "2026-11-25T09:30:00Z")
    others = {"gateway": GW_DIGEST}
    write_project(world.state, world.deps.shipped_dir, install.release_tag, install.steward_digest, others=others,
                  ask=setting)
    write_install(world.state, replace(install, others=others, ask=setting))


@pytest.mark.parametrize("gateway, status, phase", [
    (None, None, "starting"), (("exited", None), None, "starting"), (("running", "starting"), None, "name_check"),
    (("running", "healthy"), {"key": False, "paired": False}, "key"),
    (("running", "healthy"), {"key": True, "paired": False}, "pair"),
    (("running", "healthy"), {"key": True, "paired": True}, "on"),
    (("running", None), {"key": True, "paired": True}, "on"),
    (("running", "healthy"), "not json", "name_check"),
    (("running", "healthy"), {"key": "yes", "paired": True}, "name_check"),
    (("running", "healthy"), {"paired": True}, "name_check"),
    (("running", "healthy"), [True, True], "name_check")])
def test_where_ask_is_comes_from_the_gateway_itself(world, gateway, status, phase):
    _ask_on_record(world)
    world.docker.containers = [c for c in world.docker.containers if c["Id"] != GATEWAY_ID]
    if gateway is not None:
        world.docker.add_gateway(*gateway)
    if status is not None:
        line = status if isinstance(status, str) else json.dumps(status)
        world.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, line + "\n")
    got = ask(world).progress()
    assert (got["phase"], got["error"], got["kept"]) == (phase, None, False)
    assert (got["code"], got["code_seconds"], got["key_note"]) == (None, None, None)
    if phase in ("key", "pair", "on"):
        assert (got["key"], got["paired"]) == (status["key"], status["paired"])
    else:
        assert (got["key"], got["paired"]) == (False, False)


def test_a_status_that_fails_keeps_the_name_check(world):
    _ask_on_record(world)
    world.docker.add_gateway()
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = (1, '{"key": true, "paired": true}\n')
    assert ask(world).progress()["phase"] == "name_check"
    world.docker.fail_on("POST", f"/containers/{GATEWAY_ID}/exec", 500, "busy")
    assert ask(world).progress()["phase"] == "name_check"


def test_with_ask_never_on_it_is_off_and_nothing_is_asked(world):
    got = ask(world).progress()
    assert (got["phase"], got["kept"], got["download"]) == ("off", False, [0, 0])
    assert world.docker.execs == []


# Turning it off, and on again

def test_turning_off_stops_the_gateway_keeps_everything_and_restarts_steward_once(world):
    a = turned_on(world)
    volumes = sorted(v["Name"] for v in world.docker.volumes)
    recreated = world.steward_recreated
    a.run_off()
    assert world.calls == ["stop_service", "write_project:off", "up", "health"]
    assert world.compose.profiles[-2:] == [("stop_service", ("gateway",)), ("up", ())]
    assert world.steward_recreated == recreated + 1 and world.compose_profiles() == ""
    assert "STEWARD_GATEWAY_URL" not in env_text(world)
    assert world.gateway()["State"] == "exited" and world.docker.removed_containers == []
    assert sorted(v["Name"] for v in world.docker.volumes) == volumes and set(GATEWAY_VOLUMES[:3]) <= set(volumes)
    install = read_install(world.state)
    assert install.ask.on is False and install.others == {"gateway": GW_DIGEST}
    got = a.progress()
    assert (got["phase"], got["error"], got["kept"]) == ("off", None, True)
    assert world.client.get("/api/state").json()["ask"] == {"on": False, "kept": True, "ready": False}


def test_turning_off_stops_ollama_on_its_card_too(world):
    _ask_on_record(world, "docker")
    world.steward_up()
    assert next(c for c in world.docker.containers if c["Id"] == OLLAMA_ID)["State"] == "running"
    world.calls.clear()
    ask(world).run_off()
    assert world.compose.profiles[-3:] == [("stop_service", ("ollama-gpu",)), ("stop_service", ("gateway",)),
                                           ("up", ())]
    assert read_install(world.state).ask == AskSetting(False, "docker", "2026-11-25T09:30:00Z")
    assert next(c for c in world.docker.containers if c["Id"] == OLLAMA_ID)["State"] == "exited"


def test_a_stop_that_fails_leaves_ask_shown_on(world):
    a = turned_on(world)
    world.compose.failures["stop_service"] = "Error response from daemon: busy"
    a.run_off()
    got = a.progress()
    assert (got["phase"], got["error"]) == ("key", "compose")
    assert read_install(world.state).ask.on is True and "STEWARD_GATEWAY_URL" in env_text(world)


def test_turning_on_again_needs_no_download_key_or_code(world):
    a = turned_on(world)
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, json.dumps({"key": True, "paired": True}) + "\n")
    a.run_off()
    world.calls.clear()
    a.run_on()
    assert world.calls == ["write_project:ask", "up", "health"] and a.progress()["phase"] == "on"
    assert read_install(world.state).ask.on is True and world.gateway()["State"] == "running"


@pytest.mark.parametrize("kept", [False, True])
def test_turning_on_starts_where_the_run_does_so_no_step_reads_done_early(world, kept):
    """C3: the first turn-on shows the download first, not "starting" with the download and the check behind it; a
    turn-on with the gateway's image kept starts there. The answer to Add Ask says the phase."""
    if kept:
        turned_on(world).run_off()
    gate = __import__("threading").Event()
    real_resolve, real_health = world.deps.registry.resolve, world.docker.exec_hook

    def resolve(*args):
        assert gate.wait(20)
        return real_resolve(*args)
    world.deps.registry.resolve = resolve
    world.docker.exec_hook = lambda cid, cmd: (gate.wait(20), None)[1] if cmd is ExecCmd.HEALTH else None
    r = world.client.post("/api/ask/on", headers=world.write_headers)
    assert (r.status_code, r.json()) == (202, {"phase": "starting" if kept else "downloading"})
    assert world.client.get("/api/ask").json()["phase"] == ("starting" if kept else "downloading")
    gate.set()
    wait_until(lambda: not world.client.app.state.ask.running, "the run to finish")
    world.docker.exec_hook = real_health


def test_the_off_sheet_and_guide_say_when_on_again_downloads(world):
    """C4: an update taken while Ask is off drops the gateway's pin, and Docker may remove the gateway, so the next
    turn-on downloads it then; both are said, as this module's docstring says them."""
    from pathlib import Path
    copy = (Path(__file__).resolve().parents[1] / "web/src/manager/copy.ts").read_text()
    guide = (Path(__file__).resolve().parents[1] / "docs/guides/gateway.md").read_text()
    for text in (copy, guide):
        assert "needs nothing" not in text and "needs no key, code or download" not in text
        assert "downloads only after an update" not in " ".join(text.split())
    said = "downloads the gateway again only after an update, or if Docker removed it"
    assert said in copy and said in " ".join(guide.split())


def test_turning_on_again_offline_with_the_image_kept_but_its_container_gone_downloads_nothing(world):
    """Docker removed the gateway's container (not its image) while Ask was off: the image itself is asked after, by
    a container created from it and never started, so nothing is pulled and no connection is needed."""
    turned_on(world).run_off()
    world.docker.containers = [c for c in world.docker.containers if c["Id"] != GATEWAY_ID]
    world.offline = True
    world.calls.clear()
    a = ask(world)
    a.run_on()
    assert a.progress()["phase"] == "key" and a.progress()["error"] is None
    assert not [c for c in world.calls if c.startswith(("pull:", "resolve:", "verify:"))]


def test_a_kept_pin_whose_image_is_gone_is_downloaded_and_checked_again_by_digest(world):
    """C5: Docker pruned the gateway's container and image while Ask was off; the pin is pulled by its digest and
    checked against the install's release before `up`, which never pulls."""
    turned_on(world).run_off()
    world.docker.containers = [c for c in world.docker.containers if c["Id"] != GATEWAY_ID]
    world.docker.images.discard("ghcr.io/steward-money/steward-gateway@" + GW_DIGEST)
    world.calls.clear()
    a = ask(world)
    a.run_on()
    assert world.calls[:2] == [GW_PULL, "verify:steward-gateway:v0.2.0"]
    assert "resolve:steward-gateway:0.2.0" not in world.calls
    assert a.progress()["phase"] == "key" and read_install(world.state).others["gateway"] == GW_DIGEST


def test_a_kept_pin_whose_image_is_gone_and_fails_its_check_starts_nothing(world):
    turned_on(world).run_off()
    world.docker.containers = [c for c in world.docker.containers if c["Id"] != GATEWAY_ID]
    world.docker.images.discard("ghcr.io/steward-money/steward-gateway@" + GW_DIGEST)
    world.calls.clear()
    world.verify_ok = False
    a = ask(world)
    a.run_on()
    assert "up" not in world.calls and a.progress()["error"] == "not_signed"
    assert world.removed_images == ["ghcr.io/steward-money/steward-gateway@" + GW_DIGEST]


def test_turning_on_again_keeps_where_ollama_runs(world):
    _ask_on_record(world, "app")
    ask(world).run_off()
    ask(world).run_on()
    assert read_install(world.state).ask.ollama == "app"
    override = json.loads((world.state / "steward" / "compose.manager.yml").read_text())["services"]
    assert override["gateway"]["environment"] == {"STEWARD_GATEWAY_OLLAMA": "app"}


# One thing at a time

def test_a_second_turn_on_while_one_runs_does_nothing(world):
    holding = []

    def sleep(seconds):
        if not holding:
            holding.append(True)
            a.turn_on()             # the run is going: this starts nothing
            assert a.running
        world.sleep(seconds)
    world.exec_answers[ExecCmd.HEALTH] = (1, b"", b"Connection refused")
    world.docker.exec_hook = lambda _id, cmd: (0, b"") if cmd is ExecCmd.HEALTH and holding else None
    a = Ask(world.deps, sleep=sleep, monotonic=world.clock)
    a.run_on()
    assert world.calls.count("write_project:ask") == 1 and not a.running


def test_ask_and_an_update_a_restore_or_a_phone_run_never_overlap(world):
    app = world.client.app
    for path in ("/api/ask/on", "/api/ask/off"):
        for who in ("update", "restore", "phone"):
            with world.deps.runs.take(who):
                r = world.client.post(path, headers=world.write_headers)
                assert (r.status_code, r.json()) == (409, {"error": "busy", "who": who}), (path, who)
    assert world.calls == [] and not app.state.ask.running
    with world.deps.runs.take("ask"):
        for path, body in (("/api/update", {"version": "0.3.0"}), ("/api/restore", {"stamp": "20261120-030000"}),
                           ("/api/phone/on", None), ("/api/phone/check", None), ("/api/phone/off", None),
                           ("/api/phone/move", {"name": "steward.tail1234.ts.net"})):
            r = world.client.post(path, json=body, headers=world.write_headers)
            assert (path, r.status_code, r.json()) == (path, 409, {"error": "busy", "who": "ask"})
    assert world.calls == [] and not app.state.phone.running


def test_ask_waits_for_an_unfinished_update_or_restore(world):
    from steward_manager.restore_flow import RESTORE_FILE
    (world.state / RESTORE_FILE).write_text(json.dumps(
        {"kind": "stamp", "id": "20261120-030000", "phase": "restoring", "kept": None}))
    r = world.client.post("/api/ask/on", headers=world.write_headers)
    assert (r.status_code, r.json()) == (409, {"error": "unfinished", "who": "restore"})


# Cut off at any step

@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(cut=st.integers(min_value=0, max_value=10))
def test_closing_the_window_at_any_step_resumes(world_factory, cut):
    w = world_factory()
    w.crash_on_side_effect(cut)
    with contextlib.suppress(Crash):
        Ask(w.deps, sleep=w.sleep, monotonic=w.clock).run_on()
    w.stop_crashing()
    assert w.existing().foreign == ()
    Ask(w.deps, sleep=w.sleep, monotonic=w.clock).run_on()
    assert Ask(w.deps).progress()["phase"] == "key" and w.steward_recreated <= 2
    assert read_install(w.state).ask.on is True and "STEWARD_GATEWAY_URL=http://gateway:8430\n" in env_text(w)


def test_cut_offs_reach_the_end(world):
    """The property above cuts within the first 11 side effects: they reach the `up`."""
    ask(world).run_on()
    assert len(world.effects) <= 10 and world.effects[-1] == "up"


# What it says, and to whom

def test_nothing_about_ask_reaches_a_log(world, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    status = json.dumps({"key": True, "paired": False, "pair_waiting": True, "secret_word": "plover"})
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, status + "\n")
    world.docker.pull_lines = [{"error": "denied plover"}]
    a = ask(world)
    a.run_on()
    world.docker.pull_lines = [{"status": "Pull complete"}]
    a.run_on()
    a.progress()
    a.run_off()
    world.client.post("/api/ask/on", headers=world.write_headers)
    wait_until(lambda: not world.client.app.state.ask.running, "the window's run to finish")
    assert world.client.get("/api/ask").json()["phase"] == "pair"
    out = capsys.readouterr()
    logged = out.out + out.err + "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("steward"))
    assert "plover" not in logged and "pair_waiting" not in logged and logged.strip() == ""


def test_the_ask_routes(world):
    assert world.client.get("/api/ask").json()["phase"] == "off"
    assert world.client.get("/api/state").json()["ask"] == {"on": False, "kept": False, "ready": False}
    assert world.client.post("/api/ask/on", headers=world.write_headers).status_code == 202
    app_ask = world.client.app.state.ask
    wait_until(lambda: not app_ask.running, "Ask to turn on")
    got = world.client.get("/api/ask").json()
    assert set(got) == {"phase", "error", "download", "kept", "key", "paired", "code", "code_seconds", "key_note",
                       "memory_gb", "host"}
    assert got["phase"] == "key"
    assert world.client.get("/api/state").json()["ask"] == {"on": True, "kept": False, "ready": False}
    assert world.client.post("/api/ask/off", json={}, headers=world.write_headers).status_code == 202
    wait_until(lambda: world.client.get("/api/ask").json()["phase"] == "off" and not app_ask.running,
               "Ask to turn off")
    assert world.client.get("/api/state").json()["ask"] == {"on": False, "kept": True, "ready": False}


def test_the_state_says_ask_without_docker(world):
    turned_on(world)
    world.docker_down = True
    assert world.client.get("/api/state").json()["ask"] == {"on": True, "kept": False, "ready": False}


@pytest.mark.parametrize("status, ready", [
    ({"key": False, "paired": False}, False), ({"key": True, "paired": False}, False),
    ({"key": True, "paired": True}, True)])
def test_the_state_says_ask_is_ready_only_once_the_gateway_has_a_key_and_is_paired(world, status, ready):
    """The record turns Ask on at the start of its run, so Installed says Ask is on, and smokes, only once the gateway
    says it has a key and is paired; before then the row opens Ask on the step that is next."""
    turned_on(world)
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, json.dumps(status) + "\n")
    assert world.client.get("/api/state").json()["ask"] == {"on": True, "kept": False, "ready": ready}


def test_the_state_says_ask_is_not_ready_while_the_gateway_is_stopped_or_its_status_cant_be_read(world):
    turned_on(world)
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, "not json\n")
    assert world.client.get("/api/state").json()["ask"]["ready"] is False
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, json.dumps({"key": True, "paired": True}) + "\n")
    world.gateway()["State"] = "exited"
    assert world.client.get("/api/state").json()["ask"]["ready"] is False


@pytest.mark.parametrize("path", ["/api/ask/on", "/api/ask/off"])
@pytest.mark.parametrize("body", [{"key": KEY}, {"api_key": KEY}, {"ollama": "docker"}, [KEY], KEY])
def test_no_ask_route_takes_a_body(world, path, body):
    r = world.client.post(path, json=body, headers=world.write_headers)
    assert (r.status_code, r.json()) == (422, {"error": "bad_body"})
    assert world.calls == [] and KEY not in world.state_text()


def test_the_ask_routes_need_the_windows_token(world):
    for path in ("/api/ask/on", "/api/ask/off"):
        assert world.client.post(path, headers={"X-Steward-Setup-Token": "x" * 43}).status_code in (401, 403)
    assert world.calls == []


# Project 8: a full disk and a signature that couldn't be checked

def test_a_gateway_download_that_runs_out_of_disk_says_so_and_not_offline(world):
    world.docker.full_disk()
    before = world.state_text()
    a = ask(world)
    a.run_on()
    assert (a.progress()["phase"], a.progress()["error"]) == ("off", "disk_full")
    assert world.calls == DOWNLOAD[:2] and world.state_text() == before and world.compose.calls == []


def test_a_gateway_whose_signature_couldnt_be_checked_is_removed_and_nothing_starts(world):
    world.verify_ok = False
    world.registry.answer_with(httpx2.Response(503), on="/tags/list")
    before = world.state_text()
    a = ask(world)
    a.run_on()
    assert (a.progress()["phase"], a.progress()["error"]) == ("off", "unchecked")
    assert world.calls == [*DOWNLOAD, "remove_image:ghcr.io/steward-money/steward-gateway"]
    assert world.removed_images == ["ghcr.io/steward-money/steward-gateway@" + GW_DIGEST]
    assert world.state_text() == before and world.gateway() is None and world.compose.calls == []
