"""The setup window replaces itself after an update (simple install, project 8): it makes its successor from the new
release's signed manager image, by the one fixed spec, renames itself aside and the new one into its name; and at each
start a window settles whatever a hand-over, whole or cut off, left behind. Docker is the fake in
tests/manager_fakes.py, and the signature check is the world's."""
import contextlib
import json
import re

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from steward_manager import server, window
from steward_manager.engine import API, WINDOW_LABEL, WINDOW_NAMES, window_spec
from steward_manager.window import HANDED_S, NAME, NEXT, PREVIOUS, PREVIOUS_LINES
from tests.manager_fakes import Crash, FakeUvicorn, World

MANAGER = "ghcr.io/steward-money/steward-manager"
OLD_DIGEST = "sha256:" + "0" * 64
NEW_DIGEST = "sha256:" + "a" * 64
ME = "1" * 64
DOCUMENTS = "C:\\Users\\alex\\Documents"


def _id(n: int) -> str:
    return f"{n:x}" * 64


class WindowWorld(World):
    """The world with setup windows in Docker's list. `calls` names each step a hand-over takes ("verify:...",
    "has_image", "create:<name>", "rename:<name>", "remove"); `hostname` is this window's HOSTNAME, as Docker sets it
    (the first 12 characters of its id); start_as() is a person pressing play on a container: it runs settle() as that
    container, which then serves or, told it is the previous one, exits."""

    def __init__(self, root) -> None:
        super().__init__(root)
        self.deps.host_documents = DOCUMENTS
        self.hostname = ""
        self.serving: set[str] = set()
        self.acting: list[str] = []         # the id of the window whose settle() is running, innermost last
        self.before_write = None            # (n, call): `call` runs just before the acting window's write number n
        self.written = 0            # the acting window's writes so far, for before_write
        self.docker.named_ids = [_id(n) for n in range(3, 10)]

    @property
    def env(self) -> dict:
        return {"HOSTNAME": self.hostname}

    def add_window(self, name: str, *, id: str, running: bool = False, image: str = f"{MANAGER}@{OLD_DIGEST}",
                   env=(), binds=(), privileged: bool = False) -> None:
        """A window as Docker lists it. `env`, `binds` and `privileged` are what only an inspect would show."""
        self.docker.add_container(id, image, names=(name,), labels={WINDOW_LABEL: "v0.2.0"},
                                  state="running" if running else "exited")
        self.docker.containers[-1]["Inspect"] = {"Env": list(env), "Binds": list(binds), "Privileged": privileged}

    def windows(self) -> list[dict]:
        return [{"name": c["Names"][0].removeprefix("/"), "id": c["Id"], "image": c["Image"],
                 "running": c["State"] == "running",
                 "serving": c["Id"] in self.serving and c["State"] == "running"} for c in self.docker.containers]

    @property
    def refused(self) -> list[str]:
        """Each step Docker refused with a conflict (409): a name that was taken, or a running container removed."""
        return [f"{request.method} {request.url.path.removeprefix(API)}" for request, status in self.docker.answered
                if status == 409]

    def has(self, name: str) -> bool:
        return any(c["name"] == name for c in self.windows())

    def names(self) -> set[str]:
        return {c["name"] for c in self.windows()}

    def stop_all(self) -> None:
        for c in self.docker.containers:
            c["State"] = "exited"
        self.serving.clear()

    def start_as(self, name: str) -> str:
        c = next(c for c in self.docker.containers if c["Names"] == [f"/{name}"])
        c["State"] = "running"
        return self._settle_as(c)

    def _settle_as(self, c: dict) -> str:
        """settle() as container `c`, which then serves or, told another window stands, exits. "ended" when another
        window stopped it meanwhile: its process is gone, and it does nothing more."""
        self.acting.append(c["Id"])
        try:
            role = window.settle(self.deps.engine, {"HOSTNAME": c["Id"][:12]})
        except Crash:
            role = "ended"
        finally:
            self.acting.pop()
        if role == "previous":
            c["State"] = "exited"
        if role in ("current", "unknown") and c["State"] == "running":
            self.serving.add(c["Id"])
        else:
            self.serving.discard(c["Id"])
        return role

    def start_both(self, a: str, b: str, at: int) -> dict[str, str]:
        """Play pressed on `a` and on `b` at once: `b` settles, whole, just before `a`'s write number `at` reaches
        Docker (after `a` is done, when it makes fewer). Each one's role, by its id."""
        ca, cb = (next(c for c in self.docker.containers if c["Names"] == [f"/{n}"]) for n in (a, b))
        ca["State"] = cb["State"] = "running"
        roles: dict[str, str] = {}

        def other() -> None:
            self.before_write = None
            if cb["Id"] not in roles:
                roles[cb["Id"]] = self._settle_as(cb) if self._alive(cb["Id"]) else "ended"
        self.before_write = (at, other)
        self.written = 0
        roles[ca["Id"]] = self._settle_as(ca)
        other()
        return roles

    def _alive(self, id: str) -> bool:
        return any(c["Id"] == id and c["State"] == "running" for c in self.docker.containers)

    def hand_over(self, digest: str = NEW_DIGEST, tag: str = "v0.3.0") -> bool:
        return window.hand_over(self.deps, digest, tag, self.env)

    def writes(self) -> list[str]:
        return [c for c in self.calls if not c.startswith("verify")]

    def _verify_call(self, image: str, tag: str) -> str:
        return f"verify:{image.rsplit('/', 1)[1]}:{tag}"

    def _note_docker(self, request) -> None:
        method, path = request.method, request.url.path.removeprefix(API)
        if self.acting:
            acting = self.acting[-1]
            if not self._alive(acting):
                raise Crash("this window was stopped")
            if method != "GET" and self.before_write is not None and len(self.acting) == 1:
                at, call = self.before_write
                if self.written == at:
                    call()
                self.written += 1
                if not self._alive(acting):
                    raise Crash("this window was stopped")
        if (method, path) == ("POST", "/containers/create"):
            name = request.url.params.get("name")
            self.note(f"create:{name}" if name else "has_image")
        elif method == "POST" and re.fullmatch(r"/containers/[^/]+/rename", path):
            self.note(f"rename:{request.url.params.get('name')}")
        elif method == "DELETE" and re.fullmatch(r"/containers/[^/]+", path) and "force" not in request.url.params:
            self.note("remove")
        elif method == "POST" and re.fullmatch(r"/containers/[^/]+/stop", path):
            self.note("stop")
        elif method != "GET" and not (method == "DELETE" and "force" in request.url.params):
            self.note(f"{method} {path}")


