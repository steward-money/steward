"""Restoring from the window (simple install 3b): a night's backup run, or a kept set (Undo), put back by Steward's own
`steward restore`. The copy is checked while Steward still runs, so a copy that won't restore never stops it; then
Steward stops, a runner of its image restores on its mounts, and Steward starts again whatever happened. Docker is the
fake in tests/manager_fakes.py; RestoreWorld names each step in `calls`."""
import json

import pytest

from steward_manager.engine import ExecCmd
from steward_manager.restore_flow import NEEDS, RESTORE_FILE, RESTORE_WAIT_S, Restorer, View, unfinished
from tests.manager_fakes import BACKUPS_ANSWER, STEWARD_ID, STEWARD_IMAGE_ID, Crash, FakeUvicorn, RestoreWorld
from tests.waiting import wait_until

PATH_ENV = {"STEWARD_DATA_DIR": "/data", "STEWARD_KEY_FILE": "/data/steward.key", "STEWARD_BACKUP_DIR": "/backups"}


@pytest.fixture
def world(tmp_path) -> RestoreWorld:
    return RestoreWorld(tmp_path)


def restorer(world: RestoreWorld) -> Restorer:
    return Restorer(world.deps, sleep=world.sleep, monotonic=world.clock)


def steward_state(world: RestoreWorld) -> str:
    return next(c["State"] for c in world.docker.containers if c["Id"] == STEWARD_ID)


def refuse(world: RestoreWorld, cmd: ExecCmd, code: str, *, runner: bool = False) -> None:
    answer = (1, json.dumps({"refused": code, "message": "That copy won't open with this install's key."}) + "\n")
    (world.docker.run_answers if runner else world.exec_answers)[cmd] = answer


# A restore

def test_restore_checks_while_steward_runs_then_stops_restores_and_starts_it(world):
    r = restorer(world)
    r.run("stamp", "20261120-030000")
    assert world.calls == ["exec:RESTORE_CHECK", "stop", "run_once:RESTORE", "start", "healthy"]
    (check,) = [e for e in world.docker.execs if e["cmd"] is ExecCmd.RESTORE_CHECK]
    assert check["container"] == STEWARD_ID and check["env"] == ["STEWARD_RESTORE_STAMP=20261120-030000"]
    (run,) = world.runner_calls("RESTORE")
    assert run.env == PATH_ENV | {"STEWARD_RESTORE_STAMP": "20261120-030000"}
    assert run.image == STEWARD_IMAGE_ID and run.volumes_from == STEWARD_ID
    assert r.progress() == {"state": "done", "error": None, "refused": None, "kept": "20261125-093000",
                            "running": False}
    assert steward_state(world) == "running" and not (world.state / RESTORE_FILE).exists()


@pytest.mark.parametrize("code", ["wrong_key", "linked"])
def test_a_copy_that_wont_restore_never_stops_steward(world, code):
    refuse(world, ExecCmd.RESTORE_CHECK, code)
    r = restorer(world)
    r.run("stamp", "20261120-030000")
    assert world.calls == ["exec:RESTORE_CHECK"] and steward_state(world) == "running"
    assert r.progress() | {"running": False} == {"state": "failed", "error": "refused", "refused": code,
                                                 "kept": None, "running": False}
    assert not (world.state / RESTORE_FILE).exists()


def test_a_check_that_answers_nothing_usable_stops_nothing(world):
    world.exec_answers[ExecCmd.RESTORE_CHECK] = (1, b"Traceback (most recent call last):\n")
    r = restorer(world)
    r.run("stamp", "20261120-030000")
    assert world.calls == ["exec:RESTORE_CHECK"] and r.progress()["error"] == "restore"
    assert r.progress()["refused"] is None


@pytest.mark.parametrize("answer", [
    (1, '{"refused": "newer", "message": "That copy is from a newer Steward."}\n'),
    (1, b""), (0, b"not json\n")])
def test_steward_is_started_again_even_when_the_restore_fails(world, answer):
    world.docker.run_answers[ExecCmd.RESTORE] = answer
    r = restorer(world)
    r.run("stamp", "20261120-030000")
    assert world.calls == ["exec:RESTORE_CHECK", "stop", "run_once:RESTORE", "start", "healthy"]
    p = r.progress()
    assert p["state"] == "failed" and p["error"] == "restore" and p["kept"] is None
    assert p["refused"] == ("newer" if isinstance(answer[1], str) else None)
    assert steward_state(world) == "running"


