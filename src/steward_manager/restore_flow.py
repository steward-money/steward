"""Restoring from the window (spec 8.2): a night's backup run, or a kept set (the Undo), put back by Steward's own
`steward restore`. The manager decides nothing about the books; it only runs Steward's commands in order.

1. checking: `steward restore --check` in Steward's running container. A copy that won't restore whole (another key,
   a missing book, a newer Steward) is refused here, with Steward's reason, and nothing stops.
2. stopping: the record of this restore is written to the manager's volume, then Steward's container stops.
3. restoring: `steward restore` in a runner of Steward's own image, on its mounts. One cut off earlier is finished
   first (`--resume`), then this one runs.
4. starting: Steward's container starts again whatever happened (a refused restore leaves the books as they were),
   and has RESTORE_WAIT_S to answer.

The record is how a restore cut off, or a window closed mid-restore, is finished: at the next start, or by Finish the
restore, the runner finishes Steward's own restore (Steward stopped first when it was started again since) and Steward
starts. Until then every other change is refused as unfinished (runs.py). A new restore keeps a record from before
until Steward has stopped, and the record stays while Steward may still hold a restore cut off (no answer, a finish
that failed, or Steward still saying interrupted). One that no runner can finish here (no paths for one, or an image
without a digest) is forgotten and said as cant_finish, so the window is never held by it. It holds the source and the
kept set's id, nothing Steward printed.
An image without the four commands in NEEDS is offered nothing. Nothing here logs."""
import contextlib
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, get_args

from steward_manager import targets
from steward_manager.engine import DIGEST_RE, STAMP_RE, EngineError, ExecCmd, ExecResult
from steward_manager.project import _write, read_install
from steward_manager.runs import Busy, Claim
from steward_manager.steward_exec import BadAnswer, healthy, one_line
from steward_manager.update import own_paths

if TYPE_CHECKING:
    from steward_manager.engine import Container
    from steward_manager.server import Deps
    from steward_manager.targets import Target

NEEDS = frozenset({"paths", "backups", "restore", "remove-kept"})
RESTORE_FILE = "restore.json"
RESTORE_WAIT_S = 900                     # migrations run before Steward answers
RESTORE_EVERY_S = 5
MAX_TEXT = 1000                          # a folder's name or a time, as Steward shows it

RestoreError = Literal["not_supported", "refused", "restore", "no_answer", "cant_finish"]
State = Literal["checking", "stopping", "restoring", "starting", "done", "failed"]
Kind = Literal["stamp", "kept"]
# What `steward restore` refuses with (Task 2's codes).
Refusal = Literal["running", "interrupted", "no_install", "no_copy", "incomplete", "wrong_key", "damaged", "linked",
                  "newer", "disk", "no_kept"]
SOURCE_ENV = {"stamp": "STEWARD_RESTORE_STAMP", "kept": "STEWARD_RESTORE_KEPT"}
PHASES = frozenset({"stopping", "restoring", "starting"})
RUN_KEYS = frozenset({"stamp", "made_at", "files"})
KEPT_KEYS = frozenset({"id", "made_at", "restored"})


@dataclass(frozen=True)
class View:
    folder: str | None
    runs: list[dict]
    kept: list[dict]
    can_restore: bool


class NotSupported(Exception):
    """Steward's image hasn't the commands a restore from the window needs, or there is no install."""


class NotFound(Exception):
    """No kept set by that id."""


class _Failed(Exception):
    def __init__(self, error: RestoreError, refused: str | None = None) -> None:
        super().__init__(error)
        self.error = error
        self.refused = refused


def _source(kind: object, ident: object) -> tuple[Kind, str]:
    if kind not in SOURCE_ENV or not isinstance(ident, str) or not STAMP_RE.fullmatch(ident):
        raise ValueError("a restore is of a run's stamp or a kept set's id")
    return kind, ident


# The record

def _read_record(state: Path) -> dict | None:
    try:
        d = json.loads((state / RESTORE_FILE).read_bytes())
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or set(d) != {"kind", "id", "phase", "kept"} or d["phase"] not in PHASES:
        return None
    try:
        _source(d["kind"], d["id"])
    except ValueError:
        return None
    if d["kept"] is not None and not (isinstance(d["kept"], str) and STAMP_RE.fullmatch(d["kept"])):
        return None
    return d


def _write_record(state: Path, kind: str, ident: str, phase: str, kept: str | None) -> None:
    record = {"kind": kind, "id": ident, "phase": phase, "kept": kept}
    _write(state / RESTORE_FILE, (json.dumps(record) + "\n").encode(), mode=0o600)


