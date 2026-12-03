"""A folder of another computer's backups, bound read-only into a fresh install (simple install 3c, Task 4): offered
only to a fresh install of this window's own that is running, whose image can take it and where nobody has an account;
checked like any folder, looked into once as Steward's user, then bound at /restore-from with one restart of Steward.
Docker is the fake in tests/manager_fakes.py; the world is a running install of 0.2.0."""
import json
from dataclasses import replace

import pytest

from steward_manager import restore_new, targets
from steward_manager.engine import LOOK_SCRIPT, Container, ExecCmd
from steward_manager.project import read_install, write_install
from tests.manager_fakes import (NEW_PC_STATUS, RESTORE_COMMANDS, STEWARD_ID, STEWARD_IMAGE_ID, RestoreWorld,
                                 restore_new_answers)
from tests.new_pc_fixtures import NOW as NEW_NOW  # noqa: F401  (the rest are fixtures)
from tests.new_pc_fixtures import old_install, old_key, pointed, restore_from, usernames  # noqa: F401
from tests.test_new_pc_restore import _halt, _renamed_not_cleared, _swapped_not_ended, fresh  # noqa: F401  (fresh is a fixture)

FOLDER = "/home/alex/Old backups"
WINDOWS_DOCUMENTS = "C:\\Users\\alex\\OneDrive\\Documents"
WINDOWS_FOLDER = "C:\\Users\\alex\\OneDrive\\Old backups"
ENGINE_FOLDER = "/run/desktop/mnt/host/c/Users/alex/OneDrive/Old backups"
TOKEN = "k" * 43


@pytest.fixture
def world(tmp_path) -> RestoreWorld:
    w = RestoreWorld(tmp_path)
    restore_new_answers(w)
    w.exec_answers[ExecCmd.SETUP_LINK] = (0, json.dumps({"link": f"http://localhost:8420/setup#{TOKEN}"}) + "\n")
    return w


def on_windows(world) -> None:
    world.docker.info.update(KernelVersion="6.6.87.2-microsoft-standard-WSL2", OperatingSystem="Docker Desktop")
    world.deps.host_documents = WINDOWS_DOCUMENTS


def looks(world) -> list[dict]:
    return [b for b in world.docker.created_bodies.values() if b.get("Cmd") == ["python", "-c", LOOK_SCRIPT]]


def override(world) -> dict:
    return json.loads((world.state / "steward" / "compose.manager.yml").read_text())["services"]["steward"]


def put(world, path):
    return world.client.put("/api/restore-from", json={"path": path}, headers=world.write_headers)


def nothing_changed(world, before: bytes) -> None:
    assert (world.state / "steward" / "compose.manager.yml").read_bytes() == before
    assert read_install(world.state).restore_from is None and "up" not in world.calls


def snapshot(world) -> bytes:
    return (world.state / "steward" / "compose.manager.yml").read_bytes()


def test_using_a_folder_looks_then_binds_it_and_restarts_steward_once(world):
    r = put(world, FOLDER)
    assert (r.status_code, r.json()) == (200, {"folder": FOLDER})
    (look,) = looks(world)
    assert look["Image"] == f"ghcr.io/steward-money/steward@{world.digest}"
    assert [m for m in look["HostConfig"]["Mounts"] if m["Type"] == "bind"] == [
        {"Type": "bind", "Source": FOLDER, "Target": "/restore-from", "ReadOnly": True}]
    steward = override(world)
    assert steward["volumes"] == [{"type": "bind", "source": FOLDER, "target": "/restore-from", "read_only": True}]
    assert steward["environment"] == {"STEWARD_RESTORE_FROM": "/restore-from", "STEWARD_RESTORE_FROM_SHOWN": FOLDER}
    assert read_install(world.state).restore_from == FOLDER
    assert world.calls.count("up") == 1
    assert world.client.get("/api/restore-from").json()["folder"] == FOLDER


def test_on_windows_the_folder_is_bound_from_where_docker_names_it_and_shown_as_the_person_wrote_it(world):
    on_windows(world)
    r = put(world, WINDOWS_FOLDER)
    assert (r.status_code, r.json()) == (200, {"folder": WINDOWS_FOLDER})
    assert looks(world)[0]["HostConfig"]["Mounts"][0]["Source"] == ENGINE_FOLDER
    assert override(world)["volumes"][0]["source"] == ENGINE_FOLDER
    assert override(world)["environment"]["STEWARD_RESTORE_FROM_SHOWN"] == WINDOWS_FOLDER
    view = world.client.get("/api/restore-from").json()
    assert (view["folder"], view["kind"], view["can"]) == (WINDOWS_FOLDER, "windows", True)
    assert view["suggested"] == WINDOWS_DOCUMENTS + "\\Steward backups"


def test_a_folder_that_is_not_there_is_refused_and_none_is_made(world):
    before = snapshot(world)
    world.docker.fail_on("POST", "/containers/create", 400, "invalid mount config: bind source path does not exist")
    r = put(world, FOLDER)
    assert (r.status_code, r.json()) == (422, {"error": "unreachable"})
    nothing_changed(world, before)
    assert not any(b"CreateMountpoint" in q.content for q in world.docker.requests)


def test_a_folder_steward_cant_list_is_refused_as_unreadable(world):
    before = snapshot(world)
    world.docker.look_answer = (3, b"", b"")
    r = put(world, FOLDER)
    assert (r.status_code, r.json()) == (422, {"error": "unreadable"})
    nothing_changed(world, before)
    assert world.docker.removed_containers == ["probe1"]


def test_a_look_that_fails_another_way_is_unreachable(world):
    before = snapshot(world)
    world.docker.look_answer = (1, b"", b"")
    r = put(world, FOLDER)
    assert (r.status_code, r.json()) == (422, {"error": "unreachable"})
    nothing_changed(world, before)