def test_a_refused_restore_leaves_nothing_to_finish_but_a_cut_off_one_does(world):
    refuse(world, ExecCmd.RESTORE, "incomplete", runner=True)
    restorer(world).run("stamp", "20261120-030000")
    assert not unfinished(world.state)
    world.docker.run_answers[ExecCmd.RESTORE] = (137, b"")      # killed partway: it may have moved books
    restorer(world).run("stamp", "20261120-030000")
    assert unfinished(world.state)


def test_a_restore_cut_off_by_another_is_finished_first(world):
    answers = iter([(1, '{"refused": "interrupted", "message": "A restore didn\'t finish."}\n'),
                    (0, json.dumps({"restored": "stamp:20261120-030000", "kept": "20261125-093100", "books": 2,
                                    "files": 1, "files_missing": 0}) + "\n")])
    given: dict = {}

    def answer(runner_id, cmd, _body):        # asked at the runner's wait and again for its logs
        if cmd is ExecCmd.RESTORE and runner_id not in given:
            given[runner_id] = next(answers)
        return given.get(runner_id)
    world.docker.run_hook = answer
    r = restorer(world)
    r.run("stamp", "20261120-030000")
    assert world.calls == ["exec:RESTORE_CHECK", "stop", "run_once:RESTORE", "run_once:RESTORE_RESUME",
                           "run_once:RESTORE", "start", "healthy"]
    assert r.progress()["state"] == "done" and r.progress()["kept"] == "20261125-093100"


def test_a_steward_that_doesnt_answer_after_the_restore_is_said_so(world):
    world.healthy_after_start = False
    r = restorer(world)
    r.run("stamp", "20261120-030000")
    p = r.progress()
    assert p["state"] == "failed" and p["error"] == "no_answer" and p["kept"] == "20261125-093000"
    assert world.clock.now - 1000.0 >= RESTORE_WAIT_S


def test_undo_restores_the_kept_set(world):
    r = restorer(world)
    r.run("stamp", "20261120-030000")
    kept = r.progress()["kept"]
    world.calls.clear()
    world.docker.run_answers[ExecCmd.RESTORE] = (0, json.dumps(
        {"restored": f"kept:{kept}", "kept": "20261125-093500", "books": 2, "files": 1, "files_missing": 0}) + "\n")
    r.run("kept", kept)
    assert world.calls == ["exec:RESTORE_CHECK", "stop", "run_once:RESTORE", "start", "healthy"]
    check = [e for e in world.docker.execs if e["cmd"] is ExecCmd.RESTORE_CHECK][-1]
    assert check["env"] == [f"STEWARD_RESTORE_KEPT={kept}"]
    assert world.runner_calls("RESTORE")[-1].env == PATH_ENV | {"STEWARD_RESTORE_KEPT": kept}
    assert r.progress()["state"] == "done" and r.progress()["kept"] == "20261125-093500"


def test_an_install_whose_image_cant_restore_is_offered_nothing(world):
    world.exec_answers[ExecCmd.CAPABILITIES] = (2, b"", b"No such command 'capabilities'.\n")
    assert restorer(world).view().can_restore is False
    r = world.client.post("/api/restore", json={"stamp": "20261120-030000"}, headers=world.write_headers)
    assert r.status_code == 409 and r.json() == {"error": "not_supported"}
    assert "stop" not in world.calls and not world.runner_calls("RESTORE")
    restorer(world).run("stamp", "20261120-030000")
    assert "stop" not in world.calls and not [e for e in world.docker.execs if e["cmd"] is ExecCmd.RESTORE_CHECK]


def test_an_image_missing_one_command_is_offered_nothing(world):
    world.exec_answers[ExecCmd.CAPABILITIES] = (0, json.dumps({"commands": sorted(NEEDS - {"remove-kept"})}) + "\n")
    assert restorer(world).view().can_restore is False