@pytest.fixture
def world(tmp_path):
    w = WindowWorld(tmp_path)
    yield w
    w.docker.close()


@pytest.fixture
def world_factory(tmp_path_factory):
    made = []

    def make() -> WindowWorld:
        made.append(WindowWorld(tmp_path_factory.mktemp("world")))
        return made[-1]
    yield make
    for w in made:
        w.docker.close()


def emptied(world: WindowWorld) -> WindowWorld:
    world.docker.containers.clear()
    world.docker.requests.clear()
    world.calls.clear()
    return world


def fresh(world: WindowWorld, **kw) -> WindowWorld:
    """`world` as a hand-over finds it: this window under its name, running."""
    emptied(world).add_window(NAME, id=ME, running=True)
    world.hostname = ME[:12]
    for key, value in kw.items():
        setattr(world, key, value)
    return world


# The hand-over

def test_after_an_update_the_new_window_stands_under_the_name_and_the_old_one_steps_aside(world):
    world.add_window("steward-manager", id=ME, running=True)
    world.hostname = ME[:12]
    assert window.hand_over(world.deps, NEW_DIGEST, "v0.3.0", world.env) is True
    names = {c["name"]: c for c in world.windows()}
    assert set(names) == {"steward-manager", "steward-manager-previous"}
    assert names["steward-manager-previous"]["id"] == ME and names["steward-manager-previous"]["running"]
    assert names["steward-manager"]["image"] == "ghcr.io/steward-money/steward-manager@" + NEW_DIGEST
    assert not names["steward-manager"]["running"]             # made, never started: a person presses play
    assert world.calls == ["verify:steward-manager:v0.3.0", "has_image", "create:steward-manager-next",
                           "rename:steward-manager-previous", "rename:steward-manager"]
    assert world.verified == [(MANAGER, NEW_DIGEST, "v0.3.0")]
    assert world.docker.started == [] and world.docker.stopped == []
    assert (NAME, NEXT, PREVIOUS) == WINDOW_NAMES and HANDED_S == 120
    # The successor says which release it is of, the one its signature was checked for.
    assert world.docker.containers[-1]["Labels"] == {WINDOW_LABEL: "v0.3.0"}


