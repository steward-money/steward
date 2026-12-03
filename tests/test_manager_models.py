"""A local model from the setup window (simple install 6): where it runs follows what the machine check saw (Ollama in
Docker on an NVIDIA card; Ollama's own app on Windows or a Mac without one; none from the window on Linux without one),
the two models this release names downloaded with progress read in a fixed shape, one at a time, stopped and started
again, and a model stopped being used kept for the next time. Docker, compose and the gateway's answers are the fakes
in tests/manager_fakes.py; nothing pulls a model."""
import json
from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from steward_manager import facts as facts_mod
from steward_manager import models as models_module
from steward_manager.ask import Ask
from steward_manager.check import KEPT, Checker
from steward_manager.engine import ExecCmd
from steward_manager.models import (APP_PULL_S, DISK_MARGIN_GB, MODEL_GB, Models, ModelNotOffered, choices,
                                    pull_progress)
from steward_manager.project import MODELS, read_install
from tests.manager_fakes import (GATEWAY_ID, GIB, OLLAMA_ID, OLLAMA_IMAGE, PULL_ID, AskWorld, _compose_labels,
                                 multiplexed)
from tests.waiting import wait_until

SORTING, SCANS = MODELS["sorting"], MODELS["scans"]
RTX = {"name": "NVIDIA GeForce RTX 3060", "memory_gb": 12.0}
GTX = {"name": "NVIDIA GeForce GTX 1650", "memory_gb": 4.0}
NOT_ON = {"error": "not_on"}


# pull_progress and choices

@pytest.mark.parametrize("log, want", [
    ("pulling manifest\npulling 6e4c38e1172f...  45% ▕███    ▏ 3.0 GB/6.6 GB  30 MB/s  2m\n",
     (3_000_000_000, 6_600_000_000)),
    ("\x1b[?25lpulling aa... 100% ▕██▏ 512 MB/512 MB\x1b[?25h", (512_000_000, 512_000_000)),
    ("pulling manifest", None), ("250% 1 GB/2 GB", None), ("50% 9 GB/2 GB", None), ("", None),
    ("10% 1 GB/2 GB\n60% 1.2 GB/2 GB", (1_200_000_000, 2_000_000_000))])
def test_pull_progress_takes_only_a_percent_and_two_sizes(log, want):
    assert pull_progress(log) == want


@given(st.text(max_size=2000))
def test_no_log_makes_progress_that_is_not_two_numbers_in_order(text):
    p = pull_progress(text)
    assert p is None or (type(p[0]) is int and type(p[1]) is int and 0 <= p[0] <= p[1])


@given(st.text(alphabet="0123456789.% /KMGB\x1b[?;lh\n", max_size=400))
def test_a_log_of_digits_sizes_and_escape_codes_still_makes_only_two_numbers_in_order(text):
    p = pull_progress(text)
    assert p is None or 0 <= p[0] <= p[1]


def test_digits_from_another_script_are_not_read_as_sizes():
    assert pull_progress("45% ٣ GB/٦ GB") is None


@pytest.mark.parametrize("gpu, kind, want", [
    ({"name": "RTX 3060", "memory_gb": 12.0}, "windows", {"docker": True, "app": False, "scans": True}),
    ({"name": "GTX 1650", "memory_gb": 4.0}, "linux", {"docker": True, "app": False, "scans": False}),
    (None, "windows", {"docker": False, "app": True, "scans": False}),
    (None, "mac", {"docker": False, "app": True, "scans": False}),
    (None, "linux", {"docker": False, "app": False, "scans": False})])
def test_where_a_model_can_run_follows_what_the_machine_check_saw(gpu, kind, want):
    assert choices(gpu, kind) == want


# The world

@pytest.fixture
def world(tmp_path, monkeypatch):
    w = AskWorld(tmp_path)
    w.record_ask(monkeypatch)
    yield w
    w.docker.close()


def machine(w: AskWorld, *, gpu: dict | None, disk: float | None = 200.0) -> None:
    """The machine check as the window kept it: this card (or none) and this much free disk."""
    facts = {"memory_gb": 16.0, "cpus": 8, "disk_free_gb": disk, "laptop": False, "gpu": gpu}
    (w.state / KEPT).write_text(json.dumps({"state": "not_measured", "rows": [], "facts": facts}))


def on_windows(w: AskWorld) -> None:
    w.docker.info |= {"OperatingSystem": "Docker Desktop", "KernelVersion": "6.6.87.2-microsoft-standard-WSL2"}


def gateway_has(w: AskWorld, *, sorting: bool = False, scans: bool = False, where: str = "docker") -> None:
    """The gateway's status: its key, paired, and these models listed by Ollama."""
    w.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, json.dumps({
        "key": True, "paired": True, "pair_waiting": False,
        "ollama": {"where": where, "answering": True, "models": {"sorting": sorting, "scans": scans}}}) + "\n")


