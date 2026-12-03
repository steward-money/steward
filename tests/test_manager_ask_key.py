"""The Claude key from the setup window (simple install 6): one request body in, the gateway's `set-key` standard input
out, in the gateway's container only, then the gateway's own check. A key Anthropic refuses is removed again; one
Anthropic doesn't answer for is kept and said to be unchecked. Docker, compose and the gateway's answers are the fakes
in tests/manager_fakes.py; nothing reaches Anthropic."""
import json
import logging

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from steward_manager.ask import KEY_SHAPE, MAX_KEY_BODY, Ask, key_from_body
from steward_manager.engine import ExecCmd
from tests.manager_fakes import GATEWAY_ID, AskWorld

KEY = "test-key-" + "A1b2" * 12
OTHER_KEY = "test-key-" + "C3d4" * 12
NOT_A_KEY = b'{"error":"bad_key"}'
STATUS = ExecCmd.GW_STATUS


def _key_ready(w: AskWorld) -> AskWorld:
    """Ask turned on and the gateway waiting for a key; nothing recorded yet."""
    a = Ask(w.deps, sleep=w.sleep, monotonic=w.clock)
    a.run_on()
    assert a.progress()["phase"] == "key"
    _forget(w)
    return w


def _forget(w: AskWorld) -> None:
    w.docker.execs.clear()
    w.docker.requests.clear()
    w.docker.raw_requests.clear()
    w.docker.stdin = b""
    w.calls.clear()


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = AskWorld(tmp_path)
    w.record_ask(monkeypatch)
    yield _key_ready(w)
    w.docker.close()


@pytest.fixture
def off_world(tmp_path, monkeypatch):
    w = AskWorld(tmp_path)
    w.record_ask(monkeypatch)
    yield w
    w.docker.close()


def post_key(w: AskWorld, key: str = KEY):
    return w.client.post("/api/ask/key", headers=w.write_headers, json={"key": key})


def cmds(w: AskWorld) -> list:
    """The gateway commands run, the status reads aside."""
    return [e["cmd"] for e in w.docker.execs if e["cmd"] is not STATUS]


def check_says(w: AskWorld, code: int, line: str) -> None:
    w.docker.gateway_answers[ExecCmd.GW_CHECK] = (code, line)


def remove_key(w: AskWorld):
    return w.client.delete("/api/ask/key", headers=w.write_headers)


# Where the key goes

