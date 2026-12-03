"""One run at a time changes the install: the manager-wide claim, and the one way a run writes the install record.

Every run that changes the install takes the claim before it starts, in one atomic step: a start, adopting or
letting go, the backup folder, an update, a restore, phone access, Ask, and a local model's place or download. A run
that can't take it is refused as busy, naming the run that holds it, and changes nothing. Reading what the screen
shows takes nothing, but for a look that starts a runner on Steward's data (restore_new.down): it holds the claim
while its runner runs, and starts none when it can't. An update or a restore that was cut off, or that a window was closed in, waits to be finished
while no run holds the claim: that is unfinished, not busy. Then no run takes it but that one's own resume, and Stop.

A run that waits on a person (a sign-in, a setting only they can change) lets the claim go while it waits, so the
others go on meanwhile, and takes it back before it changes anything again. While another run holds it then, the run
waits, says so, and writes nothing. Such a run is still going: active() says so until its claim ends, which is what
keeps the setup window from closing itself under it. It doesn't wait without limit: once WAIT_ON_PERSON_S have passed
with no request that carries the window's token, the run ends itself as the person's own Not now would (phone.py),
so a tab closed at a sign-in doesn't keep the window, and Docker's socket, open for good.

A window that handed over to its successor (window.hand_over) takes no new run: replace() says so once, and from then
every take() is refused as Replaced, a busy answer whose `who` is "window", which the page has its own words for. A
run that already holds or waits on a claim goes on to its end, and the window exits only after it.

A run writes the record only through change_install(), under its own claim: the record is read again there, and the
run's change is made to that, so no run writes back a record (or its pins) it read earlier. Nothing here logs."""
import threading
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from steward_manager.engine import EngineError, EngineInfo
from steward_manager.hostpath import DRIVES, BadFolder, check_folder, host_kind
from steward_manager.project import PROJECT, Install, read_install, write_install, write_override, write_project

if TYPE_CHECKING:
    from steward_manager.server import Deps

Who = Literal["start", "adopt", "backups", "restore_folder", "update", "restore", "phone", "ask", "models"]
REPLACED = "window"     # what a refusal names once this window has handed over: no run, the window itself
WAIT_ON_PERSON_S = 30 * 60      # how long a run waits on a person with no request that carries the window's token
Waiting = Literal["update", "restore"]
Project = Literal["whole", "override", "none"]


class Busy(Exception):
    """Another run holds the claim and is changing the install: `who` names it."""

    def __init__(self, who: "Who | None" = None) -> None:
        super().__init__(who or "busy")
        self.who = who


class Replaced(Busy):
    """This window handed over to its successor and is closing: it starts no new run. The new window does."""

    def __init__(self) -> None:
        super().__init__(REPLACED)


class Unfinished(Exception):
    """An update or a restore waits to be finished and no run holds the claim: `who` names which. Only its own resume,
    and Stop, start until it is."""

    def __init__(self, who: "Waiting") -> None:
        super().__init__(who)
        self.who = who


class NoRecord(Exception):
    """There is no install record of this window's own to change."""


class NotClaimed(RuntimeError):
    """A write to the install by a run that doesn't hold the claim: a bug, never a person's doing."""


class Claim:
    """The claim one run holds. end() gives it up, once; a claim given up holds nothing. let_go() and take_back() are
    for a run that waits on a person: the slot is free while it waits, and the run writes nothing until it holds it
    again."""

    def __init__(self, runs: "Runs", who: Who) -> None:
        self._runs = runs
        self.who = who
        self.ended = False

    @property
    def held(self) -> bool:
        return self._runs.holder() is self

    def end(self) -> None:
        self._runs._end(self)

    def let_go(self) -> None:
        """Free the slot while the run waits on a person; the claim isn't ended, and take_back() holds it again."""
        self._runs._let_go(self)

    def take_back(self) -> bool:
        """Hold the slot again: True once this claim holds it (or still did). False while another run holds it, an
        update or a restore waits to be finished, or the claim has ended; then nothing is held."""
        return self._runs._take_back(self)

    def __enter__(self) -> "Claim":
        return self

    def __exit__(self, *_exc) -> None:
        self.end()