def app_answers(w: AskWorld, line: str = '{"answering": true, "version": "0.12.3"}\n', code: int = 0) -> None:
    w.docker.gateway_answers[ExecCmd.GW_OLLAMA_APP] = (code, line)


def pull_status(w: AskWorld, line: str) -> None:
    w.docker.gateway_answers[ExecCmd.GW_PULL_STATUS] = (0, line)


def made(w: AskWorld) -> Models:
    return Models(w.deps, Ask(w.deps, sleep=w.sleep, monotonic=w.clock), Checker(w.deps), sleep=w.sleep,
                  monotonic=w.clock)


def on(w: AskWorld, *, gpu: dict | None = RTX, disk: float | None = 200.0, windows: bool = False) -> Models:
    """Ask on, with its key and paired, on a machine with this card (or none); nothing recorded yet."""
    machine(w, gpu=gpu, disk=disk)
    if windows:
        on_windows(w)
    gateway_has(w)
    Ask(w.deps, sleep=w.sleep, monotonic=w.clock).run_on()
    m = made(w)
    assert m.on()
    w.calls.clear()
    w.effects.clear()
    return m


def on_with_docker(w: AskWorld, **kw) -> Models:
    m = on(w, **kw)
    m.run_choose("docker")
    assert m.progress()["where"] == "docker"
    w.calls.clear()
    w.effects.clear()
    return m


def on_with_app(w: AskWorld) -> Models:
    m = on(w, gpu=None, windows=True)
    app_answers(w)
    m.run_choose("app")
    assert m.progress()["where"] == "app"
    gateway_has(w, where="app")
    w.calls.clear()
    w.effects.clear()
    return m


def pull_done(w: AskWorld, **listed) -> None:
    """The one-shot pull ends: compose's --rm takes its container away, and the gateway lists what Ollama has."""
    w.docker.containers = [c for c in w.docker.containers if c["Id"] != PULL_ID]
    gateway_has(w, **listed)


def override(w: AskWorld) -> dict:
    return json.loads((w.state / "steward" / "compose.manager.yml").read_text())["services"]


def ollama(w: AskWorld) -> dict | None:
    return next((c for c in w.docker.containers if c["Id"] == OLLAMA_ID), None)


def post(w: AskWorld, path: str, **kw):
    return w.client.post(path, headers=w.write_headers, **kw)


def gateway_execs(w: AskWorld) -> list[ExecCmd]:
    return [e["cmd"] for e in w.docker.execs if e["container"] == GATEWAY_ID]


# Where it runs

def test_with_an_nvidia_card_ollama_runs_in_docker_and_the_app_is_never_offered(world):
    m = on(world, gpu=RTX, windows=True)
    assert m.progress()["choices"] == {"docker": True, "app": False, "scans": True}
    app_answers(world)
    with pytest.raises(ModelNotOffered):
        m.choose("app")
    assert read_install(world.state).ask.ollama is None and ExecCmd.GW_OLLAMA_APP not in gateway_execs(world)
    assert post(world, "/api/ask/model/where", json={"where": "app"}).json() == {"error": "not_offered"}
    m.run_choose("docker")
    assert read_install(world.state).ask.ollama == "docker"
    assert world.compose_profiles() == "gateway,ollama-nvidia"


def test_choosing_docker_pulls_the_pin_compose_names_and_starts_ollama_without_restarting_steward(world):
    m = on(world)
    restarts = world.steward_recreated
    m.run_choose("docker")
    assert world.calls == [f"pull:{OLLAMA_IMAGE}", "write_project:ask", "up"]
    assert world.effects == [f"pull:{OLLAMA_IMAGE}", "write_install", "write_project:ask", "up"]
    assert world.steward_recreated == restarts and world.gateway_recreated == 0
    assert ollama(world)["State"] == "running"
    assert {name: svc["labels"] for name, svc in override(world).items() if name.startswith("ollama")} == {
        "ollama-gpu": {"app.stewardmoney.manager": "1"}, "ollama-pull": {"app.stewardmoney.manager": "1"}}
    got = m.progress()
    assert (got["where"], got["error"], got["pull"]) == ("docker", None, None)


def watch_change(w: AskWorld, m: Models) -> list:
    """What progress() says of the change of where at each step a change takes: as Ollama's image starts and each time
    Docker says how far it got, then as compose stops a service or starts the project."""
    seen: list = []
    real_pull, compose = w.deps.engine.pull, w.deps.compose
    real_up, real_stop = compose.up, compose.stop_service

    def pull(repo, digest, on_progress):
        seen.append(("pull", m.progress()["changing"]))

        def said(done, total):
            on_progress(done, total)
            seen.append(("bytes", m.progress()["changing"]))
        return real_pull(repo, digest, said)

    def up(*a, **kw):
        seen.append(("up", m.progress()["changing"]))
        return real_up(*a, **kw)

    def stop_service(*a, **kw):
        seen.append(("stop_service", m.progress()["changing"]))
        return real_stop(*a, **kw)
    w.deps.engine.pull, compose.up, compose.stop_service = pull, up, stop_service
    return seen


