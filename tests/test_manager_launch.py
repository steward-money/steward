"""The launcher the pasted line runs (simple install, project 8): `python -m steward_manager launch`, in a container
that is given the Docker socket and goes when it is done. It removes an earlier setup window, only one with the
window's own label and name; makes the kept window from the one fixed spec; starts it; prints the address the window
printed; and exits. Docker is the fake in tests/manager_fakes.py."""
import contextlib
import re
import runpy

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from steward_manager import launch as launch_module
from steward_manager import server, window
from steward_manager.engine import WINDOW_LABEL, WINDOW_NAMES, Engine, window_spec
from steward_manager.launch import (EVERY_S, NAME_TAKEN, NEWER_HERE, NO_ADDRESS, NO_DOCKER, NOT_PINNED, WAIT_S,
                                    launch)
from steward_manager.server import start_lines
from tests.manager_fakes import Crash, FakeDocker

DIGEST = "sha256:" + "a" * 64
MANAGER = "ghcr.io/steward-money/steward-manager@" + DIGEST
TOKEN = "t" * 43
DOCUMENTS = "C:\\Users\\alex\\Documents"
OLD = "ghcr.io/steward-money/steward-manager@sha256:" + "0" * 64
ENV = {"STEWARD_WINDOW_DIGEST": DIGEST, "STEWARD_HOST_DOCUMENTS": DOCUMENTS, "STEWARD_RELEASE_TAG": "v0.2.0"}
LABELS = {WINDOW_LABEL: "1"}


class Run:
    """One launch on the fake: what it printed, its exit code, and a clock that moves only when slept on."""

    def __init__(self, docker, env=ENV) -> None:
        self.docker, self.said, self.now, self.slept = docker, [], 0.0, []
        self.code = launch(Engine(docker.transport), env, out=self.said.append, sleep=self.sleep,
                           monotonic=lambda: self.now)

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def docker(fake_docker):
    fake_docker.window_lines = (start_lines(TOKEN) + "\n").encode()
    return fake_docker


def calls(docker) -> list[str]:
    """Each request as "METHOD path?query", without the API version."""
    return [f"{r.method} {r.url.raw_path.decode().removeprefix('/v1.44')}" for r in docker.requests]


def test_the_launcher_makes_the_kept_window_starts_it_and_prints_its_address(docker):
    run = Run(docker)
    assert run.code == 0 and run.said == [start_lines(TOKEN)]
    (body,) = docker.bodies("POST", "/containers/create")
    assert body == window_spec(DIGEST, DOCUMENTS, "v0.2.0")
    assert body["Labels"] == {WINDOW_LABEL: "v0.2.0"}       # the window says which release it is of: this line's
    (window,) = docker.containers
    assert (window["Names"], window["Image"], window["State"]) == (["/steward-manager"], MANAGER, "running")
    assert calls(docker) == ["GET /containers/json?all=true", "POST /containers/create?name=steward-manager",
                             "POST /containers/probe1/start", "GET /containers/probe1/logs?stdout=true&stderr=true&tail=40"]


def test_a_second_paste_replaces_the_earlier_window_whether_it_runs_or_not(docker):
    for state in ("running", "exited", "created"):
        docker.containers.clear()
        docker.requests.clear()
        docker.add_container("old1", OLD, names=("steward-manager",), labels=LABELS, state=state)
        run = Run(docker)
        assert run.code == 0 and run.said == [start_lines(TOKEN)]
        (new,) = docker.containers
        assert (new["Names"], new["Image"], new["State"]) == (["/steward-manager"], MANAGER, "running")
        new_id = new["Id"]
        # The new window is made first, beside the earlier one; only then is that one stopped (when it runs) and
        # removed, never by force and never with a volume; then the new one takes the name and is started.
        assert calls(docker)[:-1] == [
            "GET /containers/json?all=true", "POST /containers/create?name=steward-manager-next",
            *(["POST /containers/old1/stop?t=10"] if state == "running" else []), "DELETE /containers/old1",
            f"POST /containers/{new_id}/rename?name=steward-manager", f"POST /containers/{new_id}/start"]


