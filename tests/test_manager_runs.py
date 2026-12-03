"""One run at a time changes the install (the security review's class A): every route that starts a run that
changes the install takes the manager-wide claim, a run that can't take it is refused as busy and changes nothing,
and every write to the install record is made to the record as it is then, under the run's claim. The sequences the
review found (1 to 6) are played out here on the fakes."""
import json
import threading
from dataclasses import replace

import pytest
from fastapi.routing import APIRoute

from steward_manager import runs as runs_module
from steward_manager.ask import Ask
from steward_manager.check import KEPT
from steward_manager.engine import ExecCmd
from steward_manager.project import read_install, write_install
from steward_manager.runs import Busy, NotClaimed, Runs, change_install
from tests.manager_fakes import AskWorld, read_override, restore_answers, tailscale_status
from tests.waiting import wait_until

RTX = {"name": "NVIDIA GeForce RTX 3060", "memory_gb": 12.0}
BUSY = {"error": "busy", "who": "start"}        # while a start holds the claim


def busy(who: str) -> dict:
    return {"error": "busy", "who": who}


def unfinished(who: str) -> dict:
    return {"error": "unfinished", "who": who}


WRITES = {"POST", "PUT", "DELETE"}
# Every write route that starts nothing that changes the install, and why.
EXEMPT = {
    ("POST", "/api/phone/use-name"): "answers what a phone-access run already waits on, in memory; that run holds the claim",
    ("POST", "/api/setup-link"): "reads Steward's one-time setup link in its own container",
    ("POST", "/api/hints"): "the browser's hints for the machine check, held in memory",
    ("POST", "/api/machine-check"): "the machine check, which keeps only its own figures",
    ("POST", "/api/laptop"): "the machine check's laptop answer",
    ("PUT", "/api/settings"): "the update check's switch, in its own file",
    ("DELETE", "/api/kept/{kept_id}"): "Steward's own remove-kept in its running container; a restore running, or one"
                                       " cut off with its journal, refuses it (test_restore.py)",
    ("POST", "/api/reset-password"): "Steward's own password reset in its container",
    ("POST", "/api/ask/key"): "the gateway's key by exec, one at a time under Ask's key lock",
    ("DELETE", "/api/ask/key"): "the gateway's key by exec, one at a time under Ask's key lock",
    ("POST", "/api/ask/code"): "the gateway's pairing code by exec, one at a time under Ask's pairing lock",
    ("POST", "/api/ask/model/app-check"): "asks whether Ollama's own app answers; a read",
    ("POST", "/api/ask/model/cancel"): "stops a download, so Stop always reaches it; the record and project stay",
    ("POST", "/api/restore-from/link"): "reads Steward's one-time setup link in its own container; writes nothing",
}
# Every write route that starts a run that changes the install, with a body that would start it.
STARTS_A_RUN = {
    ("POST", "/api/adopt"): {"name": "steward-steward-1"},
    ("DELETE", "/api/adopt"): None,
    ("POST", "/api/start"): None,
    ("POST", "/api/stop"): None,
    ("PUT", "/api/backups/folder"): {"path": "/home/alex/Steward backups"},
    ("PUT", "/api/restore-from"): {"path": "/home/alex/Old backups"},
    ("POST", "/api/restore-from/finish"): None,
    ("POST", "/api/update"): {"version": "0.3.0"},
    ("POST", "/api/update/resume"): None,
    ("POST", "/api/restore"): {"stamp": "20261120-030000"},
    ("POST", "/api/restore/resume"): None,
    ("POST", "/api/phone/on"): None,
    ("POST", "/api/phone/check"): None,
    ("POST", "/api/phone/off"): None,
    ("POST", "/api/phone/move"): {"name": "steward.tail1234.ts.net"},
    ("POST", "/api/ask/on"): None,
    ("POST", "/api/ask/off"): None,
    ("POST", "/api/ask/model/where"): {"where": None},
    ("POST", "/api/ask/model/pull"): {"which": "sorting"},
}


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = AskWorld(tmp_path)
    w.record_ask(monkeypatch)
    yield w
    w.docker.close()


