"""The pairing code in the setup window (simple install 6): the gateway's `pair --json` asked for a code, the code held
in the manager's memory only with its ten minutes, shown in `GET /api/ask` alone for a person to read and type into
Steward. It goes when the gateway says it is paired, when the gateway says no pairing is waiting (ten minutes, or five
wrong tries), and when Ask is turned off. Docker and the gateway's answers are the fakes in tests/manager_fakes.py."""
import json
import logging

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from steward_manager.ask import CODE_RE, CODE_S, Ask
from steward_manager.engine import ExecCmd
from tests.manager_fakes import GATEWAY_ID, AskWorld
from tests.waiting import wait_until

CODE = "K7M-4QX"
OTHER_CODE = "ABC-DEF"
PAIR = ExecCmd.GW_PAIR
NOT_READY = {"error": "not_ready"}
BAD_ANSWER = {"error": "bad_answer"}


def gateway_says(w: AskWorld, *, key: bool = True, paired: bool = False, pair_waiting: bool = True) -> None:
    w.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, json.dumps({
        "key": key, "paired": paired, "pair_waiting": pair_waiting,
        "ollama": {"where": "docker", "answering": False, "models": {"sorting": False, "scans": False}}}) + "\n")


def pair_answers(w: AskWorld, line: str, code: int = 0) -> None:
    w.docker.gateway_answers[PAIR] = (code, line)


def post_code(w: AskWorld, **kw):
    return w.client.post("/api/ask/code", headers=w.write_headers, **kw)


def shown(w: AskWorld) -> dict:
    return w.client.get("/api/ask").json()


def _on(w: AskWorld) -> AskWorld:
    """Ask turned on, the key given and the gateway waiting to be paired; nothing recorded yet."""
    Ask(w.deps, sleep=w.sleep, monotonic=w.clock).run_on()
    gateway_says(w)
    w.docker.execs.clear()
    w.calls.clear()
    return w


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = AskWorld(tmp_path)
    w.record_ask(monkeypatch)
    yield _on(w)
    w.docker.close()


@pytest.fixture
def off_world(tmp_path, monkeypatch):
    w = AskWorld(tmp_path)
    w.record_ask(monkeypatch)
    yield w
    w.docker.close()


def clocked(w: AskWorld) -> Ask:
    """An Ask on the world's clock, so ten minutes pass in no time."""
    return Ask(w.deps, sleep=w.sleep, monotonic=w.clock)


def get_code(w: AskWorld) -> None:
    assert post_code(w).status_code == 200
    w.code_at = len(w.docker.execs)


# The code, shown

def test_the_window_shows_the_gateways_code_and_how_long_it_lasts(world):
    r = post_code(world)
    assert (r.status_code, r.json()) == (200, {})
    p = shown(world)
    assert (p["phase"], p["code"]) == ("pair", CODE) and 590 <= p["code_seconds"] <= 600
    assert isinstance(p["code_seconds"], int) and "code_gone" not in p
    (asked,) = [e for e in world.docker.execs if e["cmd"] is PAIR]
    assert asked["container"] == GATEWAY_ID and asked["env"] == []


def test_the_seconds_count_down_on_the_managers_clock(world):
    a = clocked(world)
    a.new_code()
    assert (a.progress()["code"], a.progress()["code_seconds"]) == (CODE, CODE_S)
    world.clock.now += 61.5
    assert a.progress()["code_seconds"] == 539
    world.clock.now += CODE_S - 62
    assert (a.progress()["code"], a.progress()["code_seconds"]) == (CODE, 1)


