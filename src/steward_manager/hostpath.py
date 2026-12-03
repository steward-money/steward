"""A folder on the person's computer, as they type it and as Docker's engine names it.

Docker Desktop on Windows reaches the Windows drives at /run/desktop/mnt/host/<drive>/..., so C:\\Users\\alex\\X is
bound from /run/desktop/mnt/host/c/Users/alex/X. That is its WSL 2 engine; its Hyper-V engine may name them under
/host_mnt instead, and its kernel is the one a Mac's Docker Desktop has, so there Windows is told from a Mac by the
Documents folder the pasted line names. No other root is ever used. On a Mac and on Linux the engine takes the path
as it is.

The line pasted into Command Prompt names no Documents folder: the text arrives as it was written, with no shell
having filled it in (`unfilled`). On that kernel the computer's kind is then "unknown", and never a Mac: read as a
Mac, a folder such as /Users/alex/x would be taken as it is, made inside Docker's own VM, and called done. The same
holds whenever the Documents folder isn't in a Mac's /Users/: missing, empty, or a WSL or Git Bash home. With an
unknown kind a folder is read only when it starts with a drive letter, as a Windows folder, which is then proved on
a drive Docker really has (backups_folder.place); any other is `unproven`. A folder is
checked before it is used: a plain absolute path of ordinary names, not a system folder, not Steward's own data or
anything holding it, not where the setup window keeps its own files (WINDOW_STATE), and on a Mac inside a folder
Docker Desktop shares by default. Nothing here touches the disk."""
import re
import unicodedata
from collections.abc import Iterable
from typing import Literal

from steward_manager.engine import EngineInfo

Kind = Literal["windows", "mac", "linux"]
HostKind = Literal["windows", "mac", "linux", "unknown"]     # unknown: a Mac's kernel, and nothing says which it is
FolderCode = Literal["relative", "unc", "system", "root_home", "data", "chars", "long", "not_shared", "window",
                     "unproven"]
# What the pasted line's Documents folder still holds when the shell it was pasted into didn't run it.
UNFILLED = ("[Environment]", "%USERPROFILE%", "$HOME")
DRIVE_ROOTS = ("/run/desktop/mnt/host", "/host_mnt")     # WSL 2's, then Hyper-V's
DRIVES = DRIVE_ROOTS[0]
WINDOWS_START = re.compile(r"[A-Za-z]:[\\/]", re.ASCII)
MAC_HOMES = "/Users/"            # where a Mac keeps its people's homes: the one Documents folder that says a Mac
MAX_FOLDER = 240
WINDOWS_BAD = frozenset('"*?<>|:')
# Lower case, compared case-blind: Windows folder names are.
WINDOWS_HOMES = ("c:\\users",)
WINDOWS_SYSTEM = ("c:\\windows", "c:\\program files", "c:\\program files (x86)", "c:\\programdata")
POSIX_HOMES = ("/home", "/Users")
# /var/run and /run hold docker.sock; on a Mac /var and /etc are /private's, which Docker Desktop shares by default.
POSIX_SYSTEM = ("/etc", "/usr", "/bin", "/sbin", "/lib", "/boot", "/proc", "/sys", "/dev", "/run", "/var/run",
                "/var/lib/docker", "/private/var/run", "/private/etc", "/System", "/Library", "/Applications")
# Inside /run, the one place a person's own drives are: Fedora, Arch and openSUSE mount a USB drive at
# /run/media/<user>/... (Debian and Ubuntu use /media/<user>/..., which no rule refuses).
POSIX_DRIVES = ("/run/media",)
ROOT_HOME = "/root"                 # the root user's home: refused with its own words
# Where the setup window keeps its project, inside its own container (project.STATE). The window starts no project
# that asks Docker for a path there (project.manager_only), and compose's reading of a project can't tell a folder of
# the person's at /state/... from a file of the project's. So a folder there is refused when it is chosen, with its
# own words (`window`), and never recorded for every later start to be refused over.
WINDOW_STATE = "/state"
MAC_SHARED = ("/Users", "/Volumes", "/private", "/tmp", "/var/folders")     # Docker Desktop's default file shares


class BadFolder(ValueError):
    """A folder Steward won't use. `code` says why; the folder itself stays out of the message."""

    def __init__(self, code: FolderCode) -> None:
        super().__init__(code)
        self.code: FolderCode = code