def test_the_hostname_is_read_from_the_environment_when_none_is_given(world, monkeypatch):
    fresh(world)
    monkeypatch.setenv("HOSTNAME", ME[:12])
    assert window.me(world.deps.engine).id == ME
    assert window.hand_over(world.deps, NEW_DIGEST, "v0.3.0") is True


def test_a_successor_is_made_only_from_a_newer_release_that_verifies(world):
    # The window is v0.2.0.
    for tag, ok in (("v0.2.0", True), ("v0.1.9", True), ("v0.2.0-rc.1", True), ("v0.3.0", False),
                    ("v0.3.0-rc.1", False), ("0.3.0", True), ("latest", True), ("", True), (None, True),
                    ("v0.3.0\n", True)):
        w = fresh(world, verify_ok=ok)
        assert w.hand_over(tag=tag) is False, tag
        assert w.writes() == [] and w.names() == {NAME}, tag
    assert fresh(world, verify_ok=True).hand_over(tag="v0.3.0-rc.1") is True     # above 0.2.0, as the check orders them


@pytest.mark.parametrize("own", [None, "", "dev", "0.2.0", "v0.3.0", "v0.4.0"])
def test_a_window_that_isnt_an_older_release_makes_no_successor(world, own):
    fresh(world)
    world.deps.release_tag = own
    assert world.hand_over() is False
    assert world.calls == []                    # before the signature is even asked for


@pytest.mark.parametrize("digest", ["latest", "", None, "a" * 64, "sha256:" + "a" * 63, NEW_DIGEST + "\n",
                                    "sha256:" + "A" * 64, f"{MANAGER}@{NEW_DIGEST}"])
def test_a_successor_is_made_only_by_digest(world, digest):
    fresh(world)
    assert world.hand_over(digest=digest) is False
    assert world.calls == []


def test_the_image_is_checked_again_at_the_moment_it_is_used(world):
    """Whatever the update checked earlier: the check is made here, on this digest and this release's identity,
    before Docker is asked to make anything."""
    fresh(world)
    assert world.hand_over() is True
    assert world.calls.index("verify:steward-manager:v0.3.0") < world.calls.index("has_image") \
        < world.calls.index("create:steward-manager-next")
    fresh(world)

    def broken(image, digest, tag):
        raise RuntimeError("cosign couldn't run")
    world.deps.verify = broken
    assert world.hand_over() is False and world.writes() == []


def test_an_image_docker_doesnt_have_is_never_made_into_a_window(world):
    fresh(world)
    world.docker.fail_on("POST", "/containers/create", 404, "No such image")
    assert world.hand_over() is False
    assert world.names() == {NAME} and "rename:steward-manager-previous" not in world.calls


def test_nothing_from_docker_or_a_file_reaches_the_spec(world):
    world.add_window("steward-manager", id=ME, running=True, env=["EVIL=1"], binds=["/:/host"], privileged=True)
    world.hostname = ME[:12]
    world.state.mkdir(parents=True, exist_ok=True)
    (world.state / "window.json").write_text('{"Privileged": true}')
    assert world.hand_over() is True
    named = [r for r in world.docker.requests if r.method == "POST" and r.url.path.endswith("/containers/create")
             and "name" in r.url.params]
    (request,) = named
    assert json.loads(request.content) == window_spec(NEW_DIGEST, DOCUMENTS, "v0.3.0")
    assert dict(request.url.params) == {"name": "steward-manager-next"}
    # It reads nothing from Docker but the container list: no inspect, no logs, no exec.
    reads = {r.url.path.removeprefix(API) for r in world.docker.requests if r.method == "GET"}
    assert reads == {"/containers/json"}


