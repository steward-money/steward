"""The setup window's server for the e2e run: the real manager app (src/steward_manager) over web/dist-manager, with
Docker, ghcr.io, compose and cosign replaced by tests/manager_fakes.py. Nothing here reaches a real Docker daemon, a
registry or the network. Run by playwright.config.ts with PYTHONPATH=../src:../tests, on 127.0.0.1 only.

Five routes exist only here: POST /_e2e/scenario, which puts the fakes in the world a test wants, POST /_e2e/phone,
which scripts what the Tailscale sidecar says next, and POST /_e2e/ask, which scripts what the gateway says next (the
name check done, the key refused, Steward paired, a download at 45%, Ollama's image held part way), POST
/_e2e/restore, which scripts what Steward says of a restore on a new computer (none, waiting, done, failed), and POST
/_e2e/window, which closes the window as its idle exit does: every later request but these routes ends without an
answer, as one to a server that has exited does. None is ever part of the product."""
import json
import os
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import uvicorn
from fastapi import Response
from uvicorn.protocols.http.h11_impl import H11Protocol
from pydantic import BaseModel

from manager_fakes import (BACKUPS_ANSWER, GIB, PULL_ID, TAILSCALE_LOG, TAILSCALE_ID, UpdateWorld, password_answers,
                           restore_answers, restore_new_answers, tailscale_status)
from steward_manager import adopt, restore_new
from steward_manager.engine import WINDOW_LABEL, ExecCmd
from steward_manager import phone as phone_module
from steward_manager.phone import Phone
from steward_manager.project import MODELS, read_install
from steward_manager.server import create_app
from steward_manager.start import Progress
from steward_manager.verify import NotSigned

LINK = json.dumps({"link": "http://localhost:8420/setup#" + "Kq7" + "t" * 40, "zone_set": True}) + "\n"
E2E_TOKEN = "e2e-" + "x" * 39            # 43 characters, as the manager's own are; manager.spec.ts has the same
PORT = int(os.environ["STEWARD_E2E_PORT"])
DIST = Path(__file__).resolve().parents[1] / "dist-manager"
PHONE_POLL_S = 0.2                        # how often a phone run asks the sidecar (the product asks every 2 s)
SLOW_UP_S = 3.0                           # how long `compose up` takes in the slow_start scenario

SCENARIOS = ("fresh", "own", "own_offline", "own_other_release", "refused", "offline", "not_signed", "slow_start",
             "own_with_update", "update_fails", "adopted_old", "backups", "restore_refused", "adoptable", "adopt_several",
             "adopted_new", "reset", "phone_off", "phone_signing_in", "phone_https_off", "phone_on", "phone_renamed", "ask_off", "ask_low_memory",
             "ask_name_check", "ask_key", "ask_pair", "ask_on", "ask_kept", "ask_card", "ask_app", "ask_linux",
             "ask_adopted", "restore_new", "restore_new_failed", "restore_new_stopped", "restore_new_halted",
             "restore_new_stuck", "desktop", "no_token", "stale_token", "closed", "start_command_prompt", "start_disk_full",
             "start_unchecked", "phone_name_taken", "phone_expiry", "ask_low_memory_windows", "ask_billing",
             "update_replaced", "update_kept")
PHONE_SCENARIOS = tuple(n for n in SCENARIOS if n.startswith("phone_"))
ASK_SCENARIOS = tuple(n for n in SCENARIOS if n.startswith("ask_"))
RESTORE_STATES = ("none", "waiting", "done", "failed")
RESTORE_FOLDER = "/home/alex/backups"       # the folder the restore_new_failed and _stopped scenarios have bound
WINDOW_SAYS = ("close",)
SAYS = ("healthy", "key_refused", "paired", "code_gone", "ollama_app", "pull_45", "pull_done", "pull_stopped",
        "ollama_held", "ollama_go")