def test_docker_not_answering_is_no_docker_and_changes_nothing(world):
    before = snapshot(world)
    world.docker.fail_on("GET", "/info", 500, "the daemon is down")
    r = put(world, FOLDER)
    assert r.status_code == 503 and r.json() == {"error": "no_docker"}
    nothing_changed(world, before)


def test_compose_failing_after_the_look_says_so(world):
    world.compose.fail_up_with("compose failed")
    r = put(world, FOLDER)
    assert (r.status_code, r.json()) == (502, {"error": "compose"})


# What 3b's table refuses, here too.

ODD_FOLDERS = [("Old backups", "relative"), ("/etc/steward", "system"), ("/", "system"), ("/home", "system"),
               ("/home/alex/../kit", "chars"), ("/home/alex/" + "a" * 300, "long"), ("/home/alex/new\nline", "chars"),
               ("/home/alex/books/old", "data"), ("/home/alex", "data")]


@pytest.mark.parametrize(("path", "code"), ODD_FOLDERS)
def test_an_odd_folder_is_refused_before_any_container(world, path, code):
    before = snapshot(world)
    for c in world.docker.containers:
        if c["Id"] == STEWARD_ID:
            c["Mounts"] = [*c["Mounts"], {"Type": "bind", "Source": "/home/alex/books", "Destination": "/data"}]
    created = list(world.docker.created)
    r = put(world, path)
    assert (r.status_code, r.json()) == (422, {"error": code}), path
    assert world.docker.created == created and looks(world) == []
    nothing_changed(world, before)


WINDOWS_ODD = [("C:\\", "system"), ("C:\\Windows\\x", "system"), ("\\\\nas\\share", "unc"), ("C:\\Users", "system"),
               ("C:\\a\\..\\b", "chars"), ("C:\\Old: backups", "chars"), ("Old backups", "relative")]


@pytest.mark.parametrize(("path", "code"), WINDOWS_ODD)
def test_an_odd_windows_folder_is_refused_before_any_container(world, path, code):
    on_windows(world)
    r = put(world, path)
    assert (r.status_code, r.json()) == (422, {"error": code}), path
    assert looks(world) == []


def test_choosing_the_folder_again_or_a_parent_of_it_is_not_counted_as_the_books(world):
    assert put(world, FOLDER).status_code == 200
    assert put(world, FOLDER).status_code == 200            # the bind of Steward's container now holds it
    for c in world.docker.containers:
        if c["Id"] == STEWARD_ID:
            c["Mounts"] = [*c["Mounts"], {"Type": "bind", "Source": FOLDER, "Destination": "/restore-from"}]
    assert put(world, FOLDER).status_code == 200


# Who is offered it

def adopt_it(world, monkeypatch) -> None:
    c = Container(id="a" * 64, image="ghcr.io/steward-money/steward:0.2.0", labels={}, state="running",
                  name="steward-steward-1", mounts=(), image_id="sha256:" + "6" * 64)
    monkeypatch.setattr(targets, "current", lambda deps: targets.Target(kind="adopted", container=c, paths=None,
                                                                        caps=frozenset({"restore-new"})))


def without_a_record(world, monkeypatch) -> None:
    (world.state / "install.json").unlink()


def stopped(world, monkeypatch) -> None:
    world.stop_steward()


def old_image(world, monkeypatch) -> None:
    world.exec_answers[ExecCmd.CAPABILITIES] = (0, json.dumps({"commands": RESTORE_COMMANDS}) + "\n")


def alex_exists(world, monkeypatch) -> None:
    restore_new_answers(world, people=True)


def unreadable_answer(world, monkeypatch) -> None:
    world.exec_answers[ExecCmd.RESTORE_NEW_STATUS] = (0, "not json\n")


CASES = {"adopted": (adopt_it, "adopted"), "none": (without_a_record, "not_installed"),
         "stopped": (stopped, "not_running"), "old image": (old_image, "not_supported"),
         "alex exists": (alex_exists, "has_account"), "an answer it can't read": (unreadable_answer, "not_supported")}


@pytest.mark.parametrize("case", sorted(CASES))
def test_it_is_offered_only_to_a_fresh_install_of_this_windows_own(world, monkeypatch, case):
    arrange, why = CASES[case]
    arrange(world, monkeypatch)
    created, ups = list(world.docker.created), world.calls.count("up")
    view = world.client.get("/api/restore-from").json()
    assert (view["can"], view["why"]) == (False, why)
    r = put(world, FOLDER)
    assert (r.status_code, r.json()) == (409, {"error": why})
    link = world.client.post("/api/restore-from/link", headers=world.write_headers)
    assert (link.status_code, link.json()) == (409, {"error": why})
    assert world.docker.created == created and world.calls.count("up") == ups


def test_the_view_of_a_fresh_install_says_it_can_and_shows_stewards_account(world):
    view = world.client.get("/api/restore-from").json()
    assert view == {"folder": None, "suggested": None, "kind": "linux", "can": True, "why": None, "running": True,
                    "status": {"people": False, "state": "none", "refused": None, "folder": False, "runs": 0,
                               "newest": None, "journal": False}}


def test_with_no_docker_the_view_says_so(world):
    world.docker.fail_on("GET", "/info", 500, "the daemon is down")
    r = world.client.get("/api/restore-from")
    assert (r.status_code, r.json()) == (503, {"error": "no_docker"})


# Stop reading it

def test_stop_reading_unbinds_and_restarts_once_and_does_nothing_twice(world):
    assert put(world, FOLDER).status_code == 200
    ups = world.calls.count("up")
    r = put(world, None)
    assert (r.status_code, r.json()) == (200, {"folder": None})
    assert world.calls.count("up") == ups + 1
    assert read_install(world.state).restore_from is None and "volumes" not in override(world)
    assert "environment" not in override(world)
    again = put(world, None)
    assert (again.status_code, again.json()) == (200, {"folder": None})
    assert world.calls.count("up") == ups + 1


