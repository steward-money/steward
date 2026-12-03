"""The machine check's facts and its run (simple install 3a): Docker's share of memory, processors and disk, the
graphics card from a throwaway probe, the browser's hints only where they describe this machine, and the check saved
into Steward and kept in the manager's own volume. Docker is the fake in tests/manager_fakes.py."""
import json
from types import SimpleNamespace

import pytest

from steward.services.machine_check import validate
from steward_manager import facts as facts_mod
from steward_manager.check import Checker, ask_laptop
from steward_manager.engine import SAVE_ENV, Engine, EngineInfo, ExecCmd
from steward_manager.facts import Hints, docker_facts, gpu, hints_apply, laptop
from steward_manager.project import Install, write_install
from steward_manager.release import STEWARD_IMAGE
from tests.manager_fakes import GIB
from tests.waiting import wait_until

IMAGE = f"{STEWARD_IMAGE}@sha256:{'a' * 64}"
SMI = ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"]
TIMING = {"pages_ms": {"home": 120.0, "spending": 140.0, "review": 90.0, "plan": 260.0}, "plan_ms": 1500.0,
          "pdf": {"confined": True, "seccomp": True, "walled": True, "reason": None}, "machine": "x86_64", "cpus": 8}
WINDOWS = Hints(os="windows", arch="x86", cores=8, battery=True)


def info(desktop=False, kernel="6.8.0-generic", cpus=8, memory_bytes=16 * GIB) -> EngineInfo:
    return EngineInfo(cpus=cpus, memory_bytes=memory_bytes, arch="x86_64", kernel=kernel, desktop=desktop)


# The browser's hints

@pytest.mark.parametrize("desktop, kernel, browser, trusted", [
    (True, "6.6.87.2-microsoft-standard-WSL2", "windows", True), (True, "6.10.14-linuxkit", "mac", True),
    (True, "6.10.14-linuxkit", "windows", False), (False, "6.8.0-generic", "windows", False),
    (False, "6.8.0-generic", "linux", False)])
def test_hints_count_only_on_docker_desktop_with_a_matching_browser(desktop, kernel, browser, trusted):
    hints = Hints(os=browser, arch="x86", cores=8, battery=True)
    documents = "/Users/alex/Documents" if "linuxkit" in kernel else None      # a linuxkit kernel alone says no Mac
    assert hints_apply(info(desktop, kernel), hints, documents) is trusted
    assert laptop(info(desktop, kernel), hints, None, documents) is (True if trusted else None)


def test_a_mac_browser_is_not_trusted_when_nothing_says_the_computer_is_a_mac():
    hints = Hints(os="mac", arch="arm", cores=8, battery=True)
    for documents in (None, "", "/home/alex/Documents", "/c/Users/alex/Documents"):
        assert not hints_apply(info(True, "6.10.14-linuxkit"), hints, documents)


def test_wsl_on_docker_desktop_with_a_browser_on_linux_or_a_mac_is_not_trusted():
    for browser in ("linux", "mac", "other", None):
        assert not hints_apply(info(True, "6.6.87.2-microsoft-standard-WSL2"), Hints(browser, None, None, True))


def test_the_persons_answer_comes_first_then_the_battery_then_nothing():
    desktop = info(True, "6.6.87.2-microsoft-standard-WSL2")
    assert laptop(desktop, WINDOWS, False) is False
    assert laptop(info(), None, True) is True
    assert laptop(desktop, WINDOWS, None) is True
    assert laptop(desktop, Hints("windows", "x86", 8, False), None) is False
    assert laptop(desktop, Hints("windows", "x86", 8, None), None) is None     # no Battery API in this browser
    assert laptop(desktop, None, None) is None
    assert ask_laptop(desktop, Hints("windows", "x86", 8, None), None) is True
    assert ask_laptop(desktop, WINDOWS, None) is False


# Docker's facts