def paired(w: AskWorld) -> None:
    w.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, json.dumps({
        "key": True, "paired": True, "pair_waiting": False,
        "ollama": {"where": "docker", "answering": True, "models": {"sorting": False, "scans": False}}}) + "\n")


def ask_on(w: AskWorld, *, gpu: dict | None = RTX) -> None:
    """Ask on, with its key and paired, on a machine with this card; nothing noted yet."""
    facts = {"memory_gb": 16.0, "cpus": 8, "disk_free_gb": 200.0, "laptop": False, "gpu": gpu}
    (w.state / KEPT).write_text(json.dumps({"state": "not_measured", "rows": [], "facts": facts}))
    paired(w)
    Ask(w.deps, sleep=w.sleep, monotonic=w.clock).run_on()
    w.calls.clear()
    w.effects.clear()


def send(w: AskWorld, method: str, path: str, body=None):
    kw = {"json": body} if body is not None else {}
    return w.client.request(method, path, headers=w.write_headers, **kw)


def held(w: AskWorld, monkeypatch, what: str, gate: threading.Event) -> threading.Event:
    """Hold the run at `what` ("pull", "stop_service", "prove") until `gate` is set; the returned event is set once
    the run is there."""
    there = threading.Event()
    if what == "pull":
        real = w.deps.engine.pull

        def pull(*args):
            there.set()
            assert gate.wait(20)
            return real(*args)
        monkeypatch.setattr(w.deps.engine, "pull", pull)
    elif what == "stop_service":
        real = w.compose.stop_service

        def stop_service(name):
            there.set()
            assert gate.wait(20)
            return real(name)
        monkeypatch.setattr(w.compose, "stop_service", stop_service)
    elif what == "prove":
        real = w.deps.engine.folder_probe

        def probe(*args, **kw):
            there.set()
            assert gate.wait(20)
            return real(*args, **kw)
        monkeypatch.setattr(w.deps.engine, "folder_probe", probe)
    return there


def idle(w: AskWorld) -> None:
    state = w.client.app.state
    wait_until(lambda: w.deps.runs.who() is None and not state.ask.running and not state.phone.running
               and not state.models.running, "every run to end")


# The claim itself

def test_the_claim_is_taken_once_and_given_up_once():
    runs = Runs()
    claim = runs.take("ask")
    with pytest.raises(Busy):
        runs.take("phone")
    claim.end()
    other = runs.take("phone")
    claim.end()                        # an old claim given up again gives up nothing of the new one
    assert other.held and runs.who() == "phone"


def test_a_claim_that_waits_on_a_person_is_still_active():
    """The setup window never closes itself under a run, nor under one that let the slot go to wait on a person."""
    runs = Runs()
    assert runs.active() is False
    claim = runs.take("phone")
    assert runs.active() is True
    claim.let_go()
    assert runs.who() is None and runs.active() is True
    other = runs.take("ask")                    # another run goes on meanwhile
    other.end()
    assert runs.active() is True
    assert claim.take_back() and runs.active() is True
    claim.end()
    claim.end()
    assert runs.active() is False


def test_a_claim_let_go_and_then_ended_is_no_longer_active():
    runs = Runs()
    claim = runs.take("phone")
    claim.let_go()
    claim.end()
    assert runs.active() is False and not claim.take_back()