def test_stop_reading_works_once_an_account_exists_and_is_refused_for_an_adopted_install(world, monkeypatch):
    assert put(world, FOLDER).status_code == 200
    alex_exists(world, monkeypatch)
    assert world.client.get("/api/restore-from").json()["why"] == "has_account"
    assert put(world, None).json() == {"folder": None}
    adopt_it(world, monkeypatch)
    r = put(world, None)
    assert (r.status_code, r.json()) == (409, {"error": "adopted"})


def test_with_steward_stopped_the_folder_still_shows_and_stop_reading_unbinds_it(world):
    """A folder that moved, or a drive unplugged, makes Docker refuse the bind, so Steward stays down. The window still
    names the folder, claims nothing of it, and Stop reading it is the way back."""
    assert put(world, FOLDER).status_code == 200
    world.stop_steward()
    view = world.client.get("/api/restore-from").json()
    assert (view["folder"], view["running"], view["status"], view["can"]) == (FOLDER, False, None, False)
    ups = world.calls.count("up")
    r = put(world, None)
    assert (r.status_code, r.json()) == (200, {"folder": None})
    assert world.calls.count("up") == ups + 1
    assert read_install(world.state).restore_from is None and "volumes" not in override(world)


def test_stop_reading_with_no_install_is_not_installed(world):
    (world.state / "install.json").unlink()
    r = put(world, None)
    assert (r.status_code, r.json()) == (409, {"error": "not_installed"})


# The link

def test_the_link_opens_on_restore_and_is_to_this_computer(world):
    r = world.client.post("/api/restore-from/link", headers=world.write_headers)
    assert (r.status_code, r.json()) == (200, {"link": f"http://localhost:8420/setup?from=manager&restore=1#{TOKEN}"})
    for bad in ("http://evil.example/setup#" + TOKEN, "http://localhost:8420/setup?x=1#" + TOKEN,
                "http://localhost:8421/setup#" + TOKEN, "https://localhost:8420/setup#" + TOKEN):
        world.exec_answers[ExecCmd.SETUP_LINK] = (0, json.dumps({"link": bad}) + "\n")
        r = world.client.post("/api/restore-from/link", headers=world.write_headers)
        assert (r.status_code, r.json()) == (502, {"error": "bad_answer"}), bad


def test_the_local_link_is_taken_once_stewards_address_has_moved(world):
    world.exec_answers[ExecCmd.SETUP_LINK] = (0, json.dumps({
        "link": f"https://steward.tail1234.ts.net/setup#{TOKEN}", "local_link": f"http://localhost:8420/setup#{TOKEN}",
        "zone_set": True}) + "\n")
    r = world.client.post("/api/restore-from/link", headers=world.write_headers)
    assert r.json() == {"link": f"http://localhost:8420/setup?from=manager&restore=1#{TOKEN}"}


def test_the_link_is_has_account_once_steward_says_someone_does(world):
    world.exec_answers[ExecCmd.SETUP_LINK] = (3, '{"already": true}\n')
    r = world.client.post("/api/restore-from/link", headers=world.write_headers)
    assert (r.status_code, r.json()) == (409, {"error": "has_account"})


def test_the_link_is_never_in_what_the_window_keeps(world):
    world.client.post("/api/restore-from/link", headers=world.write_headers)
    assert TOKEN not in world.state_text()


# What Steward says

GOOD = {"people": False, "state": "waiting", "refused": None, "folder": True, "runs": 2, "newest": "2026-11-20T03:00:00",
        "journal": False}


@pytest.mark.parametrize("answer", [
    {**GOOD, "extra": 1}, {k: v for k, v in GOOD.items() if k != "runs"}, {**GOOD, "people": "no"},
    {**GOOD, "people": 0}, {**GOOD, "state": "weird"}, {**GOOD, "refused": "Bad Code"}, {**GOOD, "refused": 5},
    {**GOOD, "folder": None}, {**GOOD, "runs": -1}, {**GOOD, "runs": True}, {**GOOD, "runs": 1.5},
    {**GOOD, "newest": 5}, {**GOOD, "newest": ""}, {**GOOD, "newest": "a\nb"}, [], "x", None])
def test_a_status_of_another_shape_is_none(world, answer):
    world.exec_answers[ExecCmd.RESTORE_NEW_STATUS] = (0, json.dumps(answer) + "\n")
    assert restore_new.status(world.deps) is None


@pytest.mark.parametrize("answer", [(0, b""), (0, b"{}\n{}\n"), (0, b"\xff\n"), (1, json.dumps(GOOD) + "\n"),
                                    (0, b" " * 20000)])
def test_a_status_that_is_not_one_line_of_json_or_failed_is_none(world, answer):
    world.exec_answers[ExecCmd.RESTORE_NEW_STATUS] = answer
    assert restore_new.status(world.deps) is None


def test_a_good_status_is_returned_as_it_is_and_a_stopped_steward_has_none(world):
    world.exec_answers[ExecCmd.RESTORE_NEW_STATUS] = (0, json.dumps(GOOD | {"refused": "bad_key"}) + "\n")
    assert restore_new.status(world.deps) == GOOD | {"refused": "bad_key"}
    world.stop_steward()
    assert restore_new.status(world.deps) is None


# One run at a time