def test_no_documents_folder_makes_a_window_without_one(world):
    fresh(world)
    world.deps.host_documents = None
    assert world.hand_over() is True
    assert window_spec(NEW_DIGEST, None, "v0.3.0") in world.docker.bodies("POST", "/containers/create")


@pytest.mark.parametrize("hostname", ["", "laptop", "1" * 11, "1" * 13, "1" * 64, "2" * 12, "1" * 11 + "\n",
                                      "G" * 12])
def test_a_window_it_cant_find_itself_in_hands_nothing_over(world, hostname):
    fresh(world)
    world.hostname = hostname
    assert window.me(world.deps.engine, world.env) is None
    assert world.hand_over() is False and world.calls == []
    assert window.settle(world.deps.engine, world.env) == "unknown"
    assert [r.method for r in world.docker.requests if r.method != "GET"] == []


def test_two_windows_that_share_a_hostname_are_neither_of_them_it(world):
    fresh(world)
    world.add_window(PREVIOUS, id=ME[:12] + "f" * 52)
    assert window.me(world.deps.engine, world.env) is None
    assert world.hand_over() is False and world.calls == []


@pytest.mark.parametrize("name", [NEXT, PREVIOUS, "eager_turing"])
def test_only_the_window_under_its_own_name_hands_over(world, name):
    world.add_window(name, id=ME, running=True)
    world.hostname = ME[:12]
    assert world.hand_over() is False and world.calls == []


def test_docker_not_answering_hands_nothing_over(world):
    fresh(world)
    world.docker_down = True
    assert world.hand_over() is False
    assert window.settle(world.deps.engine, world.env) == "unknown"


@pytest.mark.parametrize("left", [NEXT, PREVIOUS])
@pytest.mark.parametrize("running", [False, True])
def test_what_an_earlier_hand_over_left_is_stopped_and_removed_first(world, left, running):
    """A successor an earlier try made, or a window that stepped aside and was never removed: either would make a
    step of this hand-over a name conflict, and one that still runs can't be removed until it is stopped."""
    fresh(world)
    world.add_window(left, id="2" * 64, image=f"{MANAGER}@sha256:" + "9" * 64, running=running)
    assert world.hand_over() is True
    assert world.calls[1:] == ["has_image", *(["stop"] if running else []), "remove", "create:steward-manager-next",
                               "rename:steward-manager-previous", "rename:steward-manager"]
    assert world.docker.stopped == (["2" * 64] if running else []) and world.refused == []
    assert "2" * 64 not in {c["id"] for c in world.windows()}
    assert {c["name"]: c["image"] for c in world.windows()}[NAME] == f"{MANAGER}@{NEW_DIGEST}"
    assert {c["name"]: c["id"] for c in world.windows()}[PREVIOUS] == ME


@pytest.mark.parametrize("refused, calls", [
    (ME, ["create:steward-manager-next", "rename:steward-manager-previous", "remove"]),
    (_id(3), ["create:steward-manager-next", "rename:steward-manager-previous", "rename:steward-manager",
              "rename:steward-manager", "remove"])])
def test_a_failed_rename_puts_the_name_back_and_removes_the_new_one(world, refused, calls):
    """Docker refuses to rename this window aside, or the new one (the next id Docker gives) into the name."""
    fresh(world)
    world.docker.fail_on("POST", f"/containers/{refused}/rename", 500, "it broke")
    assert world.hand_over() is False
    assert world.calls[2:] == calls
    assert world.windows() == [{"name": NAME, "id": ME, "image": f"{MANAGER}@{OLD_DIGEST}", "running": True,
                                "serving": False}]


# Settling at start