def test_disk_and_memory_are_dockers_share(tmp_path, monkeypatch):
    seen = []

    def statvfs(path):
        seen.append(path)
        return SimpleNamespace(f_bavail=25 * 2**18, f_frsize=4096)          # 25 GiB free
    monkeypatch.setattr(facts_mod.os, "statvfs", statvfs)
    got = docker_facts(info(cpus=6, memory_bytes=8_369_000_000), tmp_path)
    assert got == {"memory_gb": 7.8, "cpus": 6, "disk_free_gb": 25.0}
    assert seen == [tmp_path]


def test_an_unreadable_disk_is_unknown(tmp_path):
    assert docker_facts(info(), tmp_path / "missing")["disk_free_gb"] is None


def test_no_graphics_card_is_none_and_a_card_is_named(fake_docker):
    engine = Engine(transport=fake_docker.transport)
    fake_docker.probe_answer = (0, b"NVIDIA GeForce RTX 4060, 8188\n", b"")
    assert gpu(engine, IMAGE) == {"name": "NVIDIA GeForce RTX 4060", "memory_gb": 8.0}
    body = fake_docker.bodies("POST", "/containers/create")[0]
    assert body["Image"] == IMAGE and body["Entrypoint"] == SMI
    assert body["HostConfig"]["DeviceRequests"][0]["Capabilities"] == [["gpu"]]
    assert body["HostConfig"]["NetworkMode"] == "none" and fake_docker.removed_containers == ["probe1"]
    fake_docker.fail_on("POST", "/containers/create", 500,
                        'could not select device driver "nvidia" with capabilities: [[gpu]]')
    assert gpu(engine, IMAGE) is None


@pytest.mark.parametrize("answer", [(1, b"NVIDIA-SMI has failed\n"), (0, b""), (0, b"RTX, lots\n"), (0, b", 8188\n"),
                                    (0, b"\xff\xfe, 8188\n"), (0, b"RTX 4060, -1\n"), (0, b"RTX 4060, nan\n")])
def test_a_probe_that_cant_name_a_card_is_none(fake_docker, answer):
    fake_docker.probe_answer = (*answer, b"")
    assert gpu(Engine(transport=fake_docker.transport), IMAGE) is None


def test_two_cards_name_the_first(fake_docker):
    fake_docker.probe_answer = (0, b"NVIDIA RTX A2000, 6138\nNVIDIA RTX A2000, 6138\n", b"")
    assert gpu(Engine(transport=fake_docker.transport), IMAGE) == {"name": "NVIDIA RTX A2000", "memory_gb": 6.0}


# The run

def _ready(world) -> None:
    world.steward_up()
    write_install(world.state, Install("v0.2.0", world.digest, "2026-11-25T09:00:00Z", "2026-11-25T09:00:00Z"))
    world.exec_answers[ExecCmd.TIME] = (0, json.dumps(TIMING) + "\n")


def _finished(world) -> bool:
    got = world.client.get("/api/machine-check").json()
    return not got["running"] and got["data"] is not None


def _saved(world) -> list[dict]:
    return [json.loads(e["env"][0].removeprefix(f"{SAVE_ENV}=")) for e in world.docker.execs if e["cmd"] is ExecCmd.SAVE]


def test_the_check_is_saved_into_steward_and_kept_here(world):
    _ready(world)
    world.docker.probe_answer = (0, b"NVIDIA GeForce RTX 4060, 8188\n", b"")
    check = Checker(world.deps).run(None, None)
    assert validate(_saved(world)[0]) == check
    assert json.loads((world.state / "machine-check.json").read_text()) == check
    assert check["state"] == "measured"
    assert [(r["feature"], r["pace"]) for r in check["rows"]] == [
        ("Steward", "brisk"), ("Reading PDFs", "brisk"), ("Hiding names", "brisk"), ("Ask", "later")]
    assert check["rows"][0]["basis"] == {"kind": "measured", "at": "2026-11-25T09:30:00Z"}
    assert check["facts"]["gpu"] == {"name": "NVIDIA GeForce RTX 4060", "memory_gb": 8.0}
    assert check["facts"]["memory_gb"] == 16.0 and check["facts"]["cpus"] == 8 and check["facts"]["laptop"] is None
    probe = world.docker.bodies("POST", "/containers/create")[0]
    assert probe["Image"] == f"{STEWARD_IMAGE}@{world.digest}"


