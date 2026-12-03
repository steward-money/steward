"""A local model for Ask, from the setup window: where it runs, the download of this release's two models, its
progress, and a way to stop it.

Where it runs follows what the machine check saw. With an NVIDIA card, Ollama runs in Docker on that card
(compose.yml's ollama-gpu, behind the ollama-nvidia profile, on the network with no way out), from the image
compose.yml pins by digest; nothing else is offered. Without one, on Windows or a Mac, Ollama's own app on this
computer, once the gateway finds it answering; the gateway is recreated with the one setting that points it there.
Without one on Linux, nothing from the window. Stopping using the model stops Ollama in Docker (or takes the app's
setting off the gateway) and keeps every model downloaded: using it again downloads nothing.

A download in Docker is compose.yml's one-shot ollama-pull, started detached; while it runs, its last log lines are
read for a percent and two sizes in a fixed shape and nothing else, and the model it pulls is kept in ask-pull.json
in the manager's volume, so a window opened mid-download still knows. It is done once the one-shot is gone and the
gateway lists the model; gone without it, it stopped, and pulling again carries on (compose.yml keeps the partial
download). A download into Ollama's own app is one long exec of the gateway's `pull`, read from its `pull-status`. Either runs on
its own thread, so its POST is answered at once. A download in Docker first pulls Ollama's pinned image, shown in
bytes as a change of where, and Stop ends that too. One download, or one change of where, at a time; a change of where
is shown while it runs (Ollama's image download in bytes, then compose's start). Model names are this release's two (project.MODELS): nothing typed
and nothing read from an answer becomes one. Nothing here logs, and nothing Ollama or the gateway printed is shown."""
import contextlib
import math
import re
import threading
import time
from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from steward_manager import gateway_exec
from steward_manager.ask import WRITE_ERRORS, Ask, write_ask
from steward_manager.compose import ComposeError
from steward_manager.engine import EngineError, ExecCmd, no_space
from steward_manager.hostpath import Kind, host_kind
from steward_manager.project import MODELS, PROJECT, Install, _write, pinned_ollama, read_install
from steward_manager.runs import Claim, NoRecord
from steward_manager.steward_exec import BadAnswer, find_service

if TYPE_CHECKING:
    from steward_manager.check import Checker
    from steward_manager.server import Deps

Which = Literal["sorting", "scans"]
Where = Literal["docker", "app"]
Stage = Literal["downloading", "starting"]       # a change of where: Ollama's image downloading, then compose's start
ModelError = Literal["not_on", "offline", "disk_full", "compose", "no_ollama", "needs_disk", "disk_unknown", "busy"]
MODEL_GB = {"sorting": 6.6, "scans": 7.2}         # each model's download, as the window offers it
SCANS_VRAM_GB = 8                                 # the model for scanned pages needs this much of the card's memory
DISK_MARGIN_GB = 2                                # free disk kept beside a download
APP_PULL_S = 6 * 3600                             # the longest a download into Ollama's own app is waited for
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# A percent, then within one line two sizes, done and total. ASCII digits only: no other script's digits are a size.
PULL_RE = re.compile(r"(\d{1,3})%[^\n]{0,80}?(\d{1,4}(?:\.\d{1,2})?) ?(KB|MB|GB)/(\d{1,4}(?:\.\d{1,2})?) ?(KB|MB|GB)",
                     re.ASCII)
UNITS = {"KB": 10**3, "MB": 10**6, "GB": 10**9}
PULL_FILE = "ask-pull.json"                       # which model the one-shot pulls: "sorting" or "scans", nothing else
LOG_TAIL = 20
WHICH: tuple[Which, ...] = ("sorting", "scans")
# The gateway's pull-status states, as the window shows them: a pull going, one that stopped, or none.
APP_STATES = {"pulling": "pulling", "stopped": "stopped", "failed": "stopped", "cancelled": "stopped", "done": None,
              "none": None}
APP_STATUS_KEYS = frozenset({"which", "state", "done_bytes", "total_bytes"})
# Ollama's version, in the gateway's own shape (steward_gateway.window.VERSION_RE, which the manager can't import).
VERSION_RE = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,4}[0-9A-Za-z.+-]{0,24}", re.ASCII)
NO_APP = {"answering": False, "version": None}


class ModelNotOffered(Exception):
    """This machine isn't offered that: a place a model can't run here, a model this card can't hold, or a download
    before a place is chosen."""


class _Failed(Exception):
    def __init__(self, error: ModelError) -> None:
        super().__init__(error)
        self.error = error