def test_every_window_name_an_update_left_is_cleared(docker):
    for i, name in enumerate(WINDOW_NAMES):
        docker.add_container(f"old{i}", OLD, names=(name,), labels=LABELS, state="exited" if i else "running")
    assert Run(docker).code == 0
    assert [(c["Names"], c["Image"]) for c in docker.containers] == [(["/steward-manager"], MANAGER)]
    assert sorted(docker.removed_containers) == ["old0", "old1", "old2"] and docker.stopped == ["old0"]
    assert [status for _, status in docker.answered if status >= 400] == []       # no step met a conflict


def test_only_a_container_with_the_windows_label_and_name_is_ever_removed(docker):
    """Nothing of Steward's, nothing of anyone else's: a container that has the name without the label, or the label
    under another name, is left as it is."""
    docker.add_container("s1", "ghcr.io/steward-money/steward@" + DIGEST, names=("steward-steward-1",),
                         labels={"app.stewardmoney.manager": "1", "com.docker.compose.project": "steward"},
                         mounts=({"Type": "volume", "Name": "steward_steward-data", "Source": "", "Destination": "/data"},))
    docker.add_container("x1", MANAGER, names=("my-window",), labels=LABELS)
    docker.add_container("x2", "nginx:1", names=("steward-manager-previous",))
    docker.add_container("x3", "docker.io/someone/steward-manager@" + DIGEST, names=("steward-manager-next",))
    run = Run(docker)
    assert run.code == 0
    assert docker.stopped == [] and docker.removed_containers == [] and docker.renamed == []
    assert {c["Id"] for c in docker.containers} == {"s1", "x1", "x2", "x3", "probe1"}


def test_a_name_someone_else_holds_is_said_and_nothing_is_touched(docker):
    docker.add_container("x1", "ghcr.io/steward-money/steward-manager:0.1.2", names=("steward-manager",))
    run = Run(docker)
    assert run.code == 1 and run.said == [NAME_TAKEN.format(name="steward-manager")]
    assert run.said == ["Another container is already named steward-manager, and this line didn't make it.\n"
                        "In Docker Desktop, under Containers, stop and delete steward-manager, then paste the line "
                        "again."]
    assert docker.stopped == [] and docker.removed_containers == [] and docker.started == []
    assert [c["Id"] for c in docker.containers] == ["x1"]
    assert [r.method for r in docker.requests] == ["GET"]           # said from the list alone: nothing was tried


@pytest.mark.parametrize("image, labels", [("nginx:1", {}), ("nginx:1", LABELS),
                                           ("docker.io/someone/steward-manager@" + DIGEST, LABELS),
                                           ("ghcr.io/steward-money/steward-manager:0.1.2", LABELS)])
def test_a_look_alike_in_the_way_of_the_new_window_is_said_and_nothing_is_touched(docker, image, labels):
    """With an earlier window here the new one is made under the next name first. Someone else's container under
    that name, whatever its image and labels say, is named; the earlier window stays as it was."""
    docker.add_container("old1", OLD, names=("steward-manager",), labels=LABELS)
    docker.add_container("x1", image, names=("steward-manager-next",), labels=labels)
    run = Run(docker)
    assert run.code == 1 and run.said == [NAME_TAKEN.format(name="steward-manager-next")]
    assert [r.method for r in docker.requests] == ["GET"]
    assert [(c["Id"], c["State"]) for c in docker.containers] == [("old1", "running"), ("x1", "running")]


def test_a_window_docker_lists_by_its_bare_image_id_is_replaced_too(docker):
    """Once the image's tag is gone Docker lists the window by its image's local ID; it is still the earlier window."""
    docker.add_container("old1", "sha256:" + "5" * 64, names=("steward-manager",), state="exited",
                         labels=LABELS | {"org.opencontainers.image.source": "https://github.com/steward-money/steward"})
    assert Run(docker).code == 0
    assert [(c["Names"], c["Image"]) for c in docker.containers] == [(["/steward-manager"], MANAGER)]