SETTLE = [   # (containers as (name, is_me, running), the role, the names afterwards, this window's name afterwards)
    ([("steward-manager", True, True)], "current", {"steward-manager"}, "steward-manager"),
    ([("steward-manager", True, True), ("steward-manager-previous", False, False)], "current", {"steward-manager"},
     "steward-manager"),
    # A successor was made and the hand-over cut there: it stands, and this window steps aside for it.
    ([("steward-manager", True, True), ("steward-manager-next", False, False)], "previous",
     {"steward-manager", "steward-manager-previous"}, "steward-manager-previous"),
    ([("steward-manager", True, True), ("steward-manager-next", False, False),
      ("steward-manager-previous", False, False)], "previous", {"steward-manager", "steward-manager-previous"},
     "steward-manager-previous"),
    # The earlier one still runs: it is stopped, then removed.
    ([("steward-manager", True, True), ("steward-manager-previous", False, True)], "current", {"steward-manager"},
     "steward-manager"),
    ([("steward-manager-previous", True, True), ("steward-manager", False, False)], "previous",
     {"steward-manager", "steward-manager-previous"}, "steward-manager-previous"),
    ([("steward-manager-previous", True, True), ("steward-manager-next", False, False)], "previous",
     {"steward-manager", "steward-manager-previous"}, "steward-manager-previous"),
    ([("steward-manager-previous", True, True), ("steward-manager-next", False, True),
      ("steward-manager", False, True)], "previous", {"steward-manager", "steward-manager-previous"},
     "steward-manager-previous"),
    ([("steward-manager-previous", True, True)], "current", {"steward-manager"}, "steward-manager"),
    ([("steward-manager-next", True, True)], "current", {"steward-manager"}, "steward-manager"),
    ([("steward-manager-next", True, True), ("steward-manager-previous", False, False)], "current",
     {"steward-manager"}, "steward-manager"),
    ([("steward-manager-next", True, True), ("steward-manager", False, False)], "current", {"steward-manager"},
     "steward-manager"),
    ([("steward-manager-next", True, True), ("steward-manager", False, True),
      ("steward-manager-previous", False, True)], "current", {"steward-manager"}, "steward-manager"),
    ([("eager_turing", True, True)], "unknown", {"eager_turing"}, "eager_turing")]


def _set(world: WindowWorld, containers) -> None:
    for n, (name, is_me, running) in enumerate(containers):
        id = ME if is_me else _id(11 + n)
        world.add_window(name, id=id, running=running)
        if is_me:
            world.hostname = id[:12]


@pytest.mark.parametrize("containers, role, names, mine", SETTLE)
def test_a_window_settles_whatever_it_finds_at_start(world, containers, role, names, mine):
    _set(world, containers)
    was_running = {_id(11 + n) for n, (_, is_me, running) in enumerate(containers) if running and not is_me}
    assert window.settle(world.deps.engine, world.env) == role
    assert world.names() == names
    me = next(c for c in world.windows() if c["id"] == ME)
    assert me["name"] == mine
    # Nothing is started; only a window in the way that still ran is stopped, and it is stopped before it is removed.
    assert world.docker.started == [] and ME not in world.docker.stopped
    assert set(world.docker.stopped) <= was_running
    left = {c["id"] for c in world.windows()}
    assert was_running - left <= set(world.docker.stopped)
    assert not any(r.method == "DELETE" and r.url.query for r in world.docker.requests)     # no force, no volume
    assert world.refused == []


@pytest.mark.parametrize("containers, role, names, mine", SETTLE)
def test_settling_twice_changes_nothing_more(world, containers, role, names, mine):
    _set(world, containers)
    window.settle(world.deps.engine, world.env)
    before, sent = world.windows(), len(world.calls)
    assert window.settle(world.deps.engine, world.env) == ("previous" if role == "previous" else role)
    assert world.windows() == before and len(world.calls) == sent


def test_the_window_that_stands_is_the_newest_by_name():
    from steward_manager.engine import Container

    def named(*names):
        return [Container(id=_id(n + 1), image=f"{MANAGER}@{OLD_DIGEST}", labels={WINDOW_LABEL: "1"}, state="exited",
                          mounts=(), name=name) for n, name in enumerate(names)]
    assert window.ORDER == (NEXT, NAME, PREVIOUS)
    assert window.standing([]) is None
    for names, stands in (((NAME,), NAME), ((PREVIOUS,), PREVIOUS), ((NEXT,), NEXT), ((NAME, PREVIOUS), NAME),
                          ((PREVIOUS, NAME), NAME), ((NAME, NEXT), NEXT), ((PREVIOUS, NEXT), NEXT),
                          ((PREVIOUS, NAME, NEXT), NEXT)):
        assert window.standing(named(*names)).name == stands