def test_using_a_folder_takes_the_claim_and_is_busy_while_another_run_holds_it(world):
    seen = []
    real = world.compose.up

    def up(*args, **kw):
        seen.append(world.deps.runs.who())
        return real(*args, **kw)
    world.compose.up = up
    assert put(world, FOLDER).status_code == 200
    assert seen == ["restore_folder"] and world.deps.runs.who() is None
    claim = world.deps.runs.take("backups")
    try:
        r = put(world, "/home/alex/Other")
        assert (r.status_code, r.json()) == (409, {"error": "busy", "who": "backups"})
        r = put(world, None)
        assert (r.status_code, r.json()) == (409, {"error": "busy", "who": "backups"})
    finally:
        claim.end()
    assert read_install(world.state).restore_from == FOLDER


def test_the_record_is_changed_to_the_record_as_it_is_then(world):
    install = read_install(world.state)
    write_install(world.state, replace(install, verified_at="2026-11-26T08:00:00Z"))
    assert put(world, FOLDER).status_code == 200
    assert read_install(world.state).verified_at == "2026-11-26T08:00:00Z"


# The body

@pytest.mark.parametrize("body", [{}, {"path": 5}, {"path": ""}, {"path": FOLDER, "more": 1},
                                  {"path": "/home/" + "a" * 2000}, {"folder": FOLDER}])
def test_a_body_of_another_shape_is_refused(world, body):
    r = world.client.put("/api/restore-from", json=body, headers=world.write_headers)
    assert r.status_code == 422 and "/home/" not in r.text
    assert looks(world) == []


def test_on_windows_the_suggested_backups_folder_and_its_parent_can_be_chosen_beside_the_backup_bind(world):
    on_windows(world)
    suggested = WINDOWS_DOCUMENTS + "\\Steward backups"
    engine_suggested = "/run/desktop/mnt/host/c/Users/alex/OneDrive/Documents/Steward backups"
    write_install(world.state, replace(read_install(world.state), backup_folder=suggested))
    for c in world.docker.containers:
        if c["Id"] == STEWARD_ID:
            c["Mounts"] = [*c["Mounts"], {"Type": "bind", "Source": engine_suggested, "Destination": "/backups"}]
    assert world.client.get("/api/restore-from").json()["suggested"] == suggested
    for chosen in (suggested, WINDOWS_DOCUMENTS):
        r = put(world, chosen)
        assert (r.status_code, r.json()) == (200, {"folder": chosen}), chosen
        assert looks(world)[-1]["HostConfig"]["Mounts"][0]["ReadOnly"] is True
        bound = {v["target"]: v for v in override(world)["volumes"]}
        assert bound["/restore-from"]["read_only"] is True and not bound.get("/backups", {}).get("read_only")
        assert "/backups" in bound


# A restore Steward's own start left half done, finished from the window (private #219). Steward is down: it stops at
# the restore's journal on every start. The window asks a runner of Steward's image where the restore stands, and
# Finish the restore runs `steward restore --resume` in one, then starts Steward, whose start ends the restore.

PATH_ENV = {"STEWARD_DATA_DIR": "/data", "STEWARD_KEY_FILE": "/data/steward.key", "STEWARD_BACKUP_DIR": "/backups"}
HALTED = NEW_PC_STATUS | {"people": True, "state": "failed", "refused": "unfinished", "journal": True}
RESUMED = (0, json.dumps({"restored": "stamp:20261120-030000", "kept": "20261128-101500", "books": 2, "files": 1,
                          "files_missing": 0}) + "\n")


def down_with(world, **status) -> None:
    """Steward stopped, after the window had asked it where its paths are, and what a runner of its image says of
    the restore."""
    assert world.client.get("/api/restore-from").json()["running"] is True
    world.stop_steward()
    world.docker.run_answers[ExecCmd.RESTORE_NEW_STATUS] = (0, json.dumps(HALTED | status) + "\n")
    world.calls.clear()


def steward_state(world) -> str:
    return next(c["State"] for c in world.docker.containers if c["Id"] == STEWARD_ID)


def finish(world, body=None):
    return world.client.post("/api/restore-from/finish", json=body, headers=world.write_headers)


@pytest.mark.parametrize("refused", ["stuck", "unfinished"])
def test_a_stopped_stewards_half_done_restore_is_read_from_a_runner_of_its_image(world, refused):
    down_with(world, refused=refused)
    r = world.client.get("/api/restore-from/down")
    assert (r.status_code, r.json()) == (200, {"status": HALTED | {"refused": refused}})
    assert world.calls == ["run_once:RESTORE_NEW_STATUS"]
    (run,) = world.runner_calls("RESTORE_NEW_STATUS")
    assert (run.image, run.volumes_from, run.env) == (STEWARD_IMAGE_ID, STEWARD_ID, PATH_ENV)
    (body,) = [b for b in world.docker.created_bodies.values() if b.get("Cmd") == list(ExecCmd.RESTORE_NEW_STATUS.value)]
    assert body["HostConfig"]["NetworkMode"] == "none" and body["HostConfig"]["ReadonlyRootfs"] is True
    assert steward_state(world) == "exited"                           # looked at, never started


def test_a_window_that_never_saw_steward_run_tells_the_runner_its_own_projects_paths(world):
    world.stop_steward()
    world.docker.run_answers[ExecCmd.RESTORE_NEW_STATUS] = (0, json.dumps(HALTED) + "\n")
    assert world.client.get("/api/restore-from/down").json() == {"status": HALTED}
    (run,) = world.runner_calls("RESTORE_NEW_STATUS")
    assert run.env == PATH_ENV | {"STEWARD_BACKUP_DIR": "/data/backups"}


def test_a_running_steward_is_asked_itself_and_no_runner_is_made(world):
    world.calls.clear()
    assert world.client.get("/api/restore-from/down").json() == {"status": None}
    assert world.calls == [] and world.runner_calls("RESTORE_NEW_STATUS") == []