def test_a_timing_that_fails_is_saved_as_not_measured(world):
    _ready(world)
    world.exec_answers[ExecCmd.TIME] = (1, "The check took longer than 90 seconds.\n")
    check = Checker(world.deps).run(None, True)
    assert check["state"] == "not_measured" and [r["feature"] for r in check["rows"]] == ["Hiding names", "Ask"]
    assert check["facts"]["laptop"] is True and validate(_saved(world)[0]) == check


def test_without_an_install_of_its_own_no_probe_runs(world):
    world.steward_up()
    world.exec_answers[ExecCmd.TIME] = (0, json.dumps(TIMING))
    check = Checker(world.deps).run(None, None)
    assert check["facts"]["gpu"] is None and world.docker.created == []


def test_an_adopted_install_is_timed_saved_and_probed_by_its_image_id(world):
    labels = {"com.docker.compose.project": "steward", "com.docker.compose.service": "steward"}
    world.docker.add_container("a" * 64, "ghcr.io/steward-money/steward:0.1.2", names=("steward-steward-1",),
                               labels=labels, image_id="sha256:" + "6" * 64,
                               mounts=({"Type": "bind", "Source": "/home/alex/steward/deploy/data", "Destination": "/data"},))
    world.exec_answers[ExecCmd.TIME] = (0, json.dumps(TIMING) + "\n")
    assert world.client.post("/api/adopt", json={"name": "steward-steward-1"}, headers=world.write_headers).status_code == 200
    check = Checker(world.deps).run(None, None)
    assert check["state"] == "measured" and validate(_saved(world)[0]) == check
    assert {e["container"] for e in world.docker.execs if e["cmd"] in (ExecCmd.TIME, ExecCmd.SAVE)} == {"a" * 64}
    assert world.docker.bodies("POST", "/containers/create")[0]["Image"] == "sha256:" + "6" * 64


def test_steward_refusing_the_save_still_keeps_the_check_here(world):
    _ready(world)
    world.exec_answers[ExecCmd.SAVE] = (1, "The machine check is over 16 KB.\n")
    check = Checker(world.deps).run(None, None)
    assert json.loads((world.state / "machine-check.json").read_text()) == check


# The routes

def test_the_machine_check_runs_on_its_own_thread_and_the_screen_reads_it(world):
    _ready(world)
    assert world.client.get("/api/machine-check").json() == {"running": False, "data": None, "ask_laptop": False}
    assert world.client.post("/api/hints", headers=world.write_headers,
                             json={"os": "windows", "arch": "x86", "cores": 8, "battery": None}).status_code == 204
    r = world.client.post("/api/machine-check", headers=world.write_headers)
    assert r.status_code == 202 and r.json() == {}
    wait_until(lambda: not world.client.get("/api/machine-check").json()["running"], "the check to finish")
    got = world.client.get("/api/machine-check").json()
    assert got["data"]["state"] == "measured" and got["ask_laptop"] is True
    assert got["data"] == json.loads((world.state / "machine-check.json").read_text())


def test_the_laptop_answer_updates_the_check_and_saves_it_again(world):
    _ready(world)
    world.docker.info["OperatingSystem"] = "Docker Desktop"
    world.docker.info["KernelVersion"] = "6.6.87.2-microsoft-standard-WSL2"
    world.client.post("/api/hints", headers=world.write_headers, json={"os": "windows", "battery": None})
    world.client.post("/api/machine-check", headers=world.write_headers)
    wait_until(lambda: _finished(world), "the check to finish")
    r = world.client.post("/api/laptop", headers=world.write_headers, json={"laptop": True})
    assert r.status_code == 200 and r.json()["ask_laptop"] is False and r.json()["data"]["facts"]["laptop"] is True
    first, second = _saved(world)
    assert first["facts"]["laptop"] is None and second == {**first, "facts": {**first["facts"], "laptop": True}}
    assert json.loads((world.state / "machine-check.json").read_text()) == second
    world.client.post("/api/machine-check", headers=world.write_headers)    # Check again keeps the answer
    wait_until(lambda: len(_saved(world)) == 3 and _finished(world), "the second check")
    assert _saved(world)[2]["facts"]["laptop"] is True


