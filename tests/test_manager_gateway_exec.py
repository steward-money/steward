"""What the manager asks the gateway (simple install 6): a fixed `ExecCmd` whose RUNS_IN is "gateway", run only in the
container labelled as this window's gateway, its answer one line of JSON or nothing; and input given only to set-key,
whose output is never read. Docker is always the fake in tests/manager_fakes.py."""
import ast
import json
from pathlib import Path

import pytest

from steward_manager import gateway_exec
from steward_manager.engine import RUNS_IN, TAKES_INPUT, ExecCmd
from steward_manager.steward_exec import BadAnswer
from tests.manager_fakes import GATEWAY_ID, STEWARD_ID

MANAGER = Path(__file__).resolve().parents[1] / "src" / "steward_manager"
KEY = "test-key-" + "A1b2" * 12
SOMEONE_ELSES = "f" * 64


def _someone_elses_gateway(world) -> None:
    """A gateway in another project, named like compose names the service, without the manager's label."""
    world.docker.add_container(SOMEONE_ELSES, "ghcr.io/steward-money/steward-gateway:0.1.2",
                               labels={"com.docker.compose.service": "gateway"})


def test_a_gateway_command_runs_only_in_this_windows_gateway(world):
    world.docker.add_gateway()
    _someone_elses_gateway(world)
    code, answer = gateway_exec.ask(world.deps.engine, ExecCmd.GW_STATUS)
    assert [e["container"] for e in world.docker.execs] == [GATEWAY_ID]
    assert code == 0 and isinstance(answer, dict) and answer["key"] is False
    assert all(e["env"] == [] for e in world.docker.execs)


def test_with_no_gateway_of_its_own_running_nothing_is_asked(world):
    _someone_elses_gateway(world)
    with pytest.raises(gateway_exec.NoGateway):
        gateway_exec.ask(world.deps.engine, ExecCmd.GW_STATUS)
    world.docker.add_gateway(state="exited")
    with pytest.raises(gateway_exec.NoGateway):
        gateway_exec.ask(world.deps.engine, ExecCmd.GW_PAIR)
    with pytest.raises(gateway_exec.NoGateway):
        gateway_exec.give(world.deps.engine, ExecCmd.GW_SET_KEY, (KEY + "\n").encode())
    assert gateway_exec.find_gateway(world.deps.engine) is None
    assert world.docker.execs == []
    world.docker.add_gateway()
    assert gateway_exec.find_gateway(world.deps.engine).id == GATEWAY_ID


@pytest.mark.parametrize("cmd", [c for c in ExecCmd if RUNS_IN[c] != "gateway"])
def test_no_other_command_is_ever_run_in_the_gateway(world, cmd):
    world.docker.add_gateway()
    with pytest.raises(TypeError):
        gateway_exec.ask(world.deps.engine, cmd)
    with pytest.raises(TypeError):
        gateway_exec.give(world.deps.engine, cmd, b"{}\n")
    assert world.docker.execs == [] and world.docker.raw_requests == []


@pytest.mark.parametrize("cmd", [("steward-gateway", "status", "--json"), ExecCmd.GW_STATUS.value, "GW_STATUS", None])
def test_only_an_execcmd_is_asked(world, cmd):
    world.docker.add_gateway()
    with pytest.raises(TypeError):
        gateway_exec.ask(world.deps.engine, cmd)
    with pytest.raises(TypeError):
        gateway_exec.give(world.deps.engine, cmd, b"")
    assert world.docker.execs == []


def _gateway_references(path: Path) -> list[str]:
    """Each reference to a GW_* command in `path` that isn't an argument of gateway_exec's ask or give."""
    tree = ast.parse(path.read_text(), str(path))
    imported = {a.asname or a.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                and node.module == "steward_manager.gateway_exec" for a in node.names}
    allowed: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        through = ((isinstance(f, ast.Attribute) and f.attr in ("ask", "give") and isinstance(f.value, ast.Name)
                    and f.value.id == "gateway_exec")
                   or (isinstance(f, ast.Name) and f.id in imported & {"ask", "give"}))
        if through:
            allowed |= {id(n) for arg in [*node.args, *(k.value for k in node.keywords)] for n in ast.walk(arg)}
    hits = []
    for node in ast.walk(tree):
        name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else None
        if name is not None and name.startswith("GW_") and id(node) not in allowed:
            hits.append((node.lineno, f"{path.name}:{node.lineno}: {name}"))
    return [hit for _, hit in sorted(hits)]


def test_only_this_module_passes_a_gateway_command_to_the_engine():
    files = sorted(p for p in MANAGER.rglob("*.py") if p.name not in ("engine.py", "gateway_exec.py"))
    assert files, "the manager's code wasn't found"
    hits = [h for f in files for h in _gateway_references(f)]
    assert hits == [], "a gateway command goes only through gateway_exec.ask or give:\n" + "\n".join(hits)
    # gateway_exec itself hands the engine only the command it was given, never one of its own choosing.
    assert _gateway_references(MANAGER / "gateway_exec.py") == []