class Runs:
    """The one slot for a run that changes the install. `unfinished` names an update or a restore that waits to be
    finished ("update" or "restore"), or None."""

    def __init__(self, unfinished: Callable[[], Waiting | None] = lambda: None) -> None:
        self._lock = threading.Lock()
        self._claim: Claim | None = None
        self._live: set[Claim] = set()       # every claim taken and not yet ended, the one that holds the slot or not
        self._unfinished = unfinished
        self._replaced = False

    def replace(self) -> None:
        """This window handed over: from now it takes no new run. A claim already taken is as it was."""
        with self._lock:
            self._replaced = True

    def watch(self, unfinished: Callable[[], Waiting | None]) -> None:
        """What says an update or a restore waits to be finished; the server's deps set it once."""
        with self._lock:
            self._unfinished = unfinished

    def take(self, who: Who, *, resuming: bool = False, stopping: bool = False) -> Claim:
        """The claim for `who`'s run. Busy, naming the holder, while another run holds it. Unfinished, naming it,
        while an update or a restore waits to be finished, unless this is that one's resume (`resuming`) or Stop
        (`stopping`), which is always safe. Replaced, whatever else, once this window has handed over."""
        with self._lock:
            if self._replaced:
                raise Replaced()
            if self._claim is not None:
                raise Busy(self._claim.who)
            waiting = self._unfinished()
            if waiting is not None and not stopping and not (resuming and waiting == who):
                raise Unfinished(waiting)
            self._claim = Claim(self, who)
            self._live.add(self._claim)
            return self._claim

    def holder(self) -> Claim | None:
        with self._lock:
            return self._claim

    def who(self) -> str | None:
        """The run that holds the claim; with none, REPLACED once this window has handed over; else None."""
        with self._lock:
            if self._claim is not None:
                return self._claim.who
            return REPLACED if self._replaced else None

    def active(self) -> bool:
        """A run is going: a claim that hasn't ended, whether it holds the slot or let it go to wait on a person."""
        with self._lock:
            return bool(self._live)

    def unfinished(self) -> Waiting | None:
        """The update or the restore that waits to be finished, whether or not its resume holds the claim now."""
        with self._lock:
            return self._unfinished()

    def refusal(self) -> Busy | Unfinished | None:
        """Why a change asked for now would be refused: Busy, naming the run that holds the claim; else Unfinished,
        naming the update or the restore that waits to be finished; else Replaced once this window has handed
        over; None when a change can start."""
        with self._lock:
            if self._claim is not None:
                return Busy(self._claim.who)
            waiting = self._unfinished()
            if waiting is not None:
                return Unfinished(waiting)
            return Replaced() if self._replaced else None

    def _end(self, claim: Claim) -> None:
        with self._lock:
            claim.ended = True
            self._live.discard(claim)
            if self._claim is claim:
                self._claim = None

    def _let_go(self, claim: Claim) -> None:
        with self._lock:
            if self._claim is claim:
                self._claim = None

    def _take_back(self, claim: Claim) -> bool:
        with self._lock:
            if self._claim is claim:
                return True
            if claim.ended or self._claim is not None or self._unfinished() is not None:
                return False
            self._claim = claim
            return True


Bound = tuple[str, str] | None


def bound(install: Install, info: EngineInfo, documents: str | None, *, proven: bool = False) -> tuple[Bound, Bound]:
    """The install's backup folder and restore folder, each as (the engine's path, the person's) or None. The backup
    folder is named under the drive root it was proved at, and a record with a drive root is a Windows install's
    whatever the Documents folder this window was given says. The restore folder is under the first root.
    BadFolder when one is no longer a folder Steward may bind.

    On a computer whose kind can't be told (hostpath.host_kind: a Mac's kernel, and no Documents folder on a drive or
    in /Users/) a recorded folder is read as it was when it was recorded, so a run that only writes the project
    again changes nothing. A Start asks for more, with `proven`: there a backup folder counts only with the drive
    root it was proved at, and a restore folder only on a drive; any other is BadFolder `unproven`, a folder that may
    be inside Docker's own VM."""
    host = host_kind(info, documents)
    kind = "windows" if install.drive_root else host
    backups = restore = None
    if install.backup_folder is not None:
        if proven and host == "unknown" and not install.drive_root:
            raise BadFolder("unproven")
        backups = (check_folder(install.backup_folder, kind, root=install.drive_root or DRIVES, recorded=True),
                   install.backup_folder)
    if install.restore_from is not None:
        restore = (check_folder(install.restore_from, kind, recorded=not proven), install.restore_from)
    return backups, restore