def test_a_restore_cut_off_is_finished_when_the_window_opens_again(world):
    def cut(_id, cmd, _body):
        if cmd is ExecCmd.RESTORE:
            raise Crash("the window closed")
        return None
    world.docker.run_hook = cut
    with pytest.raises(Crash):
        restorer(world).run("stamp", "20261120-030000")
    assert steward_state(world) == "exited" and unfinished(world.state)
    world.docker.run_hook = None
    world.docker.run_answers[ExecCmd.RESTORE_RESUME] = (0, json.dumps(
        {"restored": "stamp:20261120-030000", "kept": "20261125-093000", "books": 2, "files": 1,
         "files_missing": 0}) + "\n")
    world.calls.clear()
    r = restorer(world)
    r.resume()
    assert world.calls == ["run_once:RESTORE_RESUME", "start", "healthy"]
    assert world.runner_calls("RESTORE_RESUME")[0].env == PATH_ENV
    assert r.progress()["state"] == "done" and r.progress()["kept"] == "20261125-093000"
    assert steward_state(world) == "running" and not unfinished(world.state)


def test_a_restore_cut_off_before_steward_stopped_needs_nothing_finished(world):
    (world.state / RESTORE_FILE).write_text(json.dumps(
        {"kind": "stamp", "id": "20261120-030000", "phase": "stopping", "kept": None}))
    assert unfinished(world.state)
    restorer(world).resume()
    assert world.calls == [] and not unfinished(world.state) and steward_state(world) == "running"


def test_nothing_is_resumed_without_a_record(world):
    world.stop_steward()
    restorer(world).resume()
    assert world.calls == [] and steward_state(world) == "exited"


# The list

def test_the_list_is_read_from_steward_while_it_runs(world):
    v = restorer(world).view()
    assert v == View(folder=BACKUPS_ANSWER["folder"], runs=BACKUPS_ANSWER["runs"], kept=BACKUPS_ANSWER["kept"],
                     can_restore=True)
    assert world.calls == ["exec:BACKUPS"]


def test_the_list_is_read_from_a_stopped_install_too(world):
    restorer(world).view()                        # Steward running: its paths are kept
    world.stop_steward()
    world.calls.clear()
    v = restorer(world).view()
    assert world.calls == ["run_once:BACKUPS"] and world.runner_calls("BACKUPS")[0].env == PATH_ENV
    assert v.runs == BACKUPS_ANSWER["runs"] and v.kept == BACKUPS_ANSWER["kept"] and v.can_restore is False


@pytest.mark.parametrize("answer", [
    {**BACKUPS_ANSWER, "runs": [{"stamp": "../x", "made_at": "x", "files": 1}]},
    {**BACKUPS_ANSWER, "runs": [{"stamp": "20261120-030000", "made_at": "x", "files": -1}]},
    {**BACKUPS_ANSWER, "kept": [{"id": "20261124-101500", "made_at": "x"}]},
    {**BACKUPS_ANSWER, "extra": 1}, {"folder": 3, "runs": [], "kept": []}, ["runs"]])
def test_a_list_of_another_shape_shows_nothing(world, answer):
    world.exec_answers[ExecCmd.BACKUPS] = (0, json.dumps(answer) + "\n")
    v = restorer(world).view()
    assert v.runs == [] and v.kept == [] and v.folder is None


def test_with_no_install_there_is_nothing_to_list(world):
    world.docker.containers = []
    assert restorer(world).view() == View(folder=None, runs=[], kept=[], can_restore=False)


# Removing a kept set

def test_a_kept_set_is_removed_when_asked(world):
    r = world.client.delete("/api/kept/20261124-101500", headers=world.write_headers)
    assert r.status_code == 200 and r.json() == {"removed": "20261124-101500"}
    (e,) = [e for e in world.docker.execs if e["cmd"] is ExecCmd.REMOVE_KEPT]
    assert e["env"] == ["STEWARD_KEPT_ID=20261124-101500"] and "stop" not in world.calls


def test_a_kept_set_that_isnt_there_is_not_found(world):
    refuse(world, ExecCmd.REMOVE_KEPT, "no_kept")
    assert world.client.delete("/api/kept/20261124-101500", headers=world.write_headers).status_code == 404


def test_removing_a_kept_set_while_a_restore_is_unfinished_is_left_to_steward_which_refuses_what_it_needs(world):
    """DELETE /api/kept takes no claim, and needn't refuse as unfinished: Steward's remove-kept refuses every set while a
    restore cut off has its journal (tests/test_restore.py::test_no_kept_set_a_cut_off_restore_needs_can_be_removed),
    and the window's Finish asks Steward for nothing by id, only `steward restore --resume` on its paths."""
    world.docker.run_answers[ExecCmd.RESTORE] = (137, b"")
    restorer(world).run("kept", "20261124-101500")                  # an Undo, cut off
    assert unfinished(world.state)
    record = (world.state / RESTORE_FILE).read_text()
    refuse(world, ExecCmd.REMOVE_KEPT, "interrupted")               # as Steward answers while its journal is there
    r = world.client.delete("/api/kept/20261124-101500", headers=world.write_headers)
    assert (r.status_code, r.json()) == (502, {"error": "bad_answer"})
    assert (world.state / RESTORE_FILE).read_text() == record
    world.docker.run_answers[ExecCmd.RESTORE_RESUME] = FINISHED
    restorer(world).resume()
    assert [c.env for c in world.runner_calls("RESTORE_RESUME")] == [PATH_ENV] and not unfinished(world.state)


