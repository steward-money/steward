"""Starting Steward, step by step: Downloaded, then Checked, then Started.

In order: the release this manager was built for, a refusal beside any Steward it didn't make, the release's digest on
ghcr.io, the download by that digest, the signature check (an image that fails it, or that couldn't be checked, is
removed, and nothing from it runs), the compose project and the install record, `compose up`, and Steward answering.
The record is written before `up`, so a start that fails after it (port 8420 taken, Docker restarted) is tried again
as this window's own install, never refused by its own leftovers. Each failure marks its step failed and nothing after
it runs. Stop skips the steps left and stops Steward if it is up; nothing here removes a volume.

On Windows and Mac a fresh install also gets its backup folder, Documents\\Steward backups as the pasted line names
Documents: after the signature check and before the project is written, the checked image proves Steward's user can
write there, and only then does the project bind it. A folder that can't be used leaves the backups in the volume and
says why in the progress, and so does a start that tries none (Linux, or a line that named no Documents folder); the
start goes on.

Once there is a record, a start is `compose up` on the project as written: the digest it pins was downloaded and
checked when the record was made, so nothing is resolved or pulled, and it needs no network. One file may be written
first: with phone access on, the override, from the record, so an install from before the sidecar's serve config was
inline starts too (`runs.refresh_override`). That holds for a manager from another release than the record's too: it
starts the release the record names and replaces no image. Replacing Steward's image means an update, with a backup first and a way back, and that is project 3b.

Nothing here logs: compose's and Steward's output stay out of the progress the screen reads."""
import contextlib
import threading
import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal

from steward_manager import existing, signed
from steward_manager.compose import ComposeError
from steward_manager.backups_folder import (FolderUnusable, StartProblem, documents_problem, in_documents,
                                            made_at_start, place)
from steward_manager.engine import DockerUnreachable, EngineError, EngineInfo, no_space
from steward_manager.hostpath import BadFolder, drive_roots, host_kind, to_shown
from steward_manager.project import Install, read_install, write_install, write_project
from steward_manager.registry import RegistryError
from steward_manager.release import STEWARD_IMAGE, version
from steward_manager.runs import Claim, bound, change_install, refresh_override
from steward_manager.steward_exec import find_steward, healthy

if TYPE_CHECKING:
    from steward_manager.server import Deps

StepId = Literal["download", "check", "start"]
StepState = Literal["waiting", "running", "done", "failed"]
ErrorCode = Literal["no_release", "no_docker", "existing", "offline", "disk_full", "not_signed", "unchecked",
                    "port_taken", "no_answer", "compose"]
HEALTH_WAIT_S = 180
HEALTH_EVERY_S = 1
PORT_TAKEN = ("port is already allocated", "address already in use")


@dataclass
class Step:
    id: StepId
    state: StepState = "waiting"
    done_bytes: int = 0
    total_bytes: int = 0


def _steps() -> list[Step]:
    return [Step("download"), Step("check"), Step("start")]


@dataclass
class Progress:
    """`finished` once the run is over, however it ended; it succeeded when `error` is None and it wasn't stopped."""
    steps: list[Step] = field(default_factory=_steps)
    error: ErrorCode | None = None
    finished: bool = False
    stopped: bool = False
    # Where a fresh start's copies go, once it has written the project: the backup folder it made ({"folder": the
    # person's path, "problem": None}) or why there is none ({"folder": None, "problem": a StartProblem}). None
    # before that, and on a start from the record, which makes no folder.
    backups: dict | None = None


class _Failed(Exception):
    def __init__(self, error: ErrorCode) -> None:
        super().__init__(error)
        self.error = error


class _Stopped(Exception):
    pass


def _iso(deps: "Deps") -> str:
    return deps.now().isoformat().replace("+00:00", "Z")


