"""The backup folder: a real folder on the person's computer, bound into Steward at /backups for backups only (C5).

On Windows and Mac the first start makes it in Documents, as the pasted line names that folder; on Linux nothing is
made until the person chooses one. A Documents folder no shell filled in (the line pasted into Command Prompt) is
named for what it is and never used. On Windows the folder is proved under each root Docker Desktop may name the drives
at (hostpath.drive_roots), and the one that works is recorded; a root counts only when Docker already has the drive
under it, one root or two, since the probe would make a missing one inside Docker. Before Steward is pointed at a folder, one throwaway container of Steward's own
verified image proves Steward's user can write there (Engine.folder_probe). Changing the folder rewrites the override
alone and restarts Steward once; it moves nothing, and the old folder keeps what it holds. An adopted install's folder is
where its own compose file puts it, and is not changed here (Decision 2). Nothing here logs."""
import contextlib
from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from steward_manager import targets
from steward_manager.engine import MAX_DOCUMENTS, DockerUnreachable, Engine, EngineError
from steward_manager.hostpath import BadFolder, HostKind, check_folder, drive_roots, host_kind, to_shown, unfilled
from steward_manager.project import read_install
from steward_manager.release import STEWARD_IMAGE
from steward_manager.runs import change_install
from steward_manager.steward_exec import find_steward

if TYPE_CHECKING:
    from steward_manager.server import Deps

NAME = "Steward backups"
UNWRITABLE = 3                          # FOLDER_SCRIPT's exit when Steward's user can't write the folder
# Why a start made no folder: on Linux none is made; the line gave no Documents folder, or one no shell filled in;
# Docker can't reach the folder, or Steward's user can't write to it. `unproven`: a start from the record stopped
# binding a folder recorded while this computer's kind couldn't be told (start.Starter._reprove).
StartProblem = Literal["command_prompt", "no_documents", "linux", "unreachable", "unwritable", "unproven"]



class FolderUnusable(Exception):
    """Docker couldn't bind the folder (`unreachable`), Steward's user can't write to it (`unwritable`), or can't list
    it (`unreadable`, for a restore folder)."""

    def __init__(self, code: Literal["unreachable", "unwritable", "unreadable"]) -> None:
        super().__init__(code)
        self.code = code


class NotHere(Exception):
    """The folder can't be changed from this window: the install is adopted (`adopted`), or there is none yet
    (`not_installed`)."""

    def __init__(self, code: Literal["adopted", "not_installed"]) -> None:
        super().__init__(code)
        self.code = code


def documents_problem(raw: str | None) -> Literal["command_prompt", "no_documents"] | None:
    """Why the Documents folder the line gave (`raw`, STEWARD_HOST_DOCUMENTS as given) names no folder: there is none
    (`no_documents`: not set, empty, or longer than MAX_DOCUMENTS characters), or it is text a shell didn't fill in
    (`command_prompt`: it starts with `$(`, or holds `[Environment]`, `%USERPROFILE%` or `$HOME`). None for anything
    else: the folder rules decide."""
    if not raw or len(raw) > MAX_DOCUMENTS:
        return "no_documents"
    if unfilled(raw):
        return "command_prompt"
    return None


def in_documents(documents: str, kind: HostKind) -> str:
    """`documents` + the separator + NAME, as given: no rule has seen it yet."""
    sep = "\\" if kind == "windows" else "/"
    return documents.rstrip("\\/" if kind == "windows" else "/") + sep + NAME


def suggested(documents: str | None, kind: HostKind) -> str | None:
    """The folder in `documents` named NAME, when that is a folder Steward may use. `kind` is what host_kind gives
    with the same documents."""
    if not documents:
        return None
    try:
        return to_shown(check_folder(in_documents(documents, kind), kind), kind)
    except BadFolder:
        return None


def made_at_start(kind: HostKind) -> bool:
    """Windows and Mac get the folder in Documents at the first start; Linux (often a server) chooses its own. A
    computer of unknown kind is Docker Desktop's too: the start says why no folder was made (the line named none)."""
    return kind in ("windows", "mac", "unknown")


def prove(engine: Engine, image: str, engine_path: str) -> None:
    """FolderUnusable unless Steward's user, in `image`, can write to the folder at `engine_path`. The probe makes the
    folder when it isn't there."""
    try:
        code = engine.folder_probe(image, engine_path).code
    except DockerUnreachable:
        raise
    except EngineError:            # Docker refused the bind (a folder it can't share) or the probe didn't finish
        raise FolderUnusable("unreachable") from None
    if code == UNWRITABLE:
        raise FolderUnusable("unwritable")
    if code != 0:
        raise FolderUnusable("unreachable")