def test_removing_the_set_undo_would_restore_takes_undo_away(world):
    r = restorer(world)
    r.run("stamp", "20261120-030000")
    world.exec_answers[ExecCmd.REMOVE_KEPT] = (0, '{"removed": "20261125-093000"}\n')
    r.remove_kept("20261125-093000")
    assert r.progress()["kept"] is None


@pytest.mark.parametrize("kept_id", ["..", "2026", "20261124-101500x", "x" * 15])
def test_a_kept_id_of_another_shape_is_not_found_before_any_docker_call(world, kept_id):
    world.client.get("/api/restore/progress")
    before = len(world.docker.requests)
    assert world.client.delete(f"/api/kept/{kept_id}", headers=world.write_headers).status_code == 404
    assert len(world.docker.requests) == before


# The routes

def test_the_window_starts_a_restore_and_follows_it(world):
    r = world.client.post("/api/restore", json={"stamp": "20261120-030000"}, headers=world.write_headers)
    assert r.status_code == 202
    wait_until(lambda: not world.client.get("/api/restore/progress").json()["running"], "the restore to finish")
    assert world.client.get("/api/restore/progress").json()["state"] == "done"
    assert world.client.get("/api/backups").json() == {"folder": BACKUPS_ANSWER["folder"],
                                                       "runs": BACKUPS_ANSWER["runs"],
                                                       "kept": BACKUPS_ANSWER["kept"], "can_restore": True}


def test_before_any_restore_there_is_no_progress(world):
    assert world.client.get("/api/restore/progress").json() == {"state": None, "error": None, "refused": None,
                                                                "kept": None, "running": False}


@pytest.mark.parametrize("body", [{"stamp": "../x"}, {"stamp": "2026"}, {"kept": 1}, {},
                                  {"stamp": "20261120-030000", "kept": "20261120-030000"},
                                  {"stamp": "20261120-030000\n"}, {"stamp": "20261120-030000", "x": 1}])
def test_a_bad_request_is_refused_before_any_docker_call(world, body):
    world.client.get("/api/restore/progress")
    before = len(world.docker.requests)
    r = world.client.post("/api/restore", json=body, headers=world.write_headers)
    assert r.status_code == 422 and len(world.docker.requests) == before


def test_a_restore_is_refused_while_an_update_is_unfinished(world):
    from steward_manager.update import Journal, write_journal
    write_journal(world.state, Journal(from_tag="v0.2.0", to_tag="v0.3.0", from_digests={}, to_digests={},
                                       manager_digest="", services=[], backup_stamp=None, kept=None, before=None,
                                       phase="stuck", error="no_answer"))
    r = world.client.post("/api/restore", json={"stamp": "20261120-030000"}, headers=world.write_headers)
    assert r.status_code == 409 and r.json() == {"error": "unfinished", "who": "update"} and "stop" not in world.calls


def test_a_record_of_another_shape_is_not_a_restore_to_finish(world):
    world.state.mkdir(parents=True, exist_ok=True)
    for text in ("{}", "not json", json.dumps({"kind": "stamp", "id": "../x", "phase": "stopping", "kept": None})):
        (world.state / RESTORE_FILE).write_text(text)
        assert not unfinished(world.state)


def test_an_update_is_refused_while_a_restore_is_unfinished(world):
    (world.state / RESTORE_FILE).write_text(json.dumps(
        {"kind": "stamp", "id": "20261120-030000", "phase": "restoring", "kept": None}))
    r = world.client.post("/api/update", json={"version": "0.3.0"}, headers=world.write_headers)
    assert r.status_code == 409 and r.json() == {"error": "unfinished", "who": "restore"}