def test_the_key_reaches_only_the_gateways_exec_input(world, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    r = post_key(world)
    assert r.status_code == 200 and r.json() == {"saved": True, "checked": True}
    assert world.docker.stdin == (KEY + "\n").encode()
    (given_,) = [e for e in world.docker.execs if e["cmd"] is ExecCmd.GW_SET_KEY]
    assert given_["container"] == GATEWAY_ID and given_["env"] == []
    assert cmds(world) == [ExecCmd.GW_SET_KEY, ExecCmd.GW_CHECK]
    out = capsys.readouterr()
    seen = (json.dumps(world.docker.request_bodies) + caplog.text + out.out + out.err + r.text + world.state_text()
            + json.dumps(world.docker.execs, default=str))
    assert KEY not in seen


def _everything_said(w: AskWorld, r, caplog, capsys) -> str:
    """Every answer, log line and file the manager made, and everything it sent Docker but the exec's input: the
    route's answer, the window's reads after it, the logs at DEBUG, the state folder and each request's body."""
    after = "".join(w.client.get(path).text for path in ("/api/ask", "/api/state", "/api/progress", "/api/busy"))
    out = capsys.readouterr()
    return (r.text + json.dumps(dict(r.headers)) + after + caplog.text + out.out + out.err + w.state_text()
            + json.dumps(w.docker.request_bodies) + json.dumps(w.docker.execs, default=str))


def _hangs(w: AskWorld, monkeypatch) -> None:
    """set-key's exec stops answering: the real hijacked start, with a short deadline, times out."""
    real = w.deps.engine.exec_stdin
    monkeypatch.setattr(w.deps.engine, "exec_stdin", lambda cid, cmd, data, timeout_s=None: real(
        cid, cmd, data, timeout_s=0.05))
    w.docker.hang = True


TRACEBACK = (f"Traceback (most recent call last):\n  File \"/app/gateway/check.py\", line 40\n"
             f"anthropic.AuthenticationError: invalid x-api-key {KEY}\n")
# Each way a key can fail to be taken, as the route answers it.
FAILURES = {
    "bad_body": (lambda w, mp: None, '{"key": "%s", "x": 1}' % KEY, (422, {"error": "bad_key"})),
    "bad_body_named": (lambda w, mp: None, '{"key": "ANTHROPIC_API_KEY=%s"}' % KEY, (422, {"error": "bad_key"})),
    "bad_body_twice": (lambda w, mp: None, '{"key": "%s", "key": "%s"}' % (KEY, KEY), (422, {"error": "bad_key"})),
    "docker_refuses": (lambda w, mp: (setattr(w.docker, "start_status", 404),
                                      check_says(w, 1, '{"ok": false, "why": "no_key"}\n')),
                       None, (502, {"error": "failed"})),
    "timeout": (lambda w, mp: (_hangs(w, mp), check_says(w, 1, '{"ok": false, "why": "no_key"}\n')),
                None, (502, {"error": "failed"})),
    "set_key_exit_1": (lambda w, mp: w.docker.gateway_answers.__setitem__(
        ExecCmd.GW_SET_KEY, (1, f"Saving {KEY}\n", f"Error: {KEY} isn't a key\n")), None, (502, {"error": "failed"})),
    "check_traceback": (lambda w, mp: check_says(w, 1, TRACEBACK), None, (200, {"saved": True, "checked": False})),
}


@pytest.mark.parametrize("how", sorted(FAILURES))
def test_a_key_that_fails_to_be_taken_is_in_no_answer_log_or_file(world, monkeypatch, caplog, capsys, how):
    caplog.set_level(logging.DEBUG)
    arrange, raw, outcome = FAILURES[how]
    arrange(world, monkeypatch)
    if raw is None:
        r = post_key(world)
    else:
        r = world.client.post("/api/ask/key", headers=world.write_headers | {"Content-Type": "application/json"},
                              content=raw)
    assert (r.status_code, r.json()) == outcome
    seen = _everything_said(world, r, caplog, capsys)
    assert KEY not in seen and KEY[9:] not in seen               # nor the key without its prefix


def test_no_exec_in_stewards_container_ever_follows_a_key(world):
    assert post_key(world).status_code == 200
    world.client.get("/api/ask")
    assert world.docker.execs and {e["container"] for e in world.docker.execs} == {GATEWAY_ID}
    # The window's own reads of Steward ask it its fixed questions, and carry nothing of the key.
    world.client.get("/api/state")
    steward = [e for e in world.docker.execs if e["container"] != GATEWAY_ID]
    assert all(e["env"] == [] and KEY not in json.dumps(e, default=str) for e in steward)


def test_the_key_is_in_no_file_of_the_managers_volume_and_no_later_answer(world):
    assert post_key(world).status_code == 200
    world.docker.gateway_answers[STATUS] = (0, json.dumps({"key": True, "paired": False}) + "\n")
    answers = [world.client.get(path).text for path in ("/api/ask", "/api/state", "/api/progress")]
    assert world.client.get("/api/ask").json()["phase"] == "pair"
    assert KEY not in world.state_text() + world.env_text() + "".join(answers)


def test_what_set_key_prints_is_never_read_into_an_answer(world):
    world.docker.gateway_answers[ExecCmd.GW_SET_KEY] = (0, f"Saved {KEY} in a file\n", f"warning: {KEY}\n")
    r = post_key(world)
    assert r.json() == {"saved": True, "checked": True} and KEY not in r.text


# Only a bare key

@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(body=st.one_of(st.text(max_size=600), st.sampled_from([
    "ANTHROPIC_API_KEY=" + KEY, f'"{KEY}"', KEY + "\n", KEY + "\r\n", KEY[:30] + "\n" + KEY[30:], "k" * 513,
    KEY[:20] + " " + KEY[20:], " " + KEY, KEY[:-1] + "а", KEY + "\0", KEY[:-1] + "１", "k" * 19, "k" * 512,
    "", KEY])))
def test_only_a_bare_key_is_passed_on_and_nothing_else_is_echoed(world, body):
    _forget(world)
    r = post_key(world, body)
    if KEY_SHAPE.fullmatch(body):
        assert r.json() == {"saved": True, "checked": True}
        assert world.docker.stdin == (body + "\n").encode()
    else:
        # Exactly these bytes: nothing of what was sent comes back.
        assert (r.status_code, r.content) == (422, NOT_A_KEY) and world.docker.execs == []


@pytest.mark.parametrize("raw", [
    '{"key": 5}', '{"key": "%s", "key": "%s"}' % (KEY, KEY), '{"key": "%s", "key": "%s"}' % (OTHER_KEY, KEY),
    '{"key": "%s", "x": 1}' % KEY, '{"api_key": "%s"}' % KEY, "[]", '["%s"]' % KEY, "not json", "null", "",
    '"%s"' % KEY, '{"key": ["%s"]}' % KEY, '{"key": null}', b"\xff\xfe", '{"key": "' + "k" * 4000 + '"}',
    '{"key": "%s"}' % KEY + " " * MAX_KEY_BODY, "[" * 2000])
def test_a_body_of_another_shape_is_refused_without_echo(world, raw):
    r = world.client.post("/api/ask/key", headers=world.write_headers | {"Content-Type": "application/json"},
                          content=raw)
    assert (r.status_code, r.content) == (422, NOT_A_KEY)
    assert world.docker.execs == [] and world.docker.stdin == b""


def test_key_from_body_takes_one_bare_key_as_it_is():
    assert key_from_body(json.dumps({"key": KEY}).encode()) == KEY
    assert key_from_body(json.dumps({"key": " " + KEY}).encode()) is None      # nothing trimmed
    assert key_from_body(b'{"key": "%s"}' % KEY.encode() + b"\n") == KEY         # JSON's own whitespace is JSON's
    assert key_from_body(b'{"key": 1e999}') is None


def test_the_route_needs_the_windows_token_and_its_own_page(world):
    r = world.client.post("/api/ask/key", headers={"X-Steward-Setup-Token": "x" * 43}, json={"key": KEY})
    assert r.status_code == 401
    r = world.client.post("/api/ask/key", headers=world.write_headers | {"Origin": "http://evil.example"},
                          json={"key": KEY})
    assert r.status_code == 403 and world.docker.execs == []


# What the gateway's check says

def test_a_key_anthropic_refuses_is_removed_again(world):
    check_says(world, 1, '{"ok": false, "why": "refused"}\n')
    r = post_key(world)
    assert (r.status_code, r.json()) == (422, {"error": "refused"})
    assert cmds(world) == [ExecCmd.GW_SET_KEY, ExecCmd.GW_CHECK, ExecCmd.GW_REMOVE_KEY]
    assert {e["container"] for e in world.docker.execs} == {GATEWAY_ID}
    assert world.client.get("/api/ask").json()["key_note"] is None


@pytest.mark.parametrize("code, line", [(1, '{"ok": false, "why": "no_answer"}\n'), (0, "Anthropic answered\n"),
                                        (1, '{"ok": false, "why": "teapot"}\n'), (0, '{"ok": "yes"}\n'),
                                        (1, ""), (0, '{"ok": true}\n{"ok": true}\n')])
def test_anthropic_not_answering_keeps_the_key_and_says_unchecked(world, code, line):
    check_says(world, code, line)
    r = post_key(world)
    assert (r.status_code, r.json()) == (200, {"saved": True, "checked": False})
    assert cmds(world) == [ExecCmd.GW_SET_KEY, ExecCmd.GW_CHECK]
    assert world.client.get("/api/ask").json()["key_note"] == "unchecked"
    check_says(world, 0, '{"ok": true}\n')
    assert post_key(world).json() == {"saved": True, "checked": True}
    assert world.client.get("/api/ask").json()["key_note"] is None


def test_a_refused_key_the_gateway_couldnt_remove_says_so_and_stays_on_the_key_step(world):
    """C1: "wasn't kept" is said only when the gateway removed it; else it says so, and pairing isn't offered."""
    check_says(world, 1, '{"ok": false, "why": "refused"}\n')
    world.docker.gateway_answers[ExecCmd.GW_REMOVE_KEY] = (1, "")
    r = post_key(world)
    assert (r.status_code, r.json()) == (502, {"error": "refused_kept"})
    world.docker.gateway_answers[STATUS] = (0, json.dumps({"key": True, "paired": False, "pair_waiting": False}) + "\n")
    got = world.client.get("/api/ask").json()
    assert (got["phase"], got["key_note"]) == ("key", "refused_kept")
    world.docker.gateway_answers[ExecCmd.GW_REMOVE_KEY] = (0, '{"removed": true}\n')
    assert remove_key(world).json() == {"removed": True}
    world.docker.gateway_answers[STATUS] = (0, json.dumps({"key": False, "paired": False}) + "\n")
    assert world.client.get("/api/ask").json()["key_note"] is None


@pytest.mark.parametrize("holds", [True, False])
def test_a_set_key_cut_off_reports_what_the_gateway_holds(world, holds):
    """C2: set-key's exec failed after the gateway may have saved the key: its status says whether it holds one."""
    def hook(cid, cmd):
        if cmd is ExecCmd.GW_SET_KEY:
            world.docker.gateway_answers[STATUS] = (0, json.dumps({"key": holds, "paired": False}) + "\n")
            return (1, b"", b"stream cut")
        return None
    world.docker.exec_hook = hook
    check_says(world, 0, '{"ok": true}\n')
    r = post_key(world)
    if holds:
        assert (r.status_code, r.json()) == (200, {"saved": True, "checked": True})
        assert cmds(world) == [ExecCmd.GW_SET_KEY, ExecCmd.GW_CHECK]
    else:
        assert (r.status_code, r.json()) == (502, {"error": "failed"})
        assert cmds(world) == [ExecCmd.GW_SET_KEY]


def test_a_spent_cap_keeps_the_key_and_says_the_cap_is_spent(world):
    check_says(world, 1, '{"ok": false, "why": "cap_spent"}\n')
    r = post_key(world)
    assert (r.status_code, r.json()) == (200, {"saved": True, "checked": False})
    assert cmds(world) == [ExecCmd.GW_SET_KEY, ExecCmd.GW_CHECK]
    assert world.client.get("/api/ask").json()["key_note"] == "cap_spent"


def test_a_key_on_an_account_with_no_credits_is_kept_and_says_billing(world):
    check_says(world, 1, '{"ok": false, "why": "billing"}\n')
    r = post_key(world)
    assert r.json() == {"saved": True, "checked": False, "note": "billing"}
    assert ExecCmd.GW_REMOVE_KEY not in cmds(world)
    assert world.client.get("/api/ask").json()["key_note"] == "billing"
    assert remove_key(world).json() == {"removed": True}
    assert world.client.get("/api/ask").json()["key_note"] is None


def test_unchecked_lasts_until_the_key_is_removed(world):
    check_says(world, 1, '{"ok": false, "why": "no_answer"}\n')
    post_key(world)
    assert world.client.get("/api/ask").json()["key_note"] == "unchecked"
    assert remove_key(world).json() == {"removed": True}
    assert world.client.get("/api/ask").json()["key_note"] is None


def test_a_key_the_check_cant_find_was_not_saved(world):
    check_says(world, 1, '{"ok": false, "why": "no_key"}\n')
    r = post_key(world)
    assert (r.status_code, r.json()) == (502, {"error": "failed"})
    assert cmds(world) == [ExecCmd.GW_SET_KEY, ExecCmd.GW_CHECK]


def test_a_set_key_that_fails_is_failed_and_nothing_is_checked(world):
    world.docker.gateway_answers[ExecCmd.GW_SET_KEY] = (1, "", f"Error: {KEY[:12]} isn't a key\n")
    r = post_key(world)
    assert (r.status_code, r.json()) == (502, {"error": "failed"})
    assert cmds(world) == [ExecCmd.GW_SET_KEY] and KEY[:12] not in r.text


def test_docker_refusing_the_input_is_failed(world):
    """The exec failed, so what the gateway holds decides: its check finds no key."""
    world.docker.start_status = 404
    check_says(world, 1, '{"ok": false, "why": "no_key"}\n')
    r = post_key(world)
    assert (r.status_code, r.json()) == (502, {"error": "failed"})
    assert cmds(world) == [ExecCmd.GW_SET_KEY, ExecCmd.GW_CHECK]


def _holds(w: AskWorld, *, paired: bool) -> None:
    w.docker.gateway_answers[STATUS] = (0, json.dumps({"key": True, "paired": paired, "pair_waiting": False}) + "\n")


@pytest.mark.parametrize("says, removed, outcome, ran", [
    ('{"ok": false, "why": "refused"}\n', True, (502, {"error": "unsure"}),
     [ExecCmd.GW_SET_KEY, ExecCmd.GW_CHECK, ExecCmd.GW_REMOVE_KEY]),
    ('{"ok": false, "why": "refused"}\n', False, (502, {"error": "refused_kept"}),
     [ExecCmd.GW_SET_KEY, ExecCmd.GW_CHECK, ExecCmd.GW_REMOVE_KEY]),
    ('{"ok": true}\n', True, (502, {"error": "unsure"}), [ExecCmd.GW_SET_KEY, ExecCmd.GW_CHECK]),
])
def test_an_existing_key_with_set_key_cut_off_is_checked_and_reported_as_it_is(world, says, removed, outcome, ran):
    """The gateway had a key and set-key's exec was cut off: the check runs (a refused key is never left held when it
    can be removed), and the window is told it isn't known whether the typed key was taken."""
    _holds(world, paired=True)
    world.docker.start_status = 404
    check_says(world, 0 if "true" in says else 1, says)
    if not removed:
        world.docker.gateway_answers[ExecCmd.GW_REMOVE_KEY] = (1, "")
    r = post_key(world)
    assert (r.status_code, r.json()) == outcome
    assert cmds(world) == ran


def test_a_refused_key_held_and_set_key_cut_off_doesnt_blame_the_new_key(world):
    """refused_kept forces the phase to the key step; whether the gateway had a key is read from its status, so a
    check that refuses the key it holds isn't said of the key just typed."""
    check_says(world, 1, '{"ok": false, "why": "refused"}\n')
    world.docker.gateway_answers[ExecCmd.GW_REMOVE_KEY] = (1, "")
    assert post_key(world).json() == {"error": "refused_kept"}
    _holds(world, paired=False)
    assert world.client.get("/api/ask").json()["phase"] == "key"
    world.docker.gateway_answers[ExecCmd.GW_REMOVE_KEY] = (0, '{"removed": true}\n')
    world.docker.start_status = 404
    _forget(world)
    r = post_key(world, OTHER_KEY)
    assert (r.status_code, r.json()) == (502, {"error": "unsure"})
    assert cmds(world) == [ExecCmd.GW_SET_KEY, ExecCmd.GW_CHECK, ExecCmd.GW_REMOVE_KEY]


def test_a_check_that_cant_read_the_gateways_settings_says_so(world):
    check_says(world, 1, '{"ok": false, "why": "config"}\n')
    r = post_key(world)
    assert (r.status_code, r.json()) == (200, {"saved": True, "checked": False})
    assert world.client.get("/api/ask").json()["key_note"] == "config"


# After the manager restarts

@pytest.mark.parametrize("says, phase, note", [('{"ok": false, "why": "refused"}\n', "key", "refused_held"),
                                              ('{"ok": true}\n', "pair", None)])
def test_a_key_held_before_a_restart_is_checked_once_before_pairing_is_offered(world, says, phase, note):
    """A refused key the gateway still holds was noted only in the last manager's memory: the first read that would
    offer pairing checks it once, and a refused one holds Ask at the key step, removed by nobody but the person."""
    _holds(world, paired=False)
    check_says(world, 0 if "true" in says else 1, says)
    fresh = Ask(world.deps, sleep=world.sleep, monotonic=world.clock)      # a new manager, nothing in its memory
    _forget(world)
    got = fresh.progress()
    assert (got["phase"], got["key_note"]) == (phase, note)
    assert cmds(world) == [ExecCmd.GW_CHECK]
    assert fresh.progress()["phase"] == phase and cmds(world) == [ExecCmd.GW_CHECK]      # once


def test_a_gateway_docker_cant_ask_takes_no_key(world):
    world.docker.fail_on("POST", f"/containers/{GATEWAY_ID}/exec", 500, "busy")
    r = post_key(world)
    assert (r.status_code, r.json()) == (409, {"error": "not_ready"}) and world.docker.stdin == b""


# When it can be given

def test_a_key_before_the_gateway_is_up_is_refused(off_world):
    r = post_key(off_world)
    assert (r.status_code, r.json()) == (409, {"error": "not_ready"})
    assert off_world.docker.execs == [] and off_world.docker.stdin == b""


def test_a_key_while_the_name_check_starts_is_refused(world):
    world.docker.add_gateway(health="starting")
    r = post_key(world)
    assert (r.status_code, r.json()) == (409, {"error": "not_ready"}) and world.docker.execs == []


@pytest.mark.parametrize("status", [{"key": True, "paired": False}, {"key": True, "paired": True}])
def test_a_key_can_be_replaced_once_paired_or_waiting_to_pair(world, status):
    world.docker.gateway_answers[STATUS] = (0, json.dumps(status) + "\n")
    assert post_key(world, OTHER_KEY).json() == {"saved": True, "checked": True}
    assert world.docker.stdin == (OTHER_KEY + "\n").encode()


def test_a_bad_key_is_refused_before_anything_is_asked(off_world):
    r = post_key(off_world, "short")
    assert (r.status_code, r.content) == (422, NOT_A_KEY) and off_world.docker.execs == []


# Removing it

def test_removing_the_key_asks_the_gateway_and_ask_waits_for_a_key_again(world):
    world.docker.gateway_answers[STATUS] = (0, json.dumps({"key": True, "paired": True}) + "\n")
    r = remove_key(world)
    assert (r.status_code, r.json()) == (200, {"removed": True})
    assert cmds(world) == [ExecCmd.GW_REMOVE_KEY]
    assert {e["container"] for e in world.docker.execs} == {GATEWAY_ID}
    world.docker.gateway_answers[STATUS] = (0, json.dumps({"key": False, "paired": True}) + "\n")
    assert world.client.get("/api/ask").json()["phase"] == "key"


def test_removing_a_key_that_isnt_there_says_so(world):
    world.docker.gateway_answers[ExecCmd.GW_REMOVE_KEY] = (0, '{"removed": false}\n')
    assert remove_key(world).json() == {"removed": False}


@pytest.mark.parametrize("line", ['{"removed": "yes"}\n', "removed\n", '{"removed": true, "x": 1}\n'])
def test_a_removal_answer_of_another_shape_is_a_bad_answer(world, line):
    world.docker.gateway_answers[ExecCmd.GW_REMOVE_KEY] = (0, line)
    r = remove_key(world)
    assert (r.status_code, r.json()) == (502, {"error": "bad_answer"})


def test_removing_the_key_with_ask_off_is_not_ready(off_world):
    r = remove_key(off_world)
    assert (r.status_code, r.json()) == (409, {"error": "not_ready"})
    assert off_world.docker.execs == []


def test_the_removal_route_needs_the_windows_token_and_its_own_page(world):
    r = world.client.delete("/api/ask/key", headers={"X-Steward-Setup-Token": "x" * 43})
    assert r.status_code == 401
    r = world.client.delete("/api/ask/key", headers=world.write_headers | {"Origin": "http://evil.example"})
    assert r.status_code == 403 and world.docker.execs == []