def test_the_scan_sees_a_gateway_command_handed_anywhere_else(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text("from steward_manager import gateway_exec\nfrom steward_manager.gateway_exec import give\n"
                     "def f(engine, c, which):\n"
                     "    gateway_exec.ask(engine, ExecCmd.GW_PULL_SORTING if which else ExecCmd.GW_PULL_SCANS)\n"
                     "    give(engine, ExecCmd.GW_SET_KEY, b'')\n"
                     "    engine.exec(c.id, ExecCmd.GW_STATUS)\n"
                     "    PULLS = {'sorting': ExecCmd.GW_PULL_SORTING}\n"
                     "    return GW_CHECK\n")
    assert _gateway_references(probe) == ["probe.py:6: GW_STATUS", "probe.py:7: GW_PULL_SORTING",
                                          "probe.py:8: GW_CHECK"]


@pytest.mark.parametrize("stdout", [b"", b"\n", b"not json\n", b'{"key": true}\n{"key": false}\n', b"\xff\xfe\n",
                                    b'{"key": true', b"{}" + b" " * (16 * 1024) + b"\n"])
def test_an_answer_that_isnt_one_json_line_is_a_bad_answer(world, stdout):
    world.docker.add_gateway()
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, stdout)
    with pytest.raises(BadAnswer) as e:
        gateway_exec.ask(world.deps.engine, ExecCmd.GW_STATUS)
    assert str(e.value) == "The gateway's answer couldn't be used"            # nothing of what it printed
    assert e.value.__cause__ is None and e.value.__suppress_context__


def test_docker_refusing_is_a_bad_answer_that_says_nothing_of_it(world):
    world.docker.add_gateway()
    world.docker.fail_on("POST", r"/containers/[^/]+/exec", 409, "container is restarting, wait until it is running")
    with pytest.raises(BadAnswer) as e:
        gateway_exec.ask(world.deps.engine, ExecCmd.GW_PAIR)
    assert "restarting" not in str(e.value)
    with pytest.raises(BadAnswer):
        gateway_exec.give(world.deps.engine, ExecCmd.GW_SET_KEY, (KEY + "\n").encode())


def test_a_refusal_is_its_exit_code_and_its_one_line(world):
    world.docker.add_gateway()
    world.docker.gateway_answers[ExecCmd.GW_CHECK] = (1, '{"ok": false, "why": "refused"}\n')
    assert gateway_exec.ask(world.deps.engine, ExecCmd.GW_CHECK) == (1, {"ok": False, "why": "refused"})


def test_every_gateway_command_has_a_scripted_answer_only_in_the_gateway(world):
    world.docker.add_gateway()
    for cmd in ExecCmd:
        if RUNS_IN[cmd] == "gateway" and cmd not in TAKES_INPUT:
            code, answer = gateway_exec.ask(world.deps.engine, cmd)
            assert isinstance(answer, dict), cmd
    world.steward_up()
    assert world.deps.engine.exec(STEWARD_ID, ExecCmd.GW_STATUS).code == 126     # Steward has no steward-gateway


def test_input_goes_only_to_set_key_and_its_output_is_never_read_back(world):
    world.docker.add_gateway()
    data = (KEY + "\n").encode()
    # Whatever set-key prints, the key included, comes back as its exit code alone.
    world.docker.gateway_answers[ExecCmd.GW_SET_KEY] = (0, b"\xff not one line\n" + data, data)
    assert gateway_exec.give(world.deps.engine, ExecCmd.GW_SET_KEY, data) == 0
    world.docker.gateway_answers[ExecCmd.GW_SET_KEY] = (1, b"That doesn't look like an API key.\n")
    assert gateway_exec.give(world.deps.engine, ExecCmd.GW_SET_KEY, data) == 1
    assert world.docker.stdin == data
    assert [(e["container"], e["cmd"], e["env"]) for e in world.docker.execs] == [
        (GATEWAY_ID, ExecCmd.GW_SET_KEY, []), (GATEWAY_ID, ExecCmd.GW_SET_KEY, [])]
    # The key is on standard input only: in no request's body, path or head.
    assert KEY not in json.dumps(world.docker.request_bodies) and all(KEY not in str(r.url) for r in world.docker.requests)
    with pytest.raises(TypeError):
        gateway_exec.ask(world.deps.engine, ExecCmd.GW_SET_KEY)
    with pytest.raises(TypeError):
        gateway_exec.give(world.deps.engine, ExecCmd.GW_STATUS, data)
    with pytest.raises(TypeError):
        gateway_exec.give(world.deps.engine, ExecCmd.GW_SET_KEY, KEY + "\n")      # bytes only
    assert len(world.docker.execs) == 2
