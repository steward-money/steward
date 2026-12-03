"""Starting Steward, step by step (simple install 3a): resolve the release on ghcr.io, download it by digest, check its
signature, write the project, start it and wait for it to answer
and hand off only a link to this computer's own
Steward. Docker, ghcr.io, compose and cosign are the fakes in tests/manager_fakes.py (`world`)
nothing here reaches a
real daemon, and the three-minute wait runs on a clock that moves only when slept on."""
import json
import re
import logging
import threading
from pathlib import Path

import httpx2
import pytest

from steward_manager.engine import FOLDER_SCRIPT, ExecCmd
from steward_manager.project import LABEL, read_install
from steward_manager.release import STEWARD_IMAGE
from steward_manager.start import HEALTH_EVERY_S, HEALTH_WAIT_S, Starter
from steward_manager.steward_exec import LOCAL_SETUP, AlreadySetUp, BadAnswer, run_timing, save_check, setup_link
from tests.manager_fakes import STEWARD_ID, TIMED_OUT, fake_verify
from tests.waiting import wait_until

LINK_TOKEN = "Kq7" + "t" * 40
GOOD_LINK = json.dumps({"link": f"http://localhost:8420/setup#{LINK_TOKEN}", "zone_set": True}) + "\n"
TIMINGS = {"pages_ms": {"home": 120.5, "spending": 98.0, "review": 140.25, "plan": 133.0}, "plan_ms": 1100.0,
           "pdf": {"canary": "ok", "confined": True, "probe": "refused", "seccomp": 2, "walled": True, "reason": None},
           "machine": "x86_64", "cpus": 8}


def _states(s: Starter) -> list[str]:
    return [st.state for st in s.progress().steps]


def _steward(world):
    world.steward_up()
    return next(c for c in world.deps.engine.containers() if c.id == STEWARD_ID)


# The start, in order

def test_a_fresh_start_resolves_downloads_checks_starts_and_waits_in_that_order(world):
    s = Starter(world.deps, sleep=world.sleep, monotonic=world.clock)
    s.run()
    assert world.calls == ["resolve", "pull", "verify", "write_project", "write_install", "up", "health"]
    assert _states(s) == ["done"] * 3 and s.progress().finished and s.progress().error is None
    assert [st.id for st in s.progress().steps] == ["download", "check", "start"]
    assert world.verified == [(STEWARD_IMAGE, world.digest, "v0.2.0")]
    assert world.docker.images == {f"{STEWARD_IMAGE}@{world.digest}"}
    install = read_install(world.state)
    assert install.release_tag == "v0.2.0" and install.steward_digest == world.digest
    override = json.loads((world.state / "steward" / "compose.manager.yml").read_text())
    assert override["services"]["steward"]["image"] == f"{STEWARD_IMAGE}@{world.digest}"


def test_the_download_reports_its_bytes_as_it_goes(world):
    seen = []
    s = Starter(world.deps, sleep=world.sleep, monotonic=world.clock)
    real = world.deps.engine.pull

    def pull(repo, digest, on_progress):
        real(repo, digest, lambda done, total: (on_progress(done, total), seen.append(
            (s.progress().steps[0].state, s.progress().steps[0].done_bytes, s.progress().steps[0].total_bytes))))
    world.deps.engine.pull = pull
    s.run()
    assert seen[0] == ("running", 100, 300) and seen[-1] == ("running", 1000, 1000)
    download = s.progress().steps[0]
    assert (download.state, download.done_bytes, download.total_bytes) == ("done", 1000, 1000)


def test_nothing_starts_unless_the_check_passes(world):
    world.verify_ok = False
    s = Starter(world.deps)
    s.run()
    assert "up" not in world.calls and read_install(world.state) is None
    assert world.removed_images == [f"{STEWARD_IMAGE}@{world.digest}"] and world.docker.images == set()
    assert s.progress().error == "not_signed" and _states(s) == ["done", "failed", "waiting"]
    assert s.progress().finished
    assert not (world.state / "steward").exists()


def test_offline_starts_nothing_and_writes_nothing(world):
    world.offline = True
    s = Starter(world.deps)
    s.run()
    assert world.calls == ["resolve"] and s.progress().error == "offline"
    assert _states(s) == ["failed", "waiting", "waiting"] and s.progress().finished
    assert not world.state.exists() or list(world.state.iterdir()) == []


def test_an_existing_install_is_refused_before_anything_downloads(world):
    world.hand_install()
    s = Starter(world.deps)
    s.run()
    assert s.progress().error == "existing" and _states(s) == ["waiting"] * 3
    assert world.calls == [] and world.registry.requests == []
    assert {(r.method, r.url.path.removeprefix("/v1.44")) for r in world.docker.requests} <= {
        ("GET", "/info"), ("GET", "/containers/json"), ("GET", "/volumes")}
    assert read_install(world.state) is None


