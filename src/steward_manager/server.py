"""The manager's web server: its own setup window, built by web/'s manager entry, and the API the window calls.

The Guard (http_guard.py) wraps everything, the server's own error answer included. Only two things are served from
the build: manager.html at / and the files in its assets folder. The token is made fresh on each start and printed once,
in the start lines; uvicorn logs no request, so it never reaches a log. Anyone who can read this terminal or
`docker logs steward-manager` already has Docker access, which is more than the token grants.

The window is a kept container that runs only while it is in use (Idle): it closes itself, exit 0, after IDLE_S with
no request that carries its token and no run going, and stays in Docker's list for a person to start again. Each
start makes a new token and prints new start lines."""
import contextlib
import json
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from steward_manager import (adopt, backups_folder, existing, notice, password, restore_flow, restore_new, targets,
                             updates, window)
from steward_manager.ask import MAX_KEY_BODY, Ask, NotReady, key_from_body
from steward_manager.backups_folder import FolderUnusable, NotHere
from steward_manager.check import Checker
from steward_manager.compose import Compose, ComposeError
from steward_manager.engine import STAMP_RE, WINDOW_PORT, Engine, EngineError, documents_ok
from steward_manager.facts import Hints
from steward_manager.hostpath import BadFolder, Kind, host_kind
from steward_manager.http_guard import Guard
from steward_manager.models import ModelNotOffered, Models
from steward_manager.phone import NotReported, Phone
from steward_manager.project import PROJECT, SHIPPED, STATE, Install, profiles, read_install
from steward_manager.registry import Registry, RegistryError
from steward_manager.release import STEWARD_IMAGE, release_tag, version
from steward_manager.restore_flow import NotFound, NotSupported, Restorer
from steward_manager.runs import Busy, Runs, Unfinished
from steward_manager.start import Starter
from steward_manager.steward_exec import AlreadySetUp, BadAnswer, find_steward, setup_link
from steward_manager.update import NotOffered, Updater, leftover, unfinished
from steward_manager.verify import verify

PORT = WINDOW_PORT
IDLE_S = 15 * 60                   # the window closes itself after this long with nothing going
IDLE_EVERY_S = 30                  # how often it looks
# The address in the start lines, with a whole token (secrets.token_urlsafe(32) is 43 characters) and never part of one.
ADDRESS_RE = re.compile(rf"http://127\.0\.0\.1:{PORT}/#([A-Za-z0-9_-]{{43}})(?![A-Za-z0-9_-])", re.ASCII)
LOG_LINES = 40
MAX_PASSWORD = 4096
MAX_RESET_BODY = 32 * 1024         # a password of MAX_PASSWORD characters, each escaped, and a name
DIST = Path("/app/web/dist-manager")    # web/dist-manager, copied in by the manager's Dockerfile
# One part of an asset's path: Vite's names, and never ".", ".." or a dotfile.
_PART = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", re.ASCII)


class Idle:
    """When the window closes itself. Use is a request with the token (touch(), from the Guard); the start counts as
    one. It is due once `idle_s` have passed since the last use while nothing is going (`busy`), on both clocks: the
    monotonic one stops while a laptop sleeps on some hosts and the wall clock can jump, so neither a sleep nor a
    clock set forward closes the window sooner than `idle_s` of awake time. leave_in() sets a moment from which it
    closes whether or not it is in use; a run that is going is still waited for, there too."""

    def __init__(self, busy: Callable[[], bool], *, monotonic: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, idle_s: float = IDLE_S) -> None:
        self._busy, self._monotonic, self._wall, self._idle_s = busy, monotonic, wall, idle_s
        self._lock = threading.Lock()
        self._leave_at: float | None = None
        self.touch()

    def touch(self) -> None:
        """A request with the token came."""
        with self._lock:
            self._used = (self._monotonic(), self._wall())

    def unused_for(self) -> float:
        """How long since the last request with the token, by whichever clock says less: as in due(), neither a
        sleep nor a clock set forward adds to it."""
        with self._lock:
            used = self._used
        return self.elapsed(used)

    def mark(self) -> tuple[float, float]:
        """Now, on both clocks, for elapsed()."""
        return self._monotonic(), self._wall()

    def elapsed(self, mark: tuple[float, float]) -> float:
        """How long since `mark`, by whichever clock says less."""
        return min(self._monotonic() - mark[0], self._wall() - mark[1])

    def leave_in(self, seconds: float) -> None:
        """Close this long from now, in use or not, as soon as nothing is going: a run is never cut."""
        with self._lock:
            self._leave_at = self._monotonic() + seconds

    def due(self) -> bool:
        with self._lock:
            (awake, wall), leave_at = self._used, self._leave_at
        now = self._monotonic()
        if self._busy():
            return False
        if leave_at is not None and now >= leave_at:
            return True
        return now - awake >= self._idle_s and self._wall() - wall >= self._idle_s

    def stays(self) -> bool:
        """Asked once the server has closed itself: something is going, so the window must not exit. A request
        can land between the look that found it due and the server's last answer, and start a run."""
        return self._busy()

    def watch(self, close: Callable[[], None], *, sleep: Callable[[float], object] = time.sleep,
              every: float = IDLE_EVERY_S, ended: Callable[[], bool] = lambda: False) -> None:
        """The body of a daemon thread: looks every `every` seconds, calls close() once when due, and returns. It
        returns without closing once `ended` says the server it watches is gone."""
        while not self.due():
            if ended():
                return
            sleep(every)
        close()


