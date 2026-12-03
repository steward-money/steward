"""Adopting an earlier install (simple install 3b): the window manages a Steward it didn't make, as it is, by reading
it. Adopting writes one record in the manager's own volume and changes nothing in Docker; Stop managing it here is the
Undo. The worlds are deploy/compose.yml (each profile), deploy/nas/compose.yml and deploy/compose.demo.yml on
FakeDocker, as a person who ran them by hand left them."""
import json
from datetime import datetime, timezone

import httpx2
import pytest

from steward_manager import targets
from steward_manager.adopt import (ADOPTED_FILE, Candidate, Refused, adopt, candidates, find_adopted, forget,
                                   read_adopted)
from steward_manager.engine import API, RUNNER_LABEL, Engine, ExecCmd
from steward_manager.existing import find
from steward_manager.project import Install, write_install
from steward_manager.registry import Registry
from steward_manager.server import Deps
from steward_manager.start import Starter
from steward_manager.updates import set_enabled
from steward_manager.restore_flow import Restorer, unfinished
from tests.manager_fakes import Crash, FakeCompose, FakeDocker, fake_verify, restore_answers

SOURCE = "https://github.com/steward-money/steward"
RELEASE = "ghcr.io/steward-money/steward:0.1.2"
STEWARD_ID = "a" * 64
DIGEST = "sha256:" + "d" * 64
BIND = "/home/alex/steward/deploy/data"
NAS_DATA = "/volume1/docker/steward/data"
COMMANDS = ["paths", "backups", "restore", "remove-kept", "reset-password-stdin", "people-json"]
PATHS = {"data_dir": "/data", "key_path": "/data/steward.key", "backups_dir": "/data/backups"}


def _release_labels(image: str = "steward", version: str = "0.1.2") -> dict:
    """What the release workflow's metadata-action puts on every image it publishes, the manager's included."""
    return {"org.opencontainers.image.source": SOURCE, "org.opencontainers.image.version": version,
            "org.opencontainers.image.title": "steward", "org.opencontainers.image.url": SOURCE + f"#{image}"}


def _compose(project: str, service: str, number: str = "1") -> dict:
    return {"com.docker.compose.project": project, "com.docker.compose.service": service,
            "com.docker.compose.container-number": number}


def _volume_mount(name: str, at: str = "/data") -> dict:
    return {"Type": "volume", "Name": name, "Source": f"/var/lib/docker/volumes/{name}/_data", "Destination": at}


def _bind(source: str, at: str = "/data") -> dict:
    return {"Type": "bind", "Source": source, "Destination": at}


def _volume(d, name: str, project: str) -> None:
    d.add_volume(name, {"com.docker.compose.project": project,
                        "com.docker.compose.volume": name.removeprefix(f"{project}_")})


def _manager(d) -> None:
    """The manager, as its pasted `docker run` starts it, its image carrying the release's labels."""
    d.add_container("m" * 64, "ghcr.io/steward-money/steward-manager:0.2.0", names=("steward-manager",),
                    labels=_release_labels("steward-manager", "0.2.0"),
                    mounts=(_bind("/var/run/docker.sock", "/var/run/docker.sock"), _volume_mount("steward-manager", "/state")))
    d.add_volume("steward-manager")


def _steward(d, data: dict, *, id: str = STEWARD_ID, project: str = "steward", name: str = "steward-steward-1",
             state: str = "running") -> None:
    """deploy/compose.yml's steward service, run by hand with docker compose up -d."""
    d.add_container(id, RELEASE, names=(name,), labels=_compose(project, "steward") | _release_labels(), state=state,
                    mounts=(data,), image_id="sha256:" + "6" * 64)


def _proxy(d, service: str) -> None:
    d.add_container("p" * 64, "ghcr.io/steward-money/steward-proxy:0.1.2", names=(f"steward-{service}-1",),
                    labels=_compose("steward", service) | _release_labels("steward-proxy"),
                    mounts=(_volume_mount("steward_caddy-data"),))
    _volume(d, "steward_caddy-data", "steward")