def _wsl(info: EngineInfo) -> bool:
    kernel = info.kernel.lower()
    return "microsoft" in kernel or "wsl2" in kernel


def unfilled(documents: str) -> bool:
    """The Documents folder the line gave is text no shell filled in: it starts with `$(`, or holds `[Environment]`,
    `%USERPROFILE%` or `$HOME`. Command Prompt hands the line's expression on as it is written."""
    return documents.startswith("$(") or any(mark in documents for mark in UNFILLED)


def host_kind(info: EngineInfo, documents: str | None = None) -> HostKind:
    """Docker Desktop on WSL 2 (a "microsoft" kernel) is Windows. On a linuxkit kernel it is Windows on Hyper-V when
    `documents`, the Documents folder the pasted line names, starts with a drive letter, and a Mac only when it is
    in a Mac's own /Users/. Anything else there says nothing of the computer, so the kind is unknown: no Documents
    folder or an empty one, text no shell filled in, or the bash line run from WSL (/home/alex) or Git Bash
    (/c/Users/alex) on Hyper-V. Off a linuxkit or WSL kernel, and without Docker Desktop, it is Linux."""
    if info.desktop:
        if _wsl(info):
            return "windows"
        if "linuxkit" in info.kernel.lower():
            if documents and WINDOWS_START.match(documents):
                return "windows"
            return "mac" if documents and documents.startswith(MAC_HOMES) else "unknown"
    return "linux"


def for_words(kind: HostKind) -> Kind:
    """The kind to choose words and the next line's shell by. An unknown kind comes from a paste into Command Prompt,
    or from the bash line run in WSL or Git Bash on Hyper-V, and Windows has all three. No folder is ever read by
    this."""
    return "windows" if kind == "unknown" else kind


def read_as(path: str, kind: HostKind, *, recorded: bool = False) -> Kind:
    """The kind a folder is read as. A known kind is itself. With an unknown one, a folder that starts with a drive
    letter is a Windows folder; any other is BadFolder `unproven`, unless it is `recorded`: a folder already in the
    install record is read as it was when it was recorded, as a Mac's (runs.bound asks for proof at Start)."""
    if kind != "unknown":
        return kind
    if isinstance(path, str) and WINDOWS_START.match(path):
        return "windows"
    if recorded:
        return "mac"
    raise BadFolder("unproven")


def drive_roots(info: EngineInfo, kind: HostKind) -> tuple[str, ...]:
    """Where the engine may name the Windows drives, in the order to try: WSL 2 has its one root, Hyper-V either, and
    so has a computer of unknown kind, where only a folder on a drive is read. On a Mac and on Linux there is
    none."""
    if kind not in ("windows", "unknown"):
        return ()
    return DRIVE_ROOTS[:1] if _wsl(info) else DRIVE_ROOTS


def _root(root: str) -> str:
    if root not in DRIVE_ROOTS:
        raise ValueError("the drives are under one of Docker Desktop's two roots")
    return root


def _control(name: str) -> bool:
    return any(unicodedata.category(ch) == "Cc" for ch in name)


def _inside(path: str, folder: str) -> bool:
    """`path` is `folder` or under it, for paths with no trailing separator."""
    sep = "\\" if "\\" in folder else "/"
    return path == folder or path.startswith(folder.rstrip(sep) + sep)


def _windows(path: str) -> str:
    """The folder with `/` read as `\\`, the drive letter upper case and no trailing `\\`; BadFolder unless every name
    is one Windows and Docker Desktop both take."""
    path = path.replace("/", "\\")
    if path.startswith("\\\\"):
        raise BadFolder("unc")
    if len(path) < 3 or not (path[0].isascii() and path[0].isalpha()) or path[1:3] != ":\\":
        raise BadFolder("relative")
    if len(path) > MAX_FOLDER:
        raise BadFolder("long")
    rest = path[3:].removesuffix("\\")
    names = rest.split("\\") if rest else []
    for n in names:
        if (not n or n in (".", "..") or n.endswith((" ", ".")) or _control(n) or any(c in WINDOWS_BAD for c in n)):
            raise BadFolder("chars")
    return path[0].upper() + ":\\" + "\\".join(names)


