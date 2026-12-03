"""A folder of another computer's backups, bound read-only into a fresh install (simple install 3c).

On a new computer the person points Steward at the folder their old backups are in. Steward sees it at /restore-from,
read-only, and nothing else of the person's computer. The spare key is never typed here: it is entered into Steward's
own first run, reached only by the one-time setup link this module asks for, while no account exists. This window
holds, takes and writes no key.

The folder is offered only to a fresh install of this window's own, running, whose image can take it (`restore-new`),
while nobody has an account. Choosing it checks it as any folder (hostpath.check_folder), looks into it once as
Steward's user in a throwaway container with it bound read-only (Engine.folder_look; a folder that isn't there is
Docker's error and none is made), then rewrites the override alone and restarts Steward once. Stop reading it unbinds
it the same way and does nothing when none is bound. Both run under the install's claim.

A restore that Steward's own start left half done is finished here too, with no terminal. A swap's journal that a
start couldn't finish stops Steward at every start, so nothing of Steward answers: not its page, and no exec in its
container. The window then asks a runner of Steward's image, on the stopped container's mounts, where the restore
stands (down), and Finish the restore (finish) stops the container, runs `steward restore --resume` in a runner
when a swap's journal is there for it to finish, and starts Steward, whose own start ends the restore with the key
that waits in its volume. That key stays there: no runner is given it and this window never reads it. Nothing here
logs, and nothing of what Steward printed is repeated.

A runner shares Steward's data volume, so each one runs (_run) only under the install's claim and only while
Steward's container is stopped for good: exited, created or dead. A Steward that halted on a restore is started again
by Docker (restart: unless-stopped) and is found restarting, which is not stopped: a look starts no runner beside it,
and finish stops it first, which also ends the starting over, and waits until Docker lists it stopped."""
import contextlib
import re
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Literal, get_args

from steward_manager import targets
from steward_manager.backups_folder import FolderUnusable, data_sources, suggested
from steward_manager.engine import DIGEST_RE, Container, DockerUnreachable, EngineError, ExecCmd, ExecResult
from steward_manager.hostpath import check_folder, host_kind, to_shown
from steward_manager.project import Install, read_install
from steward_manager.release import STEWARD_IMAGE
from steward_manager.restore_flow import RESTORE_WAIT_S, Refusal
from steward_manager.runs import Busy, Claim, NotClaimed, Unfinished, change_install
from steward_manager.steward_exec import AlreadySetUp, BadAnswer, find_steward, one_line, setup_link
from steward_manager.update import own_paths

if TYPE_CHECKING:
    from steward_manager.server import Deps

NEEDS = frozenset({"restore-new"})
UNREADABLE = 3                          # LOOK_SCRIPT's exit when Steward's user can't list the folder
STATES = frozenset({"none", "waiting", "done", "failed"})
STATUS_KEYS = frozenset({"people", "state", "refused", "folder", "runs", "newest", "journal"})
_CODE = re.compile(r"[a-z_]{1,40}", re.ASCII)
MAX_RUNS = 100_000
MAX_STAMP = 64
HALTED = frozenset({"stuck", "unfinished"})     # Steward's codes for a start that kept a restore half done
STATUS_S = 60                                   # a runner that only reads where the restore stands
STOPPED = frozenset({"exited", "created", "dead"})     # Docker's states of a container nothing will start on its own
STOP_WAIT_S = 20                                # for Docker to list a container it was told to stop as stopped
STOP_EVERY_S = 0.5
ANSWER_WAIT_S = 30                              # for a Steward just started to say where the restore stands
ANSWER_EVERY_S = 1
# What a look says of a Steward found starting over and over with a folder of backups bound, in the shape of Steward's
# own answer. `restarting` is this window's code, not one of Steward's: the screen says Steward keeps stopping to
# finish a restore and offers Finish the restore, which stops it and then looks for real.
LOOPING = {"people": True, "state": "failed", "refused": "restarting", "folder": False, "runs": 0, "newest": None,
           "journal": False}
_sleep, _monotonic = time.sleep, time.monotonic


class NotHere(Exception):
    """A restore folder can't be chosen from this window: the install is adopted (`adopted`), there is none yet
    (`not_installed`), Steward isn't running (`not_running`), its image can't take one (`not_supported`), or someone
    already has an account (`has_account`)."""

    def __init__(self, code: Literal["adopted", "not_installed", "not_running", "not_supported", "has_account"]
                 ) -> None:
        super().__init__(code)
        self.code = code


