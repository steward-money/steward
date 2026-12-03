"""The password reset button (simple install 3b, C18): the window lists the household and resets one person's password
with Steward's own `steward reset-password --stdin-json`. The password travels only from the request body to the
exec's standard input: never in its arguments or environment, a log, the manager's volume or an answer. An image
without the command is offered nothing."""
import json
import logging

import pytest

from steward_manager import password
from steward_manager.engine import ExecCmd
from tests.manager_fakes import PEOPLE_ANSWER, RestoreWorld, password_answers

KIT = {"username": "kit", "password": "correct horse battery staple"}


@pytest.fixture
def world(tmp_path):
    """The manager's own install running, its image holding the 3b commands, and Steward's household alex and kit."""
    w = RestoreWorld(tmp_path)
    password_answers(w)
    yield w
    w.docker.close()


def _resets(world) -> list[dict]:
    return [e for e in world.docker.execs if e["cmd"] is ExecCmd.RESET_PASSWORD]


# The password goes to standard input and nowhere else

@pytest.mark.parametrize("pw", ["correct horse battery staple", 'a"b\\c', "naïve 🌰 café long one", "x" * 4096])
def test_the_password_reaches_only_the_exec_input(world, pw, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    r = world.client.post("/api/reset-password", headers=world.write_headers, json={"username": "kit", "password": pw})
    assert r.status_code == 200 and r.json() == {"done": True}
    assert json.loads(world.docker.stdin) == {"username": "kit", "password": pw}
    seen = json.dumps(world.docker.request_bodies) + caplog.text + "".join(capsys.readouterr()) + r.text \
        + world.state_text()
    assert pw not in seen


def test_the_reset_runs_stewards_command_with_no_settings(world):
    world.client.post("/api/reset-password", headers=world.write_headers, json=KIT)
    (reset,) = _resets(world)
    assert reset["env"] == [] and reset["container"] == world.docker.containers[0]["Id"]
    (start,) = world.docker.raw_requests
    assert start["body"] == {"Detach": False, "Tty": False}
    assert world.docker.stdin == (json.dumps(KIT) + "\n").encode()


@pytest.mark.parametrize("body", [
    '{"username": "kit"}', '{"username": "kit", "password": 5}', '{"username": "kit", "password": "p", "x": 1}',
    "not json", '{"username": "", "password": "p"}', '{"password": "secret words here"}', "[]", '"kit"', "",
    '{"username": "kit", "password": ""}', '{"username": "' + "k" * 65 + '", "password": "secret words here"}',
    '{"username": "kit\\n", "password": "secret words here"}', '{"username": 7, "password": "secret words here"}',
    '{"username": "kit", "password": "' + "y" * 4097 + '"}',
    '{"username": "kit", "username": "alex", "password": "secret words here"}',
    '{"username": "kit", "password": ["secret words here"]}', '{"username": "kit", "password": "s"} trailing',
])
def test_a_bad_request_is_refused_without_echo(world, body):
    r = world.client.post("/api/reset-password", headers=world.write_headers | {"Content-Type": "application/json"},
                          content=body.encode())
    assert r.status_code == 422 and r.json() == {"error": "bad_request"}
    assert (body not in r.text) or body == ""
    assert world.docker.execs == [] and world.docker.raw_requests == []


@pytest.mark.parametrize("body", [b"\xff\xfe not utf-8", b'{"username": "kit", "password": "' + b"z" * 70_000 + b'"}'])
def test_a_body_that_isnt_text_or_is_too_long_is_refused(world, body):
    r = world.client.post("/api/reset-password", headers=world.write_headers, content=body)
    assert r.status_code == 422 and r.json() == {"error": "bad_request"}
    assert world.docker.execs == []


# Steward's answers

def test_a_weak_password_shows_stewards_sentence(world):
    sentence = "Use a longer password: at least 12 characters."
    world.exec_answers[ExecCmd.RESET_PASSWORD] = (1, json.dumps({"error": "weak", "message": sentence}) + "\n")
    r = world.client.post("/api/reset-password", headers=world.write_headers, json={"username": "kit", "password": "p"})
    assert r.status_code == 422 and r.json() == {"error": "weak", "message": sentence}


def test_a_name_steward_doesnt_know_is_said(world):
    world.exec_answers[ExecCmd.RESET_PASSWORD] = (1, '{"error": "no_user"}\n')
    r = world.client.post("/api/reset-password", headers=world.write_headers, json=KIT)
    assert r.status_code == 404 and r.json() == {"error": "no_user"}


@pytest.mark.parametrize("answer", [
    (2, '{"error": "bad_input"}\n'), (0, "Password updated.\n"), (0, '{"ok": false}\n'), (1, '{"error": "weak"}\n'),
    (1, '{"error": "weak", "message": "a\\nb"}\n'), (1, json.dumps({"error": "weak", "message": "w" * 501}) + "\n"),
    (1, '{"error": "no_user", "x": 1}\n'), (0, '{"ok": true, "passkeys_removed": 1}\n{"ok": true}\n'), (137, ""),
    (0, '{"ok": true, "passkeys_removed": "1"}\n'), (1, '{"ok": true, "passkeys_removed": 1}\n'),
])
def test_any_other_answer_is_a_failure_that_says_nothing_of_it(world, answer):
    world.exec_answers[ExecCmd.RESET_PASSWORD] = answer
    r = world.client.post("/api/reset-password", headers=world.write_headers, json=KIT)
    assert r.status_code == 502 and r.json() == {"error": "failed"}


def test_docker_refusing_the_exec_is_a_failure(world):
    world.docker.start_status = 404
    r = world.client.post("/api/reset-password", headers=world.write_headers, json=KIT)
    assert r.status_code == 502 and r.json() == {"error": "failed"} and KIT["password"] not in r.text


# Who may ask, and which images are offered it

def test_reset_needs_the_token_and_this_computers_origin(world):
    evil = {"Origin": "http://evil.example"}
    assert world.client.post("/api/reset-password", headers=evil, json=KIT).status_code == 403
    no_token = {"X-Steward-Setup-Token": "x" * 43, "Origin": f"http://{world.HOST}"}
    assert world.client.post("/api/reset-password", headers=no_token, json=KIT).status_code == 401
    assert world.client.get("/api/members", headers={"X-Steward-Setup-Token": "x" * 43}).status_code == 401
    assert world.docker.execs == [] and world.docker.raw_requests == []


@pytest.mark.parametrize("caps", [(2, "", "No such command 'capabilities'."), (0, '{"commands": ["paths"]}\n')])
def test_an_image_without_the_command_is_offered_nothing(world, caps):
    world.exec_answers[ExecCmd.CAPABILITIES] = caps
    assert world.client.get("/api/members").json() == {"error": "not_supported"}
    r = world.client.post("/api/reset-password", headers=world.write_headers, json=KIT)
    assert r.status_code == 409 and r.json() == {"error": "not_supported"}
    assert _resets(world) == [] and world.docker.raw_requests == []
    assert not [e for e in world.docker.execs if e["cmd"] is ExecCmd.PEOPLE]


def test_a_stopped_steward_is_offered_nothing(world):
    world.stop_steward()
    assert world.client.get("/api/members").status_code == 409
    assert world.client.post("/api/reset-password", headers=world.write_headers, json=KIT).status_code == 409
    assert world.docker.execs == []


def test_no_docker_is_said(world):
    world.docker_down = True
    assert world.client.get("/api/members").json() == {"error": "no_docker"}
    r = world.client.post("/api/reset-password", headers=world.write_headers, json=KIT)
    assert r.status_code == 503 and r.json() == {"error": "no_docker"}


# The household

def test_the_household_is_listed_without_roles(world):
    r = world.client.get("/api/members")
    assert r.status_code == 200
    assert r.json() == [{"username": "alex", "display_name": "Alex", "person": "Person 1"},
                        {"username": "kit", "display_name": "Kit", "person": "Person 2"}]
    assert password.members(world.deps) == [password.Member("alex", "Alex", "Person 1"),
                                            password.Member("kit", "Kit", "Person 2")]


@pytest.mark.parametrize("answer", [
    (1, "No book ours.\n"), (0, "Person 1\tAlex\talex\tmanager\tid 1\n"), (0, '{"username": "alex"}\n'),
    (0, json.dumps([PEOPLE_ANSWER[0] | {"email": "alex@example.com"}]) + "\n"),
    (0, json.dumps([{k: v for k, v in PEOPLE_ANSWER[0].items() if k != "role"}]) + "\n"),
    (0, json.dumps([PEOPLE_ANSWER[0] | {"person": "Person 3"}]) + "\n"),
    (0, json.dumps([PEOPLE_ANSWER[0] | {"username": ""}]) + "\n"),
    (0, json.dumps([PEOPLE_ANSWER[0] | {"display_name": "A\nB"}]) + "\n"),
    (0, json.dumps([PEOPLE_ANSWER[0] | {"display_name": 5}]) + "\n"),
    (0, json.dumps([PEOPLE_ANSWER[0] | {"display_name": "d" * 201}]) + "\n"),
])
def test_a_household_answer_of_another_shape_is_refused(world, answer):
    world.exec_answers[ExecCmd.PEOPLE] = answer
    r = world.client.get("/api/members")
    assert r.status_code == 502 and r.json() == {"error": "bad_answer"}


def test_the_reset_answers_its_outcome_to_the_caller(world):
    assert password.reset(world.deps, "kit", KIT["password"]) == ("done", None)
    world.exec_answers[ExecCmd.RESET_PASSWORD] = (1, '{"error": "weak", "message": "Too short."}\n')
    assert password.reset(world.deps, "kit", "p") == ("weak", "Too short.")
    world.exec_answers[ExecCmd.RESET_PASSWORD] = (1, '{"error": "no_user"}\n')
    assert password.reset(world.deps, "lee", KIT["password"]) == ("no_user", None)