def test_the_battery_on_docker_desktop_answers_for_the_person(world):
    _ready(world)
    world.docker.info["OperatingSystem"] = "Docker Desktop"
    world.docker.info["KernelVersion"] = "6.10.14-linuxkit"
    world.deps.host_documents = "/Users/alex/Documents"
    world.client.post("/api/hints", headers=world.write_headers, json={"os": "mac", "arch": "arm", "battery": True})
    world.client.post("/api/machine-check", headers=world.write_headers)
    wait_until(lambda: _finished(world), "the check to finish")
    got = world.client.get("/api/machine-check").json()
    assert got["data"]["facts"]["laptop"] is True and got["ask_laptop"] is False


def test_the_kept_check_is_read_back_after_a_restart(world):
    _ready(world)
    check = Checker(world.deps).run(None, None)
    assert world.client.get("/api/machine-check").json() == {"running": False, "data": check, "ask_laptop": True}


@pytest.mark.parametrize("body", [{"os": "windows", "extra": 1}, {"os": "android"}, {"arch": "mips"},
                                  {"cores": "8"}, {"cores": True}, {"cores": 8.0}, {"cores": 0}, {"battery": 1},
                                  {"battery": "yes"}, [], "windows"])
def test_hints_with_unknown_keys_are_refused(world, body):
    assert world.client.post("/api/hints", headers=world.write_headers, json=body).status_code == 422


@pytest.mark.parametrize("body", [{}, {"laptop": None}, {"laptop": 1}, {"laptop": "yes"}, {"laptop": True, "x": 1}])
def test_a_laptop_answer_is_yes_or_no(world, body):
    assert world.client.post("/api/laptop", headers=world.write_headers, json=body).status_code == 422


def test_a_laptop_answer_before_any_check_is_kept_for_it(world):
    _ready(world)
    r = world.client.post("/api/laptop", headers=world.write_headers, json={"laptop": False})
    assert r.json() == {"running": False, "data": None, "ask_laptop": False} and _saved(world) == []
    world.client.post("/api/machine-check", headers=world.write_headers)
    wait_until(lambda: _finished(world), "the check to finish")
    assert world.client.get("/api/machine-check").json()["data"]["facts"]["laptop"] is False


@pytest.mark.parametrize("path", ["/api/hints", "/api/machine-check", "/api/laptop"])
def test_the_check_writes_are_guarded(world, path):
    assert world.client.post(path, headers={"Origin": "http://evil.example"}, json={}).status_code == 403
    assert world.client.post(path, headers={"X-Steward-Setup-Token": "x" * 43, "Origin": f"http://{world.HOST}"},
                             json={}).status_code == 401
    assert world.docker.execs == []


# Project 8: free disk is the computer's, not Docker's virtual size

def _volume_has(monkeypatch, gb: float) -> None:
    monkeypatch.setattr(facts_mod.os, "statvfs", lambda path: SimpleNamespace(f_bavail=int(gb * 2**18), f_frsize=4096))


@pytest.mark.parametrize("desktop, volume_gb, host, want", [
    (True, 950.0, 20 * GIB, 20.0), (True, 12.0, 400 * GIB, 12.0), (True, 950.0, None, None), (True, 950.0, 0, 0.0),
    (False, 80.0, None, 80.0), (False, 80.0, 5 * GIB, 80.0)])
def test_free_disk_is_never_dockers_virtual_size_alone(tmp_path, monkeypatch, desktop, volume_gb, host, want):
    _volume_has(monkeypatch, volume_gb)
    got = docker_facts(info(desktop=desktop), tmp_path, host_free_bytes=host)
    assert got["disk_free_gb"] == want and got["memory_gb"] == 16.0 and got["cpus"] == 8


def test_on_docker_desktop_a_volume_that_cant_be_read_is_no_figure_either(tmp_path):
    assert docker_facts(info(desktop=True), tmp_path / "missing", host_free_bytes=20 * GIB)["disk_free_gb"] is None
