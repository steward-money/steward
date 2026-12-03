"""The install the 3b flows act on: the manager's own Steward or one it adopted (adopt.py), what its image can do, and
where its data, key and backups are.

A runner borrows Steward's mounts but not its environment, so it is told the paths Steward uses. Steward says them
(`steward paths --json`) while it runs; they are kept in the manager's volume for when it is stopped, which is when a
runner needs them. Steward's answers are read as untrusted: a path is used only in the shape the engine accepts.
Nothing here logs."""
import contextlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from steward_manager.engine import Container, Engine, EngineError, ExecCmd, valid_path
from steward_manager.project import _write, read_install
from steward_manager.steward_exec import BadAnswer, find_steward, one_line

if TYPE_CHECKING:
    from steward_manager.server import Deps

PATHS_FILE = "paths.json"
MAX_COMMAND = 64


@dataclass(frozen=True)
class Paths:
    data_dir: str
    key_path: str
    backups_dir: str


@dataclass(frozen=True)
class Target:
    kind: Literal["own", "adopted"]
    container: Container
    paths: Paths | None
    caps: frozenset[str]


def _ask(engine: Engine, c: Container, cmd: ExecCmd) -> object | None:
    """Steward's one line of JSON for `cmd`, or None when it refused, Docker couldn't ask, or it wasn't one line."""
    try:
        r = engine.exec(c.id, cmd)
        return one_line(r.stdout) if r.code == 0 else None
    except (EngineError, BadAnswer):
        return None


def capabilities(engine: Engine, c: Container) -> frozenset[str]:
    """The commands Steward's image says it has (`steward capabilities --json`). An image without that command, or an
    answer of another shape, has none."""
    answer = _ask(engine, c, ExecCmd.CAPABILITIES)
    commands = answer.get("commands") if isinstance(answer, dict) and set(answer) == {"commands"} else None
    if not isinstance(commands, list) or not all(isinstance(x, str) and 0 < len(x) <= MAX_COMMAND for x in commands):
        return frozenset()
    return frozenset(commands)


def _paths(d: object) -> Paths | None:
    if not isinstance(d, dict) or set(d) != {"data_dir", "key_path", "backups_dir"} \
            or not all(valid_path(v) for v in d.values()):
        return None
    return Paths(**d)


def _kept(state: Path, c: Container) -> Paths | None:
    try:
        d = json.loads((state / PATHS_FILE).read_bytes())
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or d.get("container") != c.name:
        return None
    return _paths(d.get("paths"))


def read_paths(engine: Engine, c: Container, state: Path) -> Paths | None:
    """Where Steward's data, key and backups are. A running Steward is asked, and its answer kept in `state` under its
    container's name; a stopped one (or one that can't say) gets what was kept for that container, if anything."""
    if c.state == "running":
        paths = _paths(_ask(engine, c, ExecCmd.PATHS))
        if paths is not None:
            if paths != _kept(state, c):
                kept = json.dumps({"container": c.name, "paths": asdict(paths)}) + "\n"
                with contextlib.suppress(OSError):    # not kept: the answer still serves while Steward runs
                    _write(state / PATHS_FILE, kept.encode(), mode=0o600)
            return paths
    return _kept(state, c)


def path_env(p: Paths) -> dict[str, str]:
    """The settings that tell a runner where Steward's data, key and backups are."""
    return {"STEWARD_DATA_DIR": p.data_dir, "STEWARD_KEY_FILE": p.key_path, "STEWARD_BACKUP_DIR": p.backups_dir}


def current(deps: "Deps") -> Target | None:
    """The install the flows act on: the manager's own Steward; else, with no install of its own, the one it adopted;
    else None. A stopped one is asked nothing."""
    from steward_manager.adopt import find_adopted, read_adopted    # adopt.py builds on this module

    c = find_steward(deps.engine)
    kind: Literal["own", "adopted"] = "own"
    if c is None and read_install(deps.state_dir) is None:
        adopted = read_adopted(deps.state_dir)
        c = find_adopted(deps.engine, adopted) if adopted is not None else None
        kind = "adopted"
    if c is None:
        return None
    caps = capabilities(deps.engine, c) if c.state == "running" else frozenset()
    return Target(kind=kind, container=c, paths=read_paths(deps.engine, c, deps.state_dir), caps=caps)