@dataclass
class Deps:
    engine: Engine
    compose: Compose
    registry: Registry
    verify: Callable[[str, str, str], None]
    state_dir: Path
    shipped_dir: Path
    dist_dir: Path
    token: str
    release_tag: str | None
    now: Callable[[], datetime]
    host_documents: str | None = None    # the person's Documents folder as their computer names it, from the line
    documents_raw: str | None = None     # that setting as the line gave it ("" when it gave none), for saying why not
    rehearse_rollback: bool = False      # an update counts the new Steward as not answering once it answers
    compose_at: Callable[[Path], Compose] = Compose    # compose on another project folder (an update's next one)
    runs: Runs = field(default_factory=Runs)           # the one claim a run that changes the install holds
    idle: Idle | None = None             # when the window closes itself; None: it never does (tests, the e2e server)

    def __post_init__(self) -> None:
        """An update or a restore that waits to be finished refuses every change but its own resume and Stop, in the
        claim itself."""
        state = self.state_dir
        self.runs.watch(lambda: "update" if unfinished(state) else "restore" if restore_flow.unfinished(state)
                        else None)


class _GuardedApp(FastAPI):
    """A FastAPI app with the Guard outside even Starlette's own error layer, so a 500 carries its headers too."""

    def __init__(self, token: str, seen: Callable[[], None] | None = None) -> None:
        super().__init__(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
        self._token = token
        self._seen = seen

    def build_middleware_stack(self):
        return Guard(super().build_middleware_stack(), self._token, self._seen)


class _Strict(BaseModel):
    """A body with no key but its own, each of exactly its type: 8.0 or true is not a count of cores."""
    model_config = ConfigDict(extra="forbid", strict=True)


class HintsBody(_Strict):
    os: Literal["windows", "mac", "linux", "other"] | None = None
    arch: Literal["x86", "arm"] | None = None
    cores: int | None = Field(None, ge=1, le=4096)
    battery: bool | None = None


class LaptopBody(_Strict):
    laptop: bool


class FolderBody(_Strict):
    path: str = Field(min_length=1, max_length=1000)


class RestoreFromBody(_Strict):
    path: str | None = Field(min_length=1, max_length=1000)     # None: stop reading the folder


class SettingsBody(_Strict):
    update_check: bool


class UpdateBody(_Strict):
    version: str = Field(min_length=1, max_length=128)


class AdoptBody(_Strict):
    name: str = Field(min_length=1, max_length=128)


class RestoreBody(_Strict):
    stamp: str | None = Field(None, max_length=15)
    kept: str | None = Field(None, max_length=15)


class NoBody(_Strict):
    """A write that takes nothing: no body, or {}. Any key, an auth key included, is refused."""


class MoveBody(_Strict):
    name: str = Field(min_length=1, max_length=253)


class WhereBody(_Strict):
    """Where a local model runs: Docker on the card, Ollama's own app, or nowhere (stop using it). Never a model."""
    where: Literal["docker", "app"] | None


class PullBody(_Strict):
    """Which of this release's two models to download, by its word. Never a model's name."""
    which: Literal["sorting", "scans"]


def _phone_state(install: Install | None) -> dict:
    """Phone access as the record has it: on once Steward's address has moved to the tailnet."""
    address = install.phone.address if install is not None and install.phone is not None else None
    return {"on": address is not None, "address": address}


def _ask_state(install: Install | None, ready: Callable[[], bool] = lambda: False) -> dict:
    """Ask as the record has it: on, or off with its key, pairing and models kept from an earlier turn-on. The record
    turns on at the start of a run, so whether Ask is ready (its gateway up, with a key, and paired) is asked of
    `ready`, and only while the record says on."""
    ask = install.ask if install is not None else None
    on = ask is not None and ask.on
    return {"on": on, "kept": ask is not None and not ask.on, "ready": on and ready()}


def _busy(who: str | None) -> Response:
    """Refused: another run holds the install's claim. `who` names it, in a fixed word the window has words for."""
    return JSONResponse({"error": "busy", "who": who}, status_code=409)


def _unfinished(who: str) -> Response:
    """Refused: an update or a restore waits to be finished, and no run holds the claim. `who` names which; the window
    offers its resume."""
    return JSONResponse({"error": "unfinished", "who": who}, status_code=409)


def _not_on() -> Response:
    return JSONResponse({"error": "not_on"}, status_code=409)


def _not_offered() -> Response:
    return JSONResponse({"error": "not_offered"}, status_code=409)


def _not_found() -> Response:
    return JSONResponse({"error": "not_found"}, status_code=404)


def _asset(root: Path, name: str) -> Path | None:
    """The file `name` names in the assets folder; None for any other path, or a link that leaves the folder."""
    parts = name.split("/")
    if not all(_PART.fullmatch(p) for p in parts):
        return None
    try:
        path = root.joinpath(*parts).resolve(strict=True)
        inside = path.is_relative_to(root.resolve(strict=True))
    except OSError:
        return None
    return path if inside and path.is_file() else None


def _bad_answer() -> Response:
    return JSONResponse({"error": "bad_answer"}, status_code=502)


def _once(pairs: list[tuple[str, object]]) -> dict:
    """A JSON object whose keys are each given once: one name given twice is no name at all."""
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("a key given twice")
    return dict(pairs)


def _reset_body(raw: bytes) -> tuple[str, str] | None:
    """The reset's body: a JSON object with exactly `username` (1 to 64 characters, no control character) and
    `password` (a string of 1 to MAX_PASSWORD characters). Anything else is None; nothing of it is kept or shown."""
    try:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_once)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(body, dict) or set(body) != {"username", "password"}:
        return None
    username, pw = body["username"], body["password"]
    if not password.plain(username, password.MAX_USERNAME) or not isinstance(pw, str) \
            or not 0 < len(pw) <= MAX_PASSWORD:
        return None
    return username, pw