@pytest.mark.parametrize("answer", [(0, "not json\n"), (1, json.dumps(HALTED) + "\n"), (0, b""),
                                    (0, json.dumps(HALTED | {"state": "weird"}) + "\n"),
                                    (0, json.dumps(HALTED | {"journal": 1}) + "\n"),
                                    (0, json.dumps({k: v for k, v in HALTED.items() if k != "journal"}) + "\n"),
                                    (0, json.dumps({**HALTED, "extra": 1}) + "\n"),
                                    (2, b"", b"Usage: steward [OPTIONS] COMMAND\nNo such command 'restore-new-status'.")])
def test_a_runners_answer_of_another_shape_is_no_status(world, answer):
    down_with(world)
    world.docker.run_answers[ExecCmd.RESTORE_NEW_STATUS] = answer
    assert world.client.get("/api/restore-from/down").json() == {"status": None}


def set_state(world, state: str) -> None:
    for c in world.docker.containers:
        if c["Id"] == STEWARD_ID:
            c["State"] = state


def bind_a_folder(world) -> None:
    write_install(world.state, replace(read_install(world.state), restore_from="/home/alex/Old backups"))


@pytest.mark.parametrize("state", ["restarting", "paused", "removing", "running"])
def test_a_look_starts_no_runner_beside_a_steward_that_is_not_truly_stopped(world, state):
    """Docker starts a halted Steward again under restart: unless-stopped, so one found restarting may be running on
    its data the next moment: no runner shares that volume with it."""
    down_with(world)
    set_state(world, state)
    assert world.client.get("/api/restore-from/down").json() == {"status": None}
    assert world.calls == [] and world.runner_calls("RESTORE_NEW_STATUS") == []


def test_a_restarting_steward_with_a_restore_folder_bound_is_said_to_keep_stopping(world):
    """What the window knows without a runner: a folder of backups is bound, and Steward starts over and over. The
    screen offers Finish the restore, which stops Steward before it looks."""
    down_with(world)
    bind_a_folder(world)
    set_state(world, "restarting")
    r = world.client.get("/api/restore-from/down")
    assert r.json() == {"status": restore_new.LOOPING} and restore_new.LOOPING["refused"] == "restarting"
    assert world.calls == [] and world.runner_calls("RESTORE_NEW_STATUS") == []
    set_state(world, "paused")
    assert world.client.get("/api/restore-from/down").json() == {"status": None}


def test_a_look_starts_no_runner_while_another_run_holds_the_claim_or_one_waits_to_be_finished(world):
    from steward_manager.update import Journal, write_journal
    down_with(world)
    claim = world.deps.runs.take("backups")
    try:
        assert world.client.get("/api/restore-from/down").json() == {"status": None}
    finally:
        claim.end()
    assert world.calls == [] and world.runner_calls("RESTORE_NEW_STATUS") == []
    write_journal(world.state, Journal(from_tag="v0.2.0", to_tag="v0.3.0", from_digests={}, to_digests={},
                                       manager_digest="", services=[], backup_stamp=None, kept=None, before=None,
                                       phase="stuck", error="no_answer"))
    assert world.client.get("/api/restore-from/down").json() == {"status": None}
    assert world.calls == [] and world.runner_calls("RESTORE_NEW_STATUS") == []


def test_a_looks_runner_runs_under_the_claim_beside_a_stopped_steward(world):
    down_with(world)
    seen = []
    world.docker.run_hook = lambda runner_id, cmd, body: seen.append((world.deps.runs.who(), steward_state(world))) or None
    assert world.client.get("/api/restore-from/down").json() == {"status": HALTED}
    assert set(seen) == {("restore", "exited")} and world.deps.runs.who() is None


@pytest.mark.parametrize("state", ["restarting", "running", "paused"])
def test_finish_runs_no_runner_beside_a_steward_that_did_not_stop(world, monkeypatch, state):
    """A stop Docker answered without stopping (or a start that slipped in): finish waits for the container to be
    stopped, and with it still up runs nothing on its data."""
    down_with(world, refused="stuck")
    world.exec_answers[ExecCmd.RESTORE_NEW_STATUS] = (0, json.dumps(HALTED) + "\n")
    set_state(world, state)
    world.calls.clear()
    monkeypatch.setattr(world.deps.engine, "stop", lambda container_id, timeout_s=30: world.calls.append("stop"))
    clock = iter(range(0, 10_000, 5))
    monkeypatch.setattr(restore_new, "_monotonic", lambda: next(clock))
    monkeypatch.setattr(restore_new, "_sleep", lambda s: None)
    r = finish(world)
    assert (r.status_code, r.json()) == (503, {"error": "no_docker"})
    assert [c for c in world.calls if not c.startswith("exec:")] == ["stop"]
    assert world.docker.created_bodies == {} or not world.runner_calls("RESTORE_NEW_STATUS")
    assert world.runner_calls("RESTORE_RESUME") == [] and world.deps.runs.who() is None


def test_finish_stops_a_restarting_steward_before_any_runner(world):
    down_with(world, refused="stuck")
    set_state(world, "restarting")
    world.docker.run_answers[ExecCmd.RESTORE_RESUME] = RESUMED
    seen = []
    world.docker.run_hook = lambda runner_id, cmd, body: seen.append((cmd.name, steward_state(world))) or None
    assert finish(world).json() == {"outcome": "finished", "refused": None}
    assert world.calls[0] == "stop" and seen and {state for _, state in seen} == {"exited"}


@pytest.mark.parametrize("arrange", ["adopted", "none"])
def test_only_this_windows_own_install_is_looked_at_or_finished(world, monkeypatch, arrange):
    {"adopted": adopt_it, "none": without_a_record}[arrange](world, monkeypatch)
    world.calls.clear()
    created = list(world.docker.created)
    assert world.client.get("/api/restore-from/down").json() == {"status": None}
    r = finish(world)
    assert (r.status_code, r.json()) == (409, {"error": "adopted" if arrange == "adopted" else "not_installed"})
    assert world.docker.created == created and "stop" not in world.calls and "start" not in world.calls


