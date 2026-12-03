"""The machine check once Ask is on (simple install 6): the two short evals run in the gateway only then, each answer is
read in its exact shape, the figures are kept as numbers, and the check Steward saves still fits its contract. The
gateway is the fake in tests/manager_fakes.py; no model is ever run."""
import json
from types import SimpleNamespace

import pytest

from steward.services.machine_check import validate
from steward_manager.ask import Ask
from steward_manager.check import EVALS, KEPT, Checker
from steward_manager import facts as facts_mod
from steward_manager.engine import FREE_SCRIPT, SAVE_ENV, ExecCmd
from steward_manager.release import STEWARD_IMAGE
from steward_manager.project import Install, write_install
from tests.manager_fakes import GIB, AskWorld
from tests.test_manager_facts import TIMING
from tests.waiting import wait_until

CH = {"docker": True, "app": False, "scans": False}


def _ready(world, *, on=True, have=True) -> Checker:
    world.steward_up()
    world.docker.add_gateway()
    write_install(world.state, Install("v0.2.0", world.digest, "2026-11-25T09:00:00Z", "2026-11-25T09:00:00Z"))
    world.exec_answers[ExecCmd.TIME] = (0, json.dumps(TIMING) + "\n")
    checker = Checker(world.deps)
    checker.set_ask(lambda: {"on": True, "choices": CH, "have": have} if on else None)
    return checker


def _ran(world) -> list[ExecCmd]:
    return [e["cmd"] for e in world.docker.execs if e["cmd"] in (ExecCmd.GW_EVAL_NAMES, ExecCmd.GW_EVAL_SORTING)]


def _rows(check: dict) -> dict:
    return {r["feature"]: r for r in check["rows"]}


def test_the_check_runs_no_eval_while_ask_is_off(world):
    check = _ready(world, on=False).run(None, None)
    assert _ran(world) == [] and "Sorting" not in _rows(check) and _rows(check)["Ask"]["pace"] == "later"


def test_the_check_runs_the_names_eval_alone_until_the_sorting_model_is_there(world):
    check = _ready(world, have=False).run(None, None)
    assert _ran(world) == [ExecCmd.GW_EVAL_NAMES]
    assert _rows(check)["Sorting"]["pace"] == "later"
    assert _rows(check)["Hiding names"]["basis"]["kind"] == "measured"


def test_the_check_runs_both_evals_once_the_model_is_there(world):
    check = _ready(world).run(None, None)
    assert _ran(world) == [ExecCmd.GW_EVAL_NAMES, ExecCmd.GW_EVAL_SORTING]
    assert (_rows(check)["Sorting"]["pace"], _rows(check)["Sorting"]["number_text"]) == ("swift", "50 rows in 4.1 s")
    assert _rows(check)["Ask"]["basis"] == {"kind": "estimate"}


@pytest.mark.parametrize("answer", ['{"question_p50_ms": "fast"}', '{"question_p50_ms": -1}', '{"question_p50_ms": NaN}',
                                    '{"question_p50_ms": true}', "<html>", '{"error": "no_models"}', "[84]"])
def test_an_eval_answer_of_another_shape_measures_nothing(world, answer):
    checker = _ready(world, have=False)
    world.docker.gateway_answers[ExecCmd.GW_EVAL_NAMES] = (0, answer + "\n")
    row = _rows(checker.run(None, None))["Hiding names"]
    assert row["basis"] == {"kind": "estimate"}
    assert "names" not in checker.kept_evals()


def test_an_eval_that_fails_leaves_its_row_as_it_was(world):
    checker = _ready(world)
    first = checker.run(None, None)
    world.docker.gateway_answers[ExecCmd.GW_EVAL_NAMES] = (1, '{"error": "away"}\n')
    world.docker.gateway_answers[ExecCmd.GW_EVAL_SORTING] = (1, '{"error": "away"}\n')
    again = checker.run(None, None)
    assert _rows(again)["Hiding names"] == _rows(first)["Hiding names"]
    assert _rows(again)["Sorting"] == _rows(first)["Sorting"]


