"""What the window tells Steward: a newer release whose signature the window checked. Steward connects to nothing, so
the window hands it over through one fixed exec (`steward window-notice save`) with one setting, a JSON value of a
fixed shape. Only the window's own Steward is told, and only one whose image has the command; an adopted install is
sent nothing.

It is best effort: `send` never raises, and a Steward that isn't told is told at the next check, update or window
start. Nothing here logs."""
import json
import re
import threading
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING

from steward_manager import targets, updates
from steward_manager.engine import NOTICE_ENV, ExecCmd
from steward_manager.project import read_install
from steward_manager.release import version

if TYPE_CHECKING:
    from steward_manager.server import Deps
    from steward_manager.targets import Target

CAP = "window-notice"
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)


def build(*, at: datetime, update: str | None, phone_expires: str | None) -> str:
    """The notice's text, compact: {"v":1,"at":"<UTC, to the second, Z>","update":...,"phone_expires":...}.
    ValueError unless `at` has a zone, `update` is None or a final release ("0.3.0"), and `phone_expires` is None or a
    day as YYYY-MM-DD."""
    if at.tzinfo is None:
        raise ValueError("the notice's time needs a zone")
    if update is not None and not (isinstance(update, str) and updates.FINAL.fullmatch(update)):
        raise ValueError("the notice names only a final release")
    if phone_expires is not None:
        if not isinstance(phone_expires, str) or not _DAY.fullmatch(phone_expires):
            raise ValueError("the notice's day is YYYY-MM-DD")
        date.fromisoformat(phone_expires)
    return json.dumps({"v": 1, "at": at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "update": update,
                       "phone_expires": phone_expires}, separators=(",", ":"))


def current(deps: "Deps") -> str | None:
    """What the window has to say now, or None when the install isn't the window's own. The update is the kept answer
    of the check, when it is a release above the install and the check is on: what the window itself announces."""
    install = read_install(deps.state_dir)
    if install is None:
        return None
    from steward_manager.phone import kept_expiry
    state = deps.state_dir
    found = updates.kept(state, version(install.release_tag)) if updates.enabled(state) else None
    return build(at=deps.now(), update=found.version if found is not None else None, phone_expires=kept_expiry(state) if install.phone is not None else None)


def _mine(target: "Target | None") -> bool:
    """The window's own Steward, running, with the command."""
    return (target is not None and target.kind == "own" and target.container.state == "running"
            and CAP in target.caps)


def send(deps: "Deps", *, target: "Target | None" = None) -> bool:
    """Tell Steward, best effort: True when it took the notice. False, with nothing sent, unless Steward's own
    container is running and its image has the command. `target` is the install as the caller just read it; without
    one it is read here. Never raises and never logs."""
    try:
        target = target if target is not None else targets.current(deps)
        text = current(deps)
        if text is None or not _mine(target):
            return False
        return deps.engine.exec(target.container.id, ExecCmd.NOTICE, env={NOTICE_ENV: text}).code == 0
    except Exception:
        return False


class First:
    """The send a window makes by itself, once per start: the first time its screen finds the window's own Steward
    running with the command, on a thread. `thread` is that send, None until then."""

    def __init__(self, deps: "Deps") -> None:
        self._deps = deps
        self._lock = threading.Lock()
        self.thread: threading.Thread | None = None

    def seen(self, target: "Target | None") -> None:
        if not _mine(target):
            return
        with self._lock:
            if self.thread is not None:
                return
            self.thread = threading.Thread(target=send, args=(self._deps,), kwargs={"target": target},
                                           name="window-notice", daemon=True)
            self.thread.start()
