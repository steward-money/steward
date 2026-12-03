"""The install the 3b flows act on (simple install 3b): the manager's own Steward, what its image can do, and where its
data, key and backups are, kept for when Steward is stopped. Docker is the fake in tests/manager_fakes.py."""
import json

import pytest

from steward_manager import targets
from steward_manager.engine import ExecCmd
from steward_manager.targets import PATHS_FILE, Paths, Target, capabilities, path_env, read_paths
from tests.manager_fakes import STEWARD_ID, STEWARD_IMAGE_ID

PATHS = {"data_dir": "/data", "key_path": "/data/steward.key", "backups_dir": "/backups"}
COMMANDS = ["paths", "backups", "restore", "remove-kept", "reset-password-stdin", "people-json"]


def _steward(world):
    world.steward_up()
    return next(c for c in world.deps.engine.containers() if c.id == STEWARD_ID)


def _execs(world, cmd):
    return [e for e in world.docker.execs if e["cmd"] is cmd]


def test_a_new_image_says_what_it_can_do(world):
    world.exec_answers[ExecCmd.CAPABILITIES] = (0, json.dumps({"commands": COMMANDS}) + "\n")
    assert capabilities(world.deps.engine, _steward(world)) == frozenset(COMMANDS)


@pytest.mark.parametrize("answer", [
    (2, b"", b"Usage: steward [OPTIONS] COMMAND\nError: No such command 'capabilities'.\n"),
    (0, b"not json\n"), (0, b'{"commands": "paths"}\n'), (0, b'{"commands": ["paths", 3]}\n'),
    (0, b'["paths"]\n'), (0, b'{"commands": ["paths"]}\n{"commands": ["restore"]}\n')])
def test_an_image_without_the_new_commands_can_do_none_of_them(world, answer):
    world.exec_answers[ExecCmd.CAPABILITIES] = answer
    assert capabilities(world.deps.engine, _steward(world)) == frozenset()


def test_an_image_docker_cannot_ask_can_do_nothing(world):
    c = _steward(world)
    world.docker.fail_on("POST", f"/containers/{STEWARD_ID}/exec", 409, "container is not running")
    assert capabilities(world.deps.engine, c) == frozenset()


def test_paths_are_kept_for_when_steward_is_stopped(world):
    world.exec_answers[ExecCmd.PATHS] = (0, json.dumps(PATHS) + "\n")
    c = _steward(world)
    assert read_paths(world.deps.engine, c, world.state) == Paths("/data", "/data/steward.key", "/backups")
    assert (world.state / PATHS_FILE).is_file()
    world.compose.stop()
    stopped = next(c for c in world.deps.engine.containers() if c.id == STEWARD_ID)
    assert stopped.state == "exited"
    assert read_paths(world.deps.engine, stopped, world.state) == Paths("/data", "/data/steward.key", "/backups")
    assert len(_execs(world, ExecCmd.PATHS)) == 1, "a stopped Steward is never asked"


def test_a_stopped_steward_with_nothing_kept_has_no_paths(world):
    c = _steward(world)
    world.compose.stop()
    stopped = next(x for x in world.deps.engine.containers() if x.id == c.id)
    assert read_paths(world.deps.engine, stopped, world.state) is None and _execs(world, ExecCmd.PATHS) == []


def test_an_image_without_paths_falls_back_to_what_was_kept(world):
    world.exec_answers[ExecCmd.PATHS] = (0, json.dumps(PATHS) + "\n")
    c = _steward(world)
    read_paths(world.deps.engine, c, world.state)
    world.exec_answers[ExecCmd.PATHS] = (2, b"", b"No such command 'paths'.\n")
    assert read_paths(world.deps.engine, c, world.state) == Paths("/data", "/data/steward.key", "/backups")


@pytest.mark.parametrize("bad", [
    {**PATHS, "data_dir": "data"}, {**PATHS, "key_path": "/data/../etc/shadow"}, {**PATHS, "backups_dir": "/b\n/x"},
    {**PATHS, "extra": "/x"}, {"data_dir": "/data", "key_path": "/data/steward.key"}, {**PATHS, "data_dir": 3}])
def test_paths_of_a_bad_shape_are_neither_used_nor_kept(world, bad):
    world.exec_answers[ExecCmd.PATHS] = (0, json.dumps(bad) + "\n")
    assert read_paths(world.deps.engine, _steward(world), world.state) is None
    assert not (world.state / PATHS_FILE).exists()


def test_paths_kept_for_another_container_are_not_used(world):
    world.exec_answers[ExecCmd.PATHS] = (0, json.dumps(PATHS) + "\n")
    c = _steward(world)
    read_paths(world.deps.engine, c, world.state)
    world.docker.add_container("b" * 64, "steward:0.1.2", names=("finance-steward-1",), state="exited")
    other = next(x for x in world.deps.engine.containers() if x.id == "b" * 64)
    assert read_paths(world.deps.engine, other, world.state) is None


def test_a_kept_file_that_was_tampered_with_is_not_used(world):
    c = _steward(world)
    world.compose.stop()
    world.state.mkdir(parents=True, exist_ok=True)
    (world.state / PATHS_FILE).write_text(json.dumps({"container": c.name, "paths": {**PATHS, "data_dir": "/../x"}}))
    stopped = next(x for x in world.deps.engine.containers() if x.id == c.id)
    assert read_paths(world.deps.engine, stopped, world.state) is None


def test_path_env_names_the_three_settings():
    assert path_env(Paths("/data", "/data/steward.key", "/backups")) == {
        "STEWARD_DATA_DIR": "/data", "STEWARD_KEY_FILE": "/data/steward.key", "STEWARD_BACKUP_DIR": "/backups"}


def test_the_current_target_is_the_managers_own_steward(world):
    world.exec_answers[ExecCmd.PATHS] = (0, json.dumps(PATHS) + "\n")
    world.exec_answers[ExecCmd.CAPABILITIES] = (0, json.dumps({"commands": COMMANDS}) + "\n")
    _steward(world)
    t = targets.current(world.deps)
    assert isinstance(t, Target) and t.kind == "own" and t.container.id == STEWARD_ID
    assert t.container.image_id == STEWARD_IMAGE_ID and t.container.health == "healthy"
    assert t.paths == Paths("/data", "/data/steward.key", "/backups") and t.caps == frozenset(COMMANDS)


def test_a_stopped_own_steward_is_still_the_target_and_is_asked_nothing(world):
    world.exec_answers[ExecCmd.PATHS] = (0, json.dumps(PATHS) + "\n")
    _steward(world)
    targets.current(world.deps)
    world.compose.stop()
    before = len(world.docker.execs)
    t = targets.current(world.deps)
    assert t.container.state == "exited" and t.paths == Paths("/data", "/data/steward.key", "/backups")
    assert t.caps == frozenset() and len(world.docker.execs) == before


def test_with_no_steward_of_its_own_there_is_no_target(world):
    world.hand_install()
    assert targets.current(world.deps) is None