async def _body_up_to(request: Request, limit: int) -> bytes | None:
    """The request's body, read as it comes; None once it is longer than `limit` bytes."""
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > limit:
            return None
    return bytes(raw)


def _adopted_view(a: adopt.Adopted, target: "targets.Target | None", kind: Kind) -> dict:
    """The adopted install for the screen: its name, where its books are, and the release its image says it is (None
    when its container is gone or its image doesn't say)."""
    running = target if target is not None and target.kind == "adopted" else None
    return {"name": a.name, "data_shown": adopt.shown(a.data_kind, a.data_source, kind),
            "version": updates.installed_version(running, None) if running is not None else None}


def create_app(deps: Deps) -> FastAPI:
    app = _GuardedApp(deps.token, deps.idle.touch if deps.idle is not None else None)
    index = deps.dist_dir / "manager.html"
    assets = deps.dist_dir / "assets"
    starter = app.state.starter = Starter(deps)
    checker = app.state.checker = Checker(deps)
    update_check = app.state.update_check = updates.Background(deps)
    first_notice = app.state.first_notice = notice.First(deps)
    updater = app.state.updater = Updater(deps)
    restorer = app.state.restorer = Restorer(deps)
    phone = app.state.phone = Phone(deps)
    ask = app.state.ask = Ask(deps)
    models = app.state.models = Models(deps, ask, checker)
    checker.set_ask(models.ask_view)
    eval_started = {"names": False, "sorting": False}    # each started once per window by a screen read, then by Check again

    def busy_now() -> bool:
        """Something is going that the window mustn't close itself under. Every run that changes the install (a
        start, adopting, the backup or restore folder, an update, a restore, phone access, Ask, a model's place)
        holds the install's claim until it ends, a run that waits on a person included. Two things hold none: a model
        download asked of the gateway, and the machine check."""
        return deps.runs.active() or models.running or checker.status()["running"]

    app.state.busy = busy_now

    def eval_once(which: str) -> None:
        """Start the check the first time the screen reads Ask on (or its sorting model there) with no figure of that
        eval kept."""
        if not eval_started[which] and which not in checker.kept_evals():
            eval_started[which] = True
            checker.start()

    download_bytes: list[int] = []     # the first size ghcr.io gave, kept: it doesn't change within a release

    def size(arch: str) -> int | None:
        if not download_bytes and deps.release_tag is not None:
            try:
                download_bytes.append(deps.registry.resolve(STEWARD_IMAGE, version(deps.release_tag), arch).size_bytes)
            except RegistryError:
                return None
        return download_bytes[0] if download_bytes else None

    @app.get("/")
    def page() -> Response:
        return FileResponse(index, media_type="text/html; charset=utf-8") if index.is_file() else _not_found()

    @app.get("/assets/{name:path}")
    def asset(name: str) -> Response:
        path = _asset(assets, name)
        return FileResponse(path) if path else _not_found()

    @app.get("/api/state")
    def state() -> dict:
        """What the setup window opens on: the release, Docker, this window's own install, anyone else's, the install
        it adopted or could adopt (and why none is offered), whether Steward runs, and what its image can do."""
        try:
            info = deps.engine.info()
            found = existing.find(deps.engine, deps.state_dir)
            target = targets.current(deps)
            offered, blocked = adopt.candidates(deps.engine, deps.state_dir, found)
        except EngineError:
            own = read_install(deps.state_dir)
            return {"tag": deps.release_tag, "docker": False, "download_bytes": download_bytes[0] if download_bytes
                    else None, "existing": {"own": own is not None, "own_tag": own and own.release_tag, "foreign": []},
                    "running": False, "desktop": False, "adopted": None, "adoptable": None, "adopt_blocked": None, "caps": [],
                    "phone": _phone_state(own), "ask": _ask_state(own)}
        first_notice.seen(target)    # once per start, the window's own Steward is told what the window knows
        kind = host_kind(info, deps.host_documents)
        adoptable = offered[0] if blocked is None and len(offered) == 1 else None
        # Only Overview, on a computer with no Steward at all, shows the download size. Asking ghcr.io for it anywhere
        # else would be a request beside the update check that its switch couldn't turn off (S21).
        fresh = found.own is None and found.adopted is None and not found.foreign
        return {"tag": deps.release_tag, "docker": True, "download_bytes": size(info.arch) if fresh else None,
                "existing": {"own": found.own is not None, "own_tag": found.own and found.own.release_tag,
                             "foreign": [asdict(f) for f in found.foreign]},
                "running": target is not None and target.container.state == "running", "desktop": info.desktop,
                "adopted": found.adopted and _adopted_view(found.adopted, target, kind),
                "adoptable": adoptable and {"name": adoptable.name, "running": adoptable.running,
                                            "data_shown": adopt.shown(adoptable.data_kind, adoptable.data_source, kind)},
                "adopt_blocked": blocked, "caps": sorted(target.caps) if target is not None else [],
                "phone": _phone_state(found.own), "ask": _ask_state(found.own, models.on)}

    @app.post("/api/adopt")
    def adopt_install(body: AdoptBody) -> Response:
        """Manage the earlier install the window offered, as it is: one record here, nothing changed in Docker."""
        try:
            with deps.runs.take("adopt"):
                a = adopt.adopt(deps, body.name)
            view = _adopted_view(a, targets.current(deps), host_kind(deps.engine.info(), deps.host_documents))
        except adopt.Refused as e:
            return JSONResponse({"error": e.code}, status_code=409)
        except EngineError:
            return JSONResponse({"error": "no_docker"}, status_code=503)
        return JSONResponse(view)

    @app.delete("/api/adopt")
    def stop_managing() -> dict:
        """Stop managing it here: the record goes, the install stays as it is. Docker is asked nothing."""
        with deps.runs.take("adopt"):
            adopt.forget(deps.state_dir)
        return {}

    @app.post("/api/start", status_code=202)
    def start() -> dict:
        starter.start()
        return {}

    @app.post("/api/stop", status_code=202)
    def stop() -> dict:
        starter.stop()
        return {}

    @app.get("/api/progress")
    def progress() -> dict:
        return asdict(starter.progress())

    @app.post("/api/setup-link")
    def link() -> Response:
        try:
            c = find_steward(deps.engine)
            if c is None:
                return _bad_answer()
            return JSONResponse({"link": setup_link(deps.engine, c)})
        except AlreadySetUp:
            return JSONResponse({"already": True})
        except (BadAnswer, EngineError):
            return _bad_answer()

    @app.post("/api/hints", status_code=204)
    def hints(body: HintsBody) -> Response:
        """The setup page's browser: its OS, processor, cores and battery, for the machine check to weigh."""
        checker.set_hints(Hints(**body.model_dump()))
        return Response(status_code=204)

    @app.post("/api/machine-check", status_code=202)
    def check() -> dict:
        checker.start()
        return {}

    @app.get("/api/machine-check")
    def check_status() -> dict:
        return checker.status()

    @app.post("/api/laptop")
    def answer_laptop(body: LaptopBody) -> dict:
        checker.answer_laptop(body.laptop)
        return checker.status()

    @app.get("/api/steward-log")
    def steward_log() -> dict:
        """Steward's own last lines, for the screen after it didn't answer or compose couldn't start it."""
        try:
            c = find_steward(deps.engine)
            text = deps.engine.logs(c.id, LOG_LINES) if c is not None else ""
        except EngineError:
            text = ""
        return {"lines": text.splitlines()[-LOG_LINES:]}

    @app.get("/api/backups/folder")
    def backup_folder() -> Response:
        """Where backups go, as the person's computer names it (None: in Steward's volume), the folder in Documents to
        suggest, the kind of computer, and whether the install is adopted, whose folder its compose file decides."""
        try:
            kind = host_kind(deps.engine.info(), deps.host_documents)
            folder, adopted = backups_folder.current(deps, kind)
        except EngineError:
            return JSONResponse({"error": "no_docker"}, status_code=503)
        return JSONResponse({"folder": folder, "suggested": backups_folder.suggested(deps.host_documents, kind),
                             "kind": kind, "adopted": adopted})

    @app.put("/api/backups/folder")
    def choose_backup_folder(body: FolderBody) -> Response:
        """Back up to this folder from now on. Nothing already backed up moves."""
        try:
            return JSONResponse({"folder": backups_folder.use(deps, body.path)})
        except (BadFolder, FolderUnusable) as e:
            return JSONResponse({"error": e.code}, status_code=422)
        except NotHere as e:
            return JSONResponse({"error": e.code}, status_code=409)
        except (ComposeError, OSError):    # compose failed, or there was no project to change
            return JSONResponse({"error": "compose"}, status_code=502)
        except EngineError:
            return JSONResponse({"error": "no_docker"}, status_code=503)

    @app.get("/api/restore-from")
    def restore_from() -> Response:
        """The folder of another computer's backups bound read-only now, whether one can be chosen here and if not
        why, and Steward's own account of a restore."""
        try:
            return JSONResponse(restore_new.view(deps))
        except EngineError:
            return JSONResponse({"error": "no_docker"}, status_code=503)

    @app.put("/api/restore-from")
    def choose_restore_from(body: RestoreFromBody) -> Response:
        """Bind this folder read-only for a restore on a new computer, or (null) stop reading the one bound."""
        try:
            if body.path is None:
                restore_new.stop_reading(deps)
                return JSONResponse({"folder": None})
            return JSONResponse({"folder": restore_new.use(deps, body.path)})
        except (BadFolder, FolderUnusable) as e:
            return JSONResponse({"error": e.code}, status_code=422)
        except restore_new.NotHere as e:
            return JSONResponse({"error": e.code}, status_code=409)
        except (ComposeError, OSError):    # compose failed, or there was no project to change
            return JSONResponse({"error": "compose"}, status_code=502)
        except EngineError:
            return JSONResponse({"error": "no_docker"}, status_code=503)

    @app.post("/api/restore-from/link")
    def restore_from_link() -> Response:
        """The one-time setup link, to this computer's Steward, opened on its restore screen."""
        try:
            return JSONResponse({"link": restore_new.link(deps)})
        except restore_new.NotHere as e:
            return JSONResponse({"error": e.code}, status_code=409)
        except BadAnswer:
            return JSONResponse({"error": "bad_answer"}, status_code=502)
        except EngineError:
            return JSONResponse({"error": "no_docker"}, status_code=503)

    @app.get("/api/restore-from/down")
    def restore_from_down() -> Response:
        """What a Steward that isn't running says of a restore on a new computer, asked of a runner of its image.
        The screen asks once it finds Steward down; null while Steward runs."""
        try:
            return JSONResponse({"status": restore_new.down(deps)})
        except EngineError:
            return JSONResponse({"error": "no_docker"}, status_code=503)

    @app.post("/api/restore-from/finish")
    def restore_from_finish(body: NoBody | None = None) -> Response:
        """Finish the restore that Steward's own start left half done: its outcome, and Steward's code when it
        refused. It takes nothing: no key, no folder, no run."""
        try:
            return JSONResponse(restore_new.finish(deps))
        except restore_new.NotHere as e:
            return JSONResponse({"error": e.code}, status_code=409)
        except (EngineError, ValueError):
            return JSONResponse({"error": "no_docker"}, status_code=503)

    @app.get("/api/update")
    def update() -> dict:
        """Whether the check is on, whether one runs now, the newer release it found, and whether the install updates
        by hand (adopted, Decision 2). A check that is due starts on a thread; nothing is announced while it runs."""
        on = updates.enabled(deps.state_dir)
        try:
            target = targets.current(deps)
        except EngineError:
            target = None
        current = updates.installed_version(target, read_install(deps.state_dir))
        checking = on and current is not None and update_check.start_if_due()
        notice = updates.kept(deps.state_dir, current) if on and current is not None and not checking else None
        return {"enabled": on, "checking": checking, "by_hand": target is not None and target.kind == "adopted",
                "notice": notice and {"version": notice.version, "notes_url": notice.notes_url}}

    @app.put("/api/settings")
    def settings(body: SettingsBody) -> dict:
        updates.set_enabled(deps.state_dir, body.update_check)
        return {"update_check": body.update_check}

    @app.post("/api/update", status_code=202)
    def start_update(body: UpdateBody) -> Response:
        """Update to the version the notice offers, on a thread; the window follows /api/update/progress. Refused while
        any run holds the install's claim, or an update or a restore is unfinished."""
        try:
            updater.start(body.version)
        except NotOffered:
            return JSONResponse({"error": "not_offered"}, status_code=409)
        return JSONResponse({}, status_code=202)

    @app.get("/api/update/progress")
    def update_progress() -> dict:
        return updater.progress()

    @app.post("/api/update/resume", status_code=202)
    def resume_update() -> dict:
        """Try Again on a stuck update, or finish one cut off: to all-new or all-old."""
        updater.resume_in_background()
        return {}

    @app.get("/api/backups")
    def backups() -> Response:
        """The backup runs and kept sets, newest first, and whether this install's Steward can restore them here."""
        try:
            return JSONResponse(asdict(restorer.view()))
        except EngineError:
            return JSONResponse({"error": "no_docker"}, status_code=503)

    @app.post("/api/restore", status_code=202)
    def start_restore(body: RestoreBody) -> Response:
        """Put back one backup run ({"stamp"}) or one kept set ({"kept"}, the Undo), on a thread; the window follows
        /api/restore/progress. Refused while any run holds the install's claim, or an update is unfinished. A restore
        cut off earlier is finished first, by Steward's own restore."""
        given = [(kind, v) for kind, v in (("stamp", body.stamp), ("kept", body.kept)) if v is not None]
        if len(given) != 1 or not STAMP_RE.fullmatch(given[0][1]):
            return JSONResponse({"error": "bad_body"}, status_code=422)
        try:
            restorer.start(*given[0])
        except NotSupported:
            return JSONResponse({"error": "not_supported"}, status_code=409)
        except EngineError:
            return JSONResponse({"error": "no_docker"}, status_code=503)
        return JSONResponse({}, status_code=202)

    @app.post("/api/restore/resume", status_code=202)
    def resume_restore() -> dict:
        """Finish the restore that was cut off, or that a window was closed in, on a thread; the window follows
        /api/restore/progress."""
        restorer.resume_in_background()
        return {}

    @app.get("/api/restore/progress")
    def restore_progress() -> dict:
        return restorer.progress()

    @app.delete("/api/kept/{kept_id}")
    def remove_kept(kept_id: str) -> Response:
        """Delete one kept set. It can't be undone; the window asks first."""
        if not STAMP_RE.fullmatch(kept_id):
            return _not_found()
        try:
            restorer.remove_kept(kept_id)
        except NotFound:
            return _not_found()
        except NotSupported:
            return JSONResponse({"error": "not_supported"}, status_code=409)
        except restore_flow.Busy as e:
            return _busy(e.who)
        except (BadAnswer, EngineError):
            return _bad_answer()
        return JSONResponse({"removed": kept_id})

    @app.get("/api/members")
    def members() -> Response:
        """Who is in the household, for Reset a password: each one's username, name and Person 1, Person 2 or
        member."""
        try:
            return JSONResponse([asdict(m) for m in password.members(deps)])
        except password.NotSupported:
            return JSONResponse({"error": "not_supported"}, status_code=409)
        except BadAnswer:
            return _bad_answer()
        except EngineError:
            return JSONResponse({"error": "no_docker"}, status_code=503)

    @app.post("/api/reset-password")
    async def reset_password(request: Request) -> Response:
        """Set a new password for one member with Steward's own reset. The body is read here, not by a model, so no
        refusal can echo it; the password goes to the reset's standard input only."""
        raw = await _body_up_to(request, MAX_RESET_BODY)
        given = _reset_body(raw) if raw is not None else None
        raw = None
        if given is None:
            return JSONResponse({"error": "bad_request"}, status_code=422)
        try:
            outcome, message = await run_in_threadpool(password.reset, deps, *given)
        except password.NotSupported:
            return JSONResponse({"error": "not_supported"}, status_code=409)
        except EngineError:
            return JSONResponse({"error": "no_docker"}, status_code=503)
        finally:
            given = None
        if outcome == "done":
            return JSONResponse({"done": True})
        if outcome == "weak":
            return JSONResponse({"error": "weak", "message": message}, status_code=422)
        if outcome == "no_user":
            return JSONResponse({"error": "no_user"}, status_code=404)
        return JSONResponse({"error": "failed"}, status_code=502)

    @app.get("/api/phone")
    def phone_progress() -> dict:
        """Phone access: where turning it on is, Tailscale's sign-in link while it needs one (only here), the
        settings still missing, and Steward's address on the tailnet."""
        return phone.progress()

    # Each run that changes the install (phone access, Ask, a local model's place or download, the backup folder, an
    # update, a restore, a start, adopting) takes the install's one claim. While another holds it, the route raises
    # runs.Busy, answered as 409 {"error": "busy", "who": ...} by busy() below; while an update or a restore waits to
    # be finished, runs.Unfinished, answered as 409 {"error": "unfinished", "who": ...} by unfinished_run() below.

    @app.post("/api/phone/on", status_code=202)
    def phone_on(body: NoBody | None = None) -> Response:
        phone.turn_on()
        return JSONResponse({}, status_code=202)

    @app.post("/api/phone/check", status_code=202)
    def phone_check(body: NoBody | None = None) -> Response:
        phone.recheck()
        return JSONResponse({}, status_code=202)

    @app.post("/api/phone/use-name", status_code=202)
    def phone_use_name(body: NoBody | None = None) -> Response:
        """Go on with the numbered name Tailscale gave the device, when the run waits on that."""
        try:
            phone.use_name()
        except NotReported:
            return JSONResponse({"error": "not_reported"}, status_code=409)
        return JSONResponse({}, status_code=202)

    @app.post("/api/phone/off", status_code=202)
    def phone_off(body: NoBody | None = None) -> Response:
        phone.turn_off()
        return JSONResponse({}, status_code=202)

    @app.post("/api/phone/move", status_code=202)
    def phone_move(body: MoveBody) -> Response:
        """Move Steward to the name the sidecar reports now, after a rename; any other name is refused."""
        try:
            phone.move_to(body.name)
        except NotReported:
            return JSONResponse({"error": "not_reported"}, status_code=409)
        return JSONResponse({}, status_code=202)

    @app.get("/api/ask")
    def ask_progress() -> dict:
        """Ask: where turning it on or off is, the download's bytes, and then what the gateway itself says (its name
        check, its key, its pairing)."""
        got = ask.progress()
        if got["phase"] == "on":
            eval_once("names")
        return got

    @app.post("/api/ask/on", status_code=202)
    def ask_on(body: NoBody | None = None) -> Response:
        """Turn Ask on, on a thread. It takes no body: the Claude key never comes this way. The answer is the phase
        the run is at, so the window ticks no step before it is done."""
        ask.turn_on()
        return JSONResponse({"phase": ask.progress()["phase"]}, status_code=202)

    @app.post("/api/ask/off", status_code=202)
    def ask_off(body: NoBody | None = None) -> Response:
        """Turn Ask off, on a thread: the gateway stopped, its key, pairing and models kept. While an off goes, it
        starts nothing more; the screen follows that one."""
        ask.turn_off()
        return JSONResponse({}, status_code=202)

    @app.post("/api/ask/key")
    async def ask_key(request: Request) -> Response:
        """Give the gateway the Claude key typed in the window. The body is read here, not by a model, so no refusal
        can echo it; the key goes to the gateway's set-key on its standard input only, and what set-key prints is
        never read. Then the gateway's own check says whether Anthropic took it."""
        raw = await _body_up_to(request, MAX_KEY_BODY)
        key = key_from_body(raw) if raw is not None else None
        raw = None
        if key is None:
            return JSONResponse({"error": "bad_key"}, status_code=422)
        try:
            outcome = await run_in_threadpool(ask.give_key, key)
        except NotReady:
            return JSONResponse({"error": "not_ready"}, status_code=409)
        finally:
            key = None
        if outcome == "billing":            # the key is good and kept; the account has no credits
            return JSONResponse({"saved": True, "checked": False, "note": "billing"})
        if outcome in ("saved", "unchecked", "config"):     # GET /api/ask's key_note says why one wasn't checked
            return JSONResponse({"saved": True, "checked": outcome == "saved"})
        if outcome == "refused":
            return JSONResponse({"error": "refused"}, status_code=422)
        if outcome == "refused_kept":       # refused, and the gateway couldn't remove it: it still holds that key
            return JSONResponse({"error": "refused_kept"}, status_code=502)
        if outcome == "unsure":             # set-key was cut off while the gateway had a key: which it holds isn't known
            return JSONResponse({"error": "unsure"}, status_code=502)
        return JSONResponse({"error": "failed"}, status_code=502)

    @app.delete("/api/ask/key")
    def ask_remove_key() -> Response:
        """Have the gateway remove its Claude key: whether there was one. The window asks first, and says it can't be
        undone here."""
        try:
            removed = ask.remove_key()
        except NotReady:
            return JSONResponse({"error": "not_ready"}, status_code=409)
        except BadAnswer:
            return _bad_answer()
        return JSONResponse({"removed": removed})

    @app.post("/api/ask/code")
    def ask_code(body: NoBody | None = None) -> Response:
        """Have the gateway make a pairing code for a person to read here and type into Steward. The code comes back
        in GET /api/ask alone, never in this answer."""
        try:
            ask.new_code()
        except NotReady:
            return JSONResponse({"error": "not_ready"}, status_code=409)
        except BadAnswer:
            return _bad_answer()
        return JSONResponse({})

    # A local model, once Ask is on. Each route answers 409 not_on before then.

    @app.get("/api/ask/model")
    def model_progress() -> Response:
        """Where a local model runs, where it could, which models are there, and a download going or stopped."""
        if not models.on():
            return _not_on()
        got = models.progress()
        if got["have"]["sorting"]:
            eval_once("sorting")
        return JSONResponse(got)

    @app.post("/api/ask/model/where", status_code=202)
    def model_where(body: WhereBody) -> Response:
        """Run a local model in Docker or in Ollama's own app, or stop using it, on a thread. Models stay."""
        if not models.on():
            return _not_on()
        try:
            models.choose(body.where)
        except ModelNotOffered:
            return _not_offered()
        return JSONResponse({}, status_code=202)

    @app.post("/api/ask/model/app-check")
    def model_app_check(body: NoBody | None = None) -> Response:
        """Whether Ollama's own app answers the gateway on this computer, and its version."""
        return JSONResponse(models.check_app()) if models.on() else _not_on()

    @app.post("/api/ask/model/pull", status_code=202)
    def model_pull(body: PullBody) -> Response:
        """Download one of this release's two models where the model runs; the window follows GET /api/ask/model."""
        if not models.on():
            return _not_on()
        try:
            models.pull(body.which)
        except ModelNotOffered:
            return _not_offered()
        return JSONResponse({}, status_code=202)

    @app.post("/api/ask/model/cancel", status_code=202)
    def model_cancel(body: NoBody | None = None) -> Response:
        """Stop the download. Pulling again carries on from where it stopped."""
        if not models.on():
            return _not_on()
        models.cancel()
        return JSONResponse({}, status_code=202)

    @app.get("/api/busy")
    def busy_with() -> dict:
        """What a change would be refused for now, so the window's line changes or goes once it is over: `who`, the
        run holding the install's claim; `unfinished`, an update or a restore waiting to be finished (its resume may
        be the run that holds the claim)."""
        return {"who": deps.runs.who(), "unfinished": deps.runs.unfinished()}      # who "window": handed over

    @app.exception_handler(Busy)
    def busy(_request, exc: Busy) -> Response:
        """Another run holds the install's claim: nothing was started, and nothing changed. The answer names it."""
        return _busy(exc.who)

    @app.exception_handler(Unfinished)
    def unfinished_run(_request, exc: Unfinished) -> Response:
        """An update or a restore waits to be finished: nothing was started, and nothing changed. The answer names
        which."""
        return _unfinished(exc.who)

    @app.exception_handler(RequestValidationError)
    def bad_body(_request, _exc) -> Response:
        """A body of another shape, answered without echoing it: a folder path names the person."""
        return JSONResponse({"error": "bad_body"}, status_code=422)

    return app