def _forget(state: Path) -> None:
    (state / RESTORE_FILE).unlink(missing_ok=True)


def unfinished(state: Path) -> bool:
    """A restore was cut off after its record was written: the window finishes it."""
    return _read_record(state) is not None


# Steward's answers

def _answer(r: ExecResult) -> dict | None:
    try:
        a = one_line(r.stdout)
    except BadAnswer:
        return None
    return a if isinstance(a, dict) else None


def _refusal(a: dict | None) -> str | None:
    code = a.get("refused") if a is not None else None
    return code if code in get_args(Refusal) else None


def _kept(a: dict | None) -> str | None:
    kept = a.get("kept") if a is not None else None
    return kept if isinstance(kept, str) and STAMP_RE.fullmatch(kept) else None


def _text(v: object) -> bool:
    return isinstance(v, str) and 0 < len(v) <= MAX_TEXT and v.isprintable()


def _run_ok(r: object) -> bool:
    return (isinstance(r, dict) and set(r) == RUN_KEYS and isinstance(r["stamp"], str)
            and bool(STAMP_RE.fullmatch(r["stamp"])) and _text(r["made_at"])
            and type(r["files"]) is int and r["files"] >= 0)


def _kept_ok(k: object) -> bool:
    return (isinstance(k, dict) and set(k) == KEPT_KEYS and isinstance(k["id"], str)
            and bool(STAMP_RE.fullmatch(k["id"])) and _text(k["made_at"]) and _text(k["restored"]))


def _backups(a: object) -> tuple[str | None, list[dict], list[dict]]:
    """`steward backups --json`, when it is of its shape; else nothing."""
    if not isinstance(a, dict) or set(a) != {"folder", "runs", "kept"} or not (a["folder"] is None or _text(a["folder"])) \
            or not isinstance(a["runs"], list) or not isinstance(a["kept"], list) \
            or not all(_run_ok(r) for r in a["runs"]) or not all(_kept_ok(k) for k in a["kept"]):
        return None, [], []
    return a["folder"], a["runs"], a["kept"]