def test_a_change_to_docker_shows_the_image_download_in_bytes_then_the_start(world):
    m = on(world)
    seen = watch_change(world, m)
    m.run_choose("docker")
    assert seen[0] == ("pull", {"where": "docker", "stage": "downloading", "done_bytes": None, "total_bytes": None})
    sizes = [c for step, c in seen if step == "bytes"]
    assert sizes and all(c["where"] == "docker" and c["stage"] == "downloading" for c in sizes)
    assert all(type(c["done_bytes"]) is int and 0 <= c["done_bytes"] <= c["total_bytes"] for c in sizes)
    assert sizes[-1]["done_bytes"] > sizes[0]["done_bytes"]
    assert seen[-1] == ("up", {"where": "docker", "stage": "starting", "done_bytes": None, "total_bytes": None})
    assert m.progress()["changing"] is None and m.progress()["where"] == "docker"


def test_a_change_to_the_app_or_to_no_model_shows_its_start_with_no_bytes(world):
    m = on_with_docker(world)
    seen = watch_change(world, m)
    m.run_choose(None)
    assert seen == [("stop_service", {"where": None, "stage": "starting", "done_bytes": None, "total_bytes": None}),
                    ("up", {"where": None, "stage": "starting", "done_bytes": None, "total_bytes": None})]
    assert m.progress()["changing"] is None


def test_a_change_to_the_app_shows_its_start(world):
    m = on(world, gpu=None, windows=True)
    app_answers(world)
    seen = watch_change(world, m)
    m.run_choose("app")
    assert seen == [("up", {"where": "app", "stage": "starting", "done_bytes": None, "total_bytes": None})]
    assert m.progress()["changing"] is None and m.progress()["where"] == "app"


def test_a_change_that_fails_is_no_longer_shown_as_going(world):
    m = on(world)
    world.docker.fail_on("POST", "/images/create", 500, "Get https://registry-1.docker.io: no route to host")
    m.run_choose("docker")
    got = m.progress()
    assert (got["changing"], got["error"]) == (None, "offline")


def test_a_retry_after_a_failed_change_is_shown_going_from_its_post_with_the_old_error_gone(world):
    """The window follows a change of where from the answer to its POST: the change is shown going before its thread
    starts, and how the last one failed is no longer said."""
    on(world)
    m = world.client.app.state.models
    world.docker.fail_on("POST", "/images/create", 500, "Get https://registry-1.docker.io: no route to host")
    assert post(world, "/api/ask/model/where", json={"where": "docker"}).status_code == 202
    wait_until(lambda: not m.running, "the first choice to fail")
    assert world.client.get("/api/ask/model").json()["error"] == "offline"
    world.docker._failures.clear()
    release = __import__("threading").Event()
    real = world.deps.engine.pull

    def slow(*args):
        release.wait(20)
        return real(*args)
    world.deps.engine.pull = slow
    try:
        assert post(world, "/api/ask/model/where", json={"where": "docker"}).status_code == 202
        got = world.client.get("/api/ask/model").json()
        assert got["error"] is None
        assert got["changing"] == {"where": "docker", "stage": "downloading", "done_bytes": None, "total_bytes": None}
    finally:
        release.set()
    wait_until(lambda: not m.running, "the retry to finish")
    got = world.client.get("/api/ask/model").json()
    assert (got["where"], got["changing"], got["error"]) == ("docker", None, None)


def test_ollama_that_cant_be_downloaded_changes_nothing(world):
    m = on(world)
    world.docker.fail_on("POST", "/images/create", 500, "Get https://registry-1.docker.io: no route to host")
    before = world.state_text()
    m.run_choose("docker")
    assert m.progress()["error"] == "offline" and m.progress()["where"] is None
    assert world.state_text() == before and "up" not in world.calls


def test_ollama_that_compose_cant_start_puts_the_record_back(world):
    m = on(world)
    world.compose.fail_up_with("Error response from daemon: could not select device driver \"nvidia\"")
    m.run_choose("docker")
    assert m.progress()["error"] == "compose"
    assert read_install(world.state).ask.ollama is None and "ollama-gpu" not in override(world)


@pytest.mark.parametrize("line, code", [
    ('{"answering": false, "version": null}\n', 0), ('{"answering": true, "version": "<b>hi</b>"}\n', 0),
    ('{"answering": true, "version": null}\n', 0), ('{"answering": "yes", "version": "0.12.3"}\n', 0),
    ('{"answering": true, "version": "0.12.3", "url": "http://x"}\n', 0), ("<html>router</html>\n", 0),
    ('{"answering": true, "version": "0.12.3"}\n', 1)])