def start_lines(token: str) -> str:
    return ("Steward's setup is running.\n"
            "Open this address in your browser:\n"
            "\n"
            f"    http://127.0.0.1:{PORT}/#{token}\n"
            "\n"
            "You can close this terminal. Setup closes itself after 15 minutes with nothing going; Steward keeps running.\n"
            "To open setup again: in Docker Desktop, under Containers, press the play button beside steward-manager,\n"
            "then open the address in its Logs.")


def host_documents(env: Mapping[str, str] = os.environ) -> str | None:
    """STEWARD_HOST_DOCUMENTS, the Documents folder the pasted line names, when it is in its shape (engine's
    documents_ok: at most MAX_DOCUMENTS characters with no control character); else None."""
    value = env.get("STEWARD_HOST_DOCUMENTS", "")
    return value if documents_ok(value) else None


def documents_raw(env: Mapping[str, str] = os.environ) -> str | None:
    """STEWARD_HOST_DOCUMENTS as the pasted line gave it, "" when it gave an empty one, so a start can say why it
    made no backup folder (backups_folder.documents_problem). None when it isn't set, is longer than MAX_DOCUMENTS
    characters or holds a control character. It is never used as a path: host_documents is."""
    value = env.get("STEWARD_HOST_DOCUMENTS")
    return value if value == "" or documents_ok(value) else None