def test_the_claim_is_taken_atomically_by_one_of_many():
    runs, got, start = Runs(), [], threading.Barrier(16)

    def race(i: int) -> None:
        start.wait()
        try:
            got.append(runs.take("ask"))
        except Busy:
            pass
    threads = [threading.Thread(target=race, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(got) == 1


def test_the_record_is_written_only_under_the_runs_claim(world):
    claim = world.deps.runs.take("ask")
    claim.end()
    with pytest.raises(NotClaimed):
        change_install(world.deps, claim, lambda i: i)


# Every route that starts a run takes the claim

def _write_routes(app) -> set[tuple[str, str]]:
    return {(m, r.path) for r in app.routes if isinstance(r, APIRoute) for m in r.methods & WRITES}


def test_every_write_route_is_listed_as_starting_a_run_or_exempt_with_its_reason(world):
    routes = _write_routes(world.client.app)
    assert not set(EXEMPT) & set(STARTS_A_RUN)
    assert routes == set(EXEMPT) | set(STARTS_A_RUN), (
        "a write route is missing: list it in STARTS_A_RUN (it changes the install) or EXEMPT, with why")


@pytest.mark.parametrize("route", sorted(STARTS_A_RUN))
def test_a_route_that_starts_a_run_is_busy_while_another_run_holds_the_claim(world, route):
    ask_on(world)
    world.docker.add_sidecar()
    world.docker.ts_status = [tailscale_status()]
    before = (world.state_text(), list(world.compose.calls), list(world.docker.stopped), list(world.docker.started),
              list(world.docker.created), sorted(world.docker.images))
    claim = world.deps.runs.take("start")
    try:
        r = send(world, *route, STARTS_A_RUN[route])
        assert (r.status_code, r.json()) == (409, BUSY), route
    finally:
        claim.end()
    after = (world.state_text(), list(world.compose.calls), list(world.docker.stopped), list(world.docker.started),
             list(world.docker.created), sorted(world.docker.images))
    assert after == before, f"{route} changed something while another run held the claim"


# The review's sequences

def test_1_the_backup_folder_waits_while_a_place_changes_and_neither_undoes_the_other(world, monkeypatch):
    ask_on(world)
    gate = threading.Event()
    there = held(world, monkeypatch, "pull", gate)
    assert send(world, "POST", "/api/ask/model/where", {"where": "docker"}).status_code == 202
    assert there.wait(20)
    r = send(world, "PUT", "/api/backups/folder", {"path": "/home/alex/Steward backups"})
    assert (r.status_code, r.json()) == (409, busy("models"))
    gate.set()
    idle(world)
    assert read_install(world.state).ask.ollama == "docker"
    r = send(world, "PUT", "/api/backups/folder", {"path": "/home/alex/Steward backups"})
    assert r.status_code == 200
    install = read_install(world.state)
    assert install.backup_folder == "/home/alex/Steward backups" and install.ask.ollama == "docker"
    override = json.loads((world.state / "steward" / "compose.manager.yml").read_text())["services"]
    assert override["steward"]["volumes"][0]["target"] == "/backups" and "ollama-gpu" in override


def test_2_turning_ask_off_waits_while_a_place_changes_so_the_gateway_never_runs_with_the_record_off(
        world, monkeypatch):
    ask_on(world)
    gate = threading.Event()
    there = held(world, monkeypatch, "pull", gate)
    assert send(world, "POST", "/api/ask/model/where", {"where": "docker"}).status_code == 202
    assert there.wait(20)
    r = send(world, "POST", "/api/ask/off")
    assert (r.status_code, r.json()) == (409, busy("models"))
    gate.set()
    idle(world)
    assert send(world, "POST", "/api/ask/off").status_code == 202
    idle(world)
    install = read_install(world.state)
    assert install.ask.on is False and world.gateway()["State"] != "running"


def test_2_a_place_isnt_changed_while_ask_is_turning_off(world, monkeypatch):
    ask_on(world)
    gate = threading.Event()
    there = held(world, monkeypatch, "stop_service", gate)
    assert send(world, "POST", "/api/ask/off").status_code == 202
    assert there.wait(20)
    r = send(world, "POST", "/api/ask/model/where", {"where": "docker"})
    assert r.status_code == 409 and r.json()["error"] in ("busy", "not_on")     # Ask shows turning off: not on
    gate.set()
    idle(world)
    install = read_install(world.state)
    assert install.ask.on is False and install.ask.ollama is None
    assert world.gateway()["State"] != "running" and "up" in world.calls


def test_3_a_download_asked_for_as_ask_turns_off_never_starts_after_it(world, monkeypatch):
    """The pull read Ask on; Ask's off came before the pull started its one-shot: the one-shot never runs with the
    record off."""
    ask_on(world)
    claim = world.deps.runs.take("models")
    change_install(world.deps, claim, lambda i: replace(i, ask=replace(i.ask, ollama="docker")))
    claim.end()
    models, a = world.client.app.state.models, world.client.app.state.ask
    real = models._docker_pull
    turned = []

    def off_first():
        if not turned:
            turned.append(True)
            try:
                a.run_off()
            except Busy:
                pass
        return real()
    monkeypatch.setattr(models, "_docker_pull", off_first)
    send(world, "POST", "/api/ask/model/pull", {"which": "sorting"})
    idle(world)
    install = read_install(world.state)
    assert not (install.ask.on is False and world.compose_runs), "the one-shot ran after Ask was off"


def test_3_a_download_is_busy_while_ask_turns_off(world, monkeypatch):
    ask_on(world)
    claim = world.deps.runs.take("models")
    change_install(world.deps, claim, lambda i: replace(i, ask=replace(i.ask, ollama="docker")))
    claim.end()
    gate = threading.Event()
    there = held(world, monkeypatch, "stop_service", gate)
    monkeypatch.setattr(world.client.app.state.models, "on", lambda: True)
    assert send(world, "POST", "/api/ask/off").status_code == 202
    assert there.wait(20)
    r = send(world, "POST", "/api/ask/model/pull", {"which": "sorting"})
    assert (r.status_code, r.json()) == (409, busy("ask"))
    gate.set()
    idle(world)
    assert world.compose_runs == []


def test_4_turn_off_clicked_again_and_again_runs_one_off(world, monkeypatch):
    ask_on(world)
    gate = threading.Event()
    there = held(world, monkeypatch, "stop_service", gate)
    a = world.client.app.state.ask
    started = []
    real_thread = threading.Thread

    def counted(*args, **kw):
        if kw.get("name", "").startswith("ask"):
            started.append(kw["name"])
        return real_thread(*args, **kw)
    monkeypatch.setattr("steward_manager.ask.threading.Thread", counted)
    assert send(world, "POST", "/api/ask/off").status_code == 202
    assert there.wait(20)
    for _ in range(5):
        r = send(world, "POST", "/api/ask/off")
        assert r.status_code == 202
        assert a.progress()["phase"] == "turning_off"
    gate.set()
    idle(world)
    assert started == ["ask-off"]
    assert world.calls.count("up") == 1 and read_install(world.state).ask.on is False


def test_4_a_turn_on_stopped_by_off_hands_over_and_nothing_runs_while_the_record_says_off(world, monkeypatch):
    """Off asked for while the turn-on waits for Steward, after compose started the gateway: the off run finishes
    the off, under the same claim, and the gateway is stopped with the record off."""
    gate = threading.Event()
    there = threading.Event()
    real_health = world.docker.exec_hook

    def hook(cid, cmd):
        if cmd is ExecCmd.HEALTH and not gate.is_set():
            there.set()
            assert gate.wait(20)
        return real_health(cid, cmd) if real_health else None
    world.docker.exec_hook = hook
    a = world.client.app.state.ask
    assert send(world, "POST", "/api/ask/on").status_code == 202
    assert there.wait(20)
    assert world.gateway()["State"] == "running" and read_install(world.state).ask.on is True
    assert send(world, "POST", "/api/ask/off").status_code == 202
    assert send(world, "POST", "/api/phone/on").json() == busy("ask")      # the claim isn't let go between the two
    gate.set()
    idle(world)
    install = read_install(world.state)
    assert install.ask.on is False and world.gateway()["State"] != "running"
    assert a.progress()["phase"] == "off" and a.progress()["error"] is None


def test_4_off_during_the_first_download_leaves_nothing_on(world, monkeypatch):
    gate = threading.Event()
    there = held(world, monkeypatch, "pull", gate)
    assert send(world, "POST", "/api/ask/on").status_code == 202
    assert there.wait(20)
    assert send(world, "POST", "/api/ask/off").status_code == 202
    gate.set()
    idle(world)
    install = read_install(world.state)
    assert install.ask is None or install.ask.on is False
    assert world.gateway() is None or world.gateway()["State"] != "running"


def test_5_two_codes_asked_for_at_once_show_the_one_the_gateway_takes(world):
    paired_waiting = (0, json.dumps({"key": True, "paired": False, "pair_waiting": True}) + "\n")
    ask_on(world)
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = paired_waiting
    a = world.client.app.state.ask
    codes = iter(["AAA-AAA", "BBB-BBB"])
    made: list[str] = []
    first_in = threading.Event()
    second_stored = threading.Event()
    lock = threading.Lock()

    def hook(cid, cmd):
        if cmd is not ExecCmd.GW_PAIR:
            return None
        with lock:
            code = next(codes)
            made.append(code)
        if code == "AAA-AAA":
            first_in.set()
            second_stored.wait(0.5)    # the second asks, and is kept, while the first is still in the gateway
        return (0, json.dumps({"code": code, "minutes": 10}) + "\n")
    world.docker.exec_hook = hook
    t1 = threading.Thread(target=a.new_code)
    t1.start()
    assert first_in.wait(20)
    t2 = threading.Thread(target=lambda: (a.new_code(), second_stored.set()))
    t2.start()
    t1.join(20)
    t2.join(20)
    assert a.progress()["code"] == made[-1]


def test_6_phone_access_and_ask_started_together_one_waits(world, monkeypatch):
    gate = threading.Event()
    there = held(world, monkeypatch, "pull", gate)
    assert send(world, "POST", "/api/ask/on").status_code == 202
    assert there.wait(20)
    r = send(world, "POST", "/api/phone/on")
    assert (r.status_code, r.json()) == (409, busy("ask"))
    gate.set()
    idle(world)
    install = read_install(world.state)
    assert install.phone is None and install.ask.on is True


def test_6_ask_waits_while_phone_access_turns_on(world, monkeypatch):
    gate = threading.Event()
    there = held(world, monkeypatch, "pull", gate)
    assert send(world, "POST", "/api/phone/on").status_code == 202
    assert there.wait(20)
    r = send(world, "POST", "/api/ask/on")
    assert (r.status_code, r.json()) == (409, busy("phone"))
    # Off, while the turn-on is held at its download with the claim: that run turns phone access off itself.
    r = send(world, "POST", "/api/phone/off")
    assert (r.status_code, r.json()) == (202, {})
    gate.set()
    phone = world.client.app.state.phone
    wait_until(lambda: not phone.running, "phone access to settle")
    install = read_install(world.state)
    assert install.ask is None and install.phone is None and phone.progress()["phase"] == "off"


# A run that waits on a person holds no claim while it waits

def signing_in(w: AskWorld) -> None:
    """Phone access turned on, and waiting at Tailscale's sign-in for a person."""
    w.docker.ts_status = [tailscale_status("NeedsLogin")]
    w.ts_logs = "To authenticate, visit:\n\n\thttps://login.tailscale.com/a/abc123def456\n"
    assert send(w, "POST", "/api/phone/on").status_code == 202
    wait_until(lambda: w.client.app.state.phone.progress()["phase"] == "sign_in", "the sign-in")


def test_phone_access_waiting_at_sign_in_holds_no_claim(world):
    signing_in(world)
    wait_until(lambda: world.deps.runs.who() is None, "the claim to be let go")
    assert send(world, "POST", "/api/stop").status_code == 202           # Stop, as in 3b and 5
    wait_until(lambda: world.deps.runs.who() is None, "Stop to finish")
    for who in ("update", "restore"):                                      # an update or a restore can start
        with world.deps.runs.take(who):
            pass
    assert world.client.app.state.phone.running
    send(world, "POST", "/api/phone/off")
    wait_until(lambda: not world.client.app.state.phone.running, "phone access to go off")


def test_phone_access_waiting_at_its_settings_holds_no_claim(world):
    world.docker.ts_status = [tailscale_status(magic_dns=False)]
    assert send(world, "POST", "/api/phone/on").status_code == 202
    wait_until(lambda: world.client.app.state.phone.progress()["phase"] == "settings", "the settings")
    wait_until(lambda: world.deps.runs.who() is None, "the claim to be let go")
    assert send(world, "POST", "/api/ask/on").status_code == 202
    idle_ask = world.client.app.state.ask
    wait_until(lambda: not idle_ask.running, "Ask to turn on")
    assert read_install(world.state).ask.on is True
    send(world, "POST", "/api/phone/off")
    wait_until(lambda: not world.client.app.state.phone.running, "phone access to go off")


def test_a_phone_run_that_resumes_after_another_run_changed_the_record_writes_on_top_of_it(world):
    signing_in(world)
    wait_until(lambda: world.deps.runs.who() is None, "the claim to be let go")
    with world.deps.runs.take("backups") as claim:              # another run changes the record meanwhile
        change_install(world.deps, claim, lambda i: replace(i, verified_at="2026-11-26T08:00:00Z",
                                                            others={**i.others, "proxy": "sha256:" + "b" * 64}))
    world.docker.ts_status = [tailscale_status()]               # the person signs in
    phone = world.client.app.state.phone
    wait_until(lambda: not phone.running, "phone access to finish")
    install = read_install(world.state)
    assert install.phone.address == "https://steward.tail1234.ts.net"
    assert install.verified_at == "2026-11-26T08:00:00Z" and install.others["proxy"] == "sha256:" + "b" * 64


def test_a_phone_run_that_cant_take_the_claim_back_waits_says_so_and_writes_nothing(world):
    signing_in(world)
    wait_until(lambda: world.deps.runs.who() is None, "the claim to be let go")
    phone = world.client.app.state.phone
    claim = world.deps.runs.take("update")
    try:
        before = world.state_text()
        world.docker.ts_status = [tailscale_status()]           # signed in while an update holds the claim
        wait_until(lambda: phone.progress()["phase"] == "waiting", "phone access to wait")
        assert phone.progress()["busy"] == "update"
        r = send(world, "POST", "/api/phone/off")             # its off needs the claim too
        assert (r.status_code, r.json()) == (409, busy("update"))
        assert world.state_text() == before and phone.running
    finally:
        claim.end()
    wait_until(lambda: not phone.running, "phone access to finish")
    assert read_install(world.state).phone.address == "https://steward.tail1234.ts.net"


def test_a_phone_run_signed_in_while_a_restore_waits_to_be_finished_says_unfinished_not_busy(world):
    signing_in(world)
    wait_until(lambda: world.deps.runs.who() is None, "the claim to be let go")
    phone = world.client.app.state.phone
    _cut_restore(world)
    world.docker.ts_status = [tailscale_status()]
    wait_until(lambda: phone.progress()["phase"] == "waiting", "phone access to wait")
    assert (phone.progress()["busy"], phone.progress()["unfinished"]) == (None, "restore")
    r = send(world, "POST", "/api/phone/off")
    assert (r.status_code, r.json()) == (409, unfinished("restore"))
    from steward_manager.restore_flow import RESTORE_FILE
    (world.state / RESTORE_FILE).unlink()                      # finished
    wait_until(lambda: not phone.running, "phone access to finish")


def test_turning_phone_access_off_while_it_waits_for_a_sign_in_turns_it_off(world):
    signing_in(world)
    wait_until(lambda: world.deps.runs.who() is None, "the claim to be let go")
    assert send(world, "POST", "/api/phone/off").status_code == 202
    phone = world.client.app.state.phone
    wait_until(lambda: not phone.running, "phone access to go off")
    assert read_install(world.state).phone is None and phone.progress()["phase"] == "off"
    assert phone.progress()["error"] is None and world.deps.runs.who() is None


def test_ask_holds_no_claim_while_it_waits_for_a_key_or_a_pairing_code(world):
    """Ask's turn-on ends once the gateway answers: the key and the code are typed later, under no claim."""
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, json.dumps({"key": False, "paired": False}) + "\n")
    assert send(world, "POST", "/api/ask/on").status_code == 202
    idle(world)
    assert world.client.app.state.ask.progress()["phase"] == "key" and world.deps.runs.who() is None
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, json.dumps(
        {"key": True, "paired": False, "pair_waiting": False}) + "\n")
    assert world.client.app.state.ask.progress()["phase"] == "pair" and world.deps.runs.who() is None
    assert send(world, "POST", "/api/stop").status_code == 202