def test_the_app_is_chosen_only_when_it_answers(world, line, code):
    m = on(world, gpu=None, windows=True)
    app_answers(world, line, code)
    assert m.check_app() == {"answering": False, "version": None}
    m.run_choose("app")
    got = m.progress()
    assert (got["where"], got["error"]) == (None, "no_ollama")
    assert read_install(world.state).ask.ollama is None and "up" not in world.calls


def test_the_app_check_says_which_version_answers(world):
    on(world, gpu=None, windows=True)
    app_answers(world)
    r = post(world, "/api/ask/model/app-check")
    assert (r.status_code, r.json()) == (200, {"answering": True, "version": "0.12.3"})


def test_choosing_the_app_writes_one_setting_and_recreates_only_the_gateway(world):
    m = on(world, gpu=None, windows=True)
    assert m.progress()["choices"] == {"docker": False, "app": True, "scans": False}
    env = (world.state / "steward" / ".env").read_text()
    restarts = world.steward_recreated
    app_answers(world)
    m.run_choose("app")
    assert world.calls == ["write_project:ask", "up"]
    assert read_install(world.state).ask.ollama == "app"
    gw = override(world)["gateway"]
    assert (gw["environment"], gw["extra_hosts"]) == ({"STEWARD_GATEWAY_OLLAMA": "app"},
                                                      ["host.docker.internal:host-gateway"])
    assert world.gateway_recreated == 1 and world.steward_recreated == restarts
    assert (world.state / "steward" / ".env").read_text() == env
    assert ollama(world) is None and world.compose_profiles() == "gateway"


def test_on_linux_without_a_card_no_model_is_offered(world):
    m = on(world, gpu=None)
    assert m.progress()["choices"] == {"docker": False, "app": False, "scans": False}
    for where in ("docker", "app"):
        with pytest.raises(ModelNotOffered):
            m.choose(where)
    assert read_install(world.state).ask.ollama is None


# Pulls in Docker

def test_a_docker_pull_has_the_manager_pull_ollamas_pinned_image_first_and_compose_pull_nothing(world):
    """compose runs the one-shot with --pull never (tests/test_manager_engine.py), so the image it runs is the one
    compose.yml pins, pulled here by that digest first, as for `up`."""
    m = on_with_docker(world)
    m.run_pull("sorting")
    assert world.calls == [f"pull:{OLLAMA_IMAGE}", "run_pull"]


def test_a_docker_pull_runs_the_one_shot_and_reads_its_log(world):
    m = on_with_docker(world)
    m.run_pull("sorting")
    assert world.compose_runs == [("ollama-pull", "qwen3.5:9b-q4_K_M")]
    world.docker.add_pull("qwen3.5:9b-q4_K_M", b"pulling aa...  45% 3.0 GB/6.6 GB\n")
    assert m.progress()["pull"] == {"which": "sorting", "state": "pulling", "done_bytes": 3_000_000_000,
                                    "total_bytes": 6_600_000_000}


def test_a_pull_log_of_another_shape_shows_a_pull_with_no_numbers(world):
    m = on_with_docker(world)
    m.run_pull("sorting")
    world.docker.add_pull(SORTING, b"\x1b[?25lpulling manifest \x1b[K250% 9 GB/2 GB")
    assert m.progress()["pull"] == {"which": "sorting", "state": "pulling", "done_bytes": None, "total_bytes": None}


def test_which_model_is_pulling_is_kept_for_a_window_opened_mid_pull(world):
    m = on_with_docker(world)
    m.run_pull("scans")
    assert (world.state / "ask-pull.json").read_bytes() == b"scans"
    assert made(world).progress()["pull"]["which"] == "scans"
    (world.state / "ask-pull.json").write_text('{"which": "llama3"}')
    assert made(world).progress()["pull"]["which"] == "sorting"


def test_a_pull_is_done_when_the_one_shot_is_gone_and_the_gateway_lists_the_model(world):
    m = on_with_docker(world)
    m.run_pull("sorting")
    pull_done(world, sorting=True)
    got = m.progress()
    assert (got["pull"], got["have"], got["error"]) == (None, {"sorting": True, "scans": False}, None)


def test_a_pull_that_stops_is_offered_again_and_resumes(world):
    m = on_with_docker(world)
    m.run_pull("sorting")
    pull_done(world)                               # the network dropped: the one-shot ended, nothing listed
    assert m.progress()["pull"] == {"which": "sorting", "state": "stopped", "done_bytes": None, "total_bytes": None}
    m.run_pull("sorting")
    assert world.compose_runs == [("ollama-pull", SORTING), ("ollama-pull", SORTING)]
    assert m.progress()["pull"]["state"] == "pulling"


def test_cancel_stops_only_this_windows_one_shot(world):
    m = on_with_docker(world)
    other = "8c" * 32
    world.docker.add_container(other, OLLAMA_IMAGE, names=("other-ollama-pull-run-1",),
                               labels=_compose_labels("ollama-pull") | {"com.docker.compose.project": "other"})
    m.run_pull("sorting")
    m.run_pull("scans")
    m.cancel()
    assert world.docker.stopped == [PULL_ID] and m.progress()["error"] is None
    assert next(c for c in world.docker.containers if c["Id"] == other)["State"] == "running"
    assert m.progress()["pull"]["state"] == "stopped"