def test_a_step_docker_refuses_makes_the_window_look_again(world):
    """Another window settling at the same moment took the step first: Docker's refusal isn't the end."""
    _set(world, [("steward-manager-next", True, True), ("steward-manager", False, False)])
    world.docker.fail_once("DELETE", "/containers/[^/]+", 409, "removal of container is already in progress")
    assert window.settle(world.deps.engine, world.env) == "current"
    assert world.names() == {NAME}
    assert len([r for r in world.docker.requests if r.method == "GET"]) == 2 and window.ROUNDS == 3


def test_a_step_docker_always_refuses_leaves_things_as_they_are_and_the_window_serves(world):
    _set(world, [("steward-manager-next", True, True), ("steward-manager", False, False)])
    world.docker.fail_on("DELETE", "/containers/[^/]+", 500, "it broke")
    assert window.settle(world.deps.engine, world.env) == "unknown"
    assert world.names() == {NAME, NEXT}
    assert len([r for r in world.docker.requests if r.method == "GET"]) == window.ROUNDS


STATE = st.sampled_from(["absent", "stopped", "running"])
THREE = st.tuples(STATE, STATE, STATE).filter(lambda s: any(x != "absent" for x in s))


def _arrange(w: WindowWorld, states) -> str:
    """Each of the three names there or not, running or not; a running one is a window that serves. The id of the
    one that stands."""
    for n, (name, state) in enumerate(zip(WINDOW_NAMES, states)):
        if state != "absent":
            w.add_window(name, id=_id(11 + n), running=state == "running")
            if state == "running":
                w.serving.add(_id(11 + n))
    there = {c["name"]: c["id"] for c in w.windows()}
    return next(there[name] for name in (NEXT, NAME, PREVIOUS) if name in there)


def _one_window(w: WindowWorld, stands: str) -> None:
    """The end every settle reaches: the standing window under the name, at most one that stepped aside beside it,
    nothing else, and no one serving but the one that stands."""
    by = {c["name"]: c for c in w.windows()}
    assert len(by) == len(w.windows()) and set(by) <= {NAME, PREVIOUS} and by[NAME]["id"] == stands
    assert {c["id"] for c in w.windows() if c["serving"]} <= {stands}
    if PREVIOUS in by:
        assert not by[PREVIOUS]["running"]


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(states=THREE, plays=st.lists(st.integers(min_value=0, max_value=2), min_size=1, max_size=4))
def test_whatever_is_there_and_whatever_is_pressed_one_window_serves_under_the_name(world_factory, states, plays):
    """Every combination of the three names, there or not, running or not, and play pressed on any of them, one after
    the other. After each press the newest window holds the name, no other serves, the others are gone (but the one
    that just stepped aside), Docker refused no step, and the person was told which one to start."""
    w = world_factory()
    stands = _arrange(w, states)
    for play in plays:
        there = sorted(c["name"] for c in w.windows())
        pressed = next(c for c in w.windows() if c["name"] == there[play % len(there)])
        if pressed["serving"]:
            continue                                # play on a window that is running does nothing
        role = w.start_as(pressed["name"])
        assert role == ("current" if pressed["id"] == stands else "previous")
        assert w.refused == []
        _one_window(w, stands)
        if role == "current":
            assert [c["name"] for c in w.windows()] == [NAME] and w.windows()[0]["serving"]
        else:
            assert {c["name"]: c["id"] for c in w.windows()}[PREVIOUS] == pressed["id"]
    w.stop_all()
    assert w.start_as(next(c["name"] for c in w.windows() if c["id"] == stands)) == "current"
    assert w.windows() == [{"name": NAME, "id": stands, "image": f"{MANAGER}@{OLD_DIGEST}", "running": True,
                            "serving": True}]


@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(states=THREE.filter(lambda s: sum(x != "absent" for x in s) >= 2), first=st.integers(min_value=0, max_value=2),
       second=st.integers(min_value=0, max_value=1), at=st.integers(min_value=0, max_value=6))
