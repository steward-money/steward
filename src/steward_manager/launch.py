"""`python -m steward_manager launch`: what the pasted line runs (pasted.py). It is one short-lived container of the
manager's image that holds Docker's socket and nothing else, and it does this and exits:

1. looks for setup windows already here (engine.is_window, the one rule: the window's label, one of its three names
   and the manager's image). A window of a newer release than this line's is left as it is, and the line says so:
   an older line never replaces a newer window. A container that has the window's name and isn't a window is someone
   else's: it is named, and nothing is touched;
2. with no window here, makes the setup window under its name, through `Engine.create_window`: the one fixed spec,
   from the digest the line is pinned to, with the Documents folder the line named, labelled with this release;
3. with one or more here, keeps the one that stands (window.standing) under the name and removes the others, makes
   the new window beside it under the next name, and only once Docker has made it stops the earlier one, removes it
   and gives the new one the name. So a window is there at every step, and a paste cut off anywhere is put right by
   the next paste or by a press of play (window.settle). Nothing is removed by force or with a volume; nothing of
   Steward's and nothing of anyone else's is touched;
4. starts the new window, waits for its own start lines and prints them, with the address to open.

It reads nothing from Docker but the container list and the new window's last lines, pulls nothing, and inspects
nothing. Nothing here logs; what it prints is the window's start lines or one plain reason it couldn't."""
import os
import time
from collections.abc import Callable, Mapping

from steward_manager.engine import DIGEST_RE, Container, Engine, EngineError, is_window, window_release
from steward_manager.pasted import DIGEST_ENV, NAME
from steward_manager.release import release_tag, version
from steward_manager.server import ADDRESS_RE, host_documents, start_lines
from steward_manager.updates import _rank
from steward_manager.window import NEXT, clear, standing

WAIT_S = 30           # how long the window is given to print its address
EVERY_S = 0.5
NOT_PINNED = ("This line doesn't say which setup window to start.\n"
              "Copy the whole line from Steward's release notes and paste it again.")
NO_DOCKER = "Docker isn't answering. Start Docker Desktop, wait until it is running, and paste the line again."
NAME_TAKEN = ("Another container is already named {name}, and this line didn't make it.\n"
              "In Docker Desktop, under Containers, stop and delete {name}, then paste the line again.")
NEWER_HERE = ("This computer already has the setup window of Steward {theirs}, and this line is for an older one"
              "{own}. In Docker Desktop, under Containers, press the play button beside steward-manager, or paste "
              "the line from Steward {theirs}'s release notes.")
NOT_MADE = ("Docker couldn't make Steward's setup window. It said:\n"
            "\n"
            "    {message}")
NOT_STARTED = ("Docker couldn't start Steward's setup window. It said:\n"
               "\n"
               "    {message}\n"
               "\n"
               "If another program is using port 8425, close it, then paste the line again.")
NO_ADDRESS = ("Steward's setup window started, but its address hasn't shown yet.\n"
              f"In Docker Desktop, under Containers, open {NAME} and look in its Logs.")


def newest(found: list[Container], own: str | None) -> str | None:
    """The version of the newest of these windows when it is of a newer release than `own`, this launcher's; else
    None. A window that names no release is older than any; a launcher with none is older than any window that names
    one."""
    ranked = [(rank, version(tag)) for c in found
              if (tag := window_release(c)) is not None and (rank := _rank(version(tag))) is not None]
    if not ranked:
        return None
    rank, theirs = max(ranked)
    mine = _rank(version(own)) if own is not None else None
    return theirs if mine is None or rank > mine else None


def launch(engine: Engine, env: Mapping[str, str] = os.environ, *, out: Callable[[str], None] = print,
           sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic) -> int:
    """Replace any earlier setup window with one made from the line's digest, start it and print its start lines.
    The exit code: 0 once the address is printed; 2 for a line with no digest, before Docker is asked anything; 1 when
    Docker didn't answer, a newer window is here, a name is someone else's, the window couldn't be made or started,
    or it printed no address in WAIT_S. Whatever was made stays, so its Logs say what happened and the next paste
    replaces it."""
    digest = env.get(DIGEST_ENV, "")
    if not DIGEST_RE.fullmatch(digest):
        out(NOT_PINNED)
        return 2
    own = release_tag(env)
    try:
        every = engine.containers()
    except EngineError:
        out(NO_DOCKER)
        return 1
    before = [c for c in every if is_window(c)]
    theirs = newest(before, own)
    if theirs is not None:
        out(NEWER_HERE.format(theirs=theirs, own=f" ({version(own)})" if own is not None else ""))
        return 1
    mine = {c.id for c in before}
    needed = (NAME, NEXT) if before else (NAME,)
    for name in needed:
        if any(c.name == name and c.id not in mine for c in every):
            out(NAME_TAKEN.format(name=name))
            return 1
    documents = host_documents(env)
    try:
        earlier = standing(before)
        if earlier is None:
            window = engine.create_window(digest, documents, name=NAME, tag=own)
        else:
            clear(engine, [c for c in before if c.id != earlier.id])
            if earlier.name != NAME:
                engine.rename(earlier.id, NAME)
            # Made before the earlier one is stopped: from here Docker has the new window, whatever comes.
            window = engine.create_window(digest, documents, name=NEXT, tag=own)
            clear(engine, [earlier])
            engine.rename(window, NAME)
    except EngineError as e:
        out(NAME_TAKEN.format(name=NAME) if e.status == 409 and not before else NOT_MADE.format(message=e.message))
        return 1
    try:
        engine.start(window)
    except EngineError as e:
        out(NOT_STARTED.format(message=e.message))
        return 1
    deadline = monotonic() + WAIT_S
    while True:
        try:
            said = ADDRESS_RE.search(engine.logs(window))
        except EngineError:
            said = None
        if said is not None:
            out(start_lines(said[1]))
            return 0
        if monotonic() >= deadline:
            out(NO_ADDRESS)
            return 1
        sleep(EVERY_S)


def main() -> int:
    return launch(Engine(), out=lambda text: print(text, flush=True))