def test_without_docker_nothing_happens(world):
    world.docker_down = True
    s = Starter(world.deps)
    s.run()
    assert s.progress().error == "no_docker" and world.calls == [] and s.progress().finished


def test_a_failed_start_is_retried_as_this_windows_own_install(world):
    world.compose.fail_up_with("Bind for 127.0.0.1:8420 failed: port is already allocated")
    first = Starter(world.deps)
    first.run()
    assert first.progress().error == "port_taken" and _states(first) == ["done", "done", "failed"]
    world.compose.fail_up_with(None)
    world.leave_volume("steward_steward-data", project="steward")
    second = Starter(world.deps)
    second.run()
    assert second.progress().finished and second.progress().error is None
    assert [v["Name"] for v in world.docker.volumes] == ["steward_steward-data"]
    assert world.calls.count("up") == 2


def _state_files(world) -> dict[str, bytes]:
    return {str(p.relative_to(world.state)): p.read_bytes() for p in sorted(world.state.rglob("*")) if p.is_file()}


def test_start_again_on_its_own_install_starts_the_recorded_digest_with_no_network(world):
    Starter(world.deps, sleep=world.sleep, monotonic=world.clock).run()
    world.compose.stop()
    before = _state_files(world)
    world.offline = True
    world.calls.clear()
    asked = len(world.registry.requests)
    s = Starter(world.deps, sleep=world.sleep, monotonic=world.clock)
    s.run()
    assert s.progress().error is None and s.progress().finished and _states(s) == ["done"] * 3
    assert world.calls == ["up", "health"] and len(world.registry.requests) == asked
    assert _state_files(world) == before          # the project and the record as written, verified_at included


def _own_install_seen_by(world, other: str) -> dict[str, bytes]:
    """An own install made at v0.2.0 and running, then a manager from `other` opened on it."""
    Starter(world.deps, sleep=world.sleep, monotonic=world.clock).run()
    before = _state_files(world)
    world.calls.clear()
    world.deps.release_tag = other
    return before


@pytest.mark.parametrize("other", ["v0.2.1", "v0.1.9"])
def test_a_manager_from_another_release_stops_and_starts_its_own_install_as_recorded(world, other):
    """Start again replaces no image, so it isn't an update (project 3b): a newer or older manager starts the project
    as written, at its recorded digest, with no resolve, pull or write."""
    before = _own_install_seen_by(world, other)
    s = Starter(world.deps, sleep=world.sleep, monotonic=world.clock)
    s.stop()
    assert world.calls == ["stop"] and not world.client.get("/api/state").json()["running"]
    world.calls.clear()
    asked = len(world.registry.requests)        # after the state, which asks ghcr.io for the download's size
    s.run()
    assert s.progress().error is None and s.progress().finished and _states(s) == ["done"] * 3
    assert world.calls == ["up", "health"] and len(world.registry.requests) == asked and world.verified[1:] == []
    assert _state_files(world) == before
    assert read_install(world.state).release_tag == "v0.2.0"
    override = json.loads((world.state / "steward" / "compose.manager.yml").read_text())
    assert override["services"]["steward"]["image"] == f"{STEWARD_IMAGE}@{world.digest}"


@pytest.mark.parametrize("other", ["v0.2.0", "v0.2.1", "v0.1.9"])
def test_start_again_on_an_own_install_needs_no_network_whatever_the_managers_release(world, other):
    before = _own_install_seen_by(world, other)
    world.compose.stop()
    world.calls.clear()
    world.offline = True
    s = Starter(world.deps, sleep=world.sleep, monotonic=world.clock)
    s.run()
    assert s.progress().error is None and _states(s) == ["done"] * 3 and world.calls == ["up", "health"]
    assert _state_files(world) == before


def test_state_names_the_release_its_own_install_was_made_with(world):
    assert world.client.get("/api/state").json()["existing"]["own_tag"] is None
    Starter(world.deps, sleep=world.sleep, monotonic=world.clock).run()
    world.deps.release_tag = "v0.2.1"
    state = world.client.get("/api/state").json()
    assert (state["tag"], state["existing"]["own"], state["existing"]["own_tag"]) == ("v0.2.1", True, "v0.2.0")
    world.docker_down = True
    state = world.client.get("/api/state").json()
    assert (state["docker"], state["existing"]["own_tag"]) == (False, "v0.2.0")


def test_the_window_has_words_for_every_error_the_start_can_end_with():
    from typing import get_args

    from steward_manager.start import ErrorCode
    root = Path(__file__).resolve().parents[1]
    api = re.search(r"export type ErrorCode = ([^;]+);", (root / "web/src/manager/api.ts").read_text())
    assert set(re.findall(r"'([a-z_]+)'", api.group(1))) == set(get_args(ErrorCode))
    copy = (root / "web/src/manager/copy.ts").read_text().split("export const ERRORS", 1)[1].split("};", 1)[0]
    assert set(re.findall(r"^  ([a-z_]+):", copy, re.M)) == set(get_args(ErrorCode)) - {"existing"}


