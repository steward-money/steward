"""The update on a button (spec 8.1; Decisions 3, 5, 15 and 16): Steward and the gateway. The manager's own code
never changes under it; once the update is done, the setup window makes its successor from the new release's manager
image and steps aside (window.py), and when that can't be done the next pasted line is offered instead.

In order, with the journal written whole before each phase:
1. checking: the manager's own install, running and answering; the new release's steward-manager image resolved,
   checked against that release's signature and pulled by digest, and its compose.yml and serve.json read from a
   container of it that never starts; then each release service that runs here resolved and checked the same way.
2. downloading: each of those pulled by digest, and with phone access on, the Tailscale image the new compose.yml
   pins; the next project written to /state/steward.next with the install's phone access as it is, and read back by
   compose, and refused unless Steward is published on 127.0.0.1:8420 alone, keeps its books where they are, and no
   service mounts Docker's socket. A failure in 1 or 2 changes nothing of the install: the update is abandoned, and
   the release images it downloaded are removed (Tailscale's stays: it isn't the release's, and the journal holds no
   pin of it). With Ask on the gateway moves with Steward, and with Ollama in Docker the new compose.yml's Ollama pin
   is pulled too (the same way: not the release's, kept). With Ask off the gateway isn't among the services, and
   the finished record drops its pin: the next turn-on downloads the new release's gateway.
3. stopping: Steward stops, so the backup holds every write up to now.
4. backing_up: `steward backup` in a runner of the stopped Steward's own image, on its own mounts. A book it skipped,
   or a backup that failed, starts the old Steward again and abandons the update. An install with no account isn't
   backed up, so no run of it lands in the backup folder: `steward keep` in the same runner copies its books into a
   kept set in its own data folder instead, for the rollback, and that set is removed once the update is done.
5. switching: /state/steward becomes steward.previous and steward.next becomes /state/steward.
6. starting: `compose up`, then up to UPDATE_WAIT_S for Steward to answer with every release service on its new
   digest (every `stop` and `up` here names the profile of each release service that ran; the sidecar's comes from
   the install record, as on every Compose the manager makes). Then done: the record names the new release, keeping
   its phone access; the window hands over to its successor, and when it couldn't, the next pasted line is offered,
   pinned to the digest just checked.
7. Anything else in 6 rolls back: Steward stops; the new image's `steward restore` puts back the copy from step 4,
   the run or the kept set (the old image's, when that fails); the projects switch back (the old one's Tailscale pin
   is still in Docker: no image the install ran is removed); the old Steward starts. When it answers, rolled back;
   when it doesn't, or the books couldn't be put back, stuck, and Try again runs 7 again.

The journal is how a window closed mid-update (or Docker restarting, or a laptop sleeping) is finished: the next start
of the window resumes it to all-new or all-old. It holds tags, digests, the backup's stamp and the kept sets' ids,
never a setting, a path from Steward or anything a command printed. Nothing here logs."""
import contextlib
import json
import os
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal, get_args

from steward_manager import notice, pasted, signed, targets, updates, window
from steward_manager.compose import ComposeError
from steward_manager.engine import DIGEST_RE, STAMP_RE, EngineError, ExecCmd, no_space
from steward_manager.existing import COMPOSE_PROJECT
from steward_manager.hostpath import BadFolder, for_words, host_kind
from steward_manager.project import (BACKUPS, LABEL, PROJECT, AskSetting, Install, PhoneSetting, _write,
                                     pinned_ollama, pinned_tailscale, read_install,
                                     write_project)
from steward_manager.registry import RegistryError
from steward_manager.runs import Busy, Claim, bound, change_install, refresh_override
from steward_manager.release import STEWARD_IMAGE, TAG_RE, version as tag_version
from steward_manager.steward_exec import (COMPOSE_SERVICE, BadAnswer, find_steward, healthy, one_line,
                                          parse_backup)
from steward_manager.targets import Paths, path_env
from steward_manager.updates import FINAL, MANAGER_IMAGE

if TYPE_CHECKING:
    from steward_manager.engine import Container
    from steward_manager.server import Deps

RELEASE_SERVICES = {"steward": "ghcr.io/steward-money/steward", "gateway": "ghcr.io/steward-money/steward-gateway",
                    "proxy": "ghcr.io/steward-money/steward-proxy", "proxy-lan": "ghcr.io/steward-money/steward-proxy"}