def _resume_both(updater: Updater, restorer: Restorer, state: Path) -> None:
    """An update and a restore both wait: each is resumed, one after the other, since one claim serves the install.
    An unfinished update goes first, as nothing else may run until it is finished. Then the restore, which starts
    Steward again. Then a finished update's leftover copy, which only a running Steward removes. One that can't
    start now (another run holds the claim, or the update is still unfinished) is left as it is: the window says it
    waits, with its button."""
    for due, resume in ((unfinished, updater.resume), (restore_flow.unfinished, restorer.resume),
                        (leftover, updater.resume)):
        if due(state):
            with contextlib.suppress(Busy, Unfinished):
                resume()


def serve() -> None:
    """`python -m steward_manager`. An update or a restore the last window didn't finish is resumed before it
    listens; when both wait, both are, one after the other on one thread. Before any of that the window settles what
    a hand-over or a paste left, whole or cut off (window.settle): a window another one stands in place of says which
    one to start and returns, without listening, a token or a resume. It serves until the window has gone unused for IDLE_S with nothing going (Idle),
    then returns, so the container exits 0 and stays for the next start. A resume counts as going until it ends. It
    never returns under a run: when one began as the server closed, it listens again and the 15 minutes start
    over. A window that handed over to its successor takes no new run (runs.Replaced) and returns once
    window.HANDED_S have passed and none is going."""
    engine = Engine()
    if window.settle(engine) == "previous":     # a newer window stands, under the name: say so, and exit
        print(window.PREVIOUS_LINES, flush=True)
        return
    token = secrets.token_urlsafe(32)
    state = STATE
    resuming = threading.Event()        # both resumes on their one thread: no claim is held between the two
    idle = Idle(busy=lambda: resuming.is_set() or app.state.busy())

    def compose_at(folder: Path) -> Compose:
        """Compose on a project folder, with the profiles the install record turns on as it is when compose runs."""
        return Compose(folder, profiles=lambda: profiles(read_install(state)))

    deps = Deps(engine=engine, compose=compose_at(state / PROJECT), registry=Registry(), verify=verify,
                state_dir=state, shipped_dir=SHIPPED, dist_dir=DIST, token=token, release_tag=release_tag(),
                now=lambda: datetime.now(timezone.utc), host_documents=host_documents(),
                documents_raw=documents_raw(),
                rehearse_rollback=os.environ.get("STEWARD_MANAGER_REHEARSE_ROLLBACK") == "1", compose_at=compose_at,
                idle=idle)
    app = create_app(deps)

    def resume_both() -> None:
        try:
            _resume_both(app.state.updater, app.state.restorer, state)
        finally:
            resuming.clear()

    update_waits = unfinished(state) or leftover(state)         # leftover: a finished update's copy, removed now
    if update_waits and restore_flow.unfinished(state):
        resuming.set()
        threading.Thread(target=resume_both, name="steward-resume-both", daemon=True).start()
    elif update_waits:
        app.state.updater.resume_in_background()
    elif restore_flow.unfinished(state):
        app.state.restorer.resume_in_background()
    print(start_lines(token), flush=True)      # flushed: under `docker run` without a terminal, stdout is buffered
    while _listen(app, idle):           # it closed itself as a run began: the run keeps its window
        idle.touch()


def _listen(app: FastAPI, idle: Idle) -> bool:
    """Serves until the window closes itself or the server is ended from outside (a signal: `docker stop`, Ctrl-C).
    True when it closed itself and may not exit: between the look that found it idle and uvicorn's last answer a
    request started a run, and the window never exits under a run. The caller listens again, on a new server."""
    listener = uvicorn.Server(uvicorn.Config(app, host=os.environ.get("STEWARD_MANAGER_LISTEN", "127.0.0.1"),
                                             port=PORT, access_log=False, log_config=None))
    ended, closed = threading.Event(), threading.Event()

    def close() -> None:
        closed.set()
        listener.should_exit = True     # uvicorn stops taking requests, finishes the ones it has and returns

    threading.Thread(target=idle.watch, args=(close,), kwargs={"sleep": ended.wait, "ended": ended.is_set},
                     name="steward-idle", daemon=True).start()
    try:
        listener.run()
    finally:                            # however the server ended, the watch ends with it
        ended.set()
    return closed.is_set() and idle.stays()