# The busy answer names the run that holds the claim

@pytest.mark.parametrize("who", ["start", "adopt", "backups", "update", "restore", "phone", "ask", "models"])
def test_the_busy_answer_names_the_run_that_holds_the_claim(world, who):
    with world.deps.runs.take(who):
        r = send(world, "POST", "/api/phone/on")
        assert (r.status_code, r.json()) == (409, busy(who))
        assert world.client.get("/api/busy").json() == {"who": who, "unfinished": None}
    assert world.client.get("/api/busy").json() == {"who": None, "unfinished": None}


# An update or a restore a window was closed in blocks every change until it is finished

def _stuck_update(w: AskWorld) -> None:
    from steward_manager.update import Journal, write_journal
    write_journal(w.state, Journal(from_tag="v0.2.0", to_tag="v0.3.0", from_digests={}, to_digests={},
                                   manager_digest="", services=[], backup_stamp=None, kept=None, before=None,
                                   phase="stuck", error="no_answer"))


def _cut_restore(w: AskWorld) -> None:
    from steward_manager.restore_flow import RESTORE_FILE
    (w.state / RESTORE_FILE).write_text(json.dumps(
        {"kind": "stamp", "id": "20261120-030000", "phase": "restoring", "kept": None}))


# Its own way out: the update's resume, or the restore's (a new restore finishes the one cut off first), and Stop.
OWN_WAY_OUT = {"update": {("POST", "/api/update/resume"), ("POST", "/api/stop")},
               "restore": {("POST", "/api/restore"), ("POST", "/api/restore/resume"), ("POST", "/api/stop")}}


