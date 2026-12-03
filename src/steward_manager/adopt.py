"""Adopting an earlier install: the window manages a Steward it didn't make, as it is. Adopting reads Docker's lists and
writes one record in the manager's own volume; it changes nothing in Docker and reads none of the install's files.
Forgetting the record (Stop managing it here) is the Undo, and leaves the install as it was.

A candidate is a container existing.find calls foreign that is Steward itself: its image is Steward's (not the proxy's,
the gateway's or the manager's), or it carries Steward's source label, and it has one mount at /data that can be named.
A runner, a `docker compose run` one-off, the manager and the demo never are. The window never chooses between two:
with more than one candidate, or beside an install of its own, nothing is offered. Nothing here logs."""
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from steward_manager import targets
from steward_manager.engine import ID_RE, Container, Engine, valid_path
from steward_manager.existing import COMPOSE_PROJECT, IGNORED_PROJECTS, Existing, find, steward_source, the_managers
from steward_manager.hostpath import Kind, to_shown
from steward_manager.project import LABEL, _write
from steward_manager.steward_exec import COMPOSE_SERVICE

if TYPE_CHECKING:
    from steward_manager.server import Deps

ADOPTED_FILE = "adopted.json"
STEWARD_ONLY_RE = re.compile(r"(?:^|/)steward(?:[:@]|$)")
OTHER_IMAGE_RE = re.compile(r"(?:^|/)steward-(?:proxy|gateway|manager)[^/:@]*(?:[:@]|$)")   # gateway-cuda builds too
ONEOFF = "com.docker.compose.oneoff"
FIELDS = frozenset({"name", "project", "service", "data_kind", "data_source", "adopted_at"})
MAX_AT = 64

Blocked = Literal["none_running", "several", "own"]
DataKind = Literal["bind", "volume"]


@dataclass(frozen=True)
class Candidate:
    name: str
    project: str | None
    service: str | None
    data_kind: DataKind
    data_source: str          # a bind's source as Docker names it, or a volume's name
    image: str
    running: bool


@dataclass(frozen=True)
class Adopted:
    name: str
    project: str | None
    service: str | None
    data_kind: DataKind
    data_source: str
    adopted_at: str


class Refused(Exception):
    """Adopting refused: `code` is the Blocked reason, or "changed" when the name isn't the one candidate now."""

    def __init__(self, code: "Blocked | Literal['changed']") -> None:
        super().__init__(code)
        self.code = code


def _name(value: object) -> bool:
    return isinstance(value, str) and bool(ID_RE.fullmatch(value))


def _steward(c: Container) -> bool:
    """Steward's own container, not one of its release's other services, a one-off or anything the manager made."""
    if LABEL in c.labels or the_managers(c) or c.labels.get(ONEOFF) == "True" or OTHER_IMAGE_RE.search(c.image):
        return False
    return bool(STEWARD_ONLY_RE.search(c.image)) or steward_source(c)


def _data(c: Container) -> tuple[DataKind, str] | None:
    """Its one mount at /data, as a name the record can hold."""
    at = [m for m in c.mounts if m.destination == "/data"]
    if len(at) != 1:
        return None
    m = at[0]
    if m.type == "volume" and _name(m.name):
        return "volume", m.name
    if m.type == "bind" and valid_path(m.source):
        return "bind", m.source
    return None


def _candidate(c: Container) -> Candidate | None:
    data = _data(c)
    project, service = c.labels.get(COMPOSE_PROJECT), c.labels.get(COMPOSE_SERVICE)
    if (data is None or not _steward(c) or not _name(c.name) or project in IGNORED_PROJECTS
            or not all(v is None or _name(v) for v in (project, service))):
        return None
    return Candidate(name=c.name, project=project, service=service, data_kind=data[0], data_source=data[1],
                     image=c.image, running=c.state == "running")


def candidates(engine: Engine, state: Path, found: Existing | None = None) -> tuple[list[Candidate], Blocked | None]:
    """The install the window could adopt, and why none is offered. Beside an install of its own: `own`. Something of
    Steward's but no container to adopt: `none_running`. More than one: `several`. Already managing one, or nothing of
    Steward's at all: nothing, and no reason. `found` is existing.find's answer, when the caller has it."""
    found = found if found is not None else find(engine, state)
    if found.own is not None:
        return [], "own"
    if found.adopted is not None:
        return [], None
    names = {f.name for f in found.foreign if f.kind == "container"}
    out = [x for c in engine.containers() if c.name in names and (x := _candidate(c)) is not None]
    if len(out) > 1:
        return out, "several"
    if not out and found.foreign:
        return [], "none_running"
    return out, None


def adopt(deps: "Deps", name: str) -> Adopted:
    """Adopt the one candidate, named as the window showed it: write the record, and keep its paths while it runs, for
    when it is stopped. Refused for a blocked one, or a name that isn't the one candidate now. Adopting the install
    already adopted gives its record."""
    engine, state = deps.engine, deps.state_dir
    kept = read_adopted(state)
    if kept is not None and kept.name == name and find_adopted(engine, kept) is not None:
        return kept
    found, blocked = candidates(engine, state)
    if blocked is not None:
        raise Refused(blocked)
    if len(found) != 1 or found[0].name != name:
        raise Refused("changed")
    c = found[0]
    a = Adopted(name=c.name, project=c.project, service=c.service, data_kind=c.data_kind, data_source=c.data_source,
                adopted_at=deps.now().isoformat().replace("+00:00", "Z"))
    _write(state / ADOPTED_FILE, (json.dumps(asdict(a)) + "\n").encode(), mode=0o600)
    container = find_adopted(engine, a)
    if container is not None and container.state == "running":
        targets.read_paths(engine, container, state)
    return a


def read_adopted(state: Path) -> Adopted | None:
    """The install the window adopted, or None when there is no record or it is of another shape."""
    try:
        d = json.loads((state / ADOPTED_FILE).read_bytes())
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or set(d) != FIELDS:
        return None
    kind, source, at = d["data_kind"], d["data_source"], d["adopted_at"]
    ok = (_name(d["name"]) and all(d[k] is None or _name(d[k]) for k in ("project", "service"))
          and ((kind == "bind" and valid_path(source)) or (kind == "volume" and _name(source)))
          and isinstance(at, str) and 0 < len(at) <= MAX_AT)
    return Adopted(**d) if ok else None


def forget(state: Path) -> None:
    """Stop managing it here: the record goes; the install, its files and its containers stay as they are."""
    (state / ADOPTED_FILE).unlink(missing_ok=True)


def find_adopted(engine: Engine, a: Adopted, containers: list[Container] | None = None) -> Container | None:
    """The adopted install's container now: by its compose project and service (compose gives a recreated one a new
    id), else by its name; either way still Steward's. A running one first. `containers` is a list already read."""
    mine = [c for c in (engine.containers() if containers is None else containers) if _steward(c)]
    pool = [c for c in mine if a.project is not None and c.labels.get(COMPOSE_PROJECT) == a.project
            and c.labels.get(COMPOSE_SERVICE) == a.service]
    pool = pool or [c for c in mine if c.name == a.name]
    pool.sort(key=lambda c: c.state != "running")
    return pool[0] if pool else None


def shown(data_kind: DataKind, data_source: str, host: Kind) -> str:
    """Where its books are, for the screen: a folder as the person's computer names it, or the Docker volume."""
    return to_shown(data_source, host) if data_kind == "bind" else f"Docker volume {data_source}"
