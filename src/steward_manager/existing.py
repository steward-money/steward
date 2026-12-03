"""Is there a Steward on this machine the manager didn't make? It refuses to set up beside one, so this errs toward
finding one: a container in the compose project named steward, one running a Steward image or labelled with Steward's
source, or one with Steward's books at /data, and a volume that could hold Steward's books (named or labelled as
compose.yml's steward-data, in any project). Books at /data means a volume named like Steward's data volume or a bind
from a path that names steward: Caddy, Vaultwarden, MinIO and others keep their own data at /data, and a real Steward
is caught by its project, its image or its source label first.

What the manager made carries its label (compose.manager.yml), whatever its service: Steward, a release service it
pinned (the gateway of Ask among them), the Tailscale sidecar of phone access, or Ollama on an NVIDIA card and its
one-shot pull. Its own data volume, the sidecar's state volume and the four volumes of the gateway and Ollama count as
its own only while its install record exists. The manager's own container, a runner it made, and its steward-manager
volume never count, nor does the demo, which holds no one's books. An install the window adopted (adopt.py) is left out
too: its container, its compose project's other containers and volumes, and its data volume."""
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from steward_manager.engine import RUNNER_LABEL, Container, Engine, Mount, Volume
from steward_manager.release import SOURCE_LABEL, SOURCE_RE
from steward_manager.project import GATEWAY_VOLUMES, LABEL, PROJECT, TAILSCALE_VOLUME, VOLUME, Install, read_install

if TYPE_CHECKING:
    from steward_manager.adopt import Adopted

STEWARD_IMAGE_RE = re.compile(r"(?:^|/)steward(?:-proxy|-gateway)?(?:[:@]|$)")   # never steward-manager
MANAGER_IMAGE_RE = re.compile(r"(?:^|/)steward-manager(?:[:@]|$)")
STEWARD_SOURCE_RE = SOURCE_RE       # release.py's: what the release workflow labels every image it publishes with
DATA_VOLUMES = frozenset({"steward_steward-data", "steward-data"})
DATA_VOLUME_KEY = "steward-data"                                             # compose.yml's name for it
IGNORED_PROJECTS = frozenset({"steward-demo"})                               # throwaway, holds no one's books
MANAGER_VOLUME = "steward-manager"
COMPOSE_PROJECT = "com.docker.compose.project"
COMPOSE_VOLUME = "com.docker.compose.volume"


@dataclass(frozen=True)
class Found:
    kind: Literal["container", "volume"]
    name: str
    why: Literal["project", "image", "data", "volume"]


@dataclass(frozen=True)
class Existing:
    own: Install | None
    foreign: tuple[Found, ...]
    adopted: "Adopted | None" = None


def steward_source(c: Container) -> bool:
    """The container's image says it was built from Steward's repository."""
    return bool(STEWARD_SOURCE_RE.fullmatch(c.labels.get(SOURCE_LABEL, "")))


def the_managers(c: Container) -> bool:
    """The manager itself (its image, or its volume mounted) or a runner it made."""
    return (bool(MANAGER_IMAGE_RE.search(c.image)) or RUNNER_LABEL in c.labels
            or any(m.name == MANAGER_VOLUME for m in c.mounts))


def _books_at_data(m: Mount) -> bool:
    if m.destination != "/data":
        return False
    if m.name is not None:
        return m.name.endswith("steward-data")          # DATA_VOLUMES, and <project>_steward-data
    return "steward" in m.source.lower()


def _why_container(c: Container) -> Literal["project", "image", "data"] | None:
    if LABEL in c.labels or the_managers(c):
        return None
    project = c.labels.get(COMPOSE_PROJECT)
    if project in IGNORED_PROJECTS:
        return None
    if project == PROJECT:
        return "project"
    if STEWARD_IMAGE_RE.search(c.image) or steward_source(c):
        return "image"
    if any(_books_at_data(m) for m in c.mounts):
        return "data"
    return None


def _foreign_volume(v: Volume, own: Install | None) -> bool:
    if v.name == MANAGER_VOLUME or (own is not None and v.name in (VOLUME, TAILSCALE_VOLUME, *GATEWAY_VOLUMES)):
        return False
    return (v.name in DATA_VOLUMES or v.name.endswith("_" + DATA_VOLUME_KEY)
            or v.labels.get(COMPOSE_VOLUME) == DATA_VOLUME_KEY or v.labels.get(COMPOSE_PROJECT) == PROJECT)


def find(engine: Engine, state: Path) -> Existing:
    """This manager's install, if it made one, the install it adopted, if any, and every container or volume of a
    Steward it didn't make and doesn't manage."""
    from steward_manager.adopt import find_adopted, read_adopted    # adopt.py builds on this module

    own = read_install(state)
    adopted = read_adopted(state)
    every = engine.containers()
    left_out: set[str] = set()
    project: str | None = None
    if adopted is not None:
        c = find_adopted(engine, adopted, every)
        project = (c.labels.get(COMPOSE_PROJECT) if c is not None else None) or adopted.project
        left_out = {x.id for x in every if project is not None and x.labels.get(COMPOSE_PROJECT) == project}
        left_out |= {c.id} if c is not None else set()

    def adopted_volume(v: Volume) -> bool:
        return adopted is not None and ((adopted.data_kind == "volume" and v.name == adopted.data_source)
                                        or (project is not None and v.labels.get(COMPOSE_PROJECT) == project))

    containers = [Found("container", c.name, why) for c in every if c.id not in left_out and (why := _why_container(c))]
    volumes = [Found("volume", v.name, "volume") for v in engine.volumes()
               if not adopted_volume(v) and _foreign_volume(v, own)]
    return Existing(own=own, foreign=(*containers, *volumes), adopted=adopted)
