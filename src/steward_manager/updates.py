"""The update check (Decision 13): when the window opens, at most once in EVERY, the manager asks ghcr.io for the
steward-manager image's tags, takes the highest final release above the install, resolves it and checks its signature,
and only then announces it. The answer is kept in the manager's volume, so a second window within the day asks nothing.

What it sends: an anonymous pull token for steward-manager, its tag list and the newest release's manifests, each with
`User-Agent: steward-manager` and nothing else of ours (registry.py); then cosign's fetch of that image's signature.
Switched off, it sends nothing. An adopted install gets the notice too, with its hand steps (Decision 2): its version is
its image's org.opencontainers.image.version label, from the container list. After each check the window's own Steward
is told what the window now announces (notice.py), so its Home can say so; an adopted one is told nothing. Nothing
here logs."""
import json
import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from steward_manager import targets
from steward_manager.engine import DIGEST_RE, EngineError
from steward_manager.project import Install, _write, read_install
from steward_manager.registry import RegistryError
from steward_manager.release import MANAGER_IMAGE, TAG_RE, version
from steward_manager.verify import NotSigned

if TYPE_CHECKING:
    from steward_manager.server import Deps
    from steward_manager.targets import Target

# ASCII only: \d would also take digits from other scripts, which no release has.
FINAL = re.compile(r"(\d+)\.(\d+)\.(\d+)", re.ASCII)
EVERY = timedelta(hours=24)
SETTINGS_FILE = "settings.json"
CHECKED_FILE = "update-check.json"
NOTES = "https://github.com/steward-money/steward/releases/tag/v{version}"
VERSION_LABEL = "org.opencontainers.image.version"
MAX_VERSION = 128          # the longest tag a registry holds


@dataclass(frozen=True)
class Notice:
    version: str
    manager_digest: str
    notes_url: str


def _notice(v: str, digest: str) -> Notice:
    return Notice(version=v, manager_digest=digest, notes_url=NOTES.format(version=v))


def _rank(v: str) -> tuple[int, int, int, int] | None:
    """A release's place in order: a final release above its own release candidates. None: not a release."""
    if len(v) > MAX_VERSION or not TAG_RE.fullmatch("v" + v):
        return None
    m = FINAL.match(v)
    return int(m[1]), int(m[2]), int(m[3]), 1 if m.end() == len(v) else 0


def newest(tags: Iterable[str], current: str) -> str | None:
    """The highest final release among `tags` above `current`; None when there is none. "0.3.0-rc.1" counts as below
    0.3.0. Of tags that name the same release ("0.3.0", "00.3.0"), the lowest string is taken, so order doesn't
    matter."""
    floor = _rank(current)
    if floor is None:
        return None
    finals = [(rank, t) for t in tags if FINAL.fullmatch(t) and (rank := _rank(t)) is not None and rank > floor]
    return min(finals, key=lambda f: (tuple(-x for x in f[0]), f[1]))[1] if finals else None


# The switch

def _settings(state: Path) -> dict | None:
    """The settings file: {} when there is none, None when it can't be read."""
    try:
        d = json.loads((state / SETTINGS_FILE).read_bytes())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def enabled(state: Path) -> bool:
    """On until switched off. A settings file that can't be read counts as off: it was written by switching."""
    d = _settings(state)
    on = None if d is None else d.get("update_check", True)
    return on if isinstance(on, bool) else False


def set_enabled(state: Path, on: bool) -> None:
    d = _settings(state) or {}
    _write(state / SETTINGS_FILE, (json.dumps(d | {"update_check": on}) + "\n").encode())


# The kept answer

def installed_version(target: "Target | None", install: Install | None) -> str | None:
    """The release the install runs: an adopted one's image label, else the version in the manager's record. None when
    there is no install or its version can't be told."""
    if target is not None and target.kind == "adopted":
        label = target.container.labels.get(VERSION_LABEL, "")
        return label if TAG_RE.fullmatch("v" + label) else None
    return version(install.release_tag) if install is not None else None