def test_the_window_finishes_a_cut_off_restore_before_it_listens(world, monkeypatch):
    from steward_manager import server
    (world.state / RESTORE_FILE).write_text(json.dumps(
        {"kind": "stamp", "id": "20261120-030000", "phase": "restoring", "kept": None}))
    order = []
    monkeypatch.setattr(server, "STATE", world.state)
    monkeypatch.setattr(server.Restorer, "resume_in_background", lambda self: order.append("resume"))
    monkeypatch.setattr(server.uvicorn, "Server", FakeUvicorn(then=lambda app: order.append("listen")))
    server.serve()
    assert order == ["resume", "listen"]
    (world.state / RESTORE_FILE).unlink()
    order.clear()
    server.serve()
    assert order == ["listen"]


def _serve_on(world, monkeypatch) -> list:
    """serve() on the world's own app, then its background resumes joined. Whether it went on to listen."""
    import threading

    from steward_manager import server
    monkeypatch.setattr(server, "STATE", world.state)
    app = world.client.app
    monkeypatch.setattr(server, "create_app", lambda deps: app)
    listened = []
    monkeypatch.setattr(server.uvicorn, "Server", FakeUvicorn(then=lambda app: listened.append(True)))
    server.serve()
    for t in threading.enumerate():
        if t.name.startswith("steward-") and t is not threading.current_thread():
            t.join(10)
            assert not t.is_alive(), t.name
    return listened


def _update_journal(world, phase: str, before: str | None) -> None:
    from steward_manager.update import Journal, write_journal
    write_journal(world.state, Journal(from_tag="v0.2.0", to_tag="v0.3.0", from_digests={}, to_digests={},
                                       manager_digest="", services=[], backup_stamp=None, kept=None, before=before,
                                       phase=phase, error=None))


def test_the_windows_start_finishes_a_cut_off_restore_and_then_removes_an_updates_leftover_copy(world, monkeypatch):
    """A finished update still names its copy of an install with no account, and a restore was cut off with Steward
    stopped. The start used to resume the update alone, which can remove nothing while Steward is down, and skip the
    restore. Both are resumed, one after the other: the restore first, since it starts Steward, then the copy's
    removal by the running Steward (private #219)."""
    from steward_manager.update import leftover, read_journal
    _update_journal(world, "done", "20261125-090000")
    (world.state / RESTORE_FILE).write_text(json.dumps(
        {"kind": "stamp", "id": "20261120-030000", "phase": "restoring", "kept": None}))
    world.stop_steward()
    world.docker.run_answers[ExecCmd.RESTORE_RESUME] = FINISHED
    world.exec_answers[ExecCmd.REMOVE_KEPT] = (0, '{"removed": "20261125-090000"}\n')
    world.calls.clear()
    listened = _serve_on(world, monkeypatch)
    assert world.calls == ["run_once:RESTORE_RESUME", "start", "healthy", "exec:REMOVE_KEPT"]
    assert listened == [True]
    (removal,) = [e for e in world.docker.execs if e["cmd"] is ExecCmd.REMOVE_KEPT]
    assert removal["env"] == ["STEWARD_KEPT_ID=20261125-090000"]
    assert not unfinished(world.state) and not leftover(world.state) and read_journal(world.state).before is None
    assert steward_state(world) == "running" and world.deps.runs.who() is None


def test_the_windows_start_finishes_an_unfinished_update_before_a_cut_off_restore(world, monkeypatch):
    """With an update's journal unfinished too, nothing else may run until it is: the update's resume goes first, and
    the restore's after it, never both at once."""
    from steward_manager import server
    _update_journal(world, "stuck", None)
    (world.state / RESTORE_FILE).write_text(json.dumps(
        {"kind": "stamp", "id": "20261120-030000", "phase": "restoring", "kept": None}))
    order = []

    def update_resume(self):
        order.append(("update", world.deps.runs.who()))
        (world.state / "update.json").unlink()            # as a resume that ended the update

    monkeypatch.setattr(server.Updater, "resume", update_resume)
    monkeypatch.setattr(server.Restorer, "resume", lambda self: order.append(("restore", world.deps.runs.who())))
    assert _serve_on(world, monkeypatch) == [True]
    assert order == [("update", None), ("restore", None)]


# A restore cut off in this window: Steward is started again and the record kept, so it waits to be finished. Stop, a
# new restore and Finish the restore stay open; every other change answers unfinished (tests/test_manager_runs.py).