@pytest.mark.parametrize("state", ["exited", "restarting"])
@pytest.mark.parametrize("refused", ["stuck", "unfinished"])
def test_finish_the_restore_stops_steward_resumes_in_a_runner_and_starts_it(world, refused, state):
    down_with(world, refused=refused)
    for c in world.docker.containers:
        if c["Id"] == STEWARD_ID:
            c["State"] = state                     # starting over and over, or stopped
    world.docker.run_answers[ExecCmd.RESTORE_RESUME] = RESUMED
    who = []
    world.docker.run_hook = lambda runner_id, cmd, body: who.append((cmd.name, world.deps.runs.who())) or None
    r = finish(world)
    assert (r.status_code, r.json()) == (200, {"outcome": "finished", "refused": None})
    assert world.calls == ["stop", "run_once:RESTORE_NEW_STATUS", "run_once:RESTORE_RESUME", "start"]
    for name in ("RESTORE_NEW_STATUS", "RESTORE_RESUME"):
        (run,) = world.runner_calls(name)
        assert (run.image, run.volumes_from, run.env) == (STEWARD_IMAGE_ID, STEWARD_ID, PATH_ENV)
    assert set(who) == {("RESTORE_NEW_STATUS", "restore"), ("RESTORE_RESUME", "restore")}
    assert world.deps.runs.who() is None and steward_state(world) == "running"


def test_a_restore_that_waits_for_stewards_start_is_finished_the_same_way(world):
    down_with(world, people=False, state="waiting", refused=None)
    r = finish(world)
    assert r.json() == {"outcome": "finished", "refused": None}
    assert world.calls == ["stop", "run_once:RESTORE_NEW_STATUS", "run_once:RESTORE_RESUME", "start"]


@pytest.mark.parametrize("status", [{"people": False, "state": "waiting", "refused": None},
                                    {"state": "failed", "refused": "unfinished"}])
@pytest.mark.parametrize("state", ["exited", "restarting"])
@pytest.mark.parametrize("after", ["done", "waiting", "silent"])
def test_with_no_journal_nothing_is_resumed_and_stewards_own_start_finishes_the_restore(world, monkeypatch, status,
                                                                                       state, after):
    """`steward restore --resume` finishes a swap from its journal and has nothing to do without one: armed and not
    yet begun, or swapped and not yet ended. Steward's start is what finishes those, so Steward is started, and asked
    once it answers. It is never left stopped."""
    down_with(world, journal=False, **status)
    set_state(world, state)
    clock = iter(range(0, 10_000, 5))
    monkeypatch.setattr(restore_new, "_monotonic", lambda: next(clock))
    monkeypatch.setattr(restore_new, "_sleep", lambda s: None)
    world.exec_answers[ExecCmd.RESTORE_NEW_STATUS] = {
        "done": (0, json.dumps(NEW_PC_STATUS | {"people": True, "state": "done"}) + "\n"),
        "waiting": (0, json.dumps(NEW_PC_STATUS | {"state": "waiting"}) + "\n"),
        "silent": (1, b"")}[after]
    r = finish(world)
    assert (r.status_code, r.json()) == (200, {"outcome": "finished", "refused": None})
    assert world.calls[:3] == ["stop", "run_once:RESTORE_NEW_STATUS", "start"]
    assert set(world.calls[3:]) <= {"exec:RESTORE_NEW_STATUS"} and (after != "done" or len(world.calls) == 4)
    assert world.runner_calls("RESTORE_RESUME") == [] and steward_state(world) == "running"
    assert world.deps.runs.who() is None


def test_a_restore_stewards_start_dropped_is_nothing_to_finish_and_steward_says_why_itself(world):
    down_with(world, journal=False, people=False, state="waiting", refused=None)
    world.exec_answers[ExecCmd.RESTORE_NEW_STATUS] = (0, json.dumps(
        NEW_PC_STATUS | {"state": "failed", "refused": "expired"}) + "\n")
    r = finish(world)
    assert (r.status_code, r.json()) == (200, {"outcome": "nothing", "refused": None})
    assert world.calls == ["stop", "run_once:RESTORE_NEW_STATUS", "start", "exec:RESTORE_NEW_STATUS"]
    assert steward_state(world) == "running"


def test_a_restore_already_done_behind_a_stopped_steward_starts_steward(world):
    """The key was renamed in and Steward went down before it served: there is nothing to resume, and the books are
    back only once Steward runs."""
    down_with(world, people=True, state="done", refused=None, journal=False)
    r = finish(world)
    assert (r.status_code, r.json()) == (200, {"outcome": "finished", "refused": None})
    assert world.calls == ["stop", "run_once:RESTORE_NEW_STATUS", "start"] and steward_state(world) == "running"


@pytest.mark.parametrize("answer, code", [
    ((1, json.dumps({"refused": "interrupted", "message": "A restore of your books didn't finish, and its notes in "
                                                           "/data/.restoring can't be read."}) + "\n"), "interrupted"),
    ((1, json.dumps({"refused": "running", "message": "Steward is still running on /data."}) + "\n"), "running"),
    ((1, json.dumps({"refused": "made up", "message": "x"}) + "\n"), None),
    ((1, b"Traceback (most recent call last):\n"), None), ((0, b"not json\n"), None), ((137, b""), None)])