def _kept(state: Path) -> tuple[datetime, str | None, str | None] | None:
    """(checked_at, version, manager_digest) from CHECKED_FILE; None when there is none or it can't be read."""
    try:
        d = json.loads((state / CHECKED_FILE).read_bytes())
        at = datetime.fromisoformat(d["checked_at"])
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if at.tzinfo is None:
        return None
    v, digest = d.get("version"), d.get("manager_digest")
    if v is None:
        return at, None, None
    if not (isinstance(v, str) and FINAL.fullmatch(v) and isinstance(digest, str) and DIGEST_RE.fullmatch(digest)):
        return None
    return at, v, digest


def due(state: Path, now: datetime) -> bool:
    """No answer kept from the last EVERY (one from the future counts as none: the clock went back)."""
    k = _kept(state)
    return k is None or not timedelta(0) <= now - k[0] < EVERY


def kept(state: Path, current: str) -> Notice | None:
    """The kept answer, when it is a release above `current`."""
    k = _kept(state)
    if k is None or k[1] is None or newest([k[1]], current) is None:
        return None
    return _notice(k[1], k[2])


def _keep(state: Path, now: datetime, found: Notice | None) -> None:
    d = {"checked_at": now.isoformat(), "version": None}
    if found is not None:
        d = {"checked_at": now.isoformat(), "version": found.version, "manager_digest": found.manager_digest}
    _write(state / CHECKED_FILE, (json.dumps(d) + "\n").encode())


def _current(deps: "Deps") -> str | None:
    try:
        target = targets.current(deps)
    except EngineError:
        target = None
    return installed_version(target, read_install(deps.state_dir))


def check(deps: "Deps", *, now: datetime) -> Notice | None:
    """The newest signed release above the install, or None. Switched off, or with no install: no request. Within
    EVERY of the last check: the kept answer, and no request. Else the tag list, then the newest release's resolve and
    signature check; a release that fails it is never announced. Every check that asks ghcr.io is kept, whatever came
    back, so none asks twice in a day."""
    state = deps.state_dir
    if not enabled(state):
        return None
    current = _current(deps)
    if current is None:
        return None
    if not due(state, now):
        return kept(state, current)
    found = None
    try:
        v = newest(deps.registry.tags(MANAGER_IMAGE), current)
        if v is not None:
            digest = deps.registry.resolve(MANAGER_IMAGE, v, deps.engine.info().arch).digest
            deps.verify(MANAGER_IMAGE, digest, "v" + v)
            found = _notice(v, digest)
    except (RegistryError, NotSigned, EngineError):
        found = None
    try:
        _keep(state, now, found)
    except OSError:     # not kept: the answer still serves this window
        pass
    return found


class Background:
    """One check at a time, on a thread, for the window: GET /api/update starts one when it is due. The time a check
    started is held here too, so a volume that can't keep the answer still doesn't ask twice in EVERY."""

    def __init__(self, deps: "Deps") -> None:
        self._deps = deps
        self._lock = threading.Lock()
        self._running = False
        self._started: datetime | None = None

    def start_if_due(self) -> bool:
        """Start a check when one is due and none runs; True while one runs."""
        now = self._deps.now()
        with self._lock:
            if self._running:
                return True
            if not due(self._deps.state_dir, now) or (
                    self._started is not None and timedelta(0) <= now - self._started < EVERY):
                return False
            self._running, self._started = True, now
        threading.Thread(target=self._body, name="update-check", daemon=True).start()
        return True

    def _body(self) -> None:
        from steward_manager import notice    # notice.py builds on this module

        try:
            check(self._deps, now=self._deps.now())
        finally:
            try:
                notice.send(self._deps)       # whatever the check found, the window's own Steward is told
            finally:
                with self._lock:
                    self._running = False