def build_world(d, name: str) -> None:
    _manager(d)
    if name == "hand_install_bind":                      # STEWARD_DATA_VOLUME left at ./data
        _steward(d, _bind(BIND))
    elif name == "hand_install_volume":                  # STEWARD_DATA_VOLUME=steward-data
        _steward(d, _volume_mount("steward_steward-data"))
        _volume(d, "steward_steward-data", "steward")
    elif name == "nas_layout":                           # deploy/nas/compose.yml with the https profile
        d.add_container("c" * 64, "steward:ae4dfcc", names=("steward",), mounts=(_bind(NAS_DATA),),
                        image_id="sha256:" + "6" * 64)
        d.add_container("t" * 64, "tailscale/tailscale:v1.104.1", names=("steward-tailscale",),
                        mounts=(_bind("/volume1/docker/steward/tailscale", "/var/lib/tailscale"),))
        d.add_container("p" * 64, "steward-proxy:ae4dfcc", names=("steward-proxy",),
                        mounts=(_bind("/volume1/docker/steward/caddy"),))
    elif name == "lan_profile":
        _steward(d, _bind(BIND))
        _proxy(d, "proxy-lan")
    elif name == "domain_profile":
        _steward(d, _bind(BIND))
        _proxy(d, "proxy")
    elif name == "tailscale_with_gateway":
        _steward(d, _volume_mount("steward_steward-data"))
        _volume(d, "steward_steward-data", "steward")
        d.add_container("t" * 64, "tailscale/tailscale:v1.104.1", names=("steward-tailscale-1",),
                        labels=_compose("steward", "tailscale"),
                        mounts=(_volume_mount("steward_tailscale-state", "/var/lib/tailscale"),
                                _bind("/home/alex/steward/deploy/tailscale/serve.json", "/config/serve.json")))
        _volume(d, "steward_tailscale-state", "steward")
        d.add_container("g" * 64, "ghcr.io/steward-money/steward-gateway:0.1.2", names=("steward-gateway-1",),
                        labels=_compose("steward", "gateway") | _release_labels("steward-gateway"),
                        mounts=(_volume_mount("steward_gateway-config", "/etc/steward-gateway"),
                                _volume_mount("steward_gateway-state", "/var/lib/steward-gateway")))
        for v in ("gateway-config", "gateway-state", "gateway-models"):
            _volume(d, f"steward_{v}", "steward")
    elif name == "demo":                                 # deploy/compose.demo.yml
        d.add_container("e" * 64, RELEASE, names=("steward-demo-steward-1",),
                        labels=_compose("steward-demo", "steward") | _release_labels(),
                        mounts=(_volume_mount("steward-demo_demo-data"),))
        _volume(d, "steward-demo_demo-data", "steward-demo")
    else:
        raise AssertionError(name)


def deps_on(d, state) -> Deps:
    """Deps on FakeDocker alone: compose, ghcr.io and cosign are there only to show they are never used."""
    def offline(request):
        raise httpx2.ConnectError("adopting never reaches ghcr.io", request=request)
    return Deps(engine=Engine(d.transport), compose=FakeCompose(), registry=Registry(transport=httpx2.MockTransport(offline)),
                verify=fake_verify(True), state_dir=state, shipped_dir=state / "shipped", dist_dir=state / "dist",
                token="t" * 43, release_tag="v0.2.0", now=lambda: datetime(2026, 11, 25, 9, 30, tzinfo=timezone.utc))


def only_candidate(d, state) -> Candidate:
    found, blocked = candidates(Engine(d.transport), state)
    assert blocked is None and len(found) == 1, (found, blocked)
    return found[0]


def exec_requests_for(d, *cmds: ExecCmd) -> set[tuple[str, str]]:
    """The requests each exec of one of `cmds` made: its create, its start and its exit code."""
    out = set()
    for i, e in enumerate(d.execs, start=1):        # FakeDocker numbers execs in the order they are made
        if e["cmd"] in cmds:
            out |= {("POST", f"{API}/containers/{e['container']}/exec"), ("POST", f"{API}/exec/exec{i}/start"),
                    ("GET", f"{API}/exec/exec{i}/json")}
    return out


def _readable(d):
    return {("GET", f"{API}/containers/json"), ("GET", f"{API}/volumes"), ("GET", f"{API}/info"),
            *exec_requests_for(d, ExecCmd.CAPABILITIES, ExecCmd.PATHS)}