CARD = (0, b"NVIDIA GeForce RTX 3060, 12288\n", b"")      # the probe's nvidia-smi on a card with 12 GB
CODE = '{"code": "K7M-4QX", "minutes": 10}\n'
PULL_LOG = "pulling 6f3a1b2c: 45% |#####     | 3.0 GB/6.6 GB 51 MB/s 1m10s\n".encode()
WINDOWS = {"KernelVersion": "6.6.87.2-microsoft-standard-WSL2", "OperatingSystem": "Docker Desktop"}
TAILNET = "tail0e2e.ts.net"                # the e2e tailnet; pytest's is tail1234.ts.net
TAG = "v0.2.0"
EXPIRES = "2027-05-20T08:00:00Z"           # the day Tailscale signs the sidecar out in the phone_expiry scenario
STALE = "e2e-" + "y" * 39                  # a code from an earlier start: not the one the page has
WINDOW_ID = "1" * 64                       # the setup window's own container in update_replaced
DOCUMENTS = "C:\\Users\\alex\\Documents"
OWN_HOSTNAME = os.environ.get("HOSTNAME")
OPEN = {"closed": False}                   # whether the window has closed itself (POST /_e2e/window)
NEW_VERSION = "0.3.0"


class Scenario(BaseModel):
    name: str


class PhoneStatus(BaseModel):
    status: str


class Say(BaseModel):
    say: str


class WindowSays(BaseModel):
    say: str


class RestoreSays(BaseModel):
    state: str


class E2EProtocol(H11Protocol):
    """uvicorn's own HTTP protocol, except that once the window has closed it ends every connection that isn't one of
    these routes, without an answer: a page then sees what it sees when the window has exited (a failed request)."""

    def data_received(self, data: bytes) -> None:
        if OPEN["closed"] and b" /_e2e/" not in data[:64]:
            self.transport.close()
            return
        super().data_received(data)


def gateway_state() -> dict:
    """What the scripted gateway holds: a key, a pairing (and whether one waits), whether the next check of the key is
    refused, what Ollama's own app answers, which models Ollama has, a download into the app, and a hold on Ollama's
    image download (ollama_held, until ollama_go)."""
    return {"key": False, "paired": False, "waiting": False, "refuse": False, "billing": False, "app": None,
            "have": {"sorting": False, "scans": False}, "pull": None, "hold": None}


def sidecar_says(status: str) -> str:
    """`tailscale status --json` for the next status a test scripts: running (signed in, HTTPS certificates still off),
    https_on (everything on, the name steward), renamed (everything on, under the name house), numbered (the name
    steward-1, as when an old computer still holds steward), expiring (https_on, and the key's sign-out day is set)."""
    if status == "running":
        return tailscale_status("Running", name=f"steward.{TAILNET}", https=False)
    if status == "numbered":
        return tailscale_status("Running", name=f"steward-1.{TAILNET}")
    if status == "expiring":
        return tailscale_status("Running", name=f"steward.{TAILNET}", key_expiry=EXPIRES)
    return tailscale_status("Running", name=f"{'house' if status == 'renamed' else 'steward'}.{TAILNET}")


def backups_answer(now: datetime) -> dict:
    """Steward's list of copies as of `now`: two nightly runs, the newest made last night whatever the hour the test runs
    at (02:00 today, or 22:00 yesterday before 02:00), and one kept set, so the window's words don't depend on the date."""
    newest = now.replace(hour=2, minute=0, second=0, microsecond=0)
    if newest > now:
        newest = (now - timedelta(days=1)).replace(hour=22, minute=0, second=0, microsecond=0)
    older = newest - timedelta(days=2)
    kept = newest - timedelta(days=3)
    stamp = lambda d: d.strftime("%Y%m%d-%H%M%S")      # noqa: E731
    return {**BACKUPS_ANSWER,
            "runs": [{"stamp": stamp(newest), "made_at": newest.isoformat(), "files": 2},
                     {"stamp": stamp(older), "made_at": older.isoformat(), "files": 2}],
            "kept": [{"id": stamp(kept), "made_at": kept.isoformat(), "restored": "stamp:" + stamp(older)}]}