STAMP2 = "20261121-030000"
FINISHED = (0, json.dumps({"restored": "stamp:20261120-030000", "kept": "20261125-093000", "books": 2, "files": 1,
                           "files_missing": 0}) + "\n")


def post(world: RestoreWorld, path: str, body=None):
    return world.client.post(path, json=body, headers=world.write_headers)


def settled(world: RestoreWorld) -> dict:
    wait_until(lambda: not world.client.get("/api/restore/progress").json()["running"], "the restore to end")
    return world.client.get("/api/restore/progress").json()


def cut_off_here(world: RestoreWorld) -> None:
    world.docker.run_answers[ExecCmd.RESTORE] = (137, b"")          # killed partway: it may have moved books
    assert post(world, "/api/restore", {"stamp": "20261120-030000"}).status_code == 202
    assert settled(world)["state"] == "failed"
    assert unfinished(world.state) and steward_state(world) == "running"
    assert world.client.get("/api/busy").json() == {"who": None, "unfinished": "restore"}
    world.calls.clear()


def test_stop_stops_steward_after_a_restore_cut_off_here(world):
    cut_off_here(world)
    assert post(world, "/api/stop").status_code == 202
    assert world.calls == ["stop"] and steward_state(world) == "exited"


def test_finish_the_restore_after_one_cut_off_here_stops_steward_finishes_it_and_starts_it(world):
    cut_off_here(world)
    world.docker.run_answers[ExecCmd.RESTORE_RESUME] = FINISHED
    assert post(world, "/api/restore/resume").status_code == 202
    p = settled(world)
    assert world.calls == ["stop", "run_once:RESTORE_RESUME", "start", "healthy"]
    assert p["state"] == "done" and p["kept"] == "20261125-093000"
    assert steward_state(world) == "running" and not unfinished(world.state)
    assert world.client.get("/api/busy").json() == {"who": None, "unfinished": None}


def test_finish_the_restore_after_stop_finishes_it_and_starts_steward(world):
    cut_off_here(world)
    assert post(world, "/api/stop").status_code == 202
    world.calls.clear()
    world.docker.run_answers[ExecCmd.RESTORE_RESUME] = FINISHED
    assert post(world, "/api/restore/resume").status_code == 202
    assert settled(world)["state"] == "done"
    assert world.calls == ["run_once:RESTORE_RESUME", "start", "healthy"] and not unfinished(world.state)


def test_a_new_restore_after_one_cut_off_here_finishes_that_one_first(world):
    cut_off_here(world)
    answers = iter([(1, '{"refused": "interrupted", "message": "A restore didn\'t finish."}\n'),
                    (0, json.dumps({"restored": f"stamp:{STAMP2}", "kept": "20261125-093100", "books": 2,
                                    "files": 1, "files_missing": 0}) + "\n")])
    given: dict = {}

    def answer(runner_id, cmd, _body):
        if cmd is ExecCmd.RESTORE and runner_id not in given:
            given[runner_id] = next(answers)
        return given.get(runner_id)
    world.docker.run_hook = answer
    assert post(world, "/api/restore", {"stamp": STAMP2}).status_code == 202
    assert settled(world)["state"] == "done"
    assert world.calls == ["exec:RESTORE_CHECK", "stop", "run_once:RESTORE", "run_once:RESTORE_RESUME",
                           "run_once:RESTORE", "start", "healthy"]
    assert not unfinished(world.state)


def test_finish_the_restore_that_cant_stop_steward_runs_nothing_and_keeps_the_record(world):
    cut_off_here(world)
    world.docker.fail_on("POST", f"/containers/{STEWARD_ID}/stop", 500, "can't stop")
    assert post(world, "/api/restore/resume").status_code == 202
    assert settled(world)["state"] == "failed"
    assert world.runner_calls("RESTORE_RESUME") == []
    assert unfinished(world.state) and steward_state(world) == "running"


def test_finish_the_restore_is_busy_while_a_restore_runs(world):
    with world.deps.runs.take("restore"):
        r = post(world, "/api/restore/resume")
        assert (r.status_code, r.json()) == (409, {"error": "busy", "who": "restore"})


def test_the_needs_are_the_four_commands():
    assert NEEDS == frozenset({"paths", "backups", "restore", "remove-kept"})


# A restore cut off is never forgotten while Steward may still hold it, and one that can't be finished here says so

INTERRUPTED = (1, '{"refused": "interrupted", "message": "A restore didn\'t finish."}\n')