def test_the_code_is_shown_only_in_the_ask_answer(world, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    get_code(world)
    assert shown(world)["code"] == CODE
    others = "".join(world.client.get(path).text for path in ("/api/state", "/api/progress", "/api/machine-check"))
    out = capsys.readouterr()
    assert CODE not in others + caplog.text + out.out + out.err
    assert CODE not in world.state_text() + world.env_text()


def test_the_window_never_hands_the_code_to_steward(world):
    get_code(world)
    for _ in range(3):
        assert shown(world)["code"] == CODE
    assert [e for e in world.docker.execs[world.code_at:] if e["container"] != GATEWAY_ID] == []
    assert CODE not in world.env_text() + world.state_text()
    assert CODE not in json.dumps(world.docker.request_bodies) + json.dumps(world.docker.execs, default=str)


def test_no_answer_holds_a_link_that_carries_the_code(world):
    get_code(world)
    p = shown(world)
    assert [k for k, v in p.items() if CODE in json.dumps(v)] == ["code"] and p["code"] == CODE
    for path in ("/api/state", "/api/progress", "/api/phone"):
        assert CODE not in world.client.get(path).text


# Only a code of the gateway's own shape

@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(code=st.one_of(st.text(max_size=600), st.sampled_from([
    "https://evil.example/K7M-4QX", "K7M4QX", "k7m-4qx", "K7M-4Q0", "<b>K7M-4QX</b>", "K7M-4QX ", " K7M-4QX",
    "K7M-4QX\n", "K7M-4QXA", "KK7M-4QX", "K7M_4QX", "K7M-4QI", "K7M-4QL", "K7M-4Q1", "K7M–4QX", "Ｋ7M-4QX", "",
    CODE, OTHER_CODE])))
def test_a_code_of_another_shape_is_never_shown(world, code):
    pair_answers(world, json.dumps({"code": code, "minutes": 10}) + "\n")
    r = post_code(world)
    p = shown(world)
    if CODE_RE.fullmatch(code):
        assert (r.status_code, r.json()) == (200, {}) and p["code"] == code
    else:
        assert (r.status_code, r.content) == (502, b'{"error":"bad_answer"}')     # nothing of it echoed
        assert (p["code"], p["code_seconds"]) == (None, None)


@pytest.mark.parametrize("answer, exit", [
    ('{"code": "K7M-4QX"}', 0), ('{"code": "K7M-4QX", "minutes": 600}', 0),
    ('{"code": "K7M-4QX", "minutes": 10, "x": 1}', 0), ("[]", 0), ('{"code": "K7M-4QX", "minutes": 10.0}', 0),
    ('{"code": "K7M-4QX", "minutes": "10"}', 0), ('{"code": "K7M-4QX", "minutes": true}', 0),
    ('{"code": ["K7M-4QX"], "minutes": 10}', 0), ('{"code": "K7M-4QX", "minutes": 10}', 1),
    ('{"code": "K7M-4QX", "minutes": 10}\n{"code": "K7M-4QX", "minutes": 10}', 0),
    ("Type this code in Steward: K7M-4QX", 0), ("", 0), ("null", 0)])
def test_an_answer_of_another_shape_gives_no_code(world, answer, exit):
    pair_answers(world, answer + "\n", exit)
    r = post_code(world)
    assert (r.status_code, r.json()) == (502, BAD_ANSWER) and CODE not in r.text
    assert (shown(world)["code"], shown(world)["code_seconds"]) == (None, None)


def test_an_answer_of_another_shape_drops_the_code_held_before(world):
    get_code(world)
    pair_answers(world, '{"code": "K7M-4QX"}\n')
    assert post_code(world).status_code == 502
    assert shown(world)["code"] is None


# When the code goes

def test_the_code_goes_when_paired(world):
    get_code(world)
    gateway_says(world, paired=True, pair_waiting=False)
    p = shown(world)
    assert (p["phase"], p["paired"], p["code"], p["code_seconds"]) == ("on", True, None, None)
    assert "code_gone" not in p
    gateway_says(world, paired=False, pair_waiting=True)     # unpaired later: the old code isn't shown again
    p = shown(world)
    assert (p["phase"], p["code"]) == ("pair", None) and "code_gone" not in p


def test_the_code_goes_after_ten_minutes(world):
    a = clocked(world)
    a.new_code()
    world.clock.now += 601
    p = a.progress()
    assert (p["phase"], p["code"], p["code_seconds"], p["code_gone"]) == ("pair", None, None, True)
    p = a.progress()                       # it stays said until a new code is asked for
    assert (p["code"], p["code_gone"]) == (None, True)
    a.new_code()
    p = a.progress()
    assert (p["code"], p["code_seconds"]) == (CODE, CODE_S) and "code_gone" not in p


def test_ten_minutes_end_the_code_even_while_the_gateway_is_between_answers(world):
    a = clocked(world)
    a.new_code()
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, "not json\n")
    assert (a.progress()["phase"], a.progress()["code"]) == ("name_check", None)
    gateway_says(world)
    assert a.progress()["code"] == CODE                   # a status it couldn't read doesn't end the code
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, "not json\n")
    world.clock.now += 601
    a.progress()
    gateway_says(world)
    p = a.progress()
    assert (p["code"], p["code_gone"]) == (None, True)


def test_five_wrong_tries_in_steward_end_the_code_here_too(world):
    get_code(world)
    gateway_says(world, paired=False, pair_waiting=False)
    p = shown(world)
    assert (p["phase"], p["code"], p["code_seconds"], p["code_gone"]) == ("pair", None, None, True)
    gateway_says(world, paired=False, pair_waiting=True)     # waiting again (pair run at a terminal): not this code
    assert shown(world)["code"] is None


def _code_made_during_a_status_read(w: AskWorld, a: Ask) -> None:
    """The gateway says no pairing waits (as it does until `pair` runs). The first status read, once it has its answer,
    has a code made before it returns: the new code's own reads and its `pair`, then the gateway saying a pairing
    waits. The read still returns what it was told before the code."""
    gateway_says(w, pair_waiting=False)
    fired = []

    def hook(_id, cmd):
        if cmd is not ExecCmd.GW_STATUS or fired:
            return None
        fired.append(cmd)
        stale = w.docker.gateway_answers[ExecCmd.GW_STATUS]
        a.new_code()
        gateway_says(w, pair_waiting=True)
        return stale

    w.docker.exec_hook = hook