@pytest.mark.parametrize("output, code", [
    ("Error response from daemon: Ports are not available: listen tcp 127.0.0.1:8420: bind: address already in use",
     "port_taken"),
    ("no such image: ghcr.io/steward-money/steward@sha256:...", "compose")])
def test_compose_failures_say_what_happened(world, output, code):
    world.compose.fail_up_with(output)
    s = Starter(world.deps)
    s.run()
    assert s.progress().error == code and _states(s) == ["done", "done", "failed"] and "health" not in world.calls


def test_no_answer_after_three_minutes(world):
    world.exec_answers[ExecCmd.HEALTH] = (1, b"", b"Connection refused")
    s = Starter(world.deps, sleep=world.sleep, monotonic=world.clock)
    s.run()
    assert s.progress().error == "no_answer" and _states(s) == ["done", "done", "failed"]
    assert world.clock.now - 1000.0 >= HEALTH_WAIT_S and set(world.clock.slept) == {HEALTH_EVERY_S}
    assert world.calls.count("health") == HEALTH_WAIT_S // HEALTH_EVERY_S + 1
    r = world.client.get("/api/steward-log")
    assert r.status_code == 200 and r.json() == {"lines": ["INFO starting Steward", "INFO the books opened"]}
    logs = [q for q in world.docker.requests if q.url.path.endswith(f"/containers/{STEWARD_ID}/logs")]
    assert logs[0].url.params["tail"] == "40"


def test_a_slow_steward_that_answers_in_time_is_started(world):
    world.exec_answers[ExecCmd.HEALTH] = (1, b"")

    def sleep(seconds):
        world.sleep(seconds)
        if len(world.clock.slept) == 5:
            world.exec_answers[ExecCmd.HEALTH] = (0, b"")
    s = Starter(world.deps, sleep=sleep, monotonic=world.clock)
    s.run()
    assert s.progress().finished and s.progress().error is None and world.calls.count("health") == 6


def test_stop_skips_the_steps_left_and_never_removes_volumes(world):
    s = Starter(world.deps, sleep=world.sleep, monotonic=world.clock)

    def verify_then_stop(image, digest, tag):
        world.calls.append("verify")
        s.stop()
    world.deps.verify = verify_then_stop
    s.run()
    assert world.calls == ["resolve", "pull", "verify"]
    assert s.progress().stopped and s.progress().finished and s.progress().error is None
    assert _states(s) == ["done", "done", "waiting"]
    assert not any(r.method == "DELETE" for r in world.docker.requests)


def test_stop_while_waiting_stops_steward_and_keeps_its_data(world):
    world.exec_answers[ExecCmd.HEALTH] = (1, b"")
    s = Starter(world.deps, sleep=lambda secs: (world.sleep(secs), s.stop()), monotonic=world.clock)
    s.run()
    assert world.calls[-3:] == ["up", "health", "stop"] and "down" not in world.calls
    assert s.progress().stopped and s.progress().error is None and _states(s) == ["done", "done", "waiting"]
    assert next(c for c in world.docker.containers if c["Id"] == STEWARD_ID)["State"] == "exited"
    assert [v["Name"] for v in world.docker.volumes] == ["steward_steward-data"]
    assert not any(r.method == "DELETE" for r in world.docker.requests)


def test_stop_as_the_last_step_finishes_still_stops(world):
    s = Starter(world.deps, sleep=world.sleep, monotonic=world.clock)
    real = world.deps.engine.exec

    def exec_then_stop(container_id, cmd, **kw):
        answer = real(container_id, cmd, **kw)
        if cmd is ExecCmd.HEALTH:
            s.stop()
        return answer
    world.deps.engine.exec = exec_then_stop
    s.run()
    assert world.calls[-2:] == ["health", "stop"] and s.progress().stopped and s.progress().error is None


def test_stop_with_nothing_running_stops_a_running_steward(world):
    Starter(world.deps, sleep=world.sleep, monotonic=world.clock).run()
    r = world.client.post("/api/stop", headers=world.write_headers)
    assert r.status_code == 202 and r.json() == {}
    progress = world.client.get("/api/progress").json()
    assert world.calls[-1] == "stop" and progress["stopped"] and progress["finished"]
    assert not any(q.method == "DELETE" for q in world.docker.requests)


def test_a_build_with_no_release_tag_never_downloads(world):
    world.deps.release_tag = None
    s = Starter(world.deps)
    s.run()
    assert s.progress().error == "no_release" and world.calls == [] and world.registry.requests == []
    assert _states(s) == ["waiting"] * 3 and s.progress().finished


# The routes