def _printable(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_STAMP and value.isprintable()


def _status_ok(answer: object) -> bool:
    if not isinstance(answer, dict) or set(answer) != STATUS_KEYS:
        return False
    return (type(answer["people"]) is bool and type(answer["folder"]) is bool and type(answer["journal"]) is bool
            and answer["state"] in STATES
            and (answer["refused"] is None or (isinstance(answer["refused"], str)
                                               and _CODE.fullmatch(answer["refused"]) is not None))
            and type(answer["runs"]) is int and 0 <= answer["runs"] <= MAX_RUNS
            and (answer["newest"] is None or _printable(answer["newest"])))


def _read_status(r: ExecResult) -> dict | None:
    if r.code != 0:
        return None
    try:
        answer = one_line(r.stdout)
    except BadAnswer:
        return None
    return answer if _status_ok(answer) else None


def _status_of(deps: "Deps", c: Container) -> dict | None:
    try:
        r = deps.engine.exec(c.id, ExecCmd.RESTORE_NEW_STATUS)
    except DockerUnreachable:
        raise
    except EngineError:
        return None
    return _read_status(r)


def _runner_for(deps: "Deps") -> tuple[Container, dict[str, str]]:
    """Steward's container of this window's own install, and the paths a runner of its image is told. NotHere when
    the install is adopted, there is none, or no runner of its image can be made (an image without a digest)."""
    target = targets.current(deps)
    install = read_install(deps.state_dir)
    if target is not None and target.kind == "adopted":
        raise NotHere("adopted")
    if install is None or target is None:
        raise NotHere("not_installed")
    c = target.container
    if not DIGEST_RE.fullmatch(c.image_id):
        raise NotHere("not_supported")
    return c, targets.path_env(target.paths if target.paths is not None else own_paths(install))


def _state(deps: "Deps", container_id: str) -> str | None:
    """The container's state as Docker lists it now; None when it is no longer listed."""
    return next((c.state for c in deps.engine.containers() if c.id == container_id), None)


def _run(deps: "Deps", claim: Claim, c: Container, cmd: ExecCmd, env: dict[str, str], timeout_s: float) -> ExecResult:
    """The one way this module starts a runner on Steward's mounts: under `claim`, and with Steward's container
    listed as stopped now. NotClaimed without the claim; EngineError while the container is anything but stopped
    (running, restarting, paused, being removed, or gone)."""
    if not claim.held:
        raise NotClaimed("a runner on Steward's data runs only under the run's claim")
    if _state(deps, c.id) not in STOPPED:
        raise EngineError(409, "Steward's container isn't stopped")
    return deps.engine.run_once(c.image_id, cmd, volumes_from=c.id, env=env, timeout_s=timeout_s)


def _stop(deps: "Deps", c: Container) -> bool:
    """Stop Steward's container, which also ends Docker starting it over and over, and wait until Docker lists it
    stopped. False when it still isn't after STOP_WAIT_S."""
    deps.engine.stop(c.id)
    deadline = _monotonic() + STOP_WAIT_S
    while _state(deps, c.id) not in STOPPED:
        if _monotonic() >= deadline:
            return False
        _sleep(STOP_EVERY_S)
    return True


def _status_in_runner(deps: "Deps", claim: Claim, c: Container, env: dict[str, str]) -> dict | None:
    try:
        r = _run(deps, claim, c, ExecCmd.RESTORE_NEW_STATUS, env, STATUS_S)
    except DockerUnreachable:
        raise
    except (EngineError, ValueError):
        return None
    return _read_status(r)


def _after_start(deps: "Deps", c: Container) -> dict | None:
    """What Steward says of the restore once it answers after a start: its answer as soon as that is no longer
    `waiting` (its start is still at the restore then), else the last one it gave within ANSWER_WAIT_S. None when it
    never answered, or stopped again."""
    deadline = _monotonic() + ANSWER_WAIT_S
    answer = None
    while True:
        state = _state(deps, c.id)
        if state == "running":
            answer = _status_of(deps, c) or answer
            if answer is not None and answer["state"] != "waiting":
                return answer
        elif state in STOPPED or state is None:
            return None
        if _monotonic() >= deadline:
            return answer
        _sleep(ANSWER_EVERY_S)


def _to_finish(answer: dict | None) -> bool:
    """A restore is there for a start to finish: one a start left half done, or one that waits for a start."""
    return answer is not None and (answer["state"] == "waiting"
                                   or (answer["state"] == "failed" and answer["refused"] in HALTED))


def down(deps: "Deps") -> dict | None:
    """What a Steward that isn't running says of a restore: `steward restore-new-status --json` in a runner of its
    image, on its mounts, in exactly its shape. None while Steward runs (it is asked itself: status()), for an install
    that isn't this window's own, and for an answer that can't be read. The runner looks and changes nothing; Steward
    is neither stopped nor started. The screen asks once it finds Steward down, to tell a restore left half done
    from a Steward that is only stopped.

    The runner runs under the install's claim, beside a container that is stopped for good. While another run holds
    the claim, or an update or a restore waits to be finished, no runner starts and the answer is None: the screen
    keeps what it had. A Steward found restarting gets no runner either: with a folder of backups bound the answer is
    LOOPING, else None. Paused or being removed: None."""
    try:
        claim = deps.runs.take("restore")
    except (Busy, Unfinished):
        return None
    with claim:
        try:
            c, env = _runner_for(deps)
        except NotHere:
            return None
        if c.state == "restarting":
            install = read_install(deps.state_dir)
            return dict(LOOPING) if install is not None and install.restore_from is not None else None
        if c.state not in STOPPED:
            return None
        return _status_in_runner(deps, claim, c, env)


def finish(deps: "Deps") -> dict:
    """Finish the restore that Steward's own start left half done. Under the install's claim: Steward's container is
    stopped (it may be starting over and over, each start stopping at the restore's journal) and waited for until
    Docker lists it stopped, and a runner says where the restore stands. With a swap's journal there, a runner runs
    `steward restore --resume`, which is what finishes a swap, and Steward is started; its own start then ends the
    restore. With none, there is nothing for a resume to do: the restore is armed and not begun, or swapped and not
    ended, and Steward's own start finishes either, so Steward is started and asked once it answers. A restore that
    is already done behind a stopped Steward starts Steward too. Steward is never left stopped over a restore its own
    start can finish.
    {"outcome": "finished" | "nothing" | "refused", "refused": Steward's code | None}:
    - finished: Steward is started, and its start ends the restore or has.
    - nothing: no restore is half done, or Steward's start dropped the one that waited and says why itself. A
      Steward that was running or starting is left so; a stopped one with no restore stays stopped.
    - refused: `steward restore --resume` refused. Steward stays stopped, since every start would stop at the same
      place; the code is for someone who can help.
    NotHere for an install that isn't this window's own, or whose image can't say where the restore stands. Docker
    giving up once the resume began starts Steward again, as after any cut, and is raised. A container that doesn't
    stop is EngineError, with no runner started."""
    with deps.runs.take("restore") as claim:
        c, env = _runner_for(deps)
        if c.state == "running":
            answer = _status_of(deps, c)
            if answer is not None and not _to_finish(answer):
                return {"outcome": "nothing", "refused": None}
        was_up = c.state not in STOPPED
        if not _stop(deps, c):
            raise EngineError(409, "Steward's container didn't stop")
        answer = _status_in_runner(deps, claim, c, env)
        if not _to_finish(answer):
            done = answer is not None and answer["state"] == "done"
            if was_up or done:
                deps.engine.start(c.id)
            if answer is None:
                raise NotHere("not_supported")
            return {"outcome": "finished" if done else "nothing", "refused": None}
        if not answer["journal"]:
            deps.engine.start(c.id)
            after = _after_start(deps, c)
            dropped = after is not None and after["state"] != "done" and not _to_finish(after)
            return {"outcome": "nothing" if dropped else "finished", "refused": None}
        try:
            r = _run(deps, claim, c, ExecCmd.RESTORE_RESUME, env, RESTORE_WAIT_S)
        except (EngineError, ValueError):
            with contextlib.suppress(EngineError):
                deps.engine.start(c.id)
            raise
        try:
            said = one_line(r.stdout)
        except BadAnswer:
            said = None
        if r.code == 0 and isinstance(said, dict) and "restored" in said:
            deps.engine.start(c.id)
            return {"outcome": "finished", "refused": None}
        code = said.get("refused") if isinstance(said, dict) else None
        return {"outcome": "refused", "refused": code if code in get_args(Refusal) else None}


def status(deps: "Deps") -> dict | None:
    """`steward restore-new-status --json`'s answer in exactly its shape, else None (Steward isn't running, can't
    answer, or answered otherwise)."""
    c = find_steward(deps.engine)
    if c is None or c.state != "running":
        return None
    return _status_of(deps, c)


def _why(deps: "Deps") -> tuple[str | None, Install | None, Container | None, dict | None]:
    """Why a restore folder can't be chosen now (a NotHere code, or None), and what was learned on the way."""
    target = targets.current(deps)
    install = read_install(deps.state_dir)
    if target is not None and target.kind == "adopted":
        return "adopted", None, None, None
    if install is None or target is None:
        return "not_installed", install, None, None
    c = target.container
    if c.state != "running":
        return "not_running", install, c, None
    if not NEEDS <= target.caps:
        return "not_supported", install, c, None
    answer = _status_of(deps, c)
    if answer is None:
        return "not_supported", install, c, None      # an answer that can't be read is not a go-ahead
    if answer["people"]:
        return "has_account", install, c, answer
    return None, install, c, answer


def view(deps: "Deps") -> dict:
    """{"folder", "suggested", "kind", "can", "why", "status", "running"}: the folder bound now as the person's
    computer names it (None: none), the folder in Documents to suggest, the kind of computer, whether one can be chosen
    here and if not why, Steward's own account of a restore, and whether Steward is running."""
    kind = host_kind(deps.engine.info(), deps.host_documents)
    why, install, c, answer = _why(deps)
    return {"folder": install.restore_from if install else None, "suggested": suggested(deps.host_documents, kind),
            "kind": kind, "can": why is None, "why": why, "status": answer,
            "running": c is not None and c.state == "running"}


def _open(deps: "Deps") -> Install:
    why, install, _c, _answer = _why(deps)
    if why is not None:
        raise NotHere(why)
    return install


def _set(deps: "Deps", claim, shown: str | None) -> None:
    change_install(deps, claim, lambda now: replace(now, restore_from=shown), project="override")
    deps.compose.up()


def use(deps: "Deps", path: str) -> str:
    """Bind `path` read-only at /restore-from: check it, look into it, write the override and the record, and `compose
    up`, which restarts Steward once. Returns the folder as the person's computer names it. It runs under the install's
    claim (runs.Busy while another run holds it). BadFolder, FolderUnusable or NotHere change nothing."""
    with deps.runs.take("restore_folder") as claim:
        install = _open(deps)
        kind = host_kind(deps.engine.info(), deps.host_documents)
        # Only Steward's books are refused: the restore folder bound now and the install's own backup folder (bound at
        # /backups, and what the window suggests first) may be chosen, or a parent of them.
        bound = {check_folder(f, kind) for f in (install.restore_from, install.backup_folder) if f}
        sources = [s for s in data_sources(deps.engine) if s not in bound]
        engine_path = check_folder(path, kind, data_sources=sources)
        try:
            code = deps.engine.folder_look(f"{STEWARD_IMAGE}@{install.steward_digest}", engine_path).code
        except DockerUnreachable:
            raise
        except EngineError:             # Docker refused the bind: a folder that isn't there or isn't shared
            raise FolderUnusable("unreachable") from None
        if code == UNREADABLE:
            raise FolderUnusable("unreadable")
        if code != 0:
            raise FolderUnusable("unreachable")
        shown = to_shown(engine_path, kind)
        _set(deps, claim, shown)
        return shown


def stop_reading(deps: "Deps") -> None:
    """Unbind the restore folder: the override and the record without it, and `compose up` once. Nothing happens when
    none is bound. It stays possible once an account exists, which is when the folder is no longer needed."""
    with deps.runs.take("restore_folder") as claim:
        target = targets.current(deps)
        if target is not None and target.kind == "adopted":
            raise NotHere("adopted")
        install = read_install(deps.state_dir)
        if install is None:
            raise NotHere("not_installed")
        if install.restore_from is None:
            return
        _set(deps, claim, None)


def link(deps: "Deps") -> str:
    """The one-time setup link of this computer's Steward, opened on the restore screen:
    http://localhost:8420/setup?from=manager&restore=1#<token>. NotHere("has_account") once anyone exists."""
    _open(deps)
    c = find_steward(deps.engine)
    if c is None:
        raise NotHere("not_running")
    try:
        return setup_link(deps.engine, c, restore=True)
    except AlreadySetUp:
        raise NotHere("has_account") from None