def _adopt_by_hand_install(world, name: str = "lan_profile", container: str = "steward-steward-1"):
    build_world(world.docker, name)
    r = world.client.post("/api/adopt", json={"name": container}, headers=world.write_headers)
    assert r.status_code == 200, r.text
    return r


# Adopting

@pytest.mark.parametrize("world_name, data_kind, data_source", [
    ("hand_install_bind", "bind", BIND), ("hand_install_volume", "volume", "steward_steward-data"),
    ("nas_layout", "bind", NAS_DATA), ("lan_profile", "bind", BIND), ("domain_profile", "bind", BIND),
    ("tailscale_with_gateway", "volume", "steward_steward-data")])
def test_adopting_reads_and_changes_nothing(fake_docker, world_name, data_kind, data_source, tmp_path):
    build_world(fake_docker, world_name)
    deps = deps_on(fake_docker, tmp_path)
    a = adopt(deps, only_candidate(fake_docker, tmp_path).name)
    assert (a.data_kind, a.data_source) == (data_kind, data_source)
    assert {(r.method, r.url.path) for r in fake_docker.requests} <= _readable(fake_docker)
    assert fake_docker.created == fake_docker.stopped == fake_docker.started == fake_docker.removed_containers == []
    assert deps.compose.calls == []
    record = json.loads((tmp_path / ADOPTED_FILE).read_text())
    assert set(record) == {"name", "project", "service", "data_kind", "data_source", "adopted_at"}
    assert read_adopted(tmp_path) == a and a.adopted_at == "2026-11-25T09:30:00Z"
    assert find_adopted(deps.engine, a).name == a.name


def test_the_candidate_is_named_by_its_compose_labels_and_the_nas_one_by_its_name(fake_docker, tmp_path):
    build_world(fake_docker, "tailscale_with_gateway")
    c = only_candidate(fake_docker, tmp_path)
    assert c == Candidate(name="steward-steward-1", project="steward", service="steward", data_kind="volume",
                          data_source="steward_steward-data", image=RELEASE, running=True)
    nas = FakeDocker()
    build_world(nas, "nas_layout")
    assert only_candidate(nas, tmp_path) == Candidate(name="steward", project=None, service=None, data_kind="bind",
                                                      data_source=NAS_DATA, image="steward:ae4dfcc", running=True)


def test_a_stopped_install_can_be_adopted_and_says_so(fake_docker, tmp_path):
    _manager(fake_docker)
    _steward(fake_docker, _bind(BIND), state="exited")
    c = only_candidate(fake_docker, tmp_path)
    assert c.running is False
    adopt(deps_on(fake_docker, tmp_path), c.name)
    assert fake_docker.execs == [], "a stopped Steward is asked nothing"


def test_two_installs_are_never_chosen_between(world):
    build_world(world.docker, "hand_install_bind")
    world.docker.add_container("c" * 64, "steward:ae4dfcc", names=("steward",), mounts=(_bind(NAS_DATA),))
    found, blocked = candidates(world.deps.engine, world.state)
    assert blocked == "several" and {c.name for c in found} == {"steward-steward-1", "steward"}
    state = world.client.get("/api/state").json()
    assert (state["adoptable"], state["adopt_blocked"]) == (None, "several")
    for name in ("steward-steward-1", "steward"):
        r = world.client.post("/api/adopt", json={"name": name}, headers=world.write_headers)
        assert (r.status_code, r.json()) == (409, {"error": "several"})
    assert not (world.state / ADOPTED_FILE).exists()


def test_a_volume_left_behind_cant_be_adopted_and_still_refuses_a_fresh_start(world):
    _manager(world.docker)
    world.leave_volume("steward_steward-data", project="steward")
    assert candidates(world.deps.engine, world.state) == ([], "none_running")
    state = world.client.get("/api/state").json()
    assert (state["adoptable"], state["adopt_blocked"], state["adopted"]) == (None, "none_running", None)
    assert state["existing"]["foreign"] == [{"kind": "volume", "name": "steward_steward-data", "why": "volume"}]
    r = world.client.post("/api/adopt", json={"name": "steward-steward-1"}, headers=world.write_headers)
    assert (r.status_code, r.json()) == (409, {"error": "none_running"})
    s = Starter(world.deps, sleep=world.sleep, monotonic=world.clock)
    s.run()
    assert s.progress().error == "existing" and world.compose.calls == []