def build() -> tuple:
    phone_module.POLL_S = PHONE_POLL_S
    root = tempfile.mkdtemp(prefix="steward-manager-e2e-")
    world = UpdateWorld(root)             # its install is cleared by reset(); the update scenarios put it back
    world.deps.dist_dir = DIST
    world.deps.token = E2E_TOKEN
    # A pull of the size the fake registry names for amd64 (190,003,500 bytes), so Downloaded matches the overview.
    layers = {"l1": 150_000_000, "l2": 40_003_500}
    world.docker.pull_lines = [
        {"status": "Pulling from steward-money/steward", "id": "v0.2.0"},
        {"status": "Downloading", "id": "l1", "progressDetail": {"current": 50_000_000, "total": layers["l1"]}},
        {"status": "Downloading", "id": "l2", "progressDetail": {"current": 10_000_000, "total": layers["l2"]}},
        {"status": "Downloading", "id": "l1", "progressDetail": {"current": layers["l1"], "total": layers["l1"]}},
        {"status": "Downloading", "id": "l2", "progressDetail": {"current": layers["l2"], "total": layers["l2"]}},
        {"status": "Pull complete", "id": "l1"},
        {"status": "Pull complete", "id": "l2"},
        {"status": "Digest: sha256:" + "a" * 64},
    ]
    world.registry.tags["steward-gateway"] = ["0.2.0", "0.3.0"]      # the gateway of 0.2.0, to download and check
    gw = gateway_state()
    # What this computer's Steward says of a restore on a new computer; `resume` is how its `restore --resume` ends in a
    # runner, for a restore its start left half done ("finishes" or "refuses").
    rn = {"state": "none", "refused": None, "people": False, "resume": None}
    app = create_app(world.deps)
    app.state.updater.__init__(world.deps, sleep=world.sleep, monotonic=world.clock)   # a new Steward that never answers waits on the fake clock
    real_steward_up = world.steward_up
    real_pull = world.deps.engine.pull
    real_verify = world.deps.verify
    pulls = list(world.docker.pull_lines)

    def held_pull(repo: str, digest: str, on_progress) -> None:
        """Docker's pull; Ollama's image, while ollama_held, says a third of its size and waits for ollama_go."""
        hold = gw["hold"]
        if hold is not None and repo.startswith("ollama/"):
            on_progress(400_000_000, 1_200_000_000)
            hold.wait(30)
        real_pull(repo, digest, on_progress)

    world.deps.engine.pull = held_pull

    def steward_up_with_sidecar(profiles=()) -> None:
        """Compose's `up`: with phone access on in the record, the Tailscale sidecar runs beside Steward."""
        real_steward_up(profiles)
        install = read_install(world.state)
        if install is not None and install.phone is not None:
            sidecar = next((c for c in world.docker.containers if c["Id"] == TAILSCALE_ID), None)
            if sidecar is None:
                world.docker.add_sidecar(log=TAILSCALE_LOG)
            else:
                sidecar["State"] = "running"

    world.steward_up = steward_up_with_sidecar
    starter = app.state.starter
    real_up = world.compose.up
    state = Path(world.state)
    kernel = dict(world.docker.info)

    def guard():
        """The window's guard of the code, built by the first request (and here for the first scenario)."""
        if app.middleware_stack is None:
            app.middleware_stack = app.build_middleware_stack()
        return app.middleware_stack

    def reset() -> None:
        """A computer with nothing of Steward's on it, ghcr.io reachable, the release signed, `up` quick."""
        # A phone or Ask run the last test left waiting (on Tailscale, or on Steward) is stopped and ends before the
        # world changes under it: it would otherwise go on into the next test's world.
        for run in (app.state.phone, app.state.ask):
            run._stop.set()
        deadline = time.monotonic() + 15
        while (app.state.phone.running or app.state.ask.running) and time.monotonic() < deadline:
            time.sleep(0.02)
        world.docker.containers.clear()
        world.docker.volumes.clear()
        world.docker.images.clear()
        world.offline = False
        world.verify_ok = True
        world.deps.release_tag = TAG
        world.exec_answers.clear()
        world.docker.exec_hook = world.docker.run_hook = None      # the update scenarios hook them
        world.docker.pull_lines = list(pulls)                  # a start_disk_full pull ended in Docker's own error
        world.deps.verify = real_verify                        # start_unchecked's check could not be made
        OPEN["closed"] = False
        guard().token = E2E_TOKEN                              # stale_token's window has another code
        if OWN_HOSTNAME is None:                               # update_replaced's window finds itself by its HOSTNAME
            os.environ.pop("HOSTNAME", None)
        else:
            os.environ["HOSTNAME"] = OWN_HOSTNAME
        world.docker.info.update(kernel)                       # a Linux computer, unless a scenario says Windows
        world.deps.host_documents = world.deps.documents_raw = None
        world.new_steward_healthy = True
        rn.update(state="none", refused=None, people=False, resume=None)
        for tags in world.registry.tags.values():
            if NEW_VERSION in tags:
                tags.remove(NEW_VERSION)       # nothing newer is out until a scenario offers it
        world.docker.archive = b""
        world.exec_answers[ExecCmd.SETUP_LINK] = (0, LINK)       # Steward makes its first-account link
        world.compose.up = real_up
        for f in state.glob("**/*"):
            if f.is_file():
                f.unlink()
        starter._progress = Progress()
        world.deps.runs.__init__()                  # no run holds the install's claim: one left from the last test writes nothing
        world.deps.__post_init__()                  # and an update or a restore left unfinished blocks it again
        app.state.checker.__init__(world.deps)      # no kept check, hints or answer
        app.state.ask.__init__(world.deps)         # no key note, no pairing code held, no failed run
        app.state.models.__init__(world.deps, app.state.ask, app.state.checker)
        app.state.checker.set_ask(app.state.models.ask_view)
        app.state.update_check.__init__(world.deps)
        app.state.updater.__init__(world.deps, sleep=world.sleep, monotonic=world.clock)
        app.state.restorer.__init__(world.deps, sleep=world.sleep, monotonic=world.clock)
        app.state.phone.__init__(world.deps)       # real seconds between its asks, so a test can look at each state
        world.docker.ts_status = []
        world.docker.probe_answer = (0, b"", b"")            # no graphics card seen, unless a scenario has one
        if gw["hold"] is not None:
            gw["hold"].set()                                 # a change of where left held lets go
        gw.update(gateway_state())

    def gateway_answers(cmd: ExecCmd):
        """The gateway's answer to one of its commands from what is scripted now; None for a command that isn't its."""
        if cmd is ExecCmd.GW_STATUS:
            return 0, json.dumps({"key": gw["key"], "paired": gw["paired"], "pair_waiting": gw["waiting"],
                                  "ollama": {"where": "docker", "answering": False, "models": gw["have"]}}) + "\n"
        if cmd is ExecCmd.GW_SET_KEY:
            gw["key"] = True
            return 0, ""
        if cmd is ExecCmd.GW_CHECK:
            if gw["billing"]:
                return 1, '{"ok": false, "why": "billing"}\n'
            return (1, '{"ok": false, "why": "refused"}\n') if gw["refuse"] else (0, '{"ok": true}\n')
        if cmd is ExecCmd.GW_REMOVE_KEY:
            had, gw["key"], gw["paired"] = gw["key"], False, False
            return 0, json.dumps({"removed": had}) + "\n"
        if cmd is ExecCmd.GW_PAIR:
            gw["waiting"] = True
            return 0, CODE
        if cmd is ExecCmd.GW_OLLAMA_APP:
            return 0, json.dumps(gw["app"] or {"answering": False, "version": None}) + "\n"
        if cmd in (ExecCmd.GW_PULL_SORTING, ExecCmd.GW_PULL_SCANS):
            which = "sorting" if cmd is ExecCmd.GW_PULL_SORTING else "scans"
            gw["pull"] = gw["pull"] or {"which": which, "state": "pulling", "done_bytes": 0, "total_bytes": 0}
            return 0, '{"ok": true, "why": null}\n'
        if cmd is ExecCmd.GW_PULL_STATUS:
            return 0, json.dumps(gw["pull"] or {"state": "none"}) + "\n"
        return None

    def restore_new_status() -> tuple:
        """`steward restore-new-status --json`: a fresh install with nobody in it; with a folder bound, the two runs of
        the day's backups (the newest made last night, whatever the hour), and the restore as /_e2e/restore says."""
        install = read_install(world.state)
        bound = install is not None and install.restore_from is not None
        newest = backups_answer(datetime.now().astimezone())["runs"][0]["made_at"] if bound else None
        # A start that kept the restore stopped at a swap's journal: that is what `restore --resume` finishes.
        journal = rn["state"] == "failed" and rn["refused"] in ("stuck", "unfinished")
        return 0, json.dumps({"people": rn["people"], "state": rn["state"], "refused": rn["refused"], "folder": bound,
                              "runs": 2 if bound else 0, "newest": newest, "journal": journal}) + "\n"

    def exec_hook(container_id: str, cmd: ExecCmd):
        if cmd is ExecCmd.RESTORE_NEW_STATUS:
            return restore_new_status()
        return gateway_answers(cmd) or world._exec_answer(container_id, cmd)

    def restore_run_hook(runner_id: str, cmd: ExecCmd, body: dict):
        """A runner beside the stopped Steward of a restore left half done: where the restore stands, and `steward
        restore --resume`, which finishes the move (Steward's next start then ends the restore) or refuses."""
        if cmd is ExecCmd.RESTORE_NEW_STATUS:
            return restore_new_status()
        if cmd is ExecCmd.RESTORE_RESUME and rn["resume"] == "refuses":
            return 1, json.dumps({"refused": "interrupted", "message": "A restore of your books didn't finish, and its "
                                  "notes in /data/.restoring can't be read."}) + "\n"
        if cmd is ExecCmd.RESTORE_RESUME and rn["resume"] == "finishes":
            rn.update(state="done", refused=None)
            return 0, json.dumps({"restored": "stamp:20261120-030000", "kept": "20261128-101500", "books": 2,
                                  "files": 1, "files_missing": 0}) + "\n"
        return world._run_answer(runner_id, cmd, body)

    def where() -> str | None:
        install = read_install(world.state)
        return install.ask.ollama if install is not None and install.ask is not None and install.ask.on else None

    def pull_says(say: str) -> None:
        """A model download as the window reads it: the one-shot's log in Docker, the gateway's status for the app."""
        in_docker = where() == "docker"
        pull = next((c for c in world.docker.containers if c["Id"] == PULL_ID), None)
        if say == "pull_45":
            if in_docker:
                world.docker.add_pull(MODELS["sorting"], PULL_LOG)
            else:
                gw["pull"] = {"which": "sorting", "state": "pulling", "done_bytes": 2_970_000_000, "total_bytes": 6_600_000_000}
        elif say == "pull_done":
            gw["have"]["sorting"], gw["pull"] = True, None
            if pull is not None:
                world.docker.containers.remove(pull)
        elif in_docker:                     # pull_stopped: the one-shot is gone and the model isn't there
            if pull is not None:
                world.docker.containers.remove(pull)
        else:
            gw["pull"] = {"which": "sorting", "state": "stopped", "done_bytes": 2_970_000_000, "total_bytes": 6_600_000_000}

    def slow_up() -> None:
        time.sleep(SLOW_UP_S)
        real_up()

    def ask_world(name: str) -> None:
        """The manager's own install of 0.2.0 on a computer where Ask is at the step the name says, the gateway
        scripted by `gw` (and /_e2e/ask). Docker Desktop on Windows for ask_app; an NVIDIA card for ask_card."""
        if name == "ask_adopted":
            world.hand_install()          # run by hand from compose.yml: its gateway is its own files'
            world.docker.containers[-1]["Mounts"] = [{"Type": "bind", "Source": "/home/alex/steward/deploy/data", "Destination": "/data"}]
            world.docker.exec_hook, world.docker.run_hook = world._exec_answer, world._run_answer
            restore_answers(world)
            adopt.adopt(world.deps, "steward-steward-1")
            return
        world.docker.exec_hook, world.docker.run_hook = exec_hook, world._run_answer
        world.install_own()
        if name in ("ask_low_memory", "ask_low_memory_windows"):
            world.docker.info["MemTotal"] = 4 * GIB
        if name in ("ask_app", "ask_low_memory_windows"):
            world.docker.info.update(WINDOWS)
        if name == "ask_billing":
            gw["billing"] = True
        if name == "ask_card":
            world.docker.probe_answer = CARD
        if name == "ask_off":
            return
        if name in ("ask_low_memory", "ask_low_memory_windows"):
            return
        gw.update(key=name in ("ask_pair", "ask_on", "ask_kept", "ask_card", "ask_app", "ask_linux"),
                  paired=name in ("ask_on", "ask_kept", "ask_card", "ask_app", "ask_linux"))
        world.ask_on(on=name != "ask_kept", ollama=None)
        if name == "ask_name_check":
            world.docker.add_gateway(health="starting")
        if name in ("ask_card", "ask_app", "ask_linux"):
            # A check made before Ask, as a window that has been through This computer has, then the one after it: the
            # first knows the card, and the second reads Ask's choices from it.
            app.state.checker.run(None, None)
            app.state.checker.run(None, None)

    @app.post("/_e2e/ask", status_code=204)
    def ask(body: Say) -> Response:
        if body.say not in SAYS:
            return Response(status_code=422)
        if body.say == "healthy":
            world.docker.add_gateway()
        elif body.say == "key_refused":
            gw["refuse"] = True
        elif body.say == "paired":
            gw.update(paired=True, waiting=False)
        elif body.say == "code_gone":
            gw["waiting"] = False
        elif body.say == "ollama_app":
            gw["app"] = {"answering": True, "version": "0.12.3"}
        elif body.say == "ollama_held":
            gw["hold"] = threading.Event()
        elif body.say == "ollama_go":
            if gw["hold"] is not None:
                gw["hold"].set()
            gw["hold"] = None
        else:
            pull_says(body.say)
        return Response(status_code=204)

    @app.post("/_e2e/window", status_code=204)
    def window_says(body: WindowSays) -> Response:
        """The window closes, as it does after 15 minutes with nothing going: nothing answers from here on, until a scenario."""
        if body.say not in WINDOW_SAYS:
            return Response(status_code=422)
        OPEN["closed"] = True
        return Response(status_code=204)

    @app.post("/_e2e/restore", status_code=204)
    def restore(body: RestoreSays) -> Response:
        """What Steward says of the restore from here on: none, waiting, done, or failed (the key was refused)."""
        if body.state not in RESTORE_STATES:
            return Response(status_code=422)
        rn.update(state=body.state, refused="wrong_key" if body.state == "failed" else None)
        return Response(status_code=204)

    @app.post("/_e2e/scenario", status_code=204)
    def scenario(body: Scenario) -> Response:
        if body.name not in SCENARIOS:
            return Response(status_code=422)
        reset()
        if body.name == "refused":
            world.hand_install()
        elif body.name == "offline":
            world.offline = True
        elif body.name == "not_signed":
            world.verify_ok = False
        elif body.name == "stale_token":
            guard().token = STALE
        elif body.name == "start_command_prompt":
            world.docker.info.update(WINDOWS)
            world.deps.documents_raw = "%USERPROFILE%\\Documents"      # the line pasted into Command Prompt
        elif body.name == "start_disk_full":
            world.docker.full_disk()
        elif body.name == "start_unchecked":
            def cut_off(image: str, digest: str, tag: str) -> None:
                world.offline = True                       # ghcr.io goes away while the signature is fetched
                raise NotSigned("cosign didn't finish checking the signature")
            world.deps.verify = cut_off
        elif body.name == "closed":
            starter.run()                 # the window of an install, open; POST /_e2e/window then closes it
            starter._progress = Progress()
        elif body.name == "slow_start":
            world.compose.up = slow_up
        elif body.name in ("own", "own_offline", "own_other_release"):
            starter.run()                 # a whole start on the fakes, then the window opens as on a second visit
            starter._progress = Progress()
            world.offline = body.name == "own_offline"
            if body.name == "own_other_release":
                world.deps.release_tag = "v0.2.1"      # the guide's newer line, pasted over the 0.2.0 install
        elif body.name in ("own_with_update", "update_fails", "update_kept", "update_replaced"):
            world.docker.exec_hook, world.docker.run_hook = world._exec_answer, world._run_answer
            world.install_own()
            world.new_steward_healthy = body.name != "update_fails"
            world.offer(NEW_VERSION)          # ghcr.io has 0.3.0, signed, and the check has found it
            if body.name == "update_replaced":
                # The update runs in a kept setup window, as Docker lists it and as the window finds itself, so it
                # makes its successor and steps aside. The others have no such window, so they keep this one.
                world.docker.add_container(WINDOW_ID, "ghcr.io/steward-money/steward-manager@sha256:" + "0" * 64,
                                           names=("steward-manager",), labels={WINDOW_LABEL: "1"})
                world.docker.named_ids = ["3" * 64]
                os.environ["HOSTNAME"] = WINDOW_ID[:12]
                world.deps.host_documents = DOCUMENTS
        elif body.name in ("backups", "restore_refused"):
            # Docker Desktop on Windows, Steward's image with the restore commands, and last night's copy to put back.
            world.docker.info.update(KernelVersion="6.6.87.2-microsoft-standard-WSL2", OperatingSystem="Docker Desktop")
            world.deps.host_documents = "C:\\Users\\alex\\Documents"
            world.docker.exec_hook, world.docker.run_hook = world._exec_answer, world._run_answer
            world.install_own()
            restore_answers(world)
            world.exec_answers[ExecCmd.BACKUPS] = (0, json.dumps(backups_answer(datetime.now().astimezone())) + "\n")
            if body.name == "restore_refused":
                world.exec_answers[ExecCmd.RESTORE_CHECK] = (1, '{"refused": "wrong_key"}\n')
        elif body.name in ("restore_new", "restore_new_failed", "restore_new_stopped", "restore_new_halted",
                           "restore_new_stuck"):
            # A fresh install of the window's own with nobody in it, on an image that takes a restore folder.
            world.docker.exec_hook, world.docker.run_hook = exec_hook, world._run_answer
            world.install_own()
            restore_new_answers(world)
            if body.name == "restore_new_failed":
                restore_new.use(world.deps, RESTORE_FOLDER)
                rn.update(state="failed", refused="wrong_key")
            if body.name == "restore_new_stopped":
                # The folder bound, then Steward down: a drive unplugged or the folder moved, so Docker refuses the bind.
                restore_new.use(world.deps, RESTORE_FOLDER)
                world._steward_stopped()
            if body.name in ("restore_new_halted", "restore_new_stuck"):
                # The key was taken and the restore stopped partway: Steward stops at its journal on every start.
                world.docker.run_hook = restore_run_hook
                restore_new.use(world.deps, RESTORE_FOLDER)
                world._steward_stopped()
                rn.update(state="failed", refused="unfinished" if body.name == "restore_new_halted" else "stuck",
                          people=True, resume="finishes" if body.name == "restore_new_halted" else "refuses")
        elif body.name == "desktop":
            # Docker Desktop, and an update to 0.3.0 that ends in Started with the old images removed.
            world.docker.info.update(WINDOWS)
            world.docker.exec_hook, world.docker.run_hook = world._exec_answer, world._run_answer
            world.install_own()
            world.docker.images.add(f"ghcr.io/steward-money/steward@{world.old_digest}")      # the image the old Steward ran
            world.offer(NEW_VERSION)
        elif body.name in ("adoptable", "adopt_several", "adopted_new"):
            # An install run by hand from compose.yml, its books in a folder beside it, as the guide's line leaves it.
            world.hand_install()
            world.docker.containers[-1]["Mounts"] = [{"Type": "bind", "Source": "/home/alex/steward/deploy/data", "Destination": "/data"}]
            if body.name == "adopt_several":
                world.docker.add_container("b" * 64, "ghcr.io/steward-money/steward:0.1.2", names=("steward-two-steward-1",),
                                           labels={"com.docker.compose.project": "steward-two", "com.docker.compose.service": "steward"},
                                           mounts=({"Type": "bind", "Source": "/home/alex/two/data", "Destination": "/data"},))
            else:
                world.docker.exec_hook, world.docker.run_hook = world._exec_answer, world._run_answer
                restore_answers(world)         # an image with the buttons: Backups, and Reset a password
                password_answers(world)
            if body.name == "adopted_new":
                adopt.adopt(world.deps, "steward-steward-1")
        elif body.name == "reset":
            world.docker.exec_hook, world.docker.run_hook = world._exec_answer, world._run_answer
            world.install_own()
            restore_answers(world)
            password_answers(world)
        elif body.name in PHONE_SCENARIOS:
            # The manager's own install, running; Tailscale is signed out, or signed in with a setting off, or the
            # phone is already on (and under another name, for phone_renamed).
            world.docker.exec_hook, world.docker.run_hook = world._exec_answer, world._run_answer
            world.install_own()
            if body.name == "phone_name_taken":
                world.docker.ts_status = [sidecar_says("numbered")]
            elif body.name == "phone_expiry":
                world.docker.ts_status = [sidecar_says("expiring")]
                Phone(world.deps, sleep=world.sleep, monotonic=world.clock).run_on()
            elif body.name == "phone_signing_in":
                world.docker.ts_status = [tailscale_status("NeedsLogin", name="")]
            elif body.name == "phone_https_off":
                world.docker.ts_status = [sidecar_says("running")]
            elif body.name in ("phone_on", "phone_renamed"):
                world.docker.ts_status = [sidecar_says("https_on")]
                Phone(world.deps, sleep=world.sleep, monotonic=world.clock).run_on()
                if body.name == "phone_renamed":
                    world.docker.ts_status = [sidecar_says("renamed")]
        elif body.name in ASK_SCENARIOS:
            ask_world(body.name)
        elif body.name == "adopted_old":
            world.hand_install()              # run by hand, from a release before the buttons: no commands to ask it
            world.docker.containers[-1]["Labels"] |= {"org.opencontainers.image.version": "0.1.2"}
            world.docker.containers[-1]["Mounts"] = [{"Type": "bind", "Source": "/home/alex/steward/deploy/data", "Destination": "/data"}]
            world.exec_answers[ExecCmd.CAPABILITIES] = (2, b"", b"Error: No such command 'capabilities'.\n")
            world.exec_answers[ExecCmd.PATHS] = (2, b"", b"Error: No such command 'paths'.\n")
            adopt.adopt(world.deps, "steward-steward-1")       # what the window's adopt button does
            world.offer(NEW_VERSION)
        return Response(status_code=204)

    @app.post("/_e2e/phone", status_code=204)
    def phone(body: PhoneStatus) -> Response:
        if body.status not in ("running", "https_on", "renamed", "numbered", "expiring"):
            return Response(status_code=422)
        world.docker.ts_status = [sidecar_says(body.status)]
        return Response(status_code=204)

    return app, world


def stop_with_owner() -> None:
    """Stop when the Playwright run that started this server is gone (server.sh does the same for its servers)."""
    owner = os.environ.get("STEWARD_E2E_OWNER")
    if not owner:
        return

    def watch() -> None:
        while True:
            try:
                os.kill(int(owner), 0)
            except OSError:
                os._exit(0)
            time.sleep(2)

    threading.Thread(target=watch, daemon=True).start()


if __name__ == "__main__":
    stop_with_owner()
    app, _ = build()
    uvicorn.run(app, host="127.0.0.1", port=PORT, access_log=False, http=E2EProtocol)