def test_stop_pressed_just_before_the_one_shot_starts_still_stops_it(world, monkeypatch):
    """Stop lands after the run's last look at it and before compose has started the one-shot: there is nothing to stop
    yet, so the run looks again once compose has started it, and stops it."""
    m = on_with_docker(world)
    real = world.deps.compose.run_pull

    def run_pull(model):
        m.cancel()                                 # Stop, pressed now
        assert world.docker.stopped == []          # no one-shot yet to stop
        real(model)
    monkeypatch.setattr(world.deps.compose, "run_pull", run_pull)
    m.run_pull("sorting")
    assert world.compose_runs == [("ollama-pull", SORTING)] and world.docker.stopped == [PULL_ID]
    assert m.progress()["error"] is None and m.progress()["pull"]["state"] == "stopped"


def test_turning_ask_off_stops_this_windows_one_shot_and_turning_it_on_shows_it_stopped(world):
    m = on_with_docker(world)
    other = "8c" * 32
    world.docker.add_container(other, OLLAMA_IMAGE, names=("other-ollama-pull-run-1",),
                               labels=_compose_labels("ollama-pull") | {"com.docker.compose.project": "other"})
    m.run_pull("sorting")
    Ask(world.deps, sleep=world.sleep, monotonic=world.clock).run_off()
    assert not read_install(world.state).ask.on
    assert world.docker.stopped == [PULL_ID]
    assert next(c for c in world.docker.containers if c["Id"] == other)["State"] == "running"
    assert (world.state / "ask-pull.json").read_bytes() == b"sorting"
    Ask(world.deps, sleep=world.sleep, monotonic=world.clock).run_on()
    again = made(world)
    assert again.progress()["pull"] == {"which": "sorting", "state": "stopped", "done_bytes": None,
                                        "total_bytes": None}
    again.run_pull("sorting")
    assert world.compose_runs == [("ollama-pull", SORTING), ("ollama-pull", SORTING)]


def test_ask_that_cant_stop_the_one_shot_stays_on(world):
    m = on_with_docker(world)
    m.run_pull("sorting")
    world.docker.fail_on("POST", f"/containers/{PULL_ID}/stop", 500, "busy")
    ask = Ask(world.deps, sleep=world.sleep, monotonic=world.clock)
    ask.run_off()
    assert read_install(world.state).ask.on and ask.progress()["error"] == "compose"
    assert not any(c == "stop_service" for c in world.calls)


def test_one_pull_at_a_time(world):
    m = on_with_docker(world)
    m.run_pull("sorting")
    m.run_pull("scans")
    assert world.compose_runs == [("ollama-pull", SORTING)] and m.progress()["error"] == "busy"
    m.run_choose(None)
    assert m.progress()["error"] == "busy" and read_install(world.state).ask.ollama == "docker"


def test_too_little_disk_starts_no_pull(world):
    m = on_with_docker(world, disk=5.0)
    m.run_pull("sorting")
    assert m.progress()["error"] == "needs_disk" and world.compose_runs == []
    assert not (world.state / "ask-pull.json").exists()


@pytest.mark.parametrize("kept", ["unmeasured", "no_check"])
def test_free_disk_that_couldnt_be_checked_starts_no_pull_and_says_so(world, kept):
    """A download that may fill Docker's disk never starts unchecked: the window says the space couldn't be checked,
    and checking this computer again measures it."""
    m = on_with_docker(world, disk=None)
    if kept == "no_check":
        (world.state / KEPT).unlink()
    m.run_pull("sorting")
    assert m.progress()["error"] == "disk_unknown" and world.compose_runs == []
    assert not any(c.startswith("pull") for c in world.calls) and not (world.state / "ask-pull.json").exists()


def test_the_disk_needed_is_the_model_and_a_margin(world):
    m = on_with_docker(world, disk=MODEL_GB["sorting"] + DISK_MARGIN_GB)
    m.run_pull("sorting")
    assert world.compose_runs == [("ollama-pull", SORTING)] and m.progress()["error"] is None


def test_scans_need_eight_gb_of_video_memory_in_docker(world):
    m = on_with_docker(world, gpu=GTX)
    assert m.progress()["choices"]["scans"] is False
    with pytest.raises(ModelNotOffered):
        m.run_pull("scans")
    assert post(world, "/api/ask/model/pull", json={"which": "scans"}).json() == {"error": "not_offered"}
    m.run_pull("sorting")
    assert world.compose_runs == [("ollama-pull", SORTING)]


def test_scans_run_on_a_card_with_the_memory(world):
    m = on_with_docker(world, gpu=RTX)
    m.run_pull("scans")
    assert world.compose_runs == [("ollama-pull", "gemma4:12b-it-qat")]