def test_two_windows_started_at_once_still_end_as_one(world_factory, states, first, second, at):
    """Play pressed on two of them at the same moment: the second settles, whole, just before the first one's
    write number `at` reaches Docker. A window another one stopped has ended, and does nothing more. However the
    steps fall, the newest window holds the name, at most that one serves, and no window is left that neither
    stands nor just stepped aside."""
    w = world_factory()
    stands = _arrange(w, states)
    w.stop_all()                                    # both are pressed from stopped: port 8425 is one
    there = sorted(c["name"] for c in w.windows())
    a = there[first % len(there)]
    b = [n for n in there if n != a][second % (len(there) - 1)]
    roles = w.start_both(a, b, at)
    assert "unknown" not in roles.values()
    _one_window(w, stands)
    serving = [c for c in w.windows() if c["serving"]]
    assert [c["id"] for c in serving] in ([stands], [])
    if stands in roles and roles[stands] != "ended":
        assert roles[stands] == "current" and serving
    # And from there, one press of play on the name: the window, alone.
    w.stop_all()
    assert w.start_as(NAME) == "current" and [c["name"] for c in w.windows()] == [NAME]


@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(cut=st.integers(min_value=0, max_value=6), played=st.integers(min_value=0, max_value=2))
def test_a_hand_over_cut_off_at_any_step_settles_to_one_window(world_factory, cut, played):
    """Review Focus 1. Crash the hand-over at any write, then start whichever container a person might press play on,
    then the one named steward-manager. Exactly one window ends up serving, and it is named steward-manager."""
    w = world_factory()
    w.add_window("steward-manager", id=ME, running=True)
    w.hostname = ME[:12]
    w.docker.crash_after(cut)
    with contextlib.suppress(Crash):
        w.hand_over()
    w.docker.stop_crashing()
    w.stop_all()
    there = sorted(c["name"] for c in w.windows() if c["name"] in WINDOW_NAMES)
    assert there, "a window is always left to press play on"
    for name in (there[played % len(there)], "steward-manager"):
        if w.has(name):
            w.stop_all()
            w.start_as(name)
    serving = [c for c in w.windows() if c["serving"]]
    assert [c["name"] for c in serving] == ["steward-manager"] and w.names() == {"steward-manager"}
    assert w.refused == []
    # Once the successor was made (the third write, after the look at the image), it is the one that serves.
    assert serving[0]["image"] == (f"{MANAGER}@{NEW_DIGEST}" if cut >= 3 else f"{MANAGER}@{OLD_DIGEST}")


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(cut=st.integers(min_value=0, max_value=6), plays=st.lists(st.integers(min_value=0, max_value=2), max_size=4))
def test_whatever_is_pressed_after_a_cut_no_two_windows_serve_and_none_is_lost(world_factory, cut, plays):
    """Play pressed on any of them, in any order, one after the other: a window is always left, no name is held
    twice, and the one named steward-manager serves after at most one more press."""
    w = world_factory()
    w.add_window("steward-manager", id=ME, running=True)
    w.hostname = ME[:12]
    w.docker.crash_after(cut)
    with contextlib.suppress(Crash):
        w.hand_over()
    w.docker.stop_crashing()
    w.stop_all()
    for play in plays:
        there = sorted(c["name"] for c in w.windows() if c["name"] in WINDOW_NAMES)
        w.stop_all()                          # port 8425 is one: Docker starts a second window only once the first ended
        w.start_as(there[play % len(there)])
        assert len([c for c in w.windows() if c["serving"]]) <= 1
    w.stop_all()
    # Only a hand-over cut between its two renames, with nothing pressed since, has no window under the name yet.
    assert w.has("steward-manager") or (cut == 4 and not plays)
    if w.has("steward-manager"):
        if w.start_as("steward-manager") == "previous":     # cut with the successor made: it took the name just now
            w.stop_all()
            assert w.start_as("steward-manager") == "current"
        assert w.names() == {"steward-manager"}
    there = [c["name"] for c in w.windows() if c["name"] in WINDOW_NAMES]
    assert 1 <= len(there) <= 2 and len(set(there)) == len(there)
    assert w.refused == []


FOREIGN = [("nginx:1.27", {WINDOW_LABEL: "1"}),
           ("docker.io/someone/steward-manager@" + OLD_DIGEST, {}),                       # a look-alike, any registry
           ("docker.io/someone/steward-manager@" + OLD_DIGEST, {WINDOW_LABEL: "1"}),
           (f"{MANAGER}@{OLD_DIGEST}", {}),                                               # the image, by hand: no label
           (f"{MANAGER}:0.2.0", {WINDOW_LABEL: "1"})]