def _posix(path: str) -> str:
    if not path.startswith("/"):
        raise BadFolder("relative")
    if len(path) > MAX_FOLDER:
        raise BadFolder("long")
    rest = path[1:].removesuffix("/")
    names = rest.split("/") if rest else []
    if any(not n or n in (".", "..") or _control(n) for n in names):
        raise BadFolder("chars")
    return "/" + "/".join(names)


def _shown(path: str, kind: Kind) -> str:
    """The folder as the person's computer names it, checked for shape only."""
    return _windows(path) if kind == "windows" else _posix(path)


def _engine(shown: str, kind: Kind, root: str = DRIVES) -> str:
    if kind != "windows":
        return shown
    names = shown[3:].split("\\") if len(shown) > 3 else []
    return "/".join([root, shown[0].lower(), *names])


def to_engine(path: str, kind: HostKind, root: str = DRIVES) -> str:
    """C:\\Users\\alex\\X -> /run/desktop/mnt/host/c/Users/alex/X on Windows, or under `root`; a Mac or Linux path as
    it is. For a folder already recorded: with an unknown kind it is read as read_as(recorded) does. BadFolder for a
    path of another shape; ValueError unless `root` is one of DRIVE_ROOTS."""
    kind = read_as(path, kind, recorded=True)
    return _engine(_shown(path, kind), kind, _root(root))


def to_shown(source: str, kind: HostKind) -> str:
    """A bind source as Docker gives it, as the person's computer names it: the inverse of to_engine, under either
    root. A source outside Docker Desktop's drives is shown as Docker names it."""
    for root in DRIVE_ROOTS if kind in ("windows", "unknown") else ():
        if source.startswith(root + "/"):
            drive, _, rest = source.removeprefix(root + "/").partition("/")
            if len(drive) == 1 and drive.isascii() and drive.isalpha():
                return drive.upper() + ":\\" + rest.replace("/", "\\")
    return source


def _one_root(source: str, root: str) -> str:
    """A bind source on a Windows drive named under `root`, whichever root Docker named it under."""
    for other in DRIVE_ROOTS:
        if other != root and source.startswith(other + "/"):
            return root + source.removeprefix(other)
    return source


def _fold(path: str, kind: Kind) -> str:
    """For comparing: Windows and Mac folder names are case-blind."""
    return path if kind == "linux" else path.casefold()


def check_folder(path: str, kind: HostKind, *, data_sources: Iterable[str] = (), root: str = DRIVES,
                 recorded: bool = False) -> str:
    """The folder's engine path, once it passes every rule; else BadFolder with the first rule it breaks. On Windows
    the path is under `root` (ValueError unless it is one of DRIVE_ROOTS), and the rules are the same under either.
    With an unknown kind the folder is read as read_as() says: one on a drive as a Windows folder, any other
    `unproven` (or, `recorded`, as it was read when the record was made)."""
    _root(root)
    kind = read_as(path, kind, recorded=recorded)
    shown = _shown(path, kind)
    if kind == "windows":
        low = shown.lower()
        if len(shown) == 3 or low in WINDOWS_HOMES or any(_inside(low, s) for s in WINDOWS_SYSTEM):
            raise BadFolder("system")
    else:
        low = _fold(shown, kind)            # a Mac's names are case-blind: /Private/etc is /private/etc
        if _inside(low, _fold(WINDOW_STATE, kind)):
            raise BadFolder("window")
        if _inside(low, ROOT_HOME):
            raise BadFolder("root_home")
        drive = any(low != _fold(d, kind) and _inside(low, _fold(d, kind)) for d in POSIX_DRIVES)
        if low == "/" or low in {_fold(h, kind) for h in POSIX_HOMES} \
                or (not drive and any(_inside(low, _fold(s, kind)) for s in POSIX_SYSTEM)):
            raise BadFolder("system")
    engine = _engine(shown, kind, root)
    mine = _fold(engine, kind)
    for source in data_sources:
        if source.startswith("/"):
            source = _one_root(source, root) if kind == "windows" else source
            theirs = _fold(source.rstrip("/") or "/", kind)
            if _inside(mine, theirs) or _inside(theirs, mine):
                raise BadFolder("data")
    if kind == "mac" and not any(_inside(_fold(shown, kind), _fold(s, kind)) for s in MAC_SHARED):
        raise BadFolder("not_shared")
    return engine