@pytest.mark.parametrize("left", ["update", "restore"])
@pytest.mark.parametrize("route", sorted(STARTS_A_RUN))
def test_an_unfinished_update_or_restore_refuses_every_other_change_as_unfinished(world, route, left):
    ask_on(world)
    world.docker.add_sidecar()
    world.docker.ts_status = [tailscale_status()]
    (_stuck_update if left == "update" else _cut_restore)(world)
    if route in OWN_WAY_OUT[left]:
        return                                   # the test below
    before = (world.compose.calls[:], world.docker.stopped[:], world.docker.started[:], world.docker.created[:])
    r = send(world, *route, STARTS_A_RUN[route])
    assert (r.status_code, r.json()) == (409, unfinished(left)), route
    assert (world.compose.calls, world.docker.stopped, world.docker.started, world.docker.created) == before
    assert world.client.get("/api/busy").json() == {"who": None, "unfinished": left}


@pytest.mark.parametrize(("left", "route"), sorted((left, r) for left, routes in OWN_WAY_OUT.items() for r in routes))
def test_an_unfinished_update_or_restore_leaves_its_own_resume_and_stop_open(world, left, route):
    ask_on(world)
    if left == "restore":
        restore_answers(world)                  # a Steward that can restore, so a new restore runs here
    (_stuck_update if left == "update" else _cut_restore)(world)
    state = world.client.app.state
    r = send(world, *route, STARTS_A_RUN[route])
    assert (r.status_code, r.json()) == (202, {}), route
    wait_until(lambda: world.deps.runs.who() is None and not state.updater.progress()["running"]
               and not state.restorer.busy, f"{route} to finish")