def drive_there(engine: Engine, image: str, engine_path: str, root: str) -> bool:
    """Whether Docker has the drive `engine_path` is on under `root`: `<root>/<drive letter>` is a folder it can bind
    as it stands. The probe can't say: it makes a folder that isn't there (CreateMountpoint), so under a root the
    drives aren't at it would make the whole path inside Docker and pass."""
    try:
        return engine.bind_there(image, engine_path[:len(root) + 2])
    except DockerUnreachable:
        raise
    except EngineError:
        return False


def place(engine: Engine, image: str, shown: str, kind: HostKind, roots: tuple[str, ...], *,
          data_sources: Iterable[str] = ()) -> tuple[str, str]:
    """Where Docker reaches the folder the person names `shown`: (the engine's path, the drive root it is under), for
    the first of `roots` where the folder passes every rule and Steward's user, in `image`, can write to it. A root
    is tried only when the drive is already there under it (drive_there), one root included: the probe makes what
    isn't there, so a drive Docker doesn't have would be made inside Docker and pass. On a Mac
    and on Linux `roots` is empty, the path is used as it is and the root is "". With an unknown kind `roots` are both
    and only a folder on a drive gets this far: it is used only once its drive is there. BadFolder when a rule refuses the
    folder (the rules are the same under every root, so nothing is proved); FolderUnusable with the reason from the
    last root tried, `unreachable` when the drive is under none."""
    sources = list(data_sources)
    if not roots:
        engine_path = check_folder(shown, kind, data_sources=sources)
        prove(engine, image, engine_path)
        return engine_path, ""
    paths = [(check_folder(shown, kind, data_sources=sources, root=root), root) for root in roots]
    paths = [(path, root) for path, root in paths if drive_there(engine, image, path, root)]
    for engine_path, root in paths:
        try:
            prove(engine, image, engine_path)
        except FolderUnusable:
            if root == paths[-1][1]:
                raise
        else:
            return engine_path, root
    raise FolderUnusable("unreachable")             # the drive is under no root


def adopted(deps: "Deps") -> bool:
    target = targets.current(deps)
    return target is not None and target.kind == "adopted"


def current(deps: "Deps", kind: HostKind) -> tuple[str | None, bool]:
    """Where backups go now, as the person's computer names it (None: in Steward's volume), and whether the install
    is adopted. An adopted install's folder is the bind its compose file puts at Steward's backup folder."""
    target = targets.current(deps)
    if target is not None and target.kind == "adopted":
        backups = target.paths and target.paths.backups_dir
        bind = next((m.source for m in target.container.mounts if m.type == "bind" and m.destination == backups), None)
        return (to_shown(bind, kind) if bind else None), True
    install = read_install(deps.state_dir)
    return (install and install.backup_folder), False


def data_sources(engine: Engine) -> list[str]:
    """Where Steward's own books are, as Docker names it: a backup folder may neither be them, hold them nor be inside
    them."""
    with contextlib.suppress(EngineError):
        c = find_steward(engine)
        if c is not None:
            return [m.source for m in c.mounts if m.source]
    return []


def use(deps: "Deps", path: str) -> str:
    """Point Steward's backups at `path`: check it, prove it, write the override and the record, and `compose up`, which
    restarts Steward once. Only the override is rewritten: compose.yml and the rest stay as the install's release wrote
    them, so a manager from another release pairs none of its own files with the record's digest. Returns the folder
    as the person's computer names it. It runs under the install's claim (runs.Busy while another run holds it), and
    only the record's backup folder and the drive root it was proved under change. BadFolder, FolderUnusable or
    NotHere change nothing."""
    with deps.runs.take("backups") as claim:
        if adopted(deps):
            raise NotHere("adopted")
        install = read_install(deps.state_dir)
        if install is None:
            raise NotHere("not_installed")
        info = deps.engine.info()
        kind = host_kind(info, deps.host_documents)
        engine_path, root = place(deps.engine, f"{STEWARD_IMAGE}@{install.steward_digest}", path, kind,
                                  drive_roots(info, kind), data_sources=data_sources(deps.engine))
        shown = to_shown(engine_path, kind)
        change_install(deps, claim, lambda now: replace(now, backup_folder=shown, drive_root=root or None),
                       project="override")
        deps.compose.up()
        return shown