def test_a_name_that_isnt_the_candidates_is_refused_as_changed(world):
    build_world(world.docker, "hand_install_bind")
    r = world.client.post("/api/adopt", json={"name": "steward-manager"}, headers=world.write_headers)
    assert (r.status_code, r.json()) == (409, {"error": "changed"})
    assert not (world.state / ADOPTED_FILE).exists()


def test_beside_an_install_of_its_own_adopting_isnt_offered(world):
    build_world(world.docker, "hand_install_bind")
    write_install(world.state, Install("v0.2.0", DIGEST, "2026-11-24T10:00:00Z", "2026-11-24T10:00:05Z"))
    assert candidates(world.deps.engine, world.state) == ([], "own")
    r = world.client.post("/api/adopt", json={"name": "steward-steward-1"}, headers=world.write_headers)
    assert (r.status_code, r.json()) == (409, {"error": "own"})


def test_adopting_is_offered_with_where_the_books_are(world):
    build_world(world.docker, "lan_profile")
    state = world.client.get("/api/state").json()
    assert state["adoptable"] == {"name": "steward-steward-1", "data_shown": BIND, "running": True}
    assert (state["adopt_blocked"], state["adopted"], state["caps"]) == (None, None, [])


def test_a_volume_is_shown_as_a_docker_volume_and_a_windows_bind_as_windows_names_it(world):
    build_world(world.docker, "hand_install_volume")
    assert world.client.get("/api/state").json()["adoptable"]["data_shown"] == "Docker volume steward_steward-data"
    world.docker.containers = [c for c in world.docker.containers if c["Id"] != STEWARD_ID]
    world.docker.volumes = [v for v in world.docker.volumes if v["Name"] != "steward_steward-data"]
    _steward(world.docker, _bind("/run/desktop/mnt/host/c/Users/alex/steward/deploy/data"))
    world.docker.info |= {"OperatingSystem": "Docker Desktop", "KernelVersion": "6.6.87.2-microsoft-standard-WSL2"}
    assert world.client.get("/api/state").json()["adoptable"]["data_shown"] == "C:\\Users\\alex\\steward\\deploy\\data"


def test_after_adopting_the_install_is_no_longer_foreign(world):
    r = _adopt_by_hand_install(world, "lan_profile")
    assert r.json() == {"name": "steward-steward-1", "data_shown": BIND, "version": "0.1.2"}
    found = find(world.deps.engine, world.state)
    assert found.foreign == () and found.adopted == read_adopted(world.state)
    state = world.client.get("/api/state").json()
    assert state["existing"]["foreign"] == [] and state["adopted"] == r.json()
    assert (state["adoptable"], state["adopt_blocked"], state["running"]) == (None, None, True)
    t = targets.current(world.deps)
    assert t.kind == "adopted" and t.container.id == STEWARD_ID
    s = Starter(world.deps, sleep=world.sleep, monotonic=world.clock)
    s.run()
    assert s.progress().error == "existing" and world.compose.calls == [], "no second Steward beside an adopted one"


def test_switched_off_opening_the_window_on_an_adopted_install_asks_ghcr_io_nothing(world):
    """S21 for an adopted install: with the check off, the routes the window opens on, before adopting and after, send
    ghcr.io nothing, the download size included."""
    set_enabled(world.state, False)
    build_world(world.docker, "lan_profile")
    assert world.client.get("/api/state").json()["adoptable"]["name"] == "steward-steward-1"
    r = world.client.post("/api/adopt", json={"name": "steward-steward-1"}, headers=world.write_headers)
    assert r.status_code == 200, r.text
    for route in ("/api/state", "/api/update", "/api/update/progress"):
        assert world.client.get(route).status_code == 200
    assert world.registry.requests == [] and world.verified == []


def test_adopting_again_is_the_same_record(world):
    first = _adopt_by_hand_install(world, "hand_install_bind").json()
    before = (world.state / ADOPTED_FILE).read_bytes()
    r = world.client.post("/api/adopt", json={"name": "steward-steward-1"}, headers=world.write_headers)
    assert (r.status_code, r.json()) == (200, first) and (world.state / ADOPTED_FILE).read_bytes() == before