def test_stop_stops_steward_while_an_update_waits_to_be_finished(world):
    ask_on(world)
    _stuck_update(world)
    assert send(world, "POST", "/api/stop").status_code == 202
    assert world.compose.calls[-1] == "stop" and world.deps.runs.who() is None


# No write uses a record read before the claim

def _meddle(w: AskWorld, field: str):
    """A change to one field of the record made while a run is mid-way, as no run would make it: a write that keeps
    a record read earlier loses it."""
    def change() -> None:
        install = read_install(w.state)
        if field == "verified_at":
            write_install(w.state, replace(install, verified_at="2026-11-26T08:00:00Z"))
        elif field == "others":
            write_install(w.state, replace(install, others={**install.others, "proxy": "sha256:" + "b" * 64}))
    return change


@pytest.mark.parametrize("run", ["ask_on", "ask_off", "where", "backups", "phone_on"])
@pytest.mark.parametrize("field", ["verified_at", "others"])
def test_no_run_writes_back_a_record_it_read_before(world, monkeypatch, run, field):
    if run in ("ask_off", "where"):
        ask_on(world)
    meddle = _meddle(world, field)
    gate, at = threading.Event(), {"ask_on": "pull", "ask_off": "stop_service", "where": "pull",
                                   "backups": "prove", "phone_on": "pull"}[run]
    there = held(world, monkeypatch, at, gate)
    if run == "phone_on":
        world.docker.add_sidecar()
        world.docker.ts_status = [tailscale_status()]
    path, body = {"ask_on": ("/api/ask/on", None), "ask_off": ("/api/ask/off", None),
                  "where": ("/api/ask/model/where", {"where": "docker"}),
                  "backups": ("/api/backups/folder", {"path": "/home/alex/Steward backups"}),
                  "phone_on": ("/api/phone/on", None)}[run]
    method = "PUT" if run == "backups" else "POST"
    result = {}
    t = threading.Thread(target=lambda: result.update(r=send(world, method, path, body)))
    t.start()
    assert there.wait(20)
    meddle()
    gate.set()
    t.join(20)
    idle(world)
    install = read_install(world.state)
    if field == "verified_at":
        assert install.verified_at == "2026-11-26T08:00:00Z", run
    else:
        assert install.others.get("proxy") == "sha256:" + "b" * 64, run