# The compose profile each release service other than Steward sits behind in the release's compose.yml. The project's
# .env turns none on, so a running one's profile goes on every `up` and `stop` the update makes; without it compose
# neither stops nor starts that service, and it would never run its new digest.
PROFILES = {"gateway": "gateway", "proxy": "domain", "proxy-lan": "lan"}
SHIPPED_NAMES = frozenset({"compose.yml", "tailscale/serve.json"})
SHIPPED_IN_IMAGE = "/app/project"        # where the manager's image keeps them (its Dockerfile)
JOURNAL_FILE = "update.json"
UPDATE_WAIT_S = 900                      # migrations run before Steward answers
UPDATE_EVERY_S = 5
NEXT = f"{PROJECT}.next"
PREVIOUS = f"{PROJECT}.previous"
RELEASES = "release"                     # /state/release/<tag>: the new release's compose files, while it updates
DATA = "/data"                           # where Steward's books are in its container
LOG_LINES = 40
# `steward backup`'s whole answer for an install with no account (steward/services/backup.py NOTHING): no run, and
# nothing wrong; the update keeps its copy with `steward keep` instead. A test keeps the two the same.
NOTHING_TO_BACK_UP = "Nothing was backed up, since nobody has an account yet."
# The paths where a Docker socket, or a folder holding one, is found.
SOCKET_FOLDERS = frozenset({"/", "/var", "/var/run", "/run", "/run/host-services"})

Phase = Literal["checking", "downloading", "stopping", "backing_up", "switching", "starting", "done",
                "rolling_back", "rolled_back", "abandoned", "stuck"]
UpdateError = Literal["not_current", "unhealthy_before", "offline", "not_signed", "unchecked", "download", "disk_full",
                      "unsafe_project", "backup", "skipped", "compose", "no_answer", "restore"]
FINISHED = frozenset({"done", "rolled_back", "abandoned"})
_KEEP = object()


@dataclass
class Journal:
    from_tag: str                        # "" when there was no install to update
    to_tag: str
    from_digests: dict[str, str]         # a release service -> the digest it ran before
    to_digests: dict[str, str]
    manager_digest: str                  # the new release's steward-manager, once checked; else ""
    services: list[str]
    backup_stamp: str | None
    kept: str | None                     # the kept set a rollback's restore made
    before: str | None                   # the kept set `steward keep` made of an install with no account
    phase: Phase
    error: UpdateError | None


class UnsafeProject(Exception):
    """A new release's compose project that would publish Steward beyond this computer, move its books, or give a
    service Docker's socket."""


class NotOffered(Exception):
    """The version asked for isn't the one the update notice offers."""


class _End(Exception):
    def __init__(self, error: UpdateError) -> None:
        super().__init__(error)
        self.error = error


# The journal

def _digests_ok(d: object) -> bool:
    return isinstance(d, dict) and all(k in RELEASE_SERVICES and isinstance(v, str) and DIGEST_RE.fullmatch(v)
                                       for k, v in d.items())


def _stamp_ok(v: object) -> bool:
    return v is None or (isinstance(v, str) and bool(STAMP_RE.fullmatch(v)))


def read_journal(state: Path) -> Journal | None:
    """The journal, or None when there is none or it can't be read."""
    try:
        d = json.loads((state / JOURNAL_FILE).read_bytes())
    except (OSError, ValueError):
        return None
    names = {f for f in Journal.__dataclass_fields__}
    if isinstance(d, dict) and set(d) == names - {"before"}:
        d["before"] = None                  # written by 3b's window, which kept no account-less set
    if not isinstance(d, dict) or set(d) != names:
        return None
    ok = (isinstance(d["from_tag"], str) and (d["from_tag"] == "" or TAG_RE.fullmatch(d["from_tag"]))
          and isinstance(d["to_tag"], str) and TAG_RE.fullmatch(d["to_tag"])
          and _digests_ok(d["from_digests"]) and _digests_ok(d["to_digests"])
          and isinstance(d["manager_digest"], str)
          and (d["manager_digest"] == "" or DIGEST_RE.fullmatch(d["manager_digest"]))
          and isinstance(d["services"], list) and all(s in RELEASE_SERVICES for s in d["services"])
          and _stamp_ok(d["backup_stamp"]) and _stamp_ok(d["kept"]) and _stamp_ok(d["before"])
          and d["phase"] in get_args(Phase) and (d["error"] is None or d["error"] in get_args(UpdateError)))
    return Journal(**d) if ok else None


def write_journal(state: Path, journal: Journal) -> None:
    """Write the journal whole or not at all."""
    _write(state / JOURNAL_FILE, (json.dumps(asdict(journal)) + "\n").encode(), mode=0o600)


def unfinished(state: Path) -> bool:
    """An update was cut off, or is stuck: the window resumes it."""
    j = read_journal(state)
    return j is not None and j.phase not in FINISHED


def leftover(state: Path) -> bool:
    """A finished update whose copy of an install with no account (`before`) wasn't removed yet: the window died
    before it could, or Steward couldn't then. The window's start, and any resume, tries again."""
    j = read_journal(state)
    return j is not None and j.phase in FINISHED and j.before is not None


# The folders

def _remove(*paths: Path) -> None:
    for path in paths:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)