def test_another_install_appearing_beside_an_adopted_one_is_foreign_and_not_offered(world):
    _adopt_by_hand_install(world, "hand_install_bind")
    world.docker.add_container("c" * 64, "steward:ae4dfcc", names=("steward",), mounts=(_bind(NAS_DATA),))
    assert find(world.deps.engine, world.state).foreign[0].name == "steward"
    assert candidates(world.deps.engine, world.state) == ([], None)
    r = world.client.post("/api/adopt", json={"name": "steward"}, headers=world.write_headers)
    assert (r.status_code, r.json()) == (409, {"error": "changed"})
    assert read_adopted(world.state).name == "steward-steward-1"


def test_forget_is_the_undo(world):
    _adopt_by_hand_install(world, "tailscale_with_gateway")
    assert find(world.deps.engine, world.state).foreign == ()
    sent = len(world.docker.requests)
    r = world.client.delete("/api/adopt", headers=world.write_headers)
    assert (r.status_code, r.json()) == (200, {})
    assert world.docker.requests[sent:] == [], "letting go asks Docker nothing and changes nothing"
    assert read_adopted(world.state) is None and not (world.state / ADOPTED_FILE).exists()
    assert {f.name for f in find(world.deps.engine, world.state).foreign} == {
        "steward-steward-1", "steward-tailscale-1", "steward-gateway-1", "steward_steward-data",
        "steward_tailscale-state", "steward_gateway-config", "steward_gateway-state", "steward_gateway-models"}
    assert world.client.get("/api/state").json()["adoptable"]["name"] == "steward-steward-1"
    forget(world.state)                                  # twice is fine


def test_stop_managing_then_undo_manages_the_same_install_again(world):
    """The window's Undo after Stop managing it here: DELETE /api/adopt, then POST it again with the name it had."""
    first = _adopt_by_hand_install(world, "tailscale_with_gateway").json()
    assert world.client.delete("/api/adopt", headers=world.write_headers).status_code == 200
    assert read_adopted(world.state) is None
    r = world.client.post("/api/adopt", json={"name": first["name"]}, headers=world.write_headers)
    assert (r.status_code, r.json()) == (200, first)
    state = world.client.get("/api/state").json()
    assert state["adopted"] == first and state["existing"]["foreign"] == [] and state["adoptable"] is None


def test_adopting_leaves_out_its_projects_other_containers_and_volumes_only(world):
    _adopt_by_hand_install(world, "tailscale_with_gateway")
    world.docker.add_volume("steward-data")              # a bare one, from another time: still someone's books
    world.docker.add_volume("mysteward_steward-data", {"com.docker.compose.project": "mysteward",
                                                       "com.docker.compose.volume": "steward-data"})
    assert [f.name for f in find(world.deps.engine, world.state).foreign] == ["steward-data", "mysteward_steward-data"]


def test_an_adopted_0_1_2_image_is_offered_open_and_the_notice_only(world):
    world.exec_answers[ExecCmd.CAPABILITIES] = (2, b"", b"Error: No such command 'capabilities'.\n")
    world.exec_answers[ExecCmd.PATHS] = (2, b"", b"Error: No such command 'paths'.\n")
    _adopt_by_hand_install(world, "hand_install_bind")
    state = world.client.get("/api/state").json()
    assert state["caps"] == [] and state["running"] is True and state["adopted"]["version"] == "0.1.2"
    assert world.client.get("/api/update").json()["by_hand"] is True
    assert world.client.get("/api/backups").json()["can_restore"] is False
    r = world.client.put("/api/backups/folder", json={"path": "/home/alex/Steward backups"}, headers=world.write_headers)
    assert (r.status_code, r.json()) == (409, {"error": "adopted"})
    r = world.client.post("/api/restore", json={"stamp": "20261120-030000"}, headers=world.write_headers)
    assert (r.status_code, r.json()) == (409, {"error": "not_supported"})


def test_an_adopted_image_with_the_new_commands_says_what_it_can_do(world):
    world.exec_answers[ExecCmd.CAPABILITIES] = (0, json.dumps({"commands": COMMANDS}) + "\n")
    world.exec_answers[ExecCmd.PATHS] = (0, json.dumps(PATHS) + "\n")
    _adopt_by_hand_install(world, "hand_install_bind")
    assert world.client.get("/api/state").json()["caps"] == sorted(COMMANDS)
    t = targets.current(world.deps)
    assert t.kind == "adopted" and t.paths == targets.Paths(**PATHS) and t.caps == frozenset(COMMANDS)