def test_start_runs_once_on_its_own_thread_and_progress_follows_it(world):
    entered, release = threading.Event(), threading.Event()

    def held(image, digest, tag):
        world.calls.append("verify")
        entered.set()
        assert release.wait(20)
    world.deps.verify = held
    assert world.client.post("/api/start", headers=world.write_headers).status_code == 202
    assert entered.wait(20)
    assert world.client.post("/api/start", headers=world.write_headers).json() == {}
    running = world.client.get("/api/progress").json()
    assert running["finished"] is False and [st["state"] for st in running["steps"]] == ["done", "running", "waiting"]
    release.set()
    wait_until(lambda: world.client.get("/api/progress").json()["finished"], "the start to finish")
    done = world.client.get("/api/progress").json()
    assert done == {"steps": [{"id": "download", "state": "done", "done_bytes": 1000, "total_bytes": 1000},
                              {"id": "check", "state": "done", "done_bytes": 0, "total_bytes": 0},
                              {"id": "start", "state": "done", "done_bytes": 0, "total_bytes": 0}],
                    "error": None, "finished": True, "stopped": False,
                    "backups": {"folder": None, "problem": "linux"}}   # Linux: no folder made, and it says so
    assert world.calls.count("pull") == 1


def test_try_again_after_a_failure_starts_afresh(world):
    world.compose.fail_up_with("port is already allocated")
    world.client.post("/api/start", headers=world.write_headers)
    wait_until(lambda: world.client.get("/api/progress").json()["finished"], "the first start to finish")
    assert world.client.get("/api/progress").json()["error"] == "port_taken"
    world.compose.fail_up_with(None)
    world.client.post("/api/start", headers=world.write_headers)
    wait_until(lambda: world.client.get("/api/progress").json()["finished"], "the second start to finish")
    assert world.client.get("/api/progress").json()["error"] is None and world.calls.count("up") == 2


def test_state_says_what_the_screens_need(world):
    r = world.client.get("/api/state")
    assert r.json() == {"tag": "v0.2.0", "docker": True, "download_bytes": world.registry.size_bytes["amd64"],
                        "existing": {"own": False, "own_tag": None, "foreign": []}, "running": False, "desktop": False,
                        "adopted": None, "adoptable": None, "adopt_blocked": None, "caps": [],
                        "phone": {"on": False, "address": None}, "ask": {"on": False, "kept": False, "ready": False}}
    world.offline = True
    assert world.client.get("/api/state").json()["download_bytes"] == world.registry.size_bytes["amd64"]   # kept
    world.steward_up()
    world.hand_install()
    state = world.client.get("/api/state").json()
    assert state["running"] is True and state["existing"]["own"] is False
    assert {"kind": "container", "name": "steward-steward-1", "why": "project"} in state["existing"]["foreign"]


def test_state_offline_has_no_download_size_and_an_own_install_is_own(world):
    world.offline = True
    assert world.client.get("/api/state").json()["download_bytes"] is None
    world.offline = False
    Starter(world.deps, sleep=world.sleep, monotonic=world.clock).run()
    state = world.client.get("/api/state").json()
    assert state["existing"] == {"own": True, "own_tag": "v0.2.0", "foreign": []} and state["running"] is True
    asked = len(world.registry.requests)
    assert state["download_bytes"] is None, "only Overview shows the size, and an install opens on Installed"
    assert world.client.get("/api/state").json()["download_bytes"] is None and len(world.registry.requests) == asked


def test_state_without_docker(world):
    world.docker_down = True
    state = world.client.get("/api/state").json()
    assert state["docker"] is False and state["running"] is False and state["download_bytes"] is None


@pytest.mark.parametrize("path", ["/api/start", "/api/stop", "/api/setup-link"])
def test_the_new_writes_are_guarded(world, path):
    assert world.client.post(path, headers={"Origin": "http://evil.example"}).status_code == 403
    assert world.client.post(path, headers={"X-Steward-Setup-Token": "x" * 43,
                                            "Origin": f"http://{world.HOST}"}).status_code == 401
    assert world.calls == []


# The handoff

@pytest.mark.parametrize("answer", ['{"link": "javascript:alert(1)"}', '{"link": "http://evil.example/setup#' + "t" * 30 + '"}',
    '{"link": "http://localhost:8420@evil.example/setup#' + "t" * 30 + '"}', '{"link": "http://localhost:8421/setup#' + "t" * 30 + '"}',
    '{"link": "https://localhost:8420/setup#' + "t" * 30 + '"}', '{"link": "http://localhost:8420/setup#' + "t" * 30 + '"}\n{"link": "x"}',
    '{"link": "http://localhost:8420/setup#' + "t" * 30 + '\\n"}', '{"link": "http://localhost:8420/setup#short"}',
    '{"link": "http://localhost:8420/setup#' + "t" * 30 + '#x"}', '{"link": ["http://localhost:8420/setup#' + "t" * 30 + '"]}',
    '["http://localhost:8420/setup#' + "t" * 30 + '"]', 'Open this within 30 minutes', '', '{"already": true}',
    '{"link": "http://localhost:8420/setup#' + "t" * 30 + '", "open": "http://evil.example"}'])