class _Stopped(Exception):
    """Stop, pressed while Ollama's image downloads for a model download in Docker."""


def _bytes(number: str, unit: str) -> int:
    return int(Decimal(number) * UNITS[unit])


def pull_progress(log: str) -> tuple[int, int] | None:
    """(bytes done, bytes total) from the last percent-and-two-sizes in `ollama pull`'s log, escape codes dropped; None
    when there is none, its percent is over 100, or done is more than total."""
    last = None
    for last in PULL_RE.finditer(ANSI_RE.sub("", log)):
        pass
    if last is None or int(last[1]) > 100:
        return None
    done, total = _bytes(last[2], last[3]), _bytes(last[4], last[5])
    return (done, total) if done <= total else None


def choices(gpu: dict | None, kind: Kind) -> dict:
    """Where a model can run here: Docker on an NVIDIA card the probe saw, else Ollama's own app on Windows or a Mac;
    the model for scanned pages only on a card with SCANS_VRAM_GB of memory."""
    return {"docker": gpu is not None, "app": gpu is None and kind != "linux",
            "scans": gpu is not None and gpu["memory_gb"] >= SCANS_VRAM_GB}


def _number(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _count(value: object) -> bool:
    return type(value) is int and value >= 0


def _app(code: int, answer: object) -> dict:
    """The gateway's `ollama-app` answer, when it exited 0 with exactly {"answering": true, "version": <x.y.z>} or
    {"answering": false, "version": null}; not answering for anything else."""
    if code != 0 or not isinstance(answer, dict) or set(answer) != {"answering", "version"}:
        return dict(NO_APP)
    version = answer["version"]
    if answer["answering"] is True and isinstance(version, str) and VERSION_RE.fullmatch(version):
        return {"answering": True, "version": version}
    return dict(NO_APP)


def _have(answer: object) -> dict:
    """Which models the gateway's status says Ollama has: its ollama.models, when both are true or false."""
    ollama = answer.get("ollama") if isinstance(answer, dict) else None
    listed = ollama.get("models") if isinstance(ollama, dict) else None
    if isinstance(listed, dict) and all(type(listed.get(w)) is bool for w in WHICH):
        return {w: listed[w] for w in WHICH}
    return {w: False for w in WHICH}


def _app_status(code: int, answer: object) -> tuple[Which, str | None, int, int] | None:
    """The gateway's pull-status, when it is {"which", "state", "done_bytes", "total_bytes"} with one of the two models,
    a state it writes, and whole byte counts with done at most total: (which, the state shown, done, total). None for
    anything else, {"state": "none"} included."""
    if code != 0 or not isinstance(answer, dict) or set(answer) != APP_STATUS_KEYS:
        return None
    which, state, done, total = (answer[k] for k in ("which", "state", "done_bytes", "total_bytes"))
    if which not in WHICH or not isinstance(state, str) or state not in APP_STATES:
        return None
    if not _count(done) or not _count(total) or done > total:
        return None
    return which, APP_STATES[state], done, total


def _shown(which: Which, state: str, done: int | None = None, total: int | None = None) -> dict:
    known = done is not None and total is not None and total > 0
    return {"which": which, "state": state, "done_bytes": done if known else None,
            "total_bytes": total if known else None}


def _changing(where: Where | None, stage: Stage, done: int | None = None, total: int | None = None) -> dict:
    """A change of where as the window shows it: to where, its stage, and Ollama's image download in bytes (done at
    most total) once Docker has said a size."""
    known = stage == "downloading" and _count(done) and _count(total) and total > 0
    return {"where": where, "stage": stage, "done_bytes": min(done, total) if known else None,
            "total_bytes": total if known else None}


class Models:
    def __init__(self, deps: "Deps", ask: Ask, checker: "Checker", *, sleep=time.sleep,
                 monotonic=time.monotonic) -> None:
        self._deps = deps
        self._ask = ask
        self._checker = checker
        self._sleep = sleep
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._running: Literal["choose", "pull"] | None = None
        self._asked: Which | None = None         # the model a download going here pulls, before Docker or the
                                                 # gateway says it is pulling
        self._cancel = threading.Event()         # Stop, for a download still pulling Ollama's image
        self._error: ModelError | None = None    # how the last choice or download failed
        self._change: dict | None = None         # the change of where going here, as _changing() shows it
        self._claim: Claim | None = None         # the install's claim, while a run here holds it
        self._pulling_where: Where | None = None     # where the download being started goes, read under the claim

    # Public

    @property
    def running(self) -> bool:
        """A change of where, or a download into Ollama's own app, is going here."""
        with self._lock:
            return self._running is not None

    @property
    def choosing(self) -> bool:
        """A change of where is going: it runs compose, so turning Ask on or off waits for it."""
        with self._lock:
            return self._running == "choose"

    def on(self) -> bool:
        """Ask is on: its gateway up, with a key, and paired. Nothing here is offered before."""
        return self._ask.progress()["phase"] == "on"

    def ask_view(self) -> dict | None:
        """What the machine check needs of Ask: {"on", "choices", "have"} (have: the sorting model is there), or None
        when Ask isn't on or the install isn't the one this window made."""
        if read_install(self._deps.state_dir) is None or not self.on():
            return None
        return {"on": True, "choices": self._choices(), "have": self._models()["sorting"]}

    def check_app(self) -> dict:
        """Whether Ollama's own app answers the gateway on this computer, and its version, in exactly that shape."""
        try:
            return _app(*gateway_exec.ask(self._deps.engine, ExecCmd.GW_OLLAMA_APP))
        except (gateway_exec.NoGateway, BadAnswer, EngineError):
            return dict(NO_APP)

    def choose(self, where: Where | None) -> None:
        """run_choose() on a thread. ModelNotOffered, before anything runs, for a place a model can't run here;
        runs.Busy while another run holds the install's claim."""
        if self._begin("choose", where):
            threading.Thread(target=self._body, args=(self._choose, where), name="ask-model-where",
                             daemon=True).start()

    def run_choose(self, where: Where | None) -> None:
        """Run a local model here ("docker" or "app"), or stop using it (None). Models downloaded stay either way."""
        if self._begin("choose", where):
            self._body(self._choose, where)

    def pull(self, which: Which) -> None:
        """run_pull() on a thread, so the POST that asks for it is answered at once. ModelNotOffered before a place is
        chosen, and for scanned pages in Docker on a card without the memory; runs.Busy while another run holds the
        install's claim. Where it goes is read under the claim."""
        if self._begin_pull(which):
            work = self._pull_docker if self._pulling_where == "docker" else self._pull_app
            threading.Thread(target=self._body, args=(work, which), name="ask-model-pull", daemon=True).start()

    def run_pull(self, which: Which) -> None:
        """Download one of this release's two models where the model runs: the one-shot in Docker (Ollama's pinned
        image pulled first), or the gateway's pull into Ollama's own app."""
        if self._begin_pull(which):
            self._body(self._pull_docker if self._pulling_where == "docker" else self._pull_app, which)

    def _begin_pull(self, which: Which) -> bool:
        if which not in WHICH:
            raise ValueError("only a model this release names is downloaded")
        if not self._begin("pull", which=which):
            return False
        with self._lock:
            self._asked = which
        return True

    def cancel(self) -> None:
        """Stop the download: this window's one-shot in Docker, or the gateway's pull into Ollama's own app. A second
        download refused while it ran is no longer said."""
        where = self._where(read_install(self._deps.state_dir))
        with self._lock:
            if self._error == "busy":
                self._error = None
            if self._running == "pull":
                self._cancel.set()       # a download still pulling Ollama's image stops there
        with contextlib.suppress(gateway_exec.NoGateway, BadAnswer, EngineError):
            if where == "docker":
                c = self._docker_pull()
                if c is not None:
                    self._deps.engine.stop(c.id)
            elif where == "app":
                gateway_exec.ask(self._deps.engine, ExecCmd.GW_PULL_CANCEL)

    def progress(self) -> dict:
        """Where the model runs, where it could, which models Ollama has, a download going or stopped, a change of
        where going (with Ollama's image download in bytes), and how the last choice or download failed."""
        where = self._where(read_install(self._deps.state_dir))
        have = self._models()
        with self._lock:
            error, asked, change = self._error, self._asked, self._change
        return {"where": where, "choices": self._choices(), "have": have,
                "pull": self._pull_shown(where, have, asked), "changing": dict(change) if change else None,
                "error": error}

    # What the machine check, the record and Docker say

    def _facts(self) -> dict:
        data = self._checker.status()["data"]
        facts = data.get("facts") if isinstance(data, dict) else None
        return facts if isinstance(facts, dict) else {}

    def _gpu(self) -> dict | None:
        gpu = self._facts().get("gpu")
        ok = isinstance(gpu, dict) and isinstance(gpu.get("name"), str) and _number(gpu.get("memory_gb"))
        return gpu if ok else None

    def _choices(self) -> dict:
        try:
            kind = host_kind(self._deps.engine.info(), self._deps.host_documents)
        except EngineError:
            kind = "linux"
        return choices(self._gpu(), kind)

    def _offered(self, where: object) -> None:
        if where not in (None, "docker", "app"):
            raise ValueError("a model runs in Docker or in Ollama's own app")
        if where is not None and not self._choices()[where]:
            raise ModelNotOffered()

    @staticmethod
    def _where(install: Install | None) -> Where | None:
        ask = install.ask if install is not None else None
        return ask.ollama if ask is not None and ask.on else None

    def _models(self) -> dict:
        try:
            code, answer = gateway_exec.ask(self._deps.engine, ExecCmd.GW_STATUS)
        except (gateway_exec.NoGateway, BadAnswer, EngineError):
            return {w: False for w in WHICH}
        return _have(answer) if code == 0 else {w: False for w in WHICH}

    def _docker_pull(self):
        """This window's one-shot pull, while it runs."""
        try:
            c = find_service(self._deps.engine, "ollama-pull")
        except EngineError:
            return None
        return c if c is not None and c.state == "running" else None

    def _pulling_file(self) -> Which | None:
        """The model the one-shot was started for; None when none was. A file of another shape is the sorting
        model."""
        try:
            said = (self._deps.state_dir / PULL_FILE).read_bytes()
        except OSError:
            return None
        return "scans" if said == b"scans" else "sorting"

    def _app_pull_status(self) -> tuple[Which, str | None, int, int] | None:
        try:
            return _app_status(*gateway_exec.ask(self._deps.engine, ExecCmd.GW_PULL_STATUS))
        except (gateway_exec.NoGateway, BadAnswer, EngineError):
            return None

    def _pull_shown(self, where: Where | None, have: dict, asked: Which | None) -> dict | None:
        if where == "docker":
            c = self._docker_pull()
            which = self._pulling_file()
            if c is not None:
                try:
                    sizes = pull_progress(self._deps.engine.logs(c.id, LOG_TAIL))
                except EngineError:
                    sizes = None
                return _shown(which or "sorting", "pulling", *(sizes or ()))
            if asked is not None:                    # asked here; Ollama's image downloads before the one-shot
                return _shown(asked, "pulling")
            if which is None:
                return None
            if have[which]:
                with contextlib.suppress(OSError):
                    (self._deps.state_dir / PULL_FILE).unlink()
                return None
            return _shown(which, "stopped")
        if where == "app":
            status = self._app_pull_status()
            if status is not None and status[1] == "pulling":
                return _shown(status[0], "pulling", status[2], status[3])
            if asked is not None:                    # asked here; the gateway hasn't written its status yet
                return _shown(asked, "pulling")
            if status is not None and status[1] == "stopped" and not have[status[0]]:
                return _shown(status[0], "stopped")
        return None

    # The runs

    def _begin(self, kind: Literal["choose", "pull"], to: Where | None = None, *, which: Which | None = None) -> bool:
        """The install's claim first (runs.Busy while another run holds it), then one change of where, or one
        download, at a time: a second is refused as busy here. What is offered is read under the claim, from the
        record the run changes. A change of where (to `to`) is shown from here, before its thread starts, so the
        answer to its POST is followed."""
        claim = self._deps.runs.take("models")
        try:
            if kind == "choose":
                self._offered(to)
            else:
                where = self._where(read_install(self._deps.state_dir))
                if where is None or (where == "docker" and which == "scans" and not self._choices()["scans"]):
                    raise ModelNotOffered()
                self._pulling_where = where
            going = self._docker_pull() is not None
            if not going and self._where(read_install(self._deps.state_dir)) == "app":
                status = self._app_pull_status()
                going = status is not None and status[1] == "pulling"
            with self._lock:
                if self._running is not None or going:
                    self._error = "busy"
                    claim.end()
                    return False
                self._running, self._error, self._claim = kind, None, claim
                self._cancel.clear()
                if kind == "choose":
                    self._change = _changing(to, "downloading" if to == "docker" else "starting")
                return True
        except BaseException:
            claim.end()
            raise

    def _body(self, work, arg) -> None:
        error: ModelError | None = None
        try:
            work(arg)
        except _Failed as e:
            error = e.error
        except _Stopped:             # Stop, pressed while Ollama's image downloaded: nothing more starts
            pass
        except Exception:            # a crash ends the run with words on the screen, never a run left going
            error = "compose"
        finally:                     # the claim is given up even when the process is going
            with self._lock:
                self._running, self._asked, self._error, self._change = None, None, error, None
                claim, self._claim = self._claim, None
            if claim is not None:
                claim.end()

    def _let_go(self) -> None:
        """Give up the install's claim before a long wait that changes neither the record nor the project."""
        with self._lock:
            claim, self._claim = self._claim, None
        if claim is not None:
            claim.end()

    def _own_on(self) -> Install:
        install = read_install(self._deps.state_dir)
        if install is None or install.ask is None or not install.ask.on:
            raise _Failed("not_on")
        return install

    def _write(self, where: Where | None) -> None:
        """The record as it is now with only where the model runs changed, then the project, under the claim."""
        try:
            write_ask(self._deps, self._claim, lambda ask: replace(ask, ollama=where))
        except NoRecord:
            raise _Failed("not_on") from None
        except WRITE_ERRORS:
            raise _Failed("compose") from None

    def _changed(self, where: Where | None, stage: Stage, done: int | None = None, total: int | None = None) -> None:
        with self._lock:
            if self._running == "choose":
                self._change = _changing(where, stage, done, total)

    def _choose(self, where: Where | None) -> None:
        deps = self._deps
        install = self._own_on()
        before = install.ask.ollama
        if where == "docker":
            try:
                repo, digest = pinned_ollama(deps.state_dir / PROJECT / "compose.yml")
            except ValueError:
                raise _Failed("compose") from None
            try:
                deps.engine.pull(repo, digest, lambda done, total: self._changed(where, "downloading", done, total))
            except EngineError as e:
                raise _Failed("disk_full" if no_space(e) else "offline") from None
            self._changed(where, "starting")
        elif where == "app" and not self.check_app()["answering"]:
            raise _Failed("no_ollama")
        try:
            if before == "docker" and where != "docker":
                deps.compose.stop_service("ollama-gpu")
            self._write(where)
            deps.compose.up()
        except ComposeError:
            with contextlib.suppress(Exception):     # back to where it was; the record and Docker say if it couldn't
                self._own_on()
                self._write(before)
                deps.compose.up()
            raise _Failed("compose") from None

    def _fetching(self, done: int, total: int) -> None:
        """Docker's bytes of Ollama's image, shown as a change of where; Stop ends the download here."""
        if self._cancel.is_set():
            raise _Stopped()
        with self._lock:
            if self._running == "pull":
                self._change = _changing("docker", "downloading", done, total)

    def _pull_docker(self, which: Which) -> None:
        """The one-shot started detached. Compose runs it with --pull never, so Ollama's image compose.yml pins is
        pulled here first by that digest, as for `up`, shown in bytes; Stop during it ends the run there. A Stop that
        lands while compose starts the one-shot finds nothing to stop yet, so the one-shot is stopped once started."""
        self._own_on()
        free = self._facts().get("disk_free_gb")
        if not _number(free):                    # never started unchecked: it could fill Docker's disk unseen
            raise _Failed("disk_unknown")
        if free < MODEL_GB[which] + DISK_MARGIN_GB:
            raise _Failed("needs_disk")
        try:
            repo, digest = pinned_ollama(self._deps.state_dir / PROJECT / "compose.yml")
        except ValueError:
            raise _Failed("compose") from None
        with self._lock:
            self._change = _changing("docker", "downloading")
        try:
            self._deps.engine.pull(repo, digest, self._fetching)
        except EngineError as e:
            raise _Failed("disk_full" if no_space(e) else "offline") from None
        with self._lock:
            self._change = None
        if self._cancel.is_set():
            raise _Stopped()
        try:
            _write(self._deps.state_dir / PULL_FILE, which.encode(), mode=0o600)
            self._deps.compose.run_pull(MODELS[which])
        except (OSError, ComposeError):
            raise _Failed("compose") from None
        if self._cancel.is_set():        # Stop pressed while compose started it found nothing to stop then
            with contextlib.suppress(EngineError):
                c = self._docker_pull()
                if c is not None:
                    self._deps.engine.stop(c.id)
            raise _Stopped()

    def _pull_app(self, which: Which) -> None:
        """The gateway's pull into Ollama's own app. Ask on is read under the claim, which is given up before the long
        exec: that changes nothing of the install, and turning Ask off stops the gateway and the pull with it."""
        self._own_on()
        self._let_go()
        try:
            code, answer = gateway_exec.ask(
                self._deps.engine, ExecCmd.GW_PULL_SCANS if which == "scans" else ExecCmd.GW_PULL_SORTING,
                timeout_s=APP_PULL_S)
        except (gateway_exec.NoGateway, BadAnswer, EngineError):
            return                   # the gateway's pull-status says where it got to
        if code != 0 and answer == {"ok": False, "why": "no_answer"}:
            raise _Failed("no_ollama")