def test_a_restore_cut_off_on_an_adopted_install_is_finished_when_the_window_opens_again(world):
    restore_answers(world)
    _adopt_by_hand_install(world, "hand_install_bind")
    def cut(_id, cmd, _body):
        if cmd is ExecCmd.RESTORE:
            raise Crash("the window closed")
        return None
    world.docker.run_hook = cut
    with pytest.raises(Crash):
        Restorer(world.deps, sleep=lambda _s: None).run("stamp", "20261120-030000")
    assert world.docker.stopped == [STEWARD_ID] and unfinished(world.state)
    assert next(c["State"] for c in world.docker.containers if c["Id"] == STEWARD_ID) == "exited"
    world.docker.run_hook = None
    world.docker.run_answers[ExecCmd.RESTORE_RESUME] = (0, json.dumps(
        {"restored": "stamp:20261120-030000", "kept": "20261125-093000", "books": 2, "files": 1,
         "files_missing": 0}) + "\n")
    r = Restorer(world.deps, sleep=lambda _s: None)
    r.resume()
    resumed = [b for b in world.docker.created_bodies.values() if b.get("Cmd") == list(ExecCmd.RESTORE_RESUME.value)]
    assert [b["HostConfig"]["VolumesFrom"][0].split(":")[0] for b in resumed] == [STEWARD_ID]
    assert world.docker.started.count(STEWARD_ID) == 1
    assert next(c["State"] for c in world.docker.containers if c["Id"] == STEWARD_ID) == "running"
    assert r.progress()["state"] == "done" and r.progress()["kept"] == "20261125-093000"
    assert not unfinished(world.state)


def test_a_project_renamed_by_hand_is_still_found(world):
    _adopt_by_hand_install(world, "hand_install_bind")
    a = read_adopted(world.state)
    # docker compose up after a change recreates the container: a new id, and here a new number in its name.
    world.docker.containers = [c for c in world.docker.containers if c["Id"] != STEWARD_ID]
    _steward(world.docker, _bind(BIND), id="b" * 64, name="steward-steward-2")
    assert find_adopted(world.deps.engine, a).id == "b" * 64
    assert targets.current(world.deps).container.id == "b" * 64
    # The project renamed (`name:` in compose.yml), the container keeping its container_name: found by its name.
    world.docker.containers = [c for c in world.docker.containers if c["Id"] != "b" * 64]
    _steward(world.docker, _bind(BIND), id="c" * 64, project="finance", name="steward-steward-1")
    assert find_adopted(world.deps.engine, a).id == "c" * 64
    assert find(world.deps.engine, world.state).foreign == ()


def test_an_adopted_install_thats_gone_is_no_target(world):
    _adopt_by_hand_install(world, "hand_install_bind")
    world.docker.containers = [c for c in world.docker.containers if c["Id"] != STEWARD_ID]
    assert targets.current(world.deps) is None
    state = world.client.get("/api/state").json()
    assert state["adopted"] == {"name": "steward-steward-1", "data_shown": BIND, "version": None}
    assert state["running"] is False


def test_the_found_container_must_still_be_a_steward(world):
    _adopt_by_hand_install(world, "nas_layout", "steward")
    a = read_adopted(world.state)
    world.docker.containers = [c for c in world.docker.containers if c["Id"] != "c" * 64]
    world.docker.add_container("x" * 64, "caddy:2", names=("steward",), mounts=(_bind("/srv/caddy"),))
    assert find_adopted(world.deps.engine, a) is None and targets.current(world.deps) is None


def test_the_demo_is_never_a_candidate(fake_docker, tmp_path):
    build_world(fake_docker, "demo")
    assert candidates(Engine(fake_docker.transport), tmp_path) == ([], None)
    _steward(fake_docker, _bind(BIND))
    assert only_candidate(fake_docker, tmp_path).name == "steward-steward-1"