@pytest.mark.parametrize("here, own, replaced", [
    ("v0.3.0", "v0.2.0", False), ("v0.2.1", "v0.2.0", False), ("v0.3.0-rc.1", "v0.2.0", False),
    ("v0.2.0", "v0.2.0-rc.1", False), ("v0.2.0", None, False),
    ("v0.2.0", "v0.2.0", True), ("v0.1.2", "v0.2.0", True), ("v0.2.0-rc.1", "v0.2.0", True),
    ("1", "v0.2.0", True), ("1", None, True), ("", "v0.2.0", True), ("latest", "v0.2.0", True)])
@pytest.mark.parametrize("name", WINDOW_NAMES)
def test_an_older_line_never_replaces_a_newer_window(docker, here, own, replaced, name):
    """The window's label carries its release. A line for an equal or a newer release replaces it; an older line
    leaves it as it is and says, in one line, which release is here and how to get the line for it."""
    docker.add_container("old1", OLD, names=(name,), labels={WINDOW_LABEL: here}, state="exited")
    env = {k: v for k, v in {**ENV, "STEWARD_RELEASE_TAG": own}.items() if v is not None}
    run = Run(docker, env)
    if replaced:
        assert run.code == 0 and [c["Image"] for c in docker.containers] == [MANAGER]
        return
    assert run.code == 1 and [r.method for r in docker.requests] == ["GET"]
    assert [(c["Id"], c["Image"], c["Names"]) for c in docker.containers] == [("old1", OLD, [f"/{name}"])]
    (said,) = run.said
    assert said == NEWER_HERE.format(theirs=here[1:], own=f" ({own[1:]})" if own else "") and "\n" not in said
    if (here, own) == ("v0.3.0", "v0.2.0"):
        assert said == ("This computer already has the setup window of Steward 0.3.0, and this line is for an older "
                        "one (0.2.0). In Docker Desktop, under Containers, press the play button beside "
                        "steward-manager, or paste the line from Steward 0.3.0's release notes.")


def _hex(n: int) -> str:
    return f"{n:x}" * 64


def _press_play(docker, id: str) -> str:
    """Play pressed in Docker Desktop on the container `id`: it settles as a window does at start."""
    c = next(c for c in docker.containers if c["Id"] == id)
    c["State"] = "running"
    role = window.settle(Engine(docker.transport), {"HOSTNAME": id[:12]})
    if role == "previous":
        c["State"] = "exited"
    return role