def test_only_the_claims_helper_and_a_first_start_write_the_record():
    """write_install is called in runs.py's helper, and in start.py for the first record, when there is none to
    read; nowhere else in the manager."""
    import ast
    from pathlib import Path

    root = Path(runs_module.__file__).parent
    callers = set()
    for f in root.glob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else None
                if name == "write_install":
                    callers.add(f.name)
    assert callers == {"runs.py", "start.py"}


# The restore folder rides every write of the project

def test_every_project_write_carries_the_restore_folder(world):
    folder = "/home/alex/Old backups"
    install = read_install(world.state)
    write_install(world.state, replace(install, restore_from=folder))
    bind = {"type": "bind", "source": folder, "target": "/restore-from", "read_only": True}

    def volumes() -> list[dict]:
        over = read_override(world.state / "steward" / "compose.manager.yml")      # phone access is on in this world
        return over["services"]["steward"].get("volumes", [])

    r = send(world, "PUT", "/api/backups/folder", {"path": "/home/alex/Steward backups"})     # an override write
    assert r.status_code == 200 and bind in volumes() and len(volumes()) == 2
    ask_on(world)                                                                              # a whole write
    assert bind in volumes()
    world.docker.add_sidecar()
    world.docker.ts_status = [tailscale_status()]
    assert send(world, "POST", "/api/phone/on").status_code == 202                            # phone access on
    idle(world)
    assert bind in volumes()
    assert send(world, "POST", "/api/ask/off").status_code == 202                             # Ask off
    idle(world)
    assert bind in volumes() and read_install(world.state).restore_from == folder