def test_the_evals_figures_are_kept_and_the_saved_check_fits_stewards_contract(world):
    checker = _ready(world)
    check = checker.run(None, None)
    kept = json.loads((world.state / EVALS).read_text())
    assert kept == {"names": {"question_p50_ms": 84.0, "at": "2026-11-25T09:30:00Z"},
                    "sorting": {"batch_ms": 4100.0, "at": "2026-11-25T09:30:00Z"}}
    saved = [json.loads(e["env"][0].removeprefix(f"{SAVE_ENV}=")) for e in world.docker.execs if e["cmd"] is ExecCmd.SAVE]
    assert validate(saved[-1]) == check
    assert checker.kept_evals() == kept


# The routes

@pytest.fixture
def asked(tmp_path, monkeypatch):
    """Ask on, with its key, paired, in the manager's own install; the gateway has no model yet."""
    w = AskWorld(tmp_path)
    w.record_ask(monkeypatch)
    w.docker.gateway_answers[ExecCmd.GW_STATUS] = _status(sorting=False)
    w.exec_answers[ExecCmd.TIME] = (0, json.dumps(TIMING) + "\n")
    Ask(w.deps, sleep=w.sleep, monotonic=w.clock).run_on()
    yield w
    w.docker.close()


def _status(*, sorting: bool) -> tuple:
    return (0, json.dumps({"key": True, "paired": True, "pair_waiting": False, "ollama": {
        "where": "docker", "answering": True, "models": {"sorting": sorting, "scans": False}}}) + "\n")


def _idle(w) -> bool:
    return not w.client.get("/api/machine-check").json()["running"]


def test_reading_ask_on_starts_the_check_once_when_no_names_figure_is_kept(asked):
    assert asked.client.get("/api/ask").json()["phase"] == "on"
    wait_until(lambda: _idle(asked) and _ran(asked), "the check ran")
    assert _ran(asked) == [ExecCmd.GW_EVAL_NAMES]
    asked.client.get("/api/ask")
    wait_until(lambda: _idle(asked), "the check is idle")
    assert _ran(asked) == [ExecCmd.GW_EVAL_NAMES]       # a figure is kept: the read starts nothing more


def test_a_failed_eval_is_not_started_again_by_every_read(asked):
    asked.docker.gateway_answers[ExecCmd.GW_EVAL_NAMES] = (1, '{"error": "away"}\n')
    asked.client.get("/api/ask")
    wait_until(lambda: _idle(asked) and _ran(asked), "the check ran")
    asked.client.get("/api/ask")
    asked.client.get("/api/ask")
    wait_until(lambda: _idle(asked), "the check is idle")
    assert _ran(asked) == [ExecCmd.GW_EVAL_NAMES]


def test_reading_the_model_with_its_sorting_model_there_starts_the_check(asked):
    facts = {"memory_gb": 16.0, "cpus": 8, "disk_free_gb": 200.0, "laptop": False,
             "gpu": {"name": "NVIDIA GeForce RTX 4060", "memory_gb": 8.0}}
    (asked.state / KEPT).write_text(json.dumps({"state": "not_measured", "rows": [], "facts": facts}))
    asked.client.get("/api/ask/model")
    assert _ran(asked) == []                             # no model there yet
    asked.docker.gateway_answers[ExecCmd.GW_STATUS] = _status(sorting=True)
    asked.client.get("/api/ask/model")
    wait_until(lambda: _idle(asked) and ExecCmd.GW_EVAL_SORTING in _ran(asked), "the sorting eval ran")


# Project 8: on Docker Desktop the free disk is read on the person's own drive

WSL = {"OperatingSystem": "Docker Desktop", "KernelVersion": "6.6.87.2-microsoft-standard-WSL2"}
HYPER_V = {"OperatingSystem": "Docker Desktop", "KernelVersion": "6.10.14-linuxkit"}
DOCUMENTS = "C:\\Users\\alex\\Documents"
IN_DOCUMENTS = "/run/desktop/mnt/host/c/Users/alex/Documents"
ON_D = "/run/desktop/mnt/host/d/Steward backups"


def _desktop(world, monkeypatch, *, info=WSL, documents=DOCUMENTS, volume_gb=950.0, **record) -> Checker:
    """Docker Desktop, whose volume reports its virtual disk's size, with the install record given these fields."""
    world.docker.info |= info
    world.deps.host_documents = documents
    world.steward_up()
    write_install(world.state, Install("v0.2.0", world.digest, "2026-11-25T09:00:00Z", "2026-11-25T09:00:00Z",
                                       **record))
    monkeypatch.setattr(facts_mod.os, "statvfs",
                        lambda path: SimpleNamespace(f_bavail=int(volume_gb * 2**18), f_frsize=4096))
    return Checker(world.deps)