def record(world: RestoreWorld) -> dict | None:
    f = world.state / RESTORE_FILE
    return json.loads(f.read_text()) if f.exists() else None


@pytest.mark.parametrize("how", ["docker_refuses", "window_closes"])
def test_a_new_restore_whose_stop_fails_keeps_the_one_cut_off_here_to_finish(world, monkeypatch, how):
    cut_off_here(world)
    before = record(world)
    if how == "docker_refuses":
        world.docker.fail_on("POST", f"/containers/{STEWARD_ID}/stop", 500, "can't stop")
        restorer(world).run("stamp", STAMP2)
    else:
        def stop(_id):
            raise Crash("the window closed as Steward stopped")
        monkeypatch.setattr(world.deps.engine, "stop", stop)
        with pytest.raises(Crash):
            restorer(world).run("stamp", STAMP2)
    assert world.runner_calls("RESTORE_RESUME") == [] and len(world.runner_calls("RESTORE")) == 1   # cut_off_here's
    assert record(world) == before and unfinished(world.state)


def test_a_restore_that_still_answers_interrupted_after_finishing_the_one_before_stays_to_finish(world):
    cut_off_here(world)
    world.docker.run_answers[ExecCmd.RESTORE] = INTERRUPTED
    world.docker.run_answers[ExecCmd.RESTORE_RESUME] = (0, '{"restored": null}\n')
    r = restorer(world)
    r.run("stamp", STAMP2)
    assert world.calls == ["exec:RESTORE_CHECK", "stop", "run_once:RESTORE", "run_once:RESTORE_RESUME",
                           "run_once:RESTORE", "start", "healthy"]
    assert r.progress() == {"state": "failed", "error": "restore", "refused": None, "kept": None, "running": False}
    assert unfinished(world.state) and record(world)["phase"] == "restoring"


@pytest.mark.parametrize("resume", [INTERRUPTED, (1, b""), (137, b""), (0, b"not json\n")])
def test_a_restore_whose_finish_of_the_one_before_fails_stays_to_finish_and_restores_nothing(world, resume):
    world.docker.run_answers[ExecCmd.RESTORE] = INTERRUPTED
    world.docker.run_answers[ExecCmd.RESTORE_RESUME] = resume
    r = restorer(world)
    r.run("stamp", STAMP2)
    assert world.calls == ["exec:RESTORE_CHECK", "stop", "run_once:RESTORE", "run_once:RESTORE_RESUME", "start",
                           "healthy"]
    assert r.progress() == {"state": "failed", "error": "restore", "refused": None, "kept": None, "running": False}
    assert unfinished(world.state) and record(world) == {"kind": "stamp", "id": STAMP2, "phase": "restoring",
                                                         "kept": None}


def test_finish_the_restore_refused_as_running_keeps_the_record_to_try_again(world):
    cut_off_here(world)
    world.docker.run_answers[ExecCmd.RESTORE_RESUME] = (1, '{"refused": "running", "message": "Busy."}\n')
    assert post(world, "/api/restore/resume").status_code == 202
    assert settled(world)["state"] == "failed"
    assert world.calls == ["stop", "run_once:RESTORE_RESUME", "start", "healthy"] and unfinished(world.state)


@pytest.mark.parametrize("why", ["no_paths", "not_a_digest"])
@pytest.mark.parametrize("steward", ["running", "stopped"])
def test_finish_the_restore_with_no_runner_possible_forgets_it_and_says_so(world, why, steward):
    cut_off_here(world)
    if steward == "stopped":
        assert post(world, "/api/stop").status_code == 202
    c = next(c for c in world.docker.containers if c["Id"] == STEWARD_ID)
    if why == "not_a_digest":
        c["ImageID"] = "steward:built-here"
    else:
        world.exec_answers[ExecCmd.PATHS] = (1, b"")             # Steward can't say, nothing kept says, nor a record
        for name in ("install.json", "paths.json"):
            (world.state / name).unlink()
    world.calls.clear()
    assert post(world, "/api/restore/resume").status_code == 202
    p = settled(world)
    assert p == {"state": "failed", "error": "cant_finish", "refused": None, "kept": None, "running": False}
    assert world.runner_calls("RESTORE_RESUME") == [] and "stop" not in world.calls
    assert not unfinished(world.state) and steward_state(world) == "running"
    assert world.client.get("/api/busy").json() == {"who": None, "unfinished": None}