def _hold_ollamas_image(world, monkeypatch):
    """Hold the image download partway, once Docker has said 100 of 300 bytes; the events are (there, gate)."""
    import threading
    gate, there = threading.Event(), threading.Event()
    real = world.deps.engine.pull

    def pull(repo, digest, on_progress):
        on_progress(100, 300)
        there.set()
        assert gate.wait(20)
        return real(repo, digest, on_progress)
    monkeypatch.setattr(world.deps.engine, "pull", pull)
    return there, gate


def test_a_docker_download_answers_at_once_and_shows_ollamas_image_in_bytes(world, monkeypatch):
    """Ollama's image is pulled on the run's thread, shown as a change of place in bytes, with Stop offered."""
    import threading
    on_with_docker(world)
    models = world.client.app.state.models
    there, gate = _hold_ollamas_image(world, monkeypatch)
    result = {}
    t = threading.Thread(target=lambda: result.update(r=post(world, "/api/ask/model/pull", json={"which": "sorting"})))
    t.start()
    assert there.wait(20)
    try:
        wait_until(lambda: "r" in result, "the POST to answer while Ollama's image downloads")
        assert result["r"].status_code == 202
        got = models.progress()
        assert got["changing"] == {"where": "docker", "stage": "downloading", "done_bytes": 100, "total_bytes": 300}
        assert got["pull"] == {"which": "sorting", "state": "pulling", "done_bytes": None, "total_bytes": None}
    finally:
        gate.set()
        t.join(20)
    wait_until(lambda: not models.running, "the download to start its one-shot")
    assert world.compose_runs == [("ollama-pull", SORTING)] and models.progress()["changing"] is None


def test_stop_while_ollamas_image_downloads_ends_it_and_starts_no_one_shot(world, monkeypatch):
    import threading
    on_with_docker(world)
    models = world.client.app.state.models
    there, gate = _hold_ollamas_image(world, monkeypatch)
    t = threading.Thread(target=lambda: post(world, "/api/ask/model/pull", json={"which": "sorting"}))
    t.start()
    assert there.wait(20)
    assert post(world, "/api/ask/model/cancel").status_code == 202
    gate.set()
    t.join(20)
    wait_until(lambda: not models.running, "the download to stop")
    got = models.progress()
    assert world.compose_runs == [] and (got["error"], got["pull"], got["changing"]) == (None, None, None)
    assert not (world.state / "ask-pull.json").exists()


def test_no_pull_until_a_place_is_chosen(world):
    m = on(world)
    with pytest.raises(ModelNotOffered):
        m.run_pull("sorting")
    assert world.compose_runs == []


# Pulls into Ollama's own app

def test_an_app_pull_is_asked_of_the_gateway_and_read_from_its_status(world, monkeypatch):
    m = on_with_app(world)
    asked = []
    real = models_module.gateway_exec.ask

    def spy(engine, cmd, **kw):
        asked.append((cmd, kw.get("timeout_s")))
        return real(engine, cmd, **kw)
    monkeypatch.setattr(models_module.gateway_exec, "ask", spy)
    m.pull("sorting")
    wait_until(lambda: not m.running, "the app pull to finish")
    assert (ExecCmd.GW_PULL_SORTING, APP_PULL_S) in asked and world.compose_runs == []
    pull_status(world, '{"which": "sorting", "state": "pulling", "done_bytes": 1000, "total_bytes": 6600}\n')
    assert m.progress()["pull"] == {"which": "sorting", "state": "pulling", "done_bytes": 1000, "total_bytes": 6600}
    for state in ("failed", "cancelled", "stopped"):
        pull_status(world, json.dumps({"which": "sorting", "state": state, "done_bytes": 10, "total_bytes": 20}))
        assert m.progress()["pull"]["state"] == "stopped"
    m.cancel()
    assert asked[-1][0] is ExecCmd.GW_PULL_CANCEL
    pull_status(world, '{"which": "sorting", "state": "done", "done_bytes": 20, "total_bytes": 20}\n')
    gateway_has(world, sorting=True, where="app")
    assert m.progress()["pull"] is None and m.progress()["have"]["sorting"] is True


def test_an_app_pull_shows_while_it_runs_before_the_gateway_writes_its_status(world):
    m = on_with_app(world)
    held = []
    release = __import__("threading").Event()

    def hold(_id, cmd):
        if cmd is ExecCmd.GW_PULL_SCANS:
            held.append(cmd)
            release.wait(20)
        return None
    world.docker.exec_hook = hold
    m.pull("scans")
    wait_until(lambda: held, "the app pull to be asked")
    assert m.progress()["pull"] == {"which": "scans", "state": "pulling", "done_bytes": None, "total_bytes": None}
    m.pull("sorting")
    m.run_choose(None)
    assert m.progress()["error"] == "busy" and read_install(world.state).ask.ollama == "app"
    release.set()
    wait_until(lambda: not m.running, "the app pull to finish")