def _looks(world) -> list[dict]:
    return [b for b in world.docker.bodies("POST", "/containers/create") if b.get("Cmd") == ["python", "-c", FREE_SCRIPT]]


def _looked_at(world) -> list[str]:
    return [m["Source"] for b in _looks(world) for m in b["HostConfig"]["Mounts"] if m["Type"] == "bind"]


def test_the_check_reads_the_backup_folders_drive_and_falls_back_to_documents(world, monkeypatch):
    checker = _desktop(world, monkeypatch, backup_folder="D:\\Steward backups")
    check = checker.run(None, None)
    assert _looked_at(world) == [ON_D] and check["facts"]["disk_free_gb"] == 20.0
    assert {b["Image"] for b in _looks(world)} == {f"{STEWARD_IMAGE}@{world.digest}"}
    world.docker.unreachable("/run/desktop/mnt/host/d")          # the drive was unplugged
    check = checker.run(None, None)
    assert _looked_at(world) == [ON_D, ON_D, IN_DOCUMENTS] and check["facts"]["disk_free_gb"] == 20.0
    assert world.docker.made_in_docker == []
    assert set(world.docker.created) == set(world.docker.removed_containers)
    assert validate(json.loads((world.state / KEPT).read_text())) == check


def test_without_a_backup_folder_the_check_reads_the_documents_folders_drive(world, monkeypatch):
    world.docker.free_answer = (0, str(400 * GIB).encode() + b"\n", b"")
    check = _desktop(world, monkeypatch, volume_gb=12.0).run(None, None)
    assert _looked_at(world) == [IN_DOCUMENTS] and check["facts"]["disk_free_gb"] == 12.0


def test_on_hyper_v_the_backup_folder_is_read_under_the_root_it_was_proved_under(world, monkeypatch):
    checker = _desktop(world, monkeypatch, info=HYPER_V, backup_folder="C:\\Users\\alex\\Documents\\Steward backups",
                       drive_root="/host_mnt")
    assert checker.run(None, None)["facts"]["disk_free_gb"] == 20.0
    assert _looked_at(world) == ["/host_mnt/c/Users/alex/Documents/Steward backups"]


def test_on_hyper_v_documents_is_tried_under_each_root(world, monkeypatch):
    world.docker.unreachable("/run/desktop/mnt/host")
    assert _desktop(world, monkeypatch, info=HYPER_V).run(None, None)["facts"]["disk_free_gb"] == 20.0
    assert _looked_at(world) == [IN_DOCUMENTS, "/host_mnt/c/Users/alex/Documents"]


@pytest.mark.parametrize("documents", [None, "Documents", "C:\\Windows", "\\\\nas\\alex\\Documents"])
def test_a_documents_folder_the_rules_refuse_is_no_figure_and_no_container(world, monkeypatch, documents):
    check = _desktop(world, monkeypatch, documents=documents).run(None, None)
    assert _looks(world) == [] and check["facts"]["disk_free_gb"] is None


def test_a_figure_that_cant_be_read_is_unknown_never_dockers_virtual_size(world, monkeypatch):
    world.docker.free_answer = (0, b"lots\n", b"")
    assert _desktop(world, monkeypatch).run(None, None)["facts"]["disk_free_gb"] is None


def test_without_a_record_of_its_own_no_container_is_made_for_the_disk(world, monkeypatch):
    world.docker.info |= WSL
    world.deps.host_documents = DOCUMENTS
    world.steward_up()
    check = Checker(world.deps).run(None, None)
    assert world.docker.created == [] and check["facts"]["disk_free_gb"] is None


def test_off_docker_desktop_no_container_is_made_for_the_disk(world, monkeypatch):
    world.deps.host_documents = "/home/alex/Documents"
    world.steward_up()
    write_install(world.state, Install("v0.2.0", world.digest, "2026-11-25T09:00:00Z", "2026-11-25T09:00:00Z",
                                       backup_folder="/home/alex/Steward backups"))
    monkeypatch.setattr(facts_mod.os, "statvfs", lambda path: SimpleNamespace(f_bavail=80 * 2**18, f_frsize=4096))
    check = Checker(world.deps).run(None, None)
    assert _looks(world) == [] and check["facts"]["disk_free_gb"] == 80.0