@settings(max_examples=120, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(states=st.tuples(*[st.sampled_from(["absent", "stopped", "running"])] * 3), cut=st.integers(0, 8),
       then=st.sampled_from(["paste", "play"]), pressed=st.integers(0, 2))
def test_a_paste_cut_off_at_any_step_leaves_a_window_and_the_next_paste_or_play_recovers(states, cut, then, pressed):
    """Whatever windows were here, the launcher ended (the terminal closed, Docker restarted) after `cut` of its
    writes. A window is still here when one was, and the next paste, or play pressed on whatever is listed, ends
    with one window, under the name."""
    docker = FakeDocker()
    docker.window_lines = (start_lines(TOKEN) + "\n").encode()
    docker.named_ids = [_hex(n) for n in range(3, 9)]
    for n, (name, state) in enumerate(zip(WINDOW_NAMES, states)):
        if state != "absent":
            docker.add_container(_hex(11 + n), OLD, names=(name,), labels={WINDOW_LABEL: "v0.1.2"},
                                 state="running" if state == "running" else "exited")
    had = bool(docker.containers)
    docker.crash_after(cut)
    with contextlib.suppress(Crash):
        Run(docker)
    docker.stop_crashing()
    assert bool(docker.containers) or not had, "a window that was here is never left as none"
    assert len({c["Names"][0] for c in docker.containers}) == len(docker.containers)
    if then == "play" and docker.containers:
        for c in docker.containers:
            c["State"] = "exited"                   # Docker restarted: nothing runs
        listed = sorted(docker.containers, key=lambda c: c["Names"][0])
        role = _press_play(docker, listed[pressed % len(listed)]["Id"])
        if role == "previous":                      # told to press play beside steward-manager
            (named,) = [c for c in docker.containers if c["Names"] == ["/steward-manager"]]
            role = _press_play(docker, named["Id"])
        assert role == "current"
        (only,) = docker.containers
        assert only["Names"] == ["/steward-manager"] and only["State"] == "running"
    else:
        run = Run(docker)
        assert run.code == 0 and run.said == [start_lines(TOKEN)]
        (only,) = docker.containers
        assert (only["Names"], only["Image"], only["State"]) == (["/steward-manager"], MANAGER, "running")
    assert [(r.method, r.url.path) for r, status in docker.answered if status == 409] == []


def test_the_new_window_is_made_before_the_earlier_one_is_stopped(docker):
    """When Docker can't make the new window, the earlier one is as it was: still running, still under its name."""
    docker.add_container("old1", OLD, names=("steward-manager",), labels=LABELS, state="running")
    docker.fail_on("POST", "/containers/create", 500, "no space left on device")
    run = Run(docker)
    assert run.code == 1 and "no space left on device" in run.said[0]
    assert docker.stopped == [] and docker.removed_containers == [] and docker.renamed == []
    assert [(c["Id"], c["Names"], c["State"]) for c in docker.containers] == [("old1", ["/steward-manager"], "running")]


def test_a_start_that_fails_after_the_stop_is_put_right_by_the_next_paste(docker):
    """Port 8425 is someone else's: the new window is made and named, and can't start. The next paste, with the port
    free, replaces it and starts."""
    docker.add_container("old1", OLD, names=("steward-manager",), labels=LABELS, state="running")
    docker.fail_once("POST", "/containers/[^/]+/start", 500, "Bind for 127.0.0.1:8425 failed: port is already allocated")
    first = Run(docker)
    assert first.code == 1 and "port is already allocated" in first.said[0]
    assert [(c["Names"], c["Image"], c["State"]) for c in docker.containers] == [(["/steward-manager"], MANAGER, "created")]
    again = Run(docker)
    assert again.code == 0 and again.said == [start_lines(TOKEN)]
    assert [(c["Names"], c["Image"], c["State"]) for c in docker.containers] == [(["/steward-manager"], MANAGER, "running")]


@pytest.mark.parametrize("digest", [None, "", "latest", "a" * 64, "sha256:" + "a" * 63, "sha256:" + "A" * 64,
                                    DIGEST + "\n", DIGEST + " --privileged"])
def test_a_line_that_names_no_digest_starts_nothing(docker, digest):
    env = {k: v for k, v in {**ENV, "STEWARD_WINDOW_DIGEST": digest}.items() if v is not None}
    run = Run(docker, env)
    assert run.code == 2 and run.said == [NOT_PINNED] and docker.requests == []


def test_docker_not_answering_is_said(docker):
    docker.fail_on("GET", "/containers/json", 500, "Docker is starting")
    run = Run(docker)
    assert run.code == 1 and run.said == [NO_DOCKER] and docker.created == []


def test_a_window_docker_cant_start_is_said_in_dockers_words(docker):
    message = "driver failed programming external connectivity: Bind for 127.0.0.1:8425 failed: port is already allocated"
    docker.fail_on("POST", "/containers/[^/]+/start", 500, message)
    run = Run(docker)
    assert run.code == 1 and len(run.said) == 1
    assert message in run.said[0] and "8425" in run.said[0] and TOKEN not in run.said[0]


def test_the_launcher_waits_for_the_address_and_prints_it_once(docker):
    lines = docker.window_lines
    docker.window_lines = b""

    class Later(Run):
        def sleep(self, seconds: float) -> None:
            super().sleep(seconds)
            if len(self.slept) == 3:
                docker.window_lines = lines

    run = Later(docker)
    assert run.code == 0 and run.said == [start_lines(TOKEN)] and run.slept == [EVERY_S] * 3


def test_half_an_address_is_never_printed(docker):
    docker.window_lines = start_lines(TOKEN)[:start_lines(TOKEN).index(TOKEN) + 20].encode()
    run = Run(docker)
    assert run.code == 1 and run.said == [NO_ADDRESS] and TOKEN[:20] not in NO_ADDRESS


def test_a_window_that_never_says_its_address_is_said_and_the_launcher_still_ends(docker):
    docker.window_lines = b"Traceback (most recent call last):\n"
    run = Run(docker)
    assert run.code == 1 and run.said == [NO_ADDRESS]
    assert sum(run.slept) == pytest.approx(WAIT_S) and (WAIT_S, EVERY_S) == (30, 0.5)
    assert "Logs" in NO_ADDRESS and "steward-manager" in NO_ADDRESS


def test_a_log_docker_cant_give_yet_is_asked_for_again(docker):
    docker.fail_on("GET", "/containers/[^/]+/logs", 500, "not yet")
    run = Run(docker)
    assert run.code == 1 and run.said == [NO_ADDRESS] and len(run.slept) == WAIT_S / EVERY_S


@pytest.mark.parametrize("given, kept", [
    (DOCUMENTS, DOCUMENTS), ("$([Environment]::GetFolderPath('MyDocuments'))", "$([Environment]::GetFolderPath('MyDocuments'))"),
    ("/home/alex/Documents", "/home/alex/Documents"), ("", None), ("x\ny", None), ("d" * 401, None), (None, None)])
def test_the_window_is_given_the_documents_folder_the_line_named_and_nothing_else_typed(docker, given, kept):
    """Command Prompt hands the PowerShell expression on as it is written; the window is told exactly that."""
    env = {"STEWARD_WINDOW_DIGEST": DIGEST, "EVIL": "1", "STEWARD_MANAGER_LISTEN": "0.0.0.0"}
    if given is not None:
        env["STEWARD_HOST_DOCUMENTS"] = given
    assert Run(docker, env).code == 0
    (body,) = docker.bodies("POST", "/containers/create")
    assert body == window_spec(DIGEST, kept)                # and no release: this line's environment named none
    assert body["Env"] == ([f"STEWARD_HOST_DOCUMENTS={kept}"] if kept else [])


def test_the_launcher_asks_docker_only_what_it_needs(docker):
    """No inspect, no exec, no image pulled or removed, no volume touched."""
    docker.add_container("old1", MANAGER, names=("steward-manager",), labels=LABELS)
    Run(docker)
    shapes = {re.sub(r"/containers/(?!json|create)[^/?]+", "/containers/{id}", c.split("?")[0]) for c in calls(docker)}
    assert shapes == {"GET /containers/json", "POST /containers/{id}/stop", "DELETE /containers/{id}",
                      "POST /containers/create", "POST /containers/{id}/rename", "POST /containers/{id}/start",
                      "GET /containers/{id}/logs"}


def test_python_dash_m_launch_runs_the_launcher_and_exits_with_its_code(monkeypatch):
    ran = []
    monkeypatch.setattr(launch_module, "main", lambda: ran.append("launch") or 3)
    monkeypatch.setattr(server, "serve", lambda: ran.append("serve"))
    monkeypatch.setattr("sys.argv", ["steward_manager", "launch"])
    with pytest.raises(SystemExit) as e:
        runpy.run_module("steward_manager", run_name="__main__")
    assert ran == ["launch"] and e.value.code == 3


@pytest.mark.parametrize("argv", [[], ["serve"], ["launch", "x"], ["--launch"]])
def test_python_dash_m_with_anything_else_is_the_window(monkeypatch, argv):
    ran = []
    monkeypatch.setattr(launch_module, "main", lambda: ran.append("launch") or 0)
    monkeypatch.setattr(server, "serve", lambda: ran.append("serve"))
    monkeypatch.setattr("sys.argv", ["steward_manager", *argv])
    runpy.run_module("steward_manager", run_name="__main__")
    assert ran == ["serve"]