def folders(deps: "Deps", install: Install) -> tuple[Bound, Bound]:
    """`bound` for the project's files, on Docker as it is now."""
    if install.backup_folder is None and install.restore_from is None:
        return None, None
    return bound(install, deps.engine.info(), deps.host_documents)


def change_install(deps: "Deps", claim: Claim, change: Callable[[Install], Install], *,
                   project: Project = "whole", missing_ok: bool = False) -> Install:
    """Under `claim`: the record read now, `change` made to it, and the record and the project written from that.
    `whole`: the record, then the override and .env, with compose.yml and serve.json copied as the install's release
    ships them. `override`: the override alone, then the record, so a project that can't be changed leaves the record
    as it was. `none`: the record alone. `change` gets the record as it is now and changes only what its run owns
    (with `missing_ok`, None when there is none, and returns the record to make). Returns what was written. NotClaimed unless `claim` holds the claim; NoRecord with no record; OSError,
    ValueError, BadFolder or EngineError when the record or the project can't be written."""
    if not claim.held:
        raise NotClaimed("the install is written only under the run's claim")
    install = read_install(deps.state_dir)
    if install is None and not missing_ok:
        raise NoRecord()
    new = change(install)
    backups = restore = None
    if project != "none":
        backups, restore = folders(deps, new)
    if project == "override":
        write_override(deps.state_dir, new.steward_digest, others=new.others, backups=backups, phone=new.phone,
                       ask=new.ask, restore_from=restore)
    write_install(deps.state_dir, replace(new, others=dict(new.others)))
    if project == "whole":
        write_project(deps.state_dir, deps.state_dir / PROJECT, new.release_tag, new.steward_digest,
                      others=new.others, backups=backups, phone=new.phone, ask=new.ask, restore_from=restore)
    return new


def rewrite_project(deps: "Deps", claim: Claim) -> Install:
    """Under `claim`: the project written again from the record as it is now, the record itself left as it is."""
    if not claim.held:
        raise NotClaimed("the install is written only under the run's claim")
    install = read_install(deps.state_dir)
    if install is None:
        raise NoRecord()
    backups, restore = folders(deps, install)
    write_project(deps.state_dir, deps.state_dir / PROJECT, install.release_tag, install.steward_digest,
                  others=install.others, backups=backups, phone=install.phone, ask=install.ask, restore_from=restore)
    return install


def refresh_override(deps: "Deps", claim: Claim) -> None:
    """Under `claim`, before a `compose up` of the install's project that nothing has just written (a start of a
    recorded install, an update's way back to the project it left): with phone access on in the record, the override
    alone is written again from the record. An install from before the sidecar's serve config was inline has an
    override that leaves compose.yml's bind of the project's serve.json standing, and `up` starts nothing of such a
    project (`Compose.check`). compose.yml, serve.json and .env stay as the install's release wrote them, and so does
    the record. With phone access off the sidecar never runs, and nothing is written. An override that can't be
    written is left as it is: `up` then reads the project and decides."""
    if not claim.held:
        raise NotClaimed("the install is written only under the run's claim")
    install = read_install(deps.state_dir)
    if install is None or install.phone is None:
        return
    try:
        backups, restore = folders(deps, install)
        write_override(deps.state_dir, install.steward_digest, others=install.others, backups=backups,
                       phone=install.phone, ask=install.ask, restore_from=restore)
    except (OSError, ValueError, EngineError):      # BadFolder is a ValueError
        pass
