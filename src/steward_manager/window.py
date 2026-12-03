"""The setup window's own container, and how it replaces itself after an update.

The window is a kept container named NAME. What a setup window is has one rule, engine.is_window, asked here and by
the launcher; a container it refuses is never renamed, stopped or removed.

Which window stands is read from the windows that are there, by name, and from nothing else: NEXT is a successor
that was made and hasn't taken the name yet, NAME is the window, PREVIOUS is one that stepped aside. A successor is
made only from a newer release's verified image (here) or from the line a person pasted, which never replaces a newer
window with an older one (launch.py). So of the windows there, the one that stands is the first of NEXT, NAME,
PREVIOUS (`standing`), every other is in its way, and a hand-over is three steps between such states:

    NAME                    this window, before
    NAME + NEXT             the successor is made               -> NEXT stands
    PREVIOUS + NEXT         this window stepped aside            -> NEXT stands
    PREVIOUS + NAME         the successor has the name           -> NAME stands

`settle` runs at every start, before the window listens, and takes whatever it finds to the same end from any of
them, with each of the three names there or not, running or not: every window that neither stands nor is this one is
stopped and removed, and the one that stands gets the name. When that is this window, it serves ("current"). When it
isn't, this window steps aside, says which one to start and exits ("previous"); the one that stands removes it at its
own start. Two windows started at once reach the same end, since both read the same rule: a step the other already
took is Docker's refusal, and the window looks again.

When an update is done, `hand_over` makes this window's successor from the new release's manager image: the image's
signature is checked again, here, for that release's identity; what an earlier hand-over left is stopped and removed;
the successor is made by `Engine.create_window` from the one fixed spec (engine.window_spec), under NEXT; this window
renames itself PREVIOUS and the new one NAME. The successor is never started here: the next press of play in Docker
Desktop starts it. This window goes on answering for HANDED_S and until no run is going, taking no new run
(runs.Runs.replace), so the page can say what happened, and then exits.

A window finds itself in Docker's container list by its HOSTNAME, which Docker sets to the first 12 characters of the
container's id. Nothing is removed by force or with a volume, and nothing is started. Nothing is read from Docker but
the container list (no inspect), and nothing a container says about itself becomes part of the successor: its spec is
a constant, and its variables are the Documents folder this window was started with and the release the update
checked. Nothing here logs."""
import contextlib
import os
import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Literal

from steward_manager.engine import DIGEST_RE, WINDOW_NAMES, Container, DockerUnreachable, Engine, EngineError, is_window
from steward_manager.release import MANAGER_IMAGE, TAG_RE, version
from steward_manager.updates import _rank

if TYPE_CHECKING:
    from steward_manager.server import Deps

NAME, NEXT, PREVIOUS = WINDOW_NAMES
ORDER = (NEXT, NAME, PREVIOUS)      # which window stands, of those there: the newest first
HANDED_S = 120          # how long a window that handed over goes on answering before it exits
STOP_S = 10             # a window in the way is given this long to end by itself
ROUNDS = 3              # how often settle() looks again after a step Docker refused
STOPPED = frozenset({"created", "exited", "dead"})
PREVIOUS_LINES = ("Steward's setup window was updated, and this is the earlier one.\n"
                  "In Docker Desktop, under Containers, press the play button beside steward-manager to open the "
                  "new one.")
HOSTNAME_RE = re.compile(r"[0-9a-f]{12}", re.ASCII)     # as Docker names a container's host: the start of its id

Role = Literal["current", "previous", "unknown"]


def windows(containers: Iterable[Container]) -> list[Container]:
    """The setup windows among Docker's containers."""
    return [c for c in containers if is_window(c)]


def standing(found: Iterable[Container]) -> Container | None:
    """Of these windows, the one that stands: the first there of NEXT, NAME, PREVIOUS. None with no window."""
    by_name = {c.name: c for c in found}
    return next((by_name[name] for name in ORDER if name in by_name), None)


def clear(engine: Engine, found: Iterable[Container]) -> None:
    """Stop and remove each of these windows: one that runs is given STOP_S to end and is then removed as any stopped
    container is, never by force and never with a volume."""
    for c in found:
        if c.state not in STOPPED:
            engine.stop(c.id, STOP_S)
        engine.remove_window(c.id)


def _hostname(env: Mapping[str, str]) -> str | None:
    host = env.get("HOSTNAME", "")
    return host if HOSTNAME_RE.fullmatch(host) else None