@pytest.mark.parametrize("extra", [
    # a runner the manager left, borrowing the install's mounts
    dict(id="r" * 64, image="sha256:" + "6" * 64, names=("brave_kit",), labels={RUNNER_LABEL: "1"},
         mounts=(_bind(BIND),)),
    # `docker compose run steward steward setup` without --rm
    dict(id="o" * 64, image=RELEASE, names=("steward-steward-run-1a2b3c",),
         labels=_compose("steward", "steward") | {"com.docker.compose.oneoff": "True"}, state="exited",
         mounts=(_bind(BIND),)),
    # a manager built here, with the repository's labels and its own volume
    dict(id="n" * 64, image="steward-manager:dev", names=("steward-manager-dev",), labels=_release_labels(),
         mounts=(_volume_mount("steward-manager", "/state"), _bind("/home/alex/x", "/data")))])
def test_runners_one_offs_and_managers_are_never_candidates(fake_docker, tmp_path, extra):
    build_world(fake_docker, "hand_install_bind")
    fake_docker.add_container(extra.pop("id"), extra.pop("image"), **extra)
    assert only_candidate(fake_docker, tmp_path).name == "steward-steward-1"


def test_a_candidate_it_cant_name_is_not_offered(fake_docker, tmp_path):
    _manager(fake_docker)
    _steward(fake_docker, _bind("/home/alex/steward/../data"))
    assert candidates(Engine(fake_docker.transport), tmp_path) == ([], "none_running")


def test_a_source_labelled_local_build_is_a_candidate(fake_docker, tmp_path):
    _manager(fake_docker)
    fake_docker.add_container("l" * 64, "books:dev", names=("steward-dev",), labels=_release_labels(),
                              mounts=(_bind("/home/alex/books/data"),))
    assert only_candidate(fake_docker, tmp_path).name == "steward-dev"


def test_the_adopt_routes_are_guarded_and_take_only_a_name(world):
    build_world(world.docker, "hand_install_bind")
    evil = {"Origin": "http://evil.example"}
    assert world.client.post("/api/adopt", json={"name": "steward-steward-1"}, headers=evil).status_code == 403
    assert world.client.delete("/api/adopt", headers=evil).status_code == 403
    for body in ({"name": "steward-steward-1", "data": "/"}, {"name": ""}, {"name": 3}):
        r = world.client.post("/api/adopt", json=body, headers=world.write_headers)
        assert (r.status_code, r.json()) == (422, {"error": "bad_body"})
    assert not (world.state / ADOPTED_FILE).exists()


def test_adopting_without_docker_is_no_docker(world):
    world.docker_down = True
    r = world.client.post("/api/adopt", json={"name": "steward-steward-1"}, headers=world.write_headers)
    assert (r.status_code, r.json()) == (503, {"error": "no_docker"})
    state = world.client.get("/api/state").json()
    assert (state["adopted"], state["adoptable"], state["adopt_blocked"], state["caps"]) == (None, None, None, [])


# The record

@pytest.mark.parametrize("record", [
    "not json", "[]", {"name": "steward"},
    {"name": "../x", "project": None, "service": None, "data_kind": "bind", "data_source": BIND, "adopted_at": "x"},
    {"name": "steward", "project": None, "service": None, "data_kind": "tmpfs", "data_source": BIND, "adopted_at": "x"},
    {"name": "steward", "project": None, "service": None, "data_kind": "bind", "data_source": "data", "adopted_at": "x"},
    {"name": "steward", "project": None, "service": None, "data_kind": "volume", "data_source": "a/b", "adopted_at": "x"},
    {"name": "steward", "project": 3, "service": None, "data_kind": "bind", "data_source": BIND, "adopted_at": "x"},
    {"name": "steward", "project": None, "service": None, "data_kind": "bind", "data_source": BIND, "adopted_at": "x",
     "extra": 1}])
def test_a_record_of_another_shape_is_none(tmp_path, record):
    (tmp_path / ADOPTED_FILE).write_text(record if isinstance(record, str) else json.dumps(record))
    assert read_adopted(tmp_path) is None


def test_the_record_is_written_whole_and_private(fake_docker, tmp_path):
    build_world(fake_docker, "hand_install_bind")
    adopt(deps_on(fake_docker, tmp_path), "steward-steward-1")
    assert (tmp_path / ADOPTED_FILE).stat().st_mode & 0o777 == 0o600


def test_the_record_is_the_one_file_named_in_the_plan():
    assert ADOPTED_FILE == "adopted.json" and Refused("several").code == "several"