def test_an_app_pull_left_running_by_another_window_is_one_at_a_time(world):
    m = on_with_app(world)
    pull_status(world, '{"which": "scans", "state": "pulling", "done_bytes": 1, "total_bytes": 2}\n')
    m.pull("sorting")
    assert m.progress()["error"] == "busy" and ExecCmd.GW_PULL_SORTING not in gateway_execs(world)


def test_an_app_pull_ollama_doesnt_answer_says_so(world):
    m = on_with_app(world)
    world.docker.gateway_answers[ExecCmd.GW_PULL_SORTING] = (1, '{"ok": false, "why": "no_answer"}\n')
    m.pull("sorting")
    wait_until(lambda: not m.running, "the app pull to finish")
    assert m.progress()["error"] == "no_ollama"


@pytest.mark.parametrize("status", [
    '{"which": "llama3", "state": "pulling", "done_bytes": 1, "total_bytes": 2}',
    '{"which": "sorting", "state": "pulling", "done_bytes": 9, "total_bytes": 2}',
    '{"which": "sorting", "state": "<b>", "done_bytes": 1, "total_bytes": 2}',
    '{"which": "sorting", "state": "pulling", "done_bytes": true, "total_bytes": 2}',
    '{"which": "sorting", "state": "pulling", "done_bytes": 1.5, "total_bytes": 2}',
    '{"which": "sorting", "state": "pulling", "done_bytes": -1, "total_bytes": 2}',
    '{"which": "sorting", "state": "pulling", "done_bytes": 1, "total_bytes": 2, "model": "llama3"}',
    '{"state": "none"}', "not json"])
def test_a_pull_status_of_another_shape_shows_no_pull(world, status):
    m = on_with_app(world)
    pull_status(world, status + "\n")
    assert m.progress()["pull"] is None


# Stop using it, and Use it again

def test_stop_using_the_model_keeps_it_and_use_it_again_needs_no_download(world):
    m = on_with_docker(world)
    gateway_has(world, sorting=True)
    restarts = world.steward_recreated
    m.run_choose(None)
    assert world.calls == ["stop_service", "write_project:ask", "up"]
    assert world.compose.profiles[-2] == ("stop_service", ("ollama-gpu",))
    assert read_install(world.state).ask.ollama is None and world.compose_profiles() == "gateway"
    assert ollama(world)["State"] == "exited"
    assert "steward_ollama-models" in {v["Name"] for v in world.docker.volumes}
    assert world.docker.removed_containers == [] and world.steward_recreated == restarts
    assert m.progress()["have"] == {"sorting": True, "scans": False} and m.progress()["where"] is None
    m.run_choose("docker")
    assert ollama(world)["State"] == "running" and world.compose_runs == []
    assert m.progress()["pull"] is None and m.progress()["have"]["sorting"] is True


def test_stop_using_the_app_takes_its_setting_off_the_gateway(world):
    m = on_with_app(world)
    m.run_choose(None)
    assert "stop_service" not in world.calls and read_install(world.state).ask.ollama is None
    assert "environment" not in override(world)["gateway"] and world.gateway_recreated == 2


# Routes

def test_the_window_chooses_and_downloads_through_its_routes(world):
    on(world)
    assert post(world, "/api/ask/model/where", json={"where": "docker"}).status_code == 202
    wait_until(lambda: world.client.get("/api/ask/model").json()["where"] == "docker", "Ollama in Docker")
    wait_until(lambda: not world.client.app.state.models.running, "the choice to finish")
    assert post(world, "/api/ask/model/pull", json={"which": "sorting"}).status_code == 202
    wait_until(lambda: not world.client.app.state.models.running, "the download to start its one-shot")
    assert world.compose_runs == [("ollama-pull", SORTING)]
    got = world.client.get("/api/ask/model").json()
    assert set(got) == {"where", "choices", "have", "pull", "changing", "error"}
    assert got["pull"]["state"] == "pulling"
    assert post(world, "/api/ask/model/cancel").status_code == 202
    assert world.docker.stopped == [PULL_ID]
    assert post(world, "/api/ask/model/where", json={"where": None}).status_code == 202
    wait_until(lambda: world.client.get("/api/ask/model").json()["where"] is None, "the model no longer used")


@pytest.mark.parametrize("path, body", [
    ("/api/ask/model/pull", {"which": "llama3"}), ("/api/ask/model/pull", {"model": SORTING}),
    ("/api/ask/model/pull", {"which": "sorting", "model": "llama3"}), ("/api/ask/model/pull", {}),
    ("/api/ask/model/pull", {"which": ["sorting"]}), ("/api/ask/model/where", {"where": "cpu"}),
    ("/api/ask/model/where", {"where": "docker", "model": SORTING}), ("/api/ask/model/where", {}),
    ("/api/ask/model/cancel", {"model": SORTING}), ("/api/ask/model/app-check", {"url": "http://x:11434"})])