def test_a_resume_steward_refuses_is_said_by_its_code_and_steward_stays_stopped(world, answer, code):
    """Every start would stop at the same journal, so Steward isn't started into it again. The answer carries the
    code alone: nothing Steward printed."""
    down_with(world, refused="stuck")
    world.docker.run_answers[ExecCmd.RESTORE_RESUME] = answer
    r = finish(world)
    assert (r.status_code, r.json()) == (200, {"outcome": "refused", "refused": code})
    assert world.calls == ["stop", "run_once:RESTORE_NEW_STATUS", "run_once:RESTORE_RESUME"]
    assert steward_state(world) == "exited" and "/data" not in r.text and world.deps.runs.who() is None


@pytest.mark.parametrize("status", [{"people": False, "state": "none", "refused": None},
                                    {"people": False, "state": "failed", "refused": "wrong_key"}])
@pytest.mark.parametrize("state", ["exited", "restarting"])
def test_with_no_restore_half_done_nothing_is_resumed_and_steward_is_left_as_it_was(world, status, state):
    down_with(world, journal=False, **status)
    for c in world.docker.containers:
        if c["Id"] == STEWARD_ID:
            c["State"] = state
    r = finish(world)
    assert (r.status_code, r.json()) == (200, {"outcome": "nothing", "refused": None})
    assert world.calls == ["stop", "run_once:RESTORE_NEW_STATUS", *(["start"] if state == "restarting" else [])]
    assert world.runner_calls("RESTORE_RESUME") == []


def test_a_running_steward_that_says_no_restore_is_half_done_is_not_stopped(world):
    world.calls.clear()
    r = finish(world)
    assert (r.status_code, r.json()) == (200, {"outcome": "nothing", "refused": None})
    assert world.calls == ["exec:RESTORE_NEW_STATUS"] and steward_state(world) == "running"


def test_a_runner_that_cant_say_where_the_restore_stands_resumes_nothing(world):
    down_with(world)
    world.docker.run_answers[ExecCmd.RESTORE_NEW_STATUS] = (2, b"", b"No such command 'restore-new-status'.")
    r = finish(world)
    assert (r.status_code, r.json()) == (409, {"error": "not_supported"})
    assert world.calls == ["stop", "run_once:RESTORE_NEW_STATUS"] and world.runner_calls("RESTORE_RESUME") == []


def test_docker_giving_up_during_the_resume_starts_steward_again(world):
    """The resume may have been cut partway: Steward's own start goes on from the journal, as after any cut."""
    from steward_manager.engine import EngineError
    down_with(world)
    real = world.deps.engine.run_once

    def run_once(image, cmd, **kw):
        if cmd is ExecCmd.RESTORE_RESUME:
            raise EngineError(500, "the daemon went away")
        return real(image, cmd, **kw)
    world.deps.engine.run_once = run_once
    r = finish(world)
    assert r.status_code == 503 and r.json() == {"error": "no_docker"}
    assert world.calls == ["stop", "run_once:RESTORE_NEW_STATUS", "start"] and world.deps.runs.who() is None


def test_finish_takes_the_claim_and_is_refused_while_another_run_holds_it_or_an_update_waits(world):
    from steward_manager.update import Journal, write_journal
    down_with(world)
    claim = world.deps.runs.take("backups")
    try:
        r = finish(world)
        assert (r.status_code, r.json()) == (409, {"error": "busy", "who": "backups"})
    finally:
        claim.end()
    write_journal(world.state, Journal(from_tag="v0.2.0", to_tag="v0.3.0", from_digests={}, to_digests={},
                                       manager_digest="", services=[], backup_stamp=None, kept=None, before=None,
                                       phase="stuck", error="no_answer"))
    r = finish(world)
    assert (r.status_code, r.json()) == (409, {"error": "unfinished", "who": "update"})
    assert world.calls == []


@pytest.mark.parametrize("body", [{"key": "ab12" * 16}, {"stamp": "20261120-030000"}, {"path": "/x"}, [1]])
def test_finish_takes_nothing_typed(world, body):
    """No key, no stamp, no folder: the runners are given the install's own three paths and nothing else."""
    down_with(world)
    r = finish(world, body)
    assert r.status_code == 422 and world.calls == [] and "ab12" not in r.text


def test_finish_the_restore_on_a_real_half_done_restore_ends_with_the_old_books(world, fresh, old_install, old_key,  # noqa: F811
                                                                                tmp_path, monkeypatch):
    """Steward's own commands behind the fake's runners, on a restore its start left half done: the window's Finish
    resumes the swap, and Steward's next start ends the restore with the old books under the spare key. The window's
    volume and its answers never hold a key."""
    from typer.testing import CliRunner

    from steward.cli import app as cli_app
    from steward.db.keys import read_key
    from steward.services import new_pc_restore as npr
    _halt(fresh, old_key, monkeypatch, "unfinished", True)
    assert world.client.get("/api/restore-from").json()["running"] is True     # the window learned Steward's paths
    world.stop_steward()
    world.calls.clear()
    answers, ran = {}, []

    def run(runner_id, cmd, body):
        if runner_id not in answers:
            env = dict(e.split("=", 1) for e in body.get("Env", []))
            here = {"STEWARD_DATA_DIR": str(fresh.data_dir), "STEWARD_KEY_FILE": str(fresh.key_path),
                    "STEWARD_BACKUP_DIR": str(tmp_path / "backups")}
            assert env == PATH_ENV
            ran.append(cmd.name)
            out = CliRunner().invoke(cli_app, list(cmd.value[1:]), env=here)
            answers[runner_id] = (out.exit_code, out.stdout.encode())
        return answers[runner_id]
    world.docker.run_hook = run
    down = world.client.get("/api/restore-from/down")
    assert down.json()["status"] | {"runs": 0, "newest": None, "folder": False} == HALTED
    r = finish(world)
    assert (r.status_code, r.json()) == (200, {"outcome": "finished", "refused": None})
    assert ran == ["RESTORE_NEW_STATUS", "RESTORE_NEW_STATUS", "RESTORE_RESUME"]
    assert not npr.half_done(fresh)
    assert npr.finish(fresh, NEW_NOW, has_people=lambda: False) == "done"
    assert usernames(fresh) == ["alex"] and read_key(fresh.key_path) == old_key
    for text in (down.text, r.text, world.state_text()):
        assert old_key not in text