class Restorer:
    def __init__(self, deps: "Deps", *, sleep=time.sleep, monotonic=time.monotonic) -> None:
        self._deps = deps
        self._sleep = sleep
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._running = False
        self._claim: Claim | None = None     # the install's claim, while a restore here holds it
        self._progress: dict = {"state": None, "error": None, "refused": None, "kept": None}

    # Public

    def view(self) -> View:
        """The backup runs and kept sets, newest first, as Steward lists them: asked in its container while it runs,
        else in a runner of its image on its mounts. Restore is offered only to an image with every command in NEEDS."""
        deps = self._deps
        target = targets.current(deps)
        if target is None:
            return View(folder=None, runs=[], kept=[], can_restore=False)
        c = target.container
        try:
            if c.state == "running":
                r = deps.engine.exec(c.id, ExecCmd.BACKUPS)
            else:
                env = self._env(target)
                if env is None or not DIGEST_RE.fullmatch(c.image_id):
                    return View(folder=None, runs=[], kept=[], can_restore=False)
                r = deps.engine.run_once(c.image_id, ExecCmd.BACKUPS, volumes_from=c.id, env=env)
        except (EngineError, ValueError):
            r = None
        folder, runs, kept = _backups(_answer(r) if r is not None and r.code == 0 else None)
        return View(folder=folder, runs=runs, kept=kept, can_restore=NEEDS <= target.caps)

    def start(self, kind: Kind, ident: str) -> None:
        """run() on a thread. NotSupported for an image that can't restore, Busy while a restore runs or another run
        holds the install's claim, runs.Unfinished while an update waits to be finished. A restore that was cut off
        doesn't refuse it: it is the restore's own record, and `steward restore` finishes that one first."""
        _source(kind, ident)
        if not self._begin(resuming=True):
            raise Busy("restore")
        try:
            target = targets.current(self._deps)
        except BaseException:
            self._end()
            raise
        if target is None or not NEEDS <= target.caps:
            self._end()
            raise NotSupported()
        threading.Thread(target=self._guarded, args=(self._run, kind, ident), name="steward-restore",
                         daemon=True).start()

    def run(self, kind: Kind, ident: str) -> None:
        _source(kind, ident)
        if self._begin(resuming=True):
            self._guarded(self._run, kind, ident)

    def resume(self) -> None:
        """Finish a restore that was cut off, or that the window was closed in: Steward's restore is finished by a
        runner and Steward starts. A Steward running after one cut off in the restoring step (started again here, or by
        hand) is stopped first. Running at any other step, it never stopped, or the restore finished: there is nothing
        to do."""
        if self._begin(resuming=True):
            self._guarded(self._resume_record)

    def resume_in_background(self) -> None:
        """resume() on a thread, the install's claim taken here first: Busy while another run holds it, runs.Unfinished
        while an update waits to be finished."""
        if self._begin(resuming=True):
            threading.Thread(target=self._guarded, args=(self._resume_record,), name="steward-restore-resume",
                             daemon=True).start()

    def _resume_record(self) -> None:
        record = _read_record(self._deps.state_dir)
        if record is not None:
            self._resume(record)

    def progress(self) -> dict:
        with self._lock:
            return {**self._progress, "running": self._running}

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._running

    def remove_kept(self, kept_id: str) -> None:
        """Delete one kept set (`steward remove-kept`). NotFound when Steward has none by that id."""
        if not isinstance(kept_id, str) or not STAMP_RE.fullmatch(kept_id):
            raise NotFound()
        deps = self._deps
        target = targets.current(deps)
        if target is None or not NEEDS <= target.caps:
            raise NotSupported()
        if self.busy:
            raise Busy("restore")
        r = deps.engine.exec(target.container.id, ExecCmd.REMOVE_KEPT, env={"STEWARD_KEPT_ID": kept_id})
        a = _answer(r)
        if r.code == 0 and a == {"removed": kept_id}:
            with self._lock:
                if self._progress["kept"] == kept_id:
                    self._progress["kept"] = None
            return
        if _refusal(a) == "no_kept":
            raise NotFound()
        raise BadAnswer("Steward didn't remove the kept set")

    # Around a run

    def _begin(self, *, resuming: bool = False) -> bool:
        """Take the install's claim for a restore: False while one runs here; Busy while another run holds the claim;
        runs.Unfinished while an update waits to be finished, or (not `resuming`) a restore does."""
        with self._lock:
            if self._running:
                return False
            self._claim = self._deps.runs.take("restore", resuming=resuming)
            self._running = True
            self._progress = {"state": None, "error": None, "refused": None, "kept": None}
            return True

    def _end(self) -> None:
        with self._lock:
            self._running = False
            if self._claim is not None:
                self._claim.end()
                self._claim = None

    def _guarded(self, body, *args) -> None:
        try:
            body(*args)
        except Exception:
            self._set(state="failed", error=self._progress["error"] or "restore")
        finally:
            self._end()

    def _set(self, **fields) -> None:
        with self._lock:
            self._progress = self._progress | fields

    def _env(self, target: "Target") -> dict[str, str] | None:
        """Where Steward's data, key and backups are, for a runner: as Steward said, else as the manager's own project
        sets them."""
        if target.paths is not None:
            return targets.path_env(target.paths)
        install = read_install(self._deps.state_dir)
        return targets.path_env(own_paths(install)) if install is not None else None

    # The restore

    def _run(self, kind: Kind, ident: str) -> None:
        deps, state = self._deps, self._deps.state_dir
        try:
            target = targets.current(deps)
            if target is None or not NEEDS <= target.caps:
                raise _Failed("not_supported")
            c = target.container
            env = self._env(target)
            if env is None or not DIGEST_RE.fullmatch(c.image_id):
                raise _Failed("restore")
            self._set(state="checking")
            self._check(c, kind, ident)
        except _Failed as e:
            return self._set(state="failed", error=e.error, refused=e.refused)

        # A record from before is a restore cut off that Steward may still hold: it stays as it is until Steward has
        # stopped, so a stop that fails (or a window closed at it) leaves that one to finish, never forgotten.
        before = _read_record(state)
        self._set(state="stopping")
        if before is None:
            _write_record(state, kind, ident, "stopping", None)
        failure: _Failed | None = None
        kept: str | None = None
        cut_off = False
        try:
            try:
                deps.engine.stop(c.id)
            except EngineError:
                cut_off = before is not None
                raise _Failed("restore") from None
            self._set(state="restoring")
            _write_record(state, kind, ident, "restoring", None)
            try:
                kept, cut_off = self._restore(c, env | {SOURCE_ENV[kind]: ident})
            except (EngineError, ValueError):      # Docker gave up partway: the restore may have begun
                failure, cut_off = _Failed("restore"), True
            if kept is not None:
                _write_record(state, kind, ident, "starting", kept)
        except _Failed as e:
            failure = e
        except Exception:                          # anything else still starts Steward again
            failure, cut_off = _Failed("restore"), True
        self._start(c, kept, failure, forget=not cut_off)

    def _check(self, c: "Container", kind: Kind, ident: str) -> None:
        """`steward restore --check` beside the running Steward: _Failed("refused", code) when Steward refuses the copy,
        _Failed("restore") when it couldn't say."""
        try:
            r = self._deps.engine.exec(c.id, ExecCmd.RESTORE_CHECK, env={SOURCE_ENV[kind]: ident},
                                       timeout_s=RESTORE_WAIT_S)
        except EngineError:
            raise _Failed("restore") from None
        a = _answer(r)
        if r.code == 0 and a is not None and a.get("ok") is True:
            return
        code = _refusal(a)
        raise _Failed("refused", code) if code is not None else _Failed("restore")

    def _runner(self, c: "Container", cmd: ExecCmd, env: dict[str, str]) -> tuple[int, dict | None]:
        r = self._deps.engine.run_once(c.image_id, cmd, volumes_from=c.id, env=env, timeout_s=RESTORE_WAIT_S)
        return r.code, _answer(r)

    def _restore(self, c: "Container", env: dict[str, str]) -> tuple[str | None, bool]:
        """`steward restore` in a runner, finishing one cut off earlier first. The kept set's id, and whether a
        restore may still be cut off partway (no answer from Steward, a finish of the one before that failed, or
        Steward still saying one is interrupted), so the record stays for the next window."""
        cmd_env = {k: v for k, v in env.items() if k not in SOURCE_ENV.values()}
        code, a = self._runner(c, ExecCmd.RESTORE, env)
        if code != 0 and _refusal(a) == "interrupted":
            resumed_code, resumed = self._runner(c, ExecCmd.RESTORE_RESUME, cmd_env)
            if resumed_code != 0 or resumed is None:
                return None, True                 # the one before is still cut off: nothing more runs
            code, a = self._runner(c, ExecCmd.RESTORE, env)
        if code == 0 and _kept(a) is not None:
            return _kept(a), False
        refused = _refusal(a)
        if refused == "interrupted":
            return None, True
        if refused is not None:
            raise _Failed("restore", refused)
        return None, True

    def _start(self, c: "Container", kept: str | None, failure: "_Failed | None", *, forget: bool) -> None:
        """Steward started again, whatever happened, and given RESTORE_WAIT_S to answer."""
        self._set(state="starting", kept=kept)
        answered = False
        with contextlib.suppress(EngineError):
            self._deps.engine.start(c.id)
            answered = self._wait(c)
        if forget:
            with contextlib.suppress(OSError):
                _forget(self._deps.state_dir)
        if failure is None and kept is None:
            failure = _Failed("restore")
        if failure is not None:
            return self._set(state="failed", error=failure.error, refused=failure.refused)
        if not answered:
            return self._set(state="failed", error="no_answer")
        self._set(state="done")

    def _wait(self, c: "Container") -> bool:
        deadline = self._monotonic() + RESTORE_WAIT_S
        while True:
            if healthy(self._deps.engine, c):
                return True
            if self._monotonic() >= deadline:
                return False
            self._sleep(RESTORE_EVERY_S)

    # Resuming

    def _resume(self, record: dict) -> None:
        deps, state = self._deps, self._deps.state_dir
        target = targets.current(deps)            # the manager's own Steward, or the one it adopted
        if target is None or (target.container.state == "running" and record["phase"] != "restoring"):
            return _forget(state)
        c, env = target.container, self._env(target)
        if env is None or not DIGEST_RE.fullmatch(c.image_id):
            # No runner can ever finish it here: forgotten, so nothing waits on it, and said; Steward is left running
            # (or started), and says itself what is left to do.
            return self._start(c, None, _Failed("cant_finish"), forget=True)
        if c.state == "running":                  # cut off while restoring, and Steward started again since
            self._set(state="stopping")
            try:
                deps.engine.stop(c.id)
            except EngineError:                   # nothing is changed, and the record stays to try again
                return self._set(state="failed", error="restore")
        kept, failure, cut_off = record["kept"], None, False
        self._set(state="restoring")
        try:
            code, a = self._runner(c, ExecCmd.RESTORE_RESUME, env)
            if code == 0 and _kept(a) is not None:
                kept = _kept(a)
            elif code != 0 or a is None:          # refused as running: something holds Steward's books; try again
                failure, cut_off = _Failed("restore", _refusal(a)), _refusal(a) in (None, "running")
        except (EngineError, ValueError):
            failure, cut_off = _Failed("restore"), True
        if kept is None and failure is None:      # nothing was cut off: the restore never began
            failure = _Failed("restore")
        self._start(c, kept, failure, forget=not cut_off)