def test_setup_link_hands_off_only_a_link_to_this_computers_steward(world, answer):
    world.steward_up()
    world.exec_answers[ExecCmd.SETUP_LINK] = (0, answer)
    r = world.client.post("/api/setup-link", headers=world.write_headers)
    assert r.status_code == 502 and r.json() == {"error": "bad_answer"}


@pytest.mark.parametrize("code", [1, 2, 126])
def test_a_refusal_from_steward_is_a_bad_answer(world, code):
    world.steward_up()
    world.exec_answers[ExecCmd.SETUP_LINK] = (code, GOOD_LINK)
    r = world.client.post("/api/setup-link", headers=world.write_headers)
    assert r.status_code == 502 and r.json() == {"error": "bad_answer"}


def test_no_steward_is_a_bad_answer(world):
    r = world.client.post("/api/setup-link", headers=world.write_headers)
    assert r.status_code == 502 and r.json() == {"error": "bad_answer"}


def test_a_good_link_comes_back_marked_from_the_manager(world):
    world.steward_up()
    world.exec_answers[ExecCmd.SETUP_LINK] = (0, GOOD_LINK)
    r = world.client.post("/api/setup-link", headers=world.write_headers)
    assert r.status_code == 200 and r.json() == {"link": f"http://localhost:8420/setup?from=manager#{LINK_TOKEN}"}
    made = [e for e in world.docker.execs if e["cmd"] is ExecCmd.SETUP_LINK]
    assert made == [{"container": STEWARD_ID, "cmd": ExecCmd.SETUP_LINK, "env": []}]


def test_already_set_up_offers_to_open_steward(world):
    world.steward_up()
    world.exec_answers[ExecCmd.SETUP_LINK] = (3, '{"already": true}\n')
    r = world.client.post("/api/setup-link", headers=world.write_headers)
    assert r.status_code == 200 and r.json() == {"already": True}


def test_already_must_be_what_steward_says_with_exit_3(world):
    c = _steward(world)
    world.exec_answers[ExecCmd.SETUP_LINK] = (3, GOOD_LINK)
    with pytest.raises(BadAnswer):
        setup_link(world.deps.engine, c)
    world.exec_answers[ExecCmd.SETUP_LINK] = (3, '{"already": true}\r\n')
    with pytest.raises(AlreadySetUp):
        setup_link(world.deps.engine, c)


def test_the_local_setup_pattern():
    assert LOCAL_SETUP.fullmatch(f"http://localhost:8420/setup#{LINK_TOKEN}")
    assert not LOCAL_SETUP.fullmatch(f"http://localhost:8420/setup#{LINK_TOKEN}\n")
    assert not LOCAL_SETUP.fullmatch("http://localhost:8420/setup#" + "t" * 129)