def _switch(state: Path) -> None:
    """steward -> steward.previous, steward.next -> steward. Run again after a cut before the first move, between the
    two or after both, it finishes (and after both it does nothing)."""
    cur, nxt, prev = state / PROJECT, state / NEXT, state / PREVIOUS
    if nxt.is_dir():
        if cur.is_dir():
            os.replace(cur, prev)
        os.replace(nxt, cur)


def _switch_started(state: Path) -> bool:
    """The switch's folders are in one of its three states: before the first move, between the two, or after both."""
    return (state / NEXT).is_dir() or ((state / PREVIOUS).is_dir() and (state / PROJECT).is_dir())


def _switch_back(state: Path) -> None:
    """The new project out of the way and steward.previous back as steward. Run again after a cut, it finishes."""
    cur, nxt, prev = state / PROJECT, state / NEXT, state / PREVIOUS
    if prev.is_dir():
        if cur.is_dir():
            _remove(nxt)
            os.replace(cur, nxt)
        os.replace(prev, cur)
    _remove(nxt)


# The rules for a new release's project

def _socket(source: object) -> bool:
    """A bind of Docker's socket or a folder that holds it."""
    if not isinstance(source, str):
        return True
    path = "/" + "/".join(p for p in source.replace("\\", "/").split("/") if p)
    return path in SOCKET_FOLDERS or path.lower().endswith(".sock") or "docker_engine" in path.lower()


def _local_8420(port: object) -> bool:
    return (isinstance(port, dict) and port.get("host_ip") == "127.0.0.1" and port.get("target") == 8420
            and str(port.get("published")) == "8420" and port.get("protocol", "tcp") == "tcp")


def check_project(config: dict, data_source: str) -> None:
    """UnsafeProject unless, in compose's reading of a project (`docker compose config --format json`), Steward's one
    port is 127.0.0.1:8420, its books at /data come from `data_source` (a volume's name or a bind's folder), and no
    service or volume reaches Docker's socket."""
    services = config.get("services") if isinstance(config, dict) else None
    volumes = (config.get("volumes") or {}) if isinstance(config, dict) else None
    if not isinstance(services, dict) or not isinstance(volumes, dict) or not isinstance(services.get("steward"), dict):
        raise UnsafeProject("there is no Steward service")
    steward = services["steward"]
    ports = steward.get("ports")
    if not isinstance(ports, list) or len(ports) != 1 or not _local_8420(ports[0]):
        raise UnsafeProject("Steward is published somewhere other than 127.0.0.1:8420")
    if steward.get("network_mode") == "host":
        raise UnsafeProject("Steward would share this computer's network")
    mounts = steward.get("volumes")
    data = [m for m in mounts if isinstance(m, dict) and m.get("target") == DATA] if isinstance(mounts, list) else []
    if len(data) != 1:
        raise UnsafeProject("Steward's books aren't in one place")
    m = data[0]
    if m.get("type") == "volume":
        named = volumes.get(m.get("source"))
        source = named.get("name") if isinstance(named, dict) else None
    else:
        source = m.get("source") if m.get("type") == "bind" else None
    if source != data_source:
        raise UnsafeProject("Steward's books would come from somewhere else")
    for svc in services.values():
        if not isinstance(svc, dict) or not isinstance(svc.get("volumes", []), list):
            raise UnsafeProject("a service can't be read")
        for v in svc.get("volumes", []):
            if not isinstance(v, dict) or (v.get("type") in ("bind", "npipe") and _socket(v.get("source"))) \
                    or v.get("type") not in ("bind", "volume", "tmpfs"):
                raise UnsafeProject("a service would reach Docker's socket")
    for named in volumes.values():
        opts = named.get("driver_opts") if isinstance(named, dict) else None
        if isinstance(opts, dict) and "device" in opts and _socket(opts["device"]):
            raise UnsafeProject("a volume would reach Docker's socket")


def own_paths(install: Install) -> Paths:
    """Where the manager's own install keeps its data, key and backups, as its project sets them: what a Steward too old
    to say (`steward paths`) uses."""
    return Paths(data_dir=DATA, key_path=f"{DATA}/steward.key",
                 backups_dir=BACKUPS if install.backup_folder else f"{DATA}/backups")


def _data_source(c: "Container") -> str | None:
    m = next((m for m in c.mounts if m.destination == DATA), None)
    if m is None:
        return None
    return m.name if m.type == "volume" else m.source or None


@dataclass
class _Prepared:
    paths: Paths
    data_source: str
    backups: tuple[str, str] | None
    phone: PhoneSetting | None = None
    ask: AskSetting | None = None
    restore_from: tuple[str, str] | None = None
    pulled: set[str] = field(default_factory=set)