def real_steward(world, fresh, tmp_path) -> list[str]:  # noqa: F811
    """Steward's own code behind the fake engine, on `fresh`'s data folder: a runner runs Steward's CLI, a start runs
    what serve runs before it opens anything (new_pc_restore.finish), and a running Steward answers
    `restore-new-status` itself. Returns the list each runner's command is added to."""
    from typer.testing import CliRunner

    from steward.cli import app as cli_app
    from steward.services import new_pc_restore as npr
    from tests.new_pc_fixtures import has_people
    here = {"STEWARD_DATA_DIR": str(fresh.data_dir), "STEWARD_KEY_FILE": str(fresh.key_path),
            "STEWARD_BACKUP_DIR": str(tmp_path / "backups")}
    answers, ran = {}, []

    def cli(cmd) -> tuple:
        out = CliRunner().invoke(cli_app, list(cmd.value[1:]), env=here)
        return out.exit_code, out.stdout.encode()

    def run(runner_id, cmd, body):
        if runner_id not in answers:
            assert dict(e.split("=", 1) for e in body.get("Env", [])) == PATH_ENV
            assert steward_state(world) == "exited" and world.deps.runs.who() == "restore"
            ran.append(cmd.name)
            answers[runner_id] = cli(cmd)
        return answers[runner_id]

    def answer(container_id, cmd):
        if cmd is ExecCmd.RESTORE_NEW_STATUS and steward_state(world) == "running":
            return cli(cmd)
        return world._exec_answer(container_id, cmd)

    real_start = world.deps.engine.start

    def start(container_id):
        real_start(container_id)
        npr.finish(fresh, NEW_NOW, has_people=has_people(fresh))
    world.docker.run_hook, world.docker.exec_hook, world.deps.engine.start = run, answer, start
    return ran


@pytest.mark.parametrize("state", ["exited", "restarting"])
@pytest.mark.parametrize("where", ["armed", "swapped", "swapped and halted", "renamed", "renamed and halted"])
def test_finish_the_restore_on_a_real_restore_with_no_journal_ends_with_steward_started_on_the_old_books(
        world, fresh, old_install, old_key, tmp_path, monkeypatch, where, state):  # noqa: F811
    """Three places a restore can stand with no journal for `restore --resume`: armed and not begun; swapped, with
    the old books in under the key that waits while the key file holds the fresh one; and the key renamed in with the
    notes left. Finish the restore runs no resume, starts Steward, and Steward's start ends each: the books open with
    the key in the key file."""
    from steward.db.keys import read_key
    from steward.services import new_pc_restore as npr
    if where == "armed":
        npr.arm(fresh, old_key, None, NEW_NOW)
    elif where.startswith("swapped"):
        _swapped_not_ended(fresh, old_key, monkeypatch, where.endswith("halted"))
    else:
        _renamed_not_cleared(fresh, old_key, monkeypatch, where.endswith("halted"))
    assert world.client.get("/api/restore-from").json()["running"] is True     # the window learned Steward's paths
    world.stop_steward()
    ran = real_steward(world, fresh, tmp_path)
    down = world.client.get("/api/restore-from/down")
    assert down.json()["status"]["journal"] is False
    assert down.json()["status"]["state"] == ("done" if where.startswith("renamed") else
                                               "failed" if where == "swapped and halted" else "waiting")
    set_state(world, state)
    world.calls.clear()
    r = finish(world)
    assert (r.status_code, r.json()) == (200, {"outcome": "finished", "refused": None})
    assert ran == ["RESTORE_NEW_STATUS", "RESTORE_NEW_STATUS"] and world.runner_calls("RESTORE_RESUME") == []
    assert world.calls[:3] == ["stop", "run_once:RESTORE_NEW_STATUS", "start"] and steward_state(world) == "running"
    assert read_key(fresh.key_path) == old_key and usernames(fresh) == ["alex"] and not npr.pending(fresh)
    assert npr.status(fresh)["state"] == "done" and world.client.get("/api/restore-from").json()["status"]["state"] == "done"
    for text in (down.text, r.text, world.state_text()):
        assert old_key not in text


@pytest.mark.parametrize("moved_in", [False, True])
def test_finish_the_restore_on_a_real_restore_that_is_stuck_leaves_steward_stopped_with_its_code(
        world, fresh, old_install, old_key, tmp_path, monkeypatch, moved_in):  # noqa: F811
    """A journal `restore --resume` refuses for good: no start would get past it, so Steward stays stopped and the
    answer is the code alone."""
    from steward.services import new_pc_restore as npr
    _halt(fresh, old_key, monkeypatch, "stuck", moved_in)
    assert world.client.get("/api/restore-from").json()["running"] is True
    world.stop_steward()
    ran = real_steward(world, fresh, tmp_path)
    world.calls.clear()
    r = finish(world)
    assert (r.status_code, r.json()) == (200, {"outcome": "refused", "refused": "interrupted"})
    assert ran == ["RESTORE_NEW_STATUS", "RESTORE_RESUME"]
    assert world.calls == ["stop", "run_once:RESTORE_NEW_STATUS", "run_once:RESTORE_RESUME"]
    assert steward_state(world) == "exited" and npr.half_done(fresh) and npr.pending(fresh)
    assert old_key not in r.text and str(fresh.data_dir) not in r.text