def test_the_setup_link_and_exec_output_never_reach_a_log(world, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    world.exec_answers[ExecCmd.HEALTH] = (0, b"health-said-this", b"health-whispered-this")
    Starter(world.deps, sleep=world.sleep, monotonic=world.clock).run()
    world.exec_answers[ExecCmd.SETUP_LINK] = (0, GOOD_LINK)
    assert LINK_TOKEN in world.client.post("/api/setup-link", headers=world.write_headers).json()["link"]
    world.exec_answers[ExecCmd.SETUP_LINK] = (0, '{"link": "javascript:leaked-' + LINK_TOKEN + '"}')
    assert world.client.post("/api/setup-link", headers=world.write_headers).status_code == 502
    world.exec_answers[ExecCmd.TIME] = (0, json.dumps(TIMINGS | {"machine": "time-said-this"}))
    run_timing(world.deps.engine, _steward(world))
    out = capsys.readouterr()
    for secret in (LINK_TOKEN, "health-said-this", "health-whispered-this", "time-said-this"):
        assert secret not in out.out and secret not in out.err and secret not in caplog.text


# The timing and the saved check

def test_the_timing_is_read_from_one_line_with_two_minutes_to_run(world):
    c = _steward(world)
    world.exec_answers[ExecCmd.TIME] = (0, json.dumps(TIMINGS) + "\n")
    assert run_timing(world.deps.engine, c) == TIMINGS
    world.exec_answers[ExecCmd.TIME] = (0, json.dumps(TIMINGS | {"plan_ms": None, "pdf": {"confined": False,
                                                                                         "reason": "unknown"}}))
    assert run_timing(world.deps.engine, c)["plan_ms"] is None
    start = [q for q in world.docker.requests if q.url.path.endswith("/start") and "/exec/" in q.url.path][0]
    assert start.extensions["timeout"]["read"] == 120


@pytest.mark.parametrize("change", [
    {"pages_ms": {"home": 1.0}}, {"pages_ms": {"home": -1.0, "spending": 1, "review": 1, "plan": 1}},
    {"pages_ms": {"home": True, "spending": 1, "review": 1, "plan": 1}}, {"plan_ms": "fast"}, {"plan_ms": float("inf")},
    {"pdf": {"confined": "yes", "reason": None}}, {"pdf": {"confined": True}}, {"pdf": {"confined": True, "reason": None,
                                                                                         "shell": "rm -rf"}},
    {"machine": "x" * 200}, {"cpus": 0}, {"cpus": 1.5}, {"extra": 1}])
def test_a_timing_of_the_wrong_shape_is_a_bad_answer(world, change):
    c = _steward(world)
    world.exec_answers[ExecCmd.TIME] = (0, json.dumps(TIMINGS | change))
    with pytest.raises(BadAnswer):
        run_timing(world.deps.engine, c)


@pytest.mark.parametrize("answer", [(1, "The check took longer than 90 seconds.\n"), (0, json.dumps(TIMINGS) * 2),
                                    (0, json.dumps(TIMINGS) + "\n" + json.dumps(TIMINGS)), (0, "[]"), (0, b"\xff")])
def test_a_timing_that_failed_or_isnt_one_line_is_a_bad_answer(world, answer):
    c = _steward(world)
    world.exec_answers[ExecCmd.TIME] = answer
    with pytest.raises(BadAnswer):
        run_timing(world.deps.engine, c)


def test_the_check_is_saved_through_its_one_environment_name(world):
    c = _steward(world)
    save_check(world.deps.engine, c, {"state": "measured"})
    assert world.docker.execs[-1] == {"container": STEWARD_ID, "cmd": ExecCmd.SAVE,
                                      "env": ['STEWARD_MACHINE_CHECK={"state": "measured"}']}
    world.exec_answers[ExecCmd.SAVE] = (1, "The machine check's state is not allowed.")
    with pytest.raises(BadAnswer):
        save_check(world.deps.engine, c, {"state": "measured"})


def test_find_steward_is_the_managers_own_container_only(world):
    from steward_manager.steward_exec import find_steward
    world.hand_install()
    assert find_steward(world.deps.engine) is None
    world.steward_up()
    found = find_steward(world.deps.engine)
    assert found.id == STEWARD_ID and found.labels[LABEL] == "1"


def test_find_service_finds_the_sidecar_only_when_it_is_the_managers(world):
    from steward_manager.steward_exec import find_service, find_steward
    world.docker.add_container("7" * 64, "tailscale/tailscale:v1.104.1", names=("steward-tailscale-1",),
                               labels={"com.docker.compose.project": "steward", "com.docker.compose.service": "tailscale"})
    world.steward_up()
    assert find_service(world.deps.engine, "tailscale") is None          # run by hand, with no manager label
    world.docker.add_sidecar(state="exited")
    world.docker.add_sidecar(id="3" * 64)
    assert find_service(world.deps.engine, "tailscale").id == "3" * 64   # a running one first
    assert find_service(world.deps.engine, "steward").id == find_steward(world.deps.engine).id == STEWARD_ID
    with pytest.raises(ValueError):
        find_service(world.deps.engine, "proxy")


def test_setup_link_uses_the_local_link_after_the_address_moves(world):
    world.steward_up()
    world.exec_answers[ExecCmd.SETUP_LINK] = (0, json.dumps({
        "link": f"https://steward.tail1234.ts.net/setup#{LINK_TOKEN}",
        "local_link": f"http://localhost:8420/setup#{LINK_TOKEN}", "zone_set": True}) + "\n")
    r = world.client.post("/api/setup-link", headers=world.write_headers)
    assert r.status_code == 200 and r.json() == {"link": f"http://localhost:8420/setup?from=manager#{LINK_TOKEN}"}


@pytest.mark.parametrize("local_link", [f"https://steward.tail1234.ts.net/setup#{LINK_TOKEN}", "javascript:alert(1)",
                                        f"http://localhost:8421/setup#{LINK_TOKEN}", None, 5, ""])
def test_a_local_link_that_isnt_to_this_computer_is_a_bad_answer_whatever_the_link(world, local_link):
    world.steward_up()
    world.exec_answers[ExecCmd.SETUP_LINK] = (0, json.dumps({
        "link": f"http://localhost:8420/setup#{LINK_TOKEN}", "local_link": local_link, "zone_set": True}) + "\n")
    r = world.client.post("/api/setup-link", headers=world.write_headers)
    assert r.status_code == 502 and r.json() == {"error": "bad_answer"}


# Where copies go (simple install 8): whatever the line gave, the start finishes and says the folder or why none

WSL = {"KernelVersion": "6.6.87.2-microsoft-standard-WSL2", "OperatingSystem": "Docker Desktop"}
HYPERV = {"KernelVersion": "6.10.14-linuxkit", "OperatingSystem": "Docker Desktop"}
LINUX: dict = {}
ODD = [("$([Environment]::GetFolderPath('MyDocuments'))", WSL, "command_prompt"),
       ("%USERPROFILE%\\Documents", WSL, "command_prompt"),
       ("/c/Users/alex/Documents", WSL, "unreachable"),     # Git Bash: the folder rules refuse it as not a Windows path
       ("\\\\server\\share\\Documents", WSL, "unreachable"), (None, WSL, "no_documents"), ("", WSL, "no_documents"),
       ("C:\\Windows", WSL, "unreachable"),
       ("$([Environment]::GetFolderPath('MyDocuments'))", HYPERV, "command_prompt"),
       ("%USERPROFILE%\\Documents", HYPERV, "command_prompt"), (None, HYPERV, "no_documents"),
       ("$HOME/Documents", HYPERV, "command_prompt"),
       ("/opt", HYPERV, "unreachable"),                     # a Mac folder Docker Desktop doesn't share
       (None, LINUX, "linux"), ("/home/alex/Documents", LINUX, "linux"), ("C:\\Users\\alex\\Documents", LINUX, "linux")]


@pytest.fixture
def world_factory(world):
    """The world on a given Docker (`info`, laid over a Linux engine's) with the Documents folder the line gave."""
    from steward_manager.server import host_documents

    def make(*, info: dict, documents_raw: str | None):
        world.docker.info.update(info)
        world.deps.documents_raw = documents_raw
        world.deps.host_documents = host_documents({} if documents_raw is None
                                                   else {"STEWARD_HOST_DOCUMENTS": documents_raw})
        return world
    return make


def _probes(world) -> list[str]:
    """The folder each probe Docker was asked for bound, as Docker names it."""
    return [b["HostConfig"]["Mounts"][0]["Source"] for b in world.docker.created_bodies.values()
            if b.get("Cmd") == ["python", "-c", FOLDER_SCRIPT]]


def _run(w) -> Starter:
    s = Starter(w.deps, sleep=w.sleep, monotonic=w.clock)
    s.run()
    return s


@pytest.mark.parametrize("raw, info, problem", ODD)
def test_start_always_says_where_copies_go(world_factory, raw, info, problem):
    """Review Focus 3. Whatever the line gave, the start finishes and its progress says the folder or why there is
    none."""
    w = world_factory(info=info, documents_raw=raw)
    p = _run(w).progress()
    assert p.error is None and p.finished and p.backups == {"folder": None, "problem": problem}
    assert read_install(w.state).backup_folder is None and read_install(w.state).drive_root is None
    assert _probes(w) == [] and w.calls.count("up") == 1


@pytest.mark.parametrize("documents", ["C:\\Users\\alex\\Documents", "C:\\Users\\Zo\u00eb Q\\OneDrive\\Documents",
                                       "D:\\Documents", "d:/Documents/"])
@pytest.mark.parametrize("info", [WSL, HYPERV])
def test_a_usable_documents_folder_is_bound_and_named(world_factory, documents, info):
    w = world_factory(info=info, documents_raw=documents)
    p = _run(w).progress()
    shown = documents[0].upper() + documents[1:].replace("/", "\\").rstrip("\\") + "\\Steward backups"
    engine = "/run/desktop/mnt/host/" + shown[0].lower() + shown[2:].replace("\\", "/")
    assert p.error is None and p.backups == {"folder": shown, "problem": None}
    assert _probes(w) == [engine]
    install = read_install(w.state)
    assert (install.backup_folder, install.drive_root) == (shown, "/run/desktop/mnt/host")
    steward = json.loads((w.state / "steward" / "compose.manager.yml").read_text())["services"]["steward"]
    assert steward["volumes"] == [{"type": "bind", "source": engine, "target": "/backups"}]


def test_a_macs_documents_folder_is_bound_as_it_is_under_no_root(world_factory):
    w = world_factory(info=HYPERV, documents_raw="/Users/alex/Documents")
    p = _run(w).progress()
    assert p.backups == {"folder": "/Users/alex/Documents/Steward backups", "problem": None}
    assert _probes(w) == ["/Users/alex/Documents/Steward backups"] and read_install(w.state).drive_root is None


def test_on_hyper_v_the_folder_is_made_under_whichever_root_reaches_the_drive(world_factory):
    w = world_factory(info=HYPERV, documents_raw="C:\\Users\\alex\\Documents")
    w.docker.unreachable("/run/desktop/mnt/host")
    p = _run(w).progress()
    shown, engine = "C:\\Users\\alex\\Documents\\Steward backups", "/host_mnt/c/Users/alex/Documents/Steward backups"
    assert p.error is None and p.backups == {"folder": shown, "problem": None}
    assert _probes(w) == [engine] and w.docker.made_in_docker == []     # no folder was made inside Docker's VM
    install = read_install(w.state)
    assert (install.backup_folder, install.drive_root) == (shown, "/host_mnt")
    steward = json.loads((w.state / "steward" / "compose.manager.yml").read_text())["services"]["steward"]
    assert steward["volumes"] == [{"type": "bind", "source": engine, "target": "/backups"}]
    assert steward["environment"]["STEWARD_BACKUP_DIR_SHOWN"] == shown
    # A start from the record writes nothing again, and the record still names the root.
    assert _run(w).progress().error is None and read_install(w.state).drive_root == "/host_mnt"


def test_on_hyper_v_a_folder_neither_root_reaches_stays_in_docker_and_says_so(world_factory):
    w = world_factory(info=HYPERV, documents_raw="C:\\Users\\alex\\Documents")
    w.docker.unreachable("/run/desktop/mnt/host")
    w.docker.unreachable("/host_mnt")
    p = _run(w).progress()
    assert p.error is None and p.backups == {"folder": None, "problem": "unreachable"}
    assert read_install(w.state).backup_folder is None
    assert _probes(w) == [] and w.docker.made_in_docker == []


@pytest.mark.parametrize("code", ["relative", "unc", "system", "root_home", "data", "chars", "long", "not_shared"])
def test_a_bad_folder_code_is_reported_as_unreachable_and_never_raised(world_factory, monkeypatch, code):
    from steward_manager import backups_folder
    from steward_manager.hostpath import BadFolder

    def refuse(*a, **k):
        raise BadFolder(code)
    monkeypatch.setattr(backups_folder, "check_folder", refuse)
    w = world_factory(info=WSL, documents_raw="C:\\Users\\alex\\Documents")
    p = _run(w).progress()
    assert p.error is None and p.finished and p.backups == {"folder": None, "problem": "unreachable"}
    assert _probes(w) == [] and read_install(w.state).backup_folder is None


def test_the_window_gets_the_documents_folder_as_the_line_gave_it():
    from steward_manager.server import documents_raw
    assert documents_raw({}) is None and documents_raw({"STEWARD_HOST_DOCUMENTS": ""}) == ""
    assert documents_raw({"STEWARD_HOST_DOCUMENTS": "%USERPROFILE%\\Documents"}) == "%USERPROFILE%\\Documents"
    for value in ("a" * 401, "C:\\Users\\alex\nDocuments", "C:\\Users\\alex\x00"):
        assert documents_raw({"STEWARD_HOST_DOCUMENTS": value}) is None


# Project 8: a full disk and a signature that couldn't be checked

def test_a_download_that_runs_out_of_disk_says_so_and_not_offline(world):
    world.docker.full_disk()
    s = Starter(world.deps)
    s.run()
    assert s.progress().error == "disk_full" and world.calls == ["resolve", "pull"]
    assert _states(s) == ["failed", "waiting", "waiting"] and s.progress().finished
    assert world.docker.images == set() and read_install(world.state) is None


def test_a_download_that_fails_any_other_way_is_still_offline(world):
    world.docker.pull_lines = [{"error": "Get https://ghcr.io/v2/: dial tcp: no route to host"}]
    s = Starter(world.deps)
    s.run()
    assert s.progress().error == "offline"


@pytest.mark.parametrize("away", ["ghcr_answers_503", "the_network_dropped"])
def test_a_signature_that_couldnt_be_checked_removes_the_image_and_starts_nothing(world, away):
    if away == "ghcr_answers_503":
        world.verify_ok = False
        world.registry.answer_with(httpx2.Response(503), on="/tags/list")
    else:
        def verify(image: str, digest: str, tag: str) -> None:
            world.offline = True
            fake_verify(False, timed_out=True)(image, digest, tag)
        world.deps.verify = verify
    s = Starter(world.deps)
    s.run()
    assert s.progress().error == "unchecked" and world.removed_images == [f"{STEWARD_IMAGE}@{world.digest}"]
    assert world.docker.images == set() and _states(s) == ["done", "failed", "waiting"]
    assert "up" not in world.calls and read_install(world.state) is None
    assert not (world.state / "steward").exists()


@pytest.mark.parametrize("said", ["the signature didn't check out", TIMED_OUT])
def test_a_signature_that_didnt_match_still_says_so(world, said):
    def verify(image: str, digest: str, tag: str) -> None:
        from steward_manager.verify import NotSigned
        raise NotSigned(said)
    world.deps.verify = verify
    s = Starter(world.deps)
    s.run()
    assert s.progress().error == "not_signed" and world.removed_images == [f"{STEWARD_IMAGE}@{world.digest}"]
    assert "up" not in world.calls and read_install(world.state) is None
    assert len([u for u in world.registry.urls if u.path.endswith("/tags/list")]) == 1