class Starter:
    def __init__(self, deps: "Deps", *, sleep=time.sleep, monotonic=time.monotonic) -> None:
        self._deps = deps
        self._sleep = sleep
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._progress = Progress()
        self._running = False
        self._claim: Claim | None = None  # the install's claim, while a run here holds it
        self._stop = threading.Event()
        self._up = False                  # compose up ran in this run, so Steward may be up
        self._digest = ""                 # the release's digest on ghcr.io, once resolved
        self._info: EngineInfo | None = None

    # Public

    def start(self) -> None:
        """run() on a thread. A second call while one runs does nothing; runs.Busy while another run holds the
        install's claim."""
        if self._begin():
            threading.Thread(target=self._body, name="steward-start", daemon=True).start()

    def run(self) -> None:
        if self._begin():
            self._body()

    def stop(self) -> None:
        """Skip the steps left, and stop Steward if it is up. With no run going, it stops a running Steward of the
        manager's own, under the install's claim: runs.Busy while another run holds it. Stopping is always safe, so an
        update or a restore that waits to be finished doesn't refuse it."""
        with self._lock:
            running = self._running
            if running:
                self._stop.set()
                return
            claim = self._deps.runs.take("start", stopping=True)
            self._stop.set()
            self._progress.stopped = self._progress.finished = True
        with claim, contextlib.suppress(EngineError, ComposeError):
            c = find_steward(self._deps.engine)
            if c is not None and c.state == "running":
                self._deps.compose.stop()

    def progress(self) -> Progress:
        """A copy of where the run is, safe to read from another thread."""
        with self._lock:
            p = self._progress
            return Progress(steps=[Step(s.id, s.state, s.done_bytes, s.total_bytes) for s in p.steps], error=p.error,
                            finished=p.finished, stopped=p.stopped, backups=p.backups and dict(p.backups))

    # The run

    def _begin(self) -> bool:
        with self._lock:
            if self._running:
                return False
            self._claim = self._deps.runs.take("start")
            self._running = True
            self._up = False
            self._stop.clear()
            self._progress = Progress()
            return True

    def _step(self, i: int, state: StepState) -> None:
        with self._lock:
            self._progress.steps[i].state = state

    def _bytes(self, done: int, total: int) -> None:
        with self._lock:
            download = self._progress.steps[0]
            download.done_bytes, download.total_bytes = done, total

    def _check_stop(self) -> None:
        if self._stop.is_set():
            raise _Stopped()

    def _body(self) -> None:
        try:
            self._steps_run()
        finally:                     # the claim is given up even when the process is going
            with self._lock:
                self._running = False
                if self._claim is not None:
                    self._claim.end()
                    self._claim = None

    def _steps_run(self) -> None:
        error: ErrorCode | None = None
        stopped = False
        try:
            works = (self._recorded,) if self._find_own() else (self._download, self._check, self._write)
            for work in (*works, self._start):
                self._check_stop()
                work()
        except _Failed as e:
            error = e.error
        except _Stopped:
            stopped = True
        except DockerUnreachable:
            error = "no_docker"
        except Exception:              # a crash ends the run with words on the screen, never a step left running
            error = "compose"
        if error is None and self._stop.is_set():      # Stop came as the last step finished: it still stops
            stopped = True
        if stopped and self._up:
            with contextlib.suppress(EngineError, ComposeError):
                self._deps.compose.stop()
        with self._lock:
            for s in self._progress.steps:
                if s.state == "running":
                    s.state = "waiting" if stopped else "failed"
            self._progress.error = error
            self._progress.stopped = stopped
            self._progress.finished = True
            self._running = False
            if self._claim is not None:
                self._claim.end()
                self._claim = None

    def _find_own(self) -> Install | None:
        """This window's own install, if an earlier run made one, whatever release made it; refuses a build with no tag
        and any Steward this manager didn't make, adopted or not."""
        deps = self._deps
        if deps.release_tag is None:
            raise _Failed("no_release")
        found = existing.find(deps.engine, deps.state_dir)
        if found.foreign or found.adopted is not None:
            raise _Failed("existing")
        return found.own

    def _recorded(self) -> None:
        """Downloaded and checked when the record was made, as the digest the project pins. With phone access on, the
        override is written again from the record, for a project from before the serve config was inline. Before
        that, a recorded folder is proved again (_reprove)."""
        self._step(0, "done")
        self._step(1, "done")
        self._reprove()
        refresh_override(self._deps, self._claim)

    def _reprove(self) -> None:
        """A start from the record binds a recorded folder only while it is proved to be on the person's computer
        (runs.bound, `proven`). One recorded while this computer was read as a Mac, on Windows from Command Prompt,
        may be inside Docker's own VM: it is taken out of the record and the override before anything starts, so
        backups go to Steward's own volume, where Steward and the window both say they need a folder, and the
        progress says why (`unproven`). Any other refusal is left as it was. Docker not answering ends the start as
        it does elsewhere."""
        deps = self._deps
        install = read_install(deps.state_dir)
        if install is None or (install.backup_folder is None and install.restore_from is None):
            return
        info = deps.engine.info()
        gone: dict = {}
        for name, alone in (("backup_folder", replace(install, restore_from=None)),
                            ("restore_from", replace(install, backup_folder=None, drive_root=None))):
            try:
                bound(alone, info, deps.host_documents, proven=True)
            except BadFolder as e:
                if e.code == "unproven":
                    gone[name] = None
        if not gone:
            return
        if "backup_folder" in gone:
            gone["drive_root"] = None
        change_install(deps, self._claim, lambda now: replace(now, **gone), project="override")
        if "backup_folder" in gone:
            with self._lock:
                self._progress.backups = {"folder": None, "problem": "unproven"}

    def _download(self) -> None:
        deps = self._deps
        tag = deps.release_tag
        self._info = deps.engine.info()
        arch = self._info.arch
        self._check_stop()
        self._step(0, "running")
        try:
            resolved = deps.registry.resolve(STEWARD_IMAGE, version(tag), arch)
        except RegistryError:          # Offline, or an answer that couldn't be used: either way, nothing to pull
            raise _Failed("offline") from None
        self._digest = resolved.digest
        self._check_stop()
        try:
            deps.engine.pull(STEWARD_IMAGE, resolved.digest, self._bytes)
        except DockerUnreachable:
            raise
        except EngineError as e:
            raise _Failed("disk_full" if no_space(e) else "offline") from None
        with self._lock:
            download = self._progress.steps[0]
            download.done_bytes = download.total_bytes = max(download.done_bytes, download.total_bytes)
        self._step(0, "done")

    def _check(self) -> None:
        deps, tag, digest = self._deps, self._deps.release_tag, self._digest
        self._step(1, "running")
        try:
            signed.check(deps, STEWARD_IMAGE, digest, tag)
        except Exception as e:         # not signed, or a check that couldn't be made: either way nothing from it runs
            with contextlib.suppress(EngineError):
                deps.engine.remove_image(f"{STEWARD_IMAGE}@{digest}")
            raise _Failed("unchecked" if isinstance(e, signed.CouldNotCheck) else "not_signed") from None
        self._step(1, "done")

    def _write(self) -> None:
        """The backup folder, then the project and the record, for the digest just checked; a fresh install only."""
        deps, tag, digest = self._deps, self._deps.release_tag, self._digest
        self._step(2, "running")
        backups = self._backups()
        self._check_stop()
        now = _iso(deps)
        try:
            write_project(deps.state_dir, deps.shipped_dir, tag, digest, backups=backups and backups[:2])
            write_install(deps.state_dir, Install(release_tag=tag, steward_digest=digest, created_at=now,
                                                  verified_at=now, backup_folder=backups and backups[1],
                                                  drive_root=backups and backups[2]))
        except OSError:
            raise _Failed("compose") from None

    def _backups(self) -> tuple[str, str, str | None] | None:
        """The folder in Documents, as (the engine's path, the person's, the drive root it is under or None), once
        the checked image has proved Steward can write there; None when no folder is made. Either way the progress
        says so: the folder, or why there is none (a StartProblem). A folder the rules refuse is `unreachable`."""
        deps = self._deps
        documents = deps.host_documents
        kind = host_kind(self._info, documents)
        found: tuple[str, str, str | None] | None = None
        problem: StartProblem | None
        if not made_at_start(kind):
            problem = "linux"
        else:       # the setting as the line gave it, or as checked when that is all this window was given
            problem = documents_problem(documents if deps.documents_raw is None else deps.documents_raw)
            if problem is None and not documents:
                problem = "no_documents"
        if problem is None:
            try:
                engine_path, root = place(deps.engine, f"{STEWARD_IMAGE}@{self._digest}",
                                          in_documents(documents, kind), kind, drive_roots(self._info, kind))
            except BadFolder:
                problem = "unreachable"
            except FolderUnusable as e:
                problem = "unwritable" if e.code == "unwritable" else "unreachable"
            else:
                found = engine_path, to_shown(engine_path, kind), root or None
        with self._lock:
            self._progress.backups = {"folder": found and found[1], "problem": problem}
        return found

    def _start(self) -> None:
        deps = self._deps
        self._step(2, "running")
        self._up = True
        try:
            deps.compose.up()
        except ComposeError as e:
            raise _Failed("port_taken" if any(p in e.output for p in PORT_TAKEN) else "compose") from None
        self._wait_for_steward()
        self._step(2, "done")

    def _wait_for_steward(self) -> None:
        deadline = self._monotonic() + HEALTH_WAIT_S
        while True:
            self._check_stop()
            c = find_steward(self._deps.engine)
            if c is not None and healthy(self._deps.engine, c):
                return
            if self._monotonic() >= deadline:
                raise _Failed("no_answer")
            self._sleep(HEALTH_EVERY_S)