def test_a_status_read_from_before_a_code_was_made_doesnt_drop_it(world):
    a = clocked(world)
    _code_made_during_a_status_read(world, a)
    p = a.progress()                       # its status said no pairing waits, but from before the code
    assert (p["phase"], p["code"], p["code_seconds"]) == ("pair", CODE, CODE_S) and "code_gone" not in p
    assert [e["cmd"] for e in world.docker.execs].count(PAIR) == 1
    p = a.progress()
    assert (p["code"], p["code_seconds"]) == (CODE, CODE_S) and "code_gone" not in p
    gateway_says(world, pair_waiting=False)                # a read begun after the code still ends it
    p = a.progress()
    assert (p["code"], p["code_gone"]) == (None, True)


def test_a_status_read_from_before_a_new_code_doesnt_drop_the_new_one(world):
    a = clocked(world)
    a.new_code()
    world.clock.now += 601                  # the first code ran out; the gateway says no pairing waits
    pair_answers(world, json.dumps({"code": OTHER_CODE, "minutes": 10}) + "\n")
    _code_made_during_a_status_read(world, a)
    p = a.progress()
    assert (p["code"], p["code_seconds"]) == (OTHER_CODE, CODE_S) and "code_gone" not in p
    assert a.progress()["code"] == OTHER_CODE


def test_a_status_read_from_before_a_code_doesnt_end_it_when_it_says_paired(world):
    a = clocked(world)
    gateway_says(world, paired=True, pair_waiting=False)
    fired = []

    def hook(_id, cmd):
        if cmd is not ExecCmd.GW_STATUS or fired:
            return None
        fired.append(cmd)
        stale = world.docker.gateway_answers[ExecCmd.GW_STATUS]
        gateway_says(world, pair_waiting=True)             # unpaired, and a code made, while the read was answered
        a.new_code()
        return stale

    world.docker.exec_hook = hook
    p = a.progress()
    assert (p["phase"], p["code"]) == ("on", None) and "code_gone" not in p
    assert a.progress()["code"] == CODE


def test_a_status_without_pair_waiting_shows_no_code(world):
    get_code(world)
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, json.dumps({"key": True, "paired": False}) + "\n")
    p = shown(world)
    assert (p["phase"], p["code"], p["code_gone"]) == ("pair", None, True)


def test_a_new_code_replaces_the_old(world):
    get_code(world)
    pair_answers(world, json.dumps({"code": OTHER_CODE, "minutes": 10}) + "\n")
    assert post_code(world).status_code == 200
    assert shown(world)["code"] == OTHER_CODE
    assert CODE not in json.dumps(shown(world))


def test_turning_ask_off_drops_the_code(world):
    get_code(world)
    a = world.client.app.state.ask
    assert world.client.post("/api/ask/off", headers=world.write_headers).status_code == 202
    wait_until(lambda: shown(world)["phase"] == "off" and not a.running, "Ask to turn off")
    assert shown(world)["code"] is None
    a.run_on()
    p = shown(world)
    assert (p["phase"], p["code"]) == ("pair", None) and "code_gone" not in p


def test_turning_ask_off_drops_the_code_even_with_no_screen_reading_it(world):
    a = clocked(world)
    a.new_code()
    a.run_off()                             # nothing reads progress while it is off
    a.run_on()
    p = a.progress()
    assert (p["phase"], p["code"]) == ("pair", None) and "code_gone" not in p


# When there is no code to get

def test_a_code_before_there_is_a_key_is_refused(world):
    gateway_says(world, key=False, pair_waiting=False)
    r = post_code(world)
    assert (r.status_code, r.json()) == (409, NOT_READY)
    assert [e for e in world.docker.execs if e["cmd"] is PAIR] == []


def test_a_code_once_paired_or_with_ask_off_is_refused(world, off_world):
    gateway_says(world, paired=True)
    for w in (world, off_world):
        r = post_code(w)
        assert (r.status_code, r.json()) == (409, NOT_READY)
        assert [e for e in w.docker.execs if e["cmd"] is PAIR] == []


def test_a_code_with_the_gateway_stopped_is_refused(world):
    world.docker.containers = [c for c in world.docker.containers if c["Id"] != GATEWAY_ID]
    assert (post_code(world).status_code, shown(world)["code"]) == (409, None)


def test_the_code_route_takes_no_body_and_needs_the_windows_token(world):
    r = post_code(world, json={"code": CODE})
    assert (r.status_code, r.json()) == (422, {"error": "bad_body"})
    r = world.client.post("/api/ask/code", headers={"X-Steward-Setup-Token": "x" * 43})
    assert r.status_code == 401
    r = world.client.post("/api/ask/code", headers=world.write_headers | {"Origin": "http://evil.example"})
    assert r.status_code == 403
    assert [e for e in world.docker.execs if e["cmd"] is PAIR] == []
    assert post_code(world, json={}).status_code == 200