class Updater:
    def __init__(self, deps: "Deps", *, sleep=time.sleep, monotonic=time.monotonic) -> None:
        self._deps = deps
        self._sleep = sleep
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._running = False
        self._claim: Claim | None = None     # the install's claim, while a run here holds it
        self._journal: Journal | None = None
        self._layers: dict[str, tuple[int, int]] = {}
        self._lines: list[str] = []
        self._next_line: str | None = None
        self._pruned = 0                     # the previous version's images removed after the last finished update
        # What became of the setup window when an update finished here: its successor stands in its place, or it
        # stays. None until then, and in a window started later.
        self._window: Literal["replaced", "kept"] | None = None

    # Public

    def start(self, version: str) -> None:
        """run() on a thread, for the version the update notice offers; NotOffered for any other. Busy while an update
        runs or another run holds the install's claim; runs.Unfinished while an update or a restore waits to be
        finished."""
        if not self._begin(journal_free=True):
            raise Busy("update")
        state = self._deps.state_dir
        install = read_install(state)
        notice = updates.kept(state, tag_version(install.release_tag)) if install is not None else None
        if notice is None or notice.version != version:
            self._end()
            raise NotOffered()
        threading.Thread(target=self._guarded, args=(self._run, version), name="steward-update", daemon=True).start()

    def run(self, version: str) -> None:
        if not FINAL.fullmatch(version):
            raise ValueError("an update is to a final release")
        if self._begin(journal_free=True):
            self._guarded(self._run, version)

    def resume(self) -> None:
        """Take an unfinished journal to all-new or all-old. runs.Busy while another run holds the install's claim."""
        if self._begin(journal_free=False):
            self._guarded(self._resume_journal)

    def resume_in_background(self) -> None:
        """resume() on a thread, the install's claim taken here first: runs.Busy while another run holds it."""
        if self._begin(journal_free=False):
            threading.Thread(target=self._guarded, args=(self._resume_journal,), name="steward-update-resume",
                             daemon=True).start()

    def _resume_journal(self) -> None:
        j = read_journal(self._deps.state_dir)
        if j is not None and j.phase not in FINISHED:
            self._resume(j)
        elif j is not None and j.before is not None:
            with self._lock:
                self._journal = Journal(**asdict(j))
            self._drop_before(j)

    def progress(self) -> dict:
        """Where the update is, for the window: its phase and error, the two versions, the bytes downloaded, the new
        Steward's last lines when it didn't answer, and once it is done, what became of the window ("replaced" by
        its successor, or "kept") and, unless it was replaced, the next pasted line. The line waits while a finished
        update is still handing over, so it never shows and then goes."""
        with self._lock:
            j = self._journal and Journal(**asdict(self._journal))
            running, lines, line, pruned = self._running, list(self._lines), self._next_line, self._pruned
            handed = self._window
            done = sum(d for d, _ in self._layers.values())
            total = sum(t for _, t in self._layers.values())
        if j is None:
            j = read_journal(self._deps.state_dir)
        if j is None:
            return {"phase": None, "error": None, "from": None, "to": None, "download": [0, 0], "lines": [],
                    "next_line": None, "running": running, "pruned": 0, "window": None}
        offered = j.phase == "done" and (handed == "kept" or (handed is None and not running))
        if offered and line is None:
            line = self._line(j)
            with self._lock:
                self._next_line = line
        return {"phase": j.phase, "error": j.error, "from": tag_version(j.from_tag) if j.from_tag else None,
                "to": tag_version(j.to_tag), "download": [done, total], "lines": lines,
                "next_line": line if offered else None, "running": running,
                "pruned": pruned if j.phase == "done" else 0, "window": handed if j.phase == "done" else None}

    # Around a run

    def _begin(self, *, journal_free: bool) -> bool:
        """Take the install's claim for an update or, not `journal_free`, its resume: False while an update runs here;
        runs.Busy while another run holds the claim; runs.Unfinished for a new update while an update or a restore
        waits to be finished, and for a resume while a restore does."""
        with self._lock:
            if self._running:
                return False
            self._claim = self._deps.runs.take("update", resuming=not journal_free)
            self._running = True
            self._layers, self._lines, self._next_line, self._pruned, self._window = {}, [], None, 0, None
            return True

    def _end(self) -> None:
        with self._lock:
            self._running = False
            if self._claim is not None:
                self._claim.end()
                self._claim = None

    def _guarded(self, body, *args) -> None:
        """A failure no step expects leaves the journal at its phase, for the window to resume."""
        try:
            body(*args)
        except Exception:
            pass
        finally:
            self._end()

    def _enter(self, j: Journal, phase: Phase, error: object = _KEEP) -> None:
        j.phase = phase
        if error is not _KEEP:
            j.error = error
        write_journal(self._deps.state_dir, j)
        with self._lock:
            self._journal = Journal(**asdict(j))

    # The update

    def _run(self, version: str) -> None:
        deps, state = self._deps, self._deps.state_dir
        install = read_install(state)
        j = Journal(from_tag=install.release_tag if install else "", to_tag=f"v{version}",
                    from_digests=({"steward": install.steward_digest} | _kept_others(install)) if install else {},
                    to_digests={}, manager_digest="", services=[], backup_stamp=None, kept=None, before=None,
                    phase="checking", error=None)
        self._enter(j, "checking")
        _remove(state / NEXT, state / PREVIOUS, state / RELEASES)      # an earlier update's leftovers
        try:
            prepared = self._check(j, install, version)
            self._enter(j, "downloading")
            self._download(j, prepared)
        except _End as e:
            return self._abandon(j, e.error)
        try:
            self._enter(j, "stopping")
            try:
                deps.compose.stop(_profiles(j))
            except ComposeError:
                raise _End("compose") from None
            self._enter(j, "backing_up")
            j.backup_stamp, j.before = self._backup(j, prepared.paths)
        except _End as e:
            return self._restart_old(j, e.error)
        self._enter(j, "switching")
        _switch(state)
        self._start_new(j)

    def _verified(self, repo: str, version: str, arch: str) -> str:
        deps = self._deps
        try:
            digest = deps.registry.resolve(repo, version, arch).digest
        except RegistryError:
            raise _End("offline") from None
        try:
            signed.check(deps, repo, digest, f"v{version}")
        except Exception as e:         # not signed, or a check that couldn't be made: nothing from it is used
            raise _End("unchecked" if isinstance(e, signed.CouldNotCheck) else "not_signed") from None
        return digest

    def _pull(self, repo: str, digest: str) -> None:
        def progress(done: int, total: int) -> None:
            with self._lock:
                self._layers[digest] = (done, total)
        try:
            self._deps.engine.pull(repo, digest, progress)
        except EngineError as e:
            raise _End("disk_full" if no_space(e) else "download") from None

    def _check(self, j: Journal, install: Install | None, version: str) -> _Prepared:
        deps, state = self._deps, self._deps.state_dir
        try:
            target = targets.current(deps)
        except EngineError:
            raise _End("unhealthy_before") from None
        if install is None or target is None or target.kind != "own":
            raise _End("not_current")
        c = target.container
        if c.state != "running" or not healthy(deps.engine, c):
            raise _End("unhealthy_before")
        data_source = _data_source(c)
        if data_source is None:
            raise _End("unsafe_project")
        try:
            info = deps.engine.info()
        except EngineError:
            raise _End("download") from None
        try:
            backups, restore_from = bound(install, info, deps.host_documents)
        except BadFolder:
            raise _End("unsafe_project") from None

        j.manager_digest = self._verified(MANAGER_IMAGE, version, info.arch)
        self._pull(MANAGER_IMAGE, j.manager_digest)
        try:
            files = deps.engine.read_files(f"{MANAGER_IMAGE}@{j.manager_digest}", SHIPPED_IN_IMAGE, SHIPPED_NAMES)
        except EngineError:
            raise _End("download") from None
        if set(files) != SHIPPED_NAMES:
            raise _End("download")
        try:
            for name, data in files.items():
                _write(state / RELEASES / j.to_tag / name, data)
        except OSError:
            raise _End("download") from None

        try:
            rows = deps.compose.ps()
        except ComposeError:
            raise _End("compose") from None
        running = {r.get("Service") for r in rows if r.get("State") == "running"}
        if install.ask is not None:
            # Ask on: the gateway moves with Steward. Ask off: it is stopped, and its pin waits for the next turn-on.
            running = (running | {"gateway"}) if install.ask.on else (running - {"gateway"})
        services = ["steward", *sorted(s for s in running if s in RELEASE_SERVICES and s != "steward")]
        found: dict[str, str] = {}
        for s in services:
            repo = RELEASE_SERVICES[s]
            if repo not in found:
                found[repo] = self._verified(repo, version, info.arch)
            j.to_digests[s] = found[repo]
        j.services = services
        return _Prepared(paths=target.paths or own_paths(install), data_source=data_source, backups=backups,
                         phone=install.phone, ask=install.ask, restore_from=restore_from)

    def _download(self, j: Journal, p: _Prepared) -> None:
        deps, state = self._deps, self._deps.state_dir
        pulled = set()
        for s in j.services:
            ref = (RELEASE_SERVICES[s], j.to_digests[s])
            if ref not in pulled:
                self._pull(*ref)
                pulled.add(ref)
        release = state / RELEASES / j.to_tag
        if p.phone is not None:
            # The sidecar runs on the new release's pin once it starts, so that pin is in Docker before anything stops.
            try:
                tailscale = pinned_tailscale(release / "compose.yml")
            except ValueError:
                raise _End("download") from None
            self._pull(*tailscale)
        if p.ask is not None and p.ask.on and p.ask.ollama == "docker":
            # Ollama in Docker runs on the new release's pin once it starts, so that pin is in Docker before anything stops.
            try:
                ollama = pinned_ollama(release / "compose.yml")
            except ValueError:
                raise _End("download") from None
            self._pull(*ollama)
        others = {s: d for s, d in j.to_digests.items() if s != "steward"}
        try:
            write_project(state, release, j.to_tag, j.to_digests["steward"], others=others, backups=p.backups,
                          into=NEXT, phone=p.phone, ask=p.ask, restore_from=p.restore_from)
        except (OSError, ValueError):
            raise _End("download") from None
        try:
            compose = deps.compose_at(state / NEXT)
            check_project(compose.config(), p.data_source)
            compose.check(_profiles(j))        # no path only the manager has, in what the update will start
        except (ComposeError, UnsafeProject):
            raise _End("unsafe_project") from None

    def _backup(self, j: Journal, paths: Paths) -> tuple[str | None, str | None]:
        """`steward backup` in a runner of the stopped Steward's image, on its mounts: (the run's stamp, None). When
        Steward says, in exactly NOTHING_TO_BACK_UP, that the install has no account yet, it made no run, and none may
        land in the backup folder: `steward keep` in a runner of the same image copies the books into a kept set in
        the data folder instead, for the rollback: (None, its id). Without that copy the update stops here."""
        engine = self._deps.engine
        try:
            c = find_steward(engine)
            if c is None:
                raise _End("backup")
            image = c.image_id if DIGEST_RE.fullmatch(c.image_id) else f"{STEWARD_IMAGE}@{j.from_digests['steward']}"
            r = engine.run_once(image, ExecCmd.BACKUP, volumes_from=c.id, env=path_env(paths))
        except (EngineError, ValueError):
            raise _End("backup") from None
        if any(line.startswith("Skipped ") for line in r.stdout.decode("utf-8", "replace").splitlines()):
            raise _End("skipped")
        if r.code != 0:
            raise _End("backup")
        if r.stdout == (NOTHING_TO_BACK_UP + "\n").encode():
            answer = self._runner(image, ExecCmd.KEEP, c.id, path_env(paths))
            before = _kept(answer) if answer is not None else None
            if before is None:
                raise _End("backup")
            return None, before
        try:
            return parse_backup(r.stdout)[0], None
        except BadAnswer:
            raise _End("backup") from None

    def _new_images(self, j: Journal) -> list[str]:
        old = set(j.from_digests.values())
        refs = [f"{MANAGER_IMAGE}@{j.manager_digest}"] if j.manager_digest else []
        refs += [f"{RELEASE_SERVICES[s]}@{d}" for s, d in j.to_digests.items() if d not in old]
        return list(dict.fromkeys(refs))

    def _abandon(self, j: Journal, error: UpdateError) -> None:
        """Nothing of the install changed: what this update wrote and downloaded goes, and it ends there."""
        state = self._deps.state_dir
        _remove(state / NEXT, state / RELEASES)
        for ref in self._new_images(j):
            with contextlib.suppress(EngineError, ValueError):
                self._deps.engine.remove_image(ref)
        self._drop_before(j)
        self._enter(j, "abandoned", error)

    def _restart_old(self, j: Journal, error: UpdateError) -> None:
        refresh_override(self._deps, self._claim)       # the old project may be from before the inline serve config
        with contextlib.suppress(ComposeError):
            self._deps.compose.up(_profiles(j))
        self._abandon(j, error)

    def _start_new(self, j: Journal) -> None:
        self._enter(j, "starting")
        try:
            self._deps.compose.up(_profiles(j))
        except ComposeError:
            return self._roll_back(j, "compose")
        if not self._wait(j.to_digests, new=True):
            return self._roll_back(j, "no_answer")
        self._done(j)

    def _answers(self, digests: dict[str, str]) -> bool:
        """Steward answers its health check, and each service in `digests` runs that digest."""
        engine = self._deps.engine
        try:
            c = find_steward(engine)
            if c is None or c.state != "running" or not healthy(engine, c):
                return False
            running = {(x.labels.get(COMPOSE_SERVICE), x.image) for x in engine.containers()
                       if x.state == "running" and x.labels.get(LABEL) == "1"
                       and x.labels.get(COMPOSE_PROJECT) == PROJECT}
        except EngineError:
            return False
        return all((s, f"{RELEASE_SERVICES[s]}@{d}") in running for s, d in digests.items())

    def _wait(self, digests: dict[str, str], *, new: bool) -> bool:
        deadline = self._monotonic() + UPDATE_WAIT_S
        while True:
            if self._answers(digests):
                return not (new and self._deps.rehearse_rollback)
            if self._monotonic() >= deadline:
                return False
            self._sleep(UPDATE_EVERY_S)

    def _done(self, j: Journal) -> None:
        deps, state = self._deps, self._deps.state_dir
        now = deps.now().isoformat().replace("+00:00", "Z")
        others = {s: d for s, d in j.to_digests.items() if s != "steward"}

        def finished(install: Install | None) -> Install:
            """The record as it is now, on the new release; with Ask off, without the gateway's pin."""
            if install is None:
                return Install(j.to_tag, j.to_digests["steward"], now, now, others=others)
            pins = dict(others)
            if install.ask is not None and not install.ask.on:
                pins.pop("gateway", None)
            return replace(install, release_tag=j.to_tag, steward_digest=j.to_digests["steward"], others=pins,
                           verified_at=now)
        change_install(deps, self._claim, finished, project="none", missing_ok=True)
        line = self._line(j)
        with self._lock:
            self._next_line = line
        self._enter(j, "done", None)
        # Only after "done": a cut before it resumes as "starting", whose rollback needs the old version's images and
        # the books' copy.
        self._drop_before(j)
        pruned = self._prune(j)
        with self._lock:
            self._pruned = pruned
        _remove(state / PREVIOUS, state / RELEASES)
        # Last, with the record and the journal written: whatever happens to the window, the update is done.
        try:
            replaced = window.hand_over(deps, j.manager_digest, j.to_tag)
        except Exception:
            replaced = False
        with self._lock:
            self._window = "replaced" if replaced else "kept"
        if replaced:
            # From here this window starts no run (a busy answer that names the window) and exits once HANDED_S have
            # passed and no run is going; this update's own claim ends just below.
            deps.runs.replace()
            if deps.idle is not None:
                deps.idle.leave_in(window.HANDED_S)
        # The release Steward was told of is the one it now runs: the new Steward is told there is none above it.
        notice.send(deps)

    def _drop_before(self, j: Journal) -> None:
        """The kept set `steward keep` made for the rollback, once the update no longer needs it: removed by the running
        Steward, as the window removes any kept set, and the journal then forgets it. One that couldn't be removed stays
        named in the journal, and the window's next start or resume tries again (leftover()); until then the window
        lists it as a copy from before an update, never as a restore's."""
        if j.before is None:
            return
        engine = self._deps.engine
        try:
            c = find_steward(engine)
            if c is None or c.state != "running":
                return
            r = engine.exec(c.id, ExecCmd.REMOVE_KEPT, env={"STEWARD_KEPT_ID": j.before})
        except (EngineError, ValueError):
            return
        try:
            answer = one_line(r.stdout)
        except BadAnswer:
            return
        gone = isinstance(answer, dict) and (answer.get("removed") == j.before if r.code == 0
                                             else answer.get("refused") == "no_kept")
        if gone:
            j.before = None
            self._enter(j, j.phase)

    def _prune(self, j: Journal) -> int:
        """After a finished update: the images only the previous version ran, by their pins. Docker refuses an image a
        container still uses, and that, like any other refusal, leaves it be. How many went."""
        state, engine = self._deps.state_dir, self._deps.engine
        keep = set(j.to_digests.values())
        refs = [f"{RELEASE_SERVICES[s]}@{d}" for s, d in j.from_digests.items() if d not in keep]
        for pinned in (pinned_tailscale, pinned_ollama):
            try:
                old = pinned(state / PREVIOUS / "compose.yml")
            except (ValueError, OSError):
                continue
            try:
                new = pinned(state / PROJECT / "compose.yml")
            except (ValueError, OSError):
                new = None
            if old != new:
                refs.append("@".join(old))
        count = 0
        for ref in dict.fromkeys(refs):
            try:
                engine.remove_image(ref)
            except (EngineError, ValueError):
                continue
            count += 1
        return count

    def _line(self, j: Journal) -> str | None:
        """The pasted line of the release just installed, pinned to the manager image it checked."""
        if not j.manager_digest:
            return None
        try:
            deps = self._deps
            kind = for_words(host_kind(deps.engine.info(), deps.host_documents))
            shell = "powershell" if kind == "windows" else "bash"
        except EngineError:
            return None
        return pasted.line(shell, tag_version(j.to_tag), j.manager_digest)

    # Putting everything back

    def _roll_back(self, j: Journal, error: UpdateError, *, resuming: bool = False) -> None:
        deps, state = self._deps, self._deps.state_dir
        self._enter(j, "rolling_back", error)
        self._keep_lines()
        try:
            deps.compose.stop(_profiles(j))
        except ComposeError:
            return self._enter(j, "stuck", "compose")
        if j.kept is None and (j.backup_stamp is not None or j.before is not None):
            j.kept = self._restore(j, resuming)
            if j.kept is None:
                return self._enter(j, "stuck", "restore")
            self._enter(j, "rolling_back")
        _switch_back(state)
        refresh_override(deps, self._claim)             # the old project may be from before the inline serve config
        try:
            deps.compose.up(_profiles(j))
        except ComposeError:
            return self._enter(j, "stuck", "compose")
        if not self._wait(j.from_digests, new=False):
            return self._enter(j, "stuck", "no_answer")
        self._enter(j, "rolled_back")
        _remove(state / RELEASES)

    def _keep_lines(self) -> None:
        """The new Steward's last lines, for the screen after it didn't answer. Kept in memory only."""
        with contextlib.suppress(EngineError):
            c = find_steward(self._deps.engine)
            if c is not None:
                lines = self._deps.engine.logs(c.id, LOG_LINES).splitlines()[-LOG_LINES:]
                with self._lock:
                    self._lines = lines

    def _restore(self, j: Journal, resuming: bool) -> str | None:
        """Put back the books from the copy made after Steward stopped, with the new image's `steward restore`, then
        the old one's; a resumed rollback first finishes a restore that may have been cut off, then looks for one that
        finished before update.json took its kept set (that set is adopted, never restored a second time). The kept
        set's id."""
        deps = self._deps
        try:
            c = find_steward(deps.engine)
        except EngineError:
            return None
        install = read_install(deps.state_dir)
        if c is None or install is None:
            return None
        if j.backup_stamp is not None:
            source, copy = f"stamp:{j.backup_stamp}", {"STEWARD_RESTORE_STAMP": j.backup_stamp}
        elif j.before is not None:
            source, copy = f"kept:{j.before}", {"STEWARD_RESTORE_KEPT": j.before}
        else:
            return None
        env = path_env(targets.read_paths(deps.engine, c, deps.state_dir) or own_paths(install))
        images = [f"{STEWARD_IMAGE}@{j.to_digests['steward']}", f"{STEWARD_IMAGE}@{j.from_digests['steward']}"]
        if resuming:
            for image in images:
                answer = self._runner(image, ExecCmd.RESTORE_RESUME, c.id, env)
                if answer is None:         # this image couldn't say: ask the other
                    continue
                if _kept(answer) is not None:
                    return _kept(answer)
                break                      # nothing was cut off
            done = self._restored_from(images, c.id, env, source)
            if done is not None:
                return done
        for image in images:
            answer = self._runner(image, ExecCmd.RESTORE, c.id, env | copy)
            if answer is not None and _kept(answer) is not None:
                return _kept(answer)
        return None

    def _restored_from(self, images: list[str], container_id: str, env: dict[str, str], source: str) -> str | None:
        """The newest kept set `steward backups` lists as restored from this update's copy (`source`: its run, or the
        kept set `steward keep` made): one only this rollback makes, since the copy was made after Steward stopped for
        this update."""
        for image in images:
            answer = self._runner(image, ExecCmd.BACKUPS, container_id, env)
            sets = answer.get("kept") if answer is not None else None
            if not isinstance(sets, list):
                continue                   # this image couldn't say: ask the other
            return next((k["id"] for k in sets if isinstance(k, dict) and k.get("restored") == source
                         and isinstance(k.get("id"), str) and STAMP_RE.fullmatch(k["id"])), None)
        return None

    def _runner(self, image: str, cmd: ExecCmd, container_id: str, env: dict[str, str]) -> dict | None:
        """Steward's one line of JSON from a runner, or None when it refused or couldn't run."""
        try:
            r = self._deps.engine.run_once(image, cmd, volumes_from=container_id, env=env)
            answer = one_line(r.stdout) if r.code == 0 else None
        except (EngineError, ValueError, BadAnswer):
            return None
        return answer if isinstance(answer, dict) else None

    # Resuming

    def _resume(self, j: Journal) -> None:
        state = self._deps.state_dir
        with self._lock:
            self._journal = Journal(**asdict(j))
        if j.phase in ("checking", "downloading"):
            self._abandon(j, j.error or "download")
        elif j.phase in ("stopping", "backing_up"):
            self._restart_old(j, j.error or "backup")
        elif j.phase == "switching":       # written once the backup was made, before either move
            if _switch_started(state):
                _switch(state)
                self._start_new(j)
            else:                          # no next project to switch to: nothing of the install changed
                self._restart_old(j, "download")
        elif j.phase == "starting":
            self._start_new(j)
        else:                              # rolling_back or stuck
            self._roll_back(j, j.error or "no_answer", resuming=True)


def _kept_others(install: Install) -> dict[str, str]:
    """The release services' pins that run with the install: with Ask off no gateway, whose pin waits for the next
    turn-on."""
    others = dict(install.others)
    if install.ask is not None and not install.ask.on:
        others.pop("gateway", None)
    return others


def _profiles(j: Journal) -> list[str]:
    """The profiles of the release services the update stops and starts: the ones running when it began. The same
    profiles serve the new project and the one put back, since both pin the same services."""
    return sorted({PROFILES[s] for s in j.services if s in PROFILES})


def _kept(answer: dict) -> str | None:
    kept = answer.get("kept")
    return kept if isinstance(kept, str) and STAMP_RE.fullmatch(kept) else None