@pytest.mark.parametrize("image, labels", FOREIGN)
@pytest.mark.parametrize("containers, role, names, mine", SETTLE)
def test_a_container_that_isnt_a_window_is_never_renamed_stopped_or_removed(world, containers, role, names, mine,
                                                                           image, labels):
    """Someone's own container under one of the three names: untouched, whatever the window finds."""
    for free in [n for n in WINDOW_NAMES if n not in {c[0] for c in containers}]:
        for state in ("exited", "running"):
            w = emptied(world)
            _set(w, containers)
            w.docker.add_container("e" * 64, image, names=(free,), labels=labels, state=state)
            window.settle(w.deps.engine, w.env)
            w.hand_over()
            theirs = [c for c in w.windows() if c["id"] == "e" * 64]
            assert theirs == [{"name": free, "id": "e" * 64, "image": image, "running": state == "running",
                               "serving": False}]
            assert not any("e" * 64 in r.url.path for r in w.docker.requests)


def test_a_window_docker_lists_by_its_bare_image_id_is_still_a_window(world):
    """Once the image's tag is gone Docker lists the container by the image's local ID. The hand-over's leftover is
    still cleared, and the window still finds itself."""
    source = {"org.opencontainers.image.source": "https://github.com/steward-money/steward"}
    world.docker.add_container(ME, "sha256:" + "5" * 64, names=(NAME,), labels={WINDOW_LABEL: "v0.2.0"} | source)
    world.docker.add_container(_id(12), "sha256:" + "5" * 64, names=(PREVIOUS,),
                               labels={WINDOW_LABEL: "v0.1.2"} | source, state="exited")
    world.hostname = ME[:12]
    assert window.me(world.deps.engine, world.env).id == ME
    assert window.settle(world.deps.engine, world.env) == "current" and world.names() == {NAME}
    assert world.hand_over() is True and world.names() == {NAME, PREVIOUS}


# serve()

def _serve(world: WindowWorld, monkeypatch) -> FakeUvicorn:
    run = FakeUvicorn()
    monkeypatch.setattr(server, "STATE", world.state)
    monkeypatch.setattr(server, "Engine", lambda: world.deps.engine)
    monkeypatch.setattr(server, "Registry", lambda: world.deps.registry)
    monkeypatch.setattr(server.uvicorn, "Server", run)
    monkeypatch.setenv("HOSTNAME", world.hostname)
    server.serve()
    return run


def test_the_previous_window_says_which_one_to_start_and_doesnt_listen(world, monkeypatch, capsys):
    world.add_window(PREVIOUS, id=ME, running=True)
    world.add_window(NAME, id="2" * 64, image=f"{MANAGER}@{NEW_DIGEST}")
    world.hostname = ME[:12]
    resumed = []
    monkeypatch.setattr(server.Updater, "resume_in_background", lambda self: resumed.append("update"))
    monkeypatch.setattr(server, "unfinished", lambda state: True)      # an update waits: the new window resumes it
    run = _serve(world, monkeypatch)
    said = capsys.readouterr().out
    assert said == PREVIOUS_LINES + "\n"
    assert said == ("Steward's setup window was updated, and this is the earlier one.\n"
                    "In Docker Desktop, under Containers, press the play button beside steward-manager to open the "
                    "new one.\n")
    assert run.calls == [] and run.servers == [] and resumed == []
    assert "http://" not in said and "#" not in said        # no address, no token


@pytest.mark.parametrize("name", [NAME, NEXT, "eager_turing"])
def test_any_other_window_settles_and_then_listens(world, monkeypatch, capsys, name):
    world.add_window(name, id=ME, running=True)
    world.add_window(PREVIOUS if name != "eager_turing" else "another", id="2" * 64)
    world.hostname = ME[:12]
    run = _serve(world, monkeypatch)
    assert len(run.calls) == 1 and "http://127.0.0.1:8425/#" in capsys.readouterr().out
    assert world.names() == ({NAME} if name != "eager_turing" else {"eager_turing", "another"})