def _me(found: Iterable[Container], env: Mapping[str, str]) -> Container | None:
    host = _hostname(env)
    if host is None:
        return None
    mine = [c for c in found if is_window(c) and c.id.startswith(host)]
    return mine[0] if len(mine) == 1 else None


def me(engine: Engine, env: Mapping[str, str] = os.environ) -> Container | None:
    """This window's own container: the one setup window whose id starts with HOSTNAME. None for a HOSTNAME that isn't
    12 hex characters (Docker isn't asked), for no match and for more than one. EngineError when Docker can't say."""
    if _hostname(env) is None:
        return None
    return _me(engine.containers(), env)


def settle(engine: Engine, env: Mapping[str, str] = os.environ) -> Role:
    """At start, before the server listens. "current": this window stands, holds the name, and every other window is
    gone. "previous": another window stands and holds the name (given it here, when it didn't yet); this one stepped
    aside and must say which one to start and exit. "unknown": it couldn't find itself, or Docker didn't answer, or
    refused a step ROUNDS times over; things stay as they are and the window serves. A step Docker refuses (another
    window settling at the same moment took it first) makes the window look again, from what is there then."""
    if _hostname(env) is None:
        return "unknown"
    for _ in range(ROUNDS):
        try:
            return _settle(engine, env)
        except DockerUnreachable:
            return "unknown"
        except (EngineError, ValueError):
            continue
    return "unknown"


def _settle(engine: Engine, env: Mapping[str, str]) -> Role:
    found = windows(engine.containers())
    mine = _me(found, env)
    if mine is None:
        return "unknown"
    stands = standing(found)
    clear(engine, [c for c in found if c.id not in (mine.id, stands.id)])
    if stands.id == mine.id:
        if mine.name != NAME:
            engine.rename(mine.id, NAME)
        return "current"
    if mine.name == NAME:                   # the name is the standing window's: this one steps aside first
        engine.rename(mine.id, PREVIOUS)
    if stands.name != NAME:
        engine.rename(stands.id, NAME)
    return "previous"


def hand_over(deps: "Deps", digest: str, to_tag: str, env: Mapping[str, str] = os.environ) -> bool:
    """Make this window's successor from release `to_tag`'s manager image and step aside. True only when the new
    window stands under NAME and this one under PREVIOUS.

    False, with nothing done, unless this window is a release and `to_tag` a newer one, `digest` is a sha256 digest,
    and this window finds itself under NAME. Then, stopping at the first failure: the signature of
    MANAGER_IMAGE@digest is checked for `to_tag`'s identity; Docker has that image; a NEXT or a PREVIOUS an earlier
    hand-over left is stopped and removed; the successor is made, labelled as `to_tag`'s; this window is renamed
    PREVIOUS; the successor is renamed NAME. A failure after the successor was made removes it, and a failure of the
    last rename gives this window its name back; where that fails too, the next start's settle() finishes the
    hand-over."""
    own = deps.release_tag
    if not (isinstance(own, str) and TAG_RE.fullmatch(own) and isinstance(to_tag, str) and TAG_RE.fullmatch(to_tag)):
        return False
    floor, rank = _rank(version(own)), _rank(version(to_tag))
    if floor is None or rank is None or rank <= floor:
        return False
    if not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
        return False
    engine = deps.engine
    if _hostname(env) is None:
        return False
    try:
        found = windows(engine.containers())
    except EngineError:
        return False
    mine = _me(found, env)
    if mine is None or mine.name != NAME:
        return False
    try:
        deps.verify(MANAGER_IMAGE, digest, to_tag)
    except Exception:           # NotSigned, or a check that couldn't run: nothing is made from it
        return False
    try:
        if not engine.has_image(f"{MANAGER_IMAGE}@{digest}"):
            return False
        clear(engine, [c for c in found if c.id != mine.id])
        next_id = engine.create_window(digest, deps.host_documents, tag=to_tag)
    except (EngineError, ValueError):
        return False
    try:
        engine.rename(mine.id, PREVIOUS)
    except (EngineError, ValueError):
        _try(engine.remove_window, next_id)
        return False
    try:
        engine.rename(next_id, NAME)
    except (EngineError, ValueError):
        _try(engine.rename, mine.id, NAME)
        _try(engine.remove_window, next_id)
        return False
    return True


def _try(call, *args) -> None:
    """A step that puts things back. When it fails too, the next start's settle() finishes it."""
    with contextlib.suppress(EngineError, ValueError):
        call(*args)