def test_no_route_takes_a_model_name(world, path, body):
    on_with_docker(world)
    r = post(world, path, json=body)
    assert (r.status_code, r.json()) == (422, {"error": "bad_body"})
    assert world.compose_runs == [] and world.calls == []


@pytest.mark.parametrize("method, path, body", [
    ("get", "/api/ask/model", None), ("post", "/api/ask/model/where", {"where": "docker"}),
    ("post", "/api/ask/model/app-check", None), ("post", "/api/ask/model/pull", {"which": "sorting"}),
    ("post", "/api/ask/model/cancel", None)])
def test_nothing_is_offered_until_ask_is_on(world, method, path, body):
    machine(world, gpu=RTX)
    kw = {"headers": world.write_headers} if method == "post" else {}
    if body is not None:
        kw["json"] = body
    r = getattr(world.client, method)(path, **kw)
    assert (r.status_code, r.json()) == (409, NOT_ON)
    gateway_has(world)
    world.docker.add_gateway(health="starting")          # Ask on in the record, the gateway still starting
    Ask(world.deps, sleep=world.sleep, monotonic=world.clock).run_on()
    world.docker.add_gateway(health="starting")
    r = getattr(world.client, method)(path, **kw)
    assert (r.status_code, r.json()) == (409, NOT_ON)
    assert world.compose_runs == [] and read_install(world.state).ask.ollama is None


def test_turning_ask_on_or_off_waits_while_a_place_is_being_chosen(world):
    """A change of where writes the install record and runs compose, as Ask, phone access, an update and a restore
    do: none starts while it runs."""
    on(world)
    release = __import__("threading").Event()
    real = world.deps.engine.pull

    def slow(*args):
        release.wait(20)
        return real(*args)
    world.deps.engine.pull = slow
    models = world.client.app.state.models
    assert post(world, "/api/ask/model/where", json={"where": "docker"}).status_code == 202
    wait_until(lambda: models.choosing, "the choice to start")
    for path, body in (("/api/ask/off", None), ("/api/ask/on", None), ("/api/phone/on", None),
                       ("/api/update", {"version": "0.3.0"}), ("/api/restore", {"stamp": "20261120-030000"}),
                       ("/api/ask/model/where", {"where": None})):
        assert post(world, path, json=body).json() == {"error": "busy", "who": "models"}, path
    release.set()
    wait_until(lambda: not models.running, "the choice to finish")
    assert post(world, "/api/ask/off").status_code == 202


def test_nothing_shown_holds_what_ollama_printed(world):
    m = on_with_docker(world)
    m.run_pull("sorting")
    world.docker.container_logs[PULL_ID] = multiplexed(b"pulling manifest\nError: <script>x</script> 40% 1 GB/2 GB\n")
    shown = json.dumps(m.progress())
    assert "script" not in shown and "Error" not in shown and "manifest" not in shown


def test_a_place_isnt_changed_while_phone_access_is_turning_on(world):
    on(world)
    with world.deps.runs.take("phone"):
        assert post(world, "/api/ask/model/where", json={"where": "docker"}).json() == {"error": "busy", "who": "phone"}
    assert read_install(world.state).ask.ollama is None and world.calls == []


# Project 8: a full disk, and the computer's own free disk

def test_ollama_that_runs_out_of_disk_changes_nothing_and_says_so(world):
    m = on(world)
    world.docker.full_disk()
    before = world.state_text()
    m.run_choose("docker")
    assert m.progress()["error"] == "disk_full" and m.progress()["where"] is None
    assert world.state_text() == before and "up" not in world.calls


def test_ollama_fetched_again_for_a_model_that_runs_out_of_disk_says_so(world):
    m = on_with_docker(world)
    world.docker.full_disk()
    m.run_pull("sorting")
    assert m.progress()["error"] == "disk_full" and world.compose_runs == []


def test_a_model_is_refused_when_the_computers_own_disk_is_short_whatever_dockers_says(world, monkeypatch):
    """Docker Desktop's volume reports its virtual disk, 900 GB here, on a computer with 5 GB left."""
    m = on_with_docker(world, windows=True)
    world.deps.host_documents = "C:\\Users\\alex\\Documents"
    world.docker.probe_answer = (0, b"NVIDIA GeForce RTX 3060, 12288\n", b"")
    world.docker.free_answer = (0, str(5 * GIB).encode() + b"\n", b"")
    monkeypatch.setattr(facts_mod.os, "statvfs", lambda path: SimpleNamespace(f_bavail=900 * 2**18, f_frsize=4096))
    assert m._checker.run(None, None)["facts"]["disk_free_gb"] == 5.0
    world.calls.clear()
    m.run_pull("sorting")
    assert m.progress()["error"] == "needs_disk" and world.compose_runs == []
    assert not [c for c in world.calls if c.startswith("pull:")]
