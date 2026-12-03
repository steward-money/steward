"""The manager's Docker client: Docker's Engine API over its socket, pinned to API version 1.44 (Engine 25 and later).

What it may run with Steward's image is fixed here: only an `ExecCmd`, each given only the settings `ALLOWED_ENV`
names for it, each value in its shape, and input only for a command in `TAKES_INPUT`. Every container it makes has
no network and no ports, and is removed whatever happens: the probe (no mounts, no capabilities, a read-only
filesystem), the runner (Steward's own mounts, borrowed from its stopped container), the folder probe (one folder,
bound at /backups), the free-disk look (one folder, bound read-only at /look) and the container files are read from
(never started). It never inspects a container. Nothing here logs; exec and runner output, and an exec's input, go back
to the caller only.

The one exception is the setup window itself and, after an update, its own successor: a kept container of the
manager's own image by digest. `window_spec` is the only place a container is given Docker's socket or a port
(127.0.0.1:8425 alone), and `create_window` the only call that makes one from it. `is_window` is the one rule for
which containers are setup windows. `rename` moves a container among the window's three names and to no other, and
`remove_window` removes a stopped one, never by force and never with a volume."""
import contextlib
import io
import json
import re
import socket
import struct
import tarfile
import time
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Literal

import httpx2

from steward_manager.release import MANAGER_IMAGE, SOURCE_LABEL, SOURCE_RE, TAG_RE

API = "/v1.44"
SOCKET = "/var/run/docker.sock"
TIMEOUT_S = 30
PULL_READ_S = 300                     # one line of a pull's progress; a layer can take a while to start
SAVE_ENV = "STEWARD_MACHINE_CHECK"    # the one name SAVE is given (Steward's `machine-check save` reads it)
NOTICE_ENV = "STEWARD_WINDOW_NOTICE"  # the one name NOTICE is given (Steward's `window-notice save` reads it)
MAX_NOTICE = 1024                     # the most bytes its value may be; Steward refuses more
RUNNER_LABEL = "app.stewardmoney.runner"
STEWARD_UID = 1000                    # Steward's user in its image (the Dockerfile's `useradd -u 1000`)
MAX_PATH = 400
MAX_DOCUMENTS = 400                   # the Documents folder the pasted line names, as the person's computer writes it
WINDOW_PORT = 8425
# On every setup window the manager makes, and on nothing else. Its value is the release the window is of ("v0.2.0"),
# or "1" for a build with no release tag.
WINDOW_LABEL = "app.stewardmoney.window"
# The setup window's container, and the two names it passes through when an update hands over to its successor.
WINDOW_NAMES = ("steward-manager", "steward-manager-next", "steward-manager-previous")
MAX_OUTPUT = 4 * 2**20                # an exec with input, or an archive of files: more than either ever needs
STAMP_RE = re.compile(r"[0-9]{8}-[0-9]{6}", re.ASCII)
HEALTH_RE = re.compile(r"\((healthy|unhealthy|health: starting)\)")
NO_SPACE = "no space left on device"  # the words Docker ends a pull with when its disk is full
FREE_RE = re.compile(rb"[0-9]{1,15}\n?", re.ASCII)

# A container or exec id or name, as Docker makes them: it can't leave its place in a path or start an option.
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", re.ASCII)
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}", re.ASCII)
# A repository with no tag: a registry host (with an optional port), then path parts that each start with a letter or
# digit, so none is "." or "..".
REPO_RE = re.compile(r"[a-z0-9][a-z0-9.-]*(?::[0-9]+)?(?:/[a-z0-9][a-z0-9._-]*)+", re.ASCII)
PINNED_RE = re.compile(REPO_RE.pattern + "@" + DIGEST_RE.pattern, re.ASCII)
WINDOW_IMAGE_RE = re.compile(re.escape(MANAGER_IMAGE) + "@" + DIGEST_RE.pattern, re.ASCII)    # a window's image, whole

_NO_ENV: Mapping[str, str] = MappingProxyType({})


class EngineError(Exception):
    """Docker answered with an error. `message` is Docker's own words, for the screen."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"Docker answered {status}: {message}")
        self.status = status
        self.message = message


class DockerUnreachable(EngineError):
    """No Docker on the socket: it isn't mounted, or Docker isn't running."""

    def __init__(self, message: str = "Docker isn't answering on its socket") -> None:
        super().__init__(0, message)


def no_space(e: EngineError) -> bool:
    """Docker's error says its disk is full."""
    return NO_SPACE in e.message.lower()


@dataclass(frozen=True)
class EngineInfo:
    cpus: int
    memory_bytes: int
    arch: str
    kernel: str
    desktop: bool          # OperatingSystem == "Docker Desktop"


@dataclass(frozen=True)
class Mount:
    type: str
    name: str | None       # a volume's name; None for a bind mount
    source: str
    destination: str


@dataclass(frozen=True)
class Container:
    id: str
    image: str
    labels: Mapping[str, str]
    state: str
    mounts: tuple[Mount, ...]
    name: str = ""         # Docker's name for it, without the leading slash, to show on a screen
    image_id: str = ""     # its image's local ID (sha256:...), what a runner of the same image is made from
    health: Literal["healthy", "unhealthy", "starting"] | None = None    # from the list's Status; None: no healthcheck


def is_window(c: Container) -> bool:
    """The one rule for what a setup window is; the launcher, a window's settling at start and its hand-over all ask
    it, and nothing is renamed, stopped or removed as a window that it refuses. A window has the window's label, one
    of the window's three names, and the manager's image from ghcr.io by digest, the whole reference and nothing
    around it. Docker lists a container by its image's bare local ID once the image's tag is gone; such a one is a
    window when the labels it carries from its image say the image was built from Steward's repository."""
    if WINDOW_LABEL not in c.labels or c.name not in WINDOW_NAMES or not isinstance(c.image, str):
        return False
    if WINDOW_IMAGE_RE.fullmatch(c.image):
        return True
    source = c.labels.get(SOURCE_LABEL)
    return bool(DIGEST_RE.fullmatch(c.image)) and isinstance(source, str) and bool(SOURCE_RE.fullmatch(source))


def window_release(c: Container) -> str | None:
    """The release a window says it is of: its label's value when that is a release tag, else None. It is only ever
    compared with another release, never made part of anything."""
    value = c.labels.get(WINDOW_LABEL)
    return value if isinstance(value, str) and TAG_RE.fullmatch(value) else None


@dataclass(frozen=True)
class Volume:
    name: str
    labels: Mapping[str, str]


@dataclass(frozen=True)
class ExecResult:
    code: int
    stdout: bytes
    stderr: bytes


class ExecCmd(Enum):
    """Everything the manager may run with Steward's image, in its container or a runner of it; the one question it
    asks the Tailscale sidecar of its own project (TS_STATUS); and what it asks the gateway of its own project (GW_*,
    through gateway_exec only). RUNS_IN says which of the three each runs in."""
    SETUP_LINK = ("steward", "setup", "--json")
    TIME = ("steward", "machine-check", "time")
    SAVE = ("steward", "machine-check", "save")
    NOTICE = ("steward", "window-notice", "save")       # what the window found, in its one setting; no input
    HEALTH = ("python", "-c", "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8420/api/health')")
    CAPABILITIES = ("steward", "capabilities", "--json")
    PATHS = ("steward", "paths", "--json")
    BACKUP = ("steward", "backup")                      # every Steward version has it; the stamp is read from its output
    BACKUPS = ("steward", "backups", "--json")
    RESTORE_CHECK = ("steward", "restore", "--check", "--json")
    RESTORE = ("steward", "restore", "--json")
    RESTORE_RESUME = ("steward", "restore", "--resume", "--json")
    REMOVE_KEPT = ("steward", "remove-kept", "--json")
    KEEP = ("steward", "keep", "--json")       # an update's copy of an install with no account, in its data folder
    PEOPLE = ("steward", "book", "people", "--json")
    # No input. In Steward's own container it takes no settings; in a runner beside a stopped one, its paths.
    RESTORE_NEW_STATUS = ("steward", "restore-new-status", "--json")
    RESET_PASSWORD = ("steward", "reset-password", "--stdin-json")
    TS_STATUS = ("tailscale", "status", "--json")      # in the sidecar only; takes no settings and no input
    # In the gateway only; none takes settings, and only GW_SET_KEY takes input (the Claude key, on standard input).
    GW_STATUS = ("steward-gateway", "status", "--json")
    GW_SET_KEY = ("steward-gateway", "set-key")
    GW_CHECK = ("steward-gateway", "check", "--json")
    GW_REMOVE_KEY = ("steward-gateway", "remove-key", "--json")
    GW_PAIR = ("steward-gateway", "pair", "--json")
    GW_EVAL_NAMES = ("steward-gateway", "eval", "redaction", "--short", "--json")
    GW_EVAL_SORTING = ("steward-gateway", "eval", "categorizer", "--short", "--json")
    GW_OLLAMA_APP = ("steward-gateway", "ollama-app", "--json")
    GW_PULL_SORTING = ("steward-gateway", "pull", "sorting", "--json")
    GW_PULL_SCANS = ("steward-gateway", "pull", "scans", "--json")
    GW_PULL_STATUS = ("steward-gateway", "pull-status", "--json")
    GW_PULL_CANCEL = ("steward-gateway", "pull-cancel")


PATH_ENV = frozenset({"STEWARD_DATA_DIR", "STEWARD_KEY_FILE", "STEWARD_BACKUP_DIR"})
STAMP_ENV = frozenset({"STEWARD_RESTORE_STAMP", "STEWARD_RESTORE_KEPT", "STEWARD_KEPT_ID"})
_RESTORE_ENV = PATH_ENV | {"STEWARD_RESTORE_STAMP", "STEWARD_RESTORE_KEPT"}
ALLOWED_ENV: Mapping[ExecCmd, frozenset[str]] = MappingProxyType({c: frozenset() for c in ExecCmd} | {
    ExecCmd.SAVE: frozenset({SAVE_ENV}), ExecCmd.NOTICE: frozenset({NOTICE_ENV}),
    ExecCmd.BACKUP: PATH_ENV, ExecCmd.BACKUPS: PATH_ENV, ExecCmd.RESTORE_RESUME: PATH_ENV, ExecCmd.KEEP: PATH_ENV,
    ExecCmd.RESTORE_NEW_STATUS: PATH_ENV,
    ExecCmd.RESTORE_CHECK: _RESTORE_ENV, ExecCmd.RESTORE: _RESTORE_ENV,
    ExecCmd.REMOVE_KEPT: PATH_ENV | {"STEWARD_KEPT_ID"},
})
TAKES_INPUT = frozenset({ExecCmd.RESET_PASSWORD, ExecCmd.GW_SET_KEY})
# Which container of the manager's project each command is run in: Steward's (or a runner of its image), the Tailscale
# sidecar's, or the gateway's.
RUNS_IN: Mapping[ExecCmd, Literal["steward", "tailscale", "gateway"]] = MappingProxyType(
    {c: "gateway" if c.name.startswith("GW_") else "tailscale" if c is ExecCmd.TS_STATUS else "steward"
     for c in ExecCmd})

# The folder probe's one command, run as root with only CHOWN, SETUID and SETGID: an empty folder Docker made (owned by
# root) is given to Steward's user; then, as that user, a file is written, synced, read back and deleted. Exit 0 when
# that worked, 3 when it didn't.
FOLDER_SCRIPT = f"""\
import os, sys
d = "/backups"
p = d + "/.steward-write-check"
try:
    if os.stat(d).st_uid == 0 and not os.listdir(d):
        os.chown(d, {STEWARD_UID}, {STEWARD_UID})
except OSError:
    pass
try:
    os.setgroups([])
    os.setgid({STEWARD_UID})
    os.setuid({STEWARD_UID})
    try:
        os.unlink(p)
    except FileNotFoundError:
        pass
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, b"steward")
        os.fsync(fd)
    finally:
        os.close(fd)
    with open(p, "rb") as f:
        ok = f.read() == b"steward"
    os.unlink(p)
except OSError:
    ok = False
sys.exit(0 if ok else 3)
"""

# The restore folder's look, run as Steward's user (the container's own user) with the folder bound read-only at
# /restore-from: exit 0 when it can be listed, 3 when it can't.
LOOK_SCRIPT = """\
import os, sys
try:
    os.listdir("/restore-from")
except OSError:
    sys.exit(3)
sys.exit(0)
"""

# The free-disk look's one command, with the folder bound read-only at /look: the bytes free to an ordinary user on
# the disk that folder is on, and nothing else.
FREE_SCRIPT = "import os;s=os.statvfs('/look');print(s.f_bavail*s.f_frsize)"


def valid_path(value: object) -> bool:
    """An absolute POSIX path of at most MAX_PATH characters with no control character and no `..` component."""
    return (isinstance(value, str) and value.startswith("/") and len(value) <= MAX_PATH
            and not any(unicodedata.category(ch) == "Cc" for ch in value) and ".." not in value.split("/"))


def documents_ok(value: object) -> bool:
    """A Documents folder as the pasted line names it: 1 to MAX_DOCUMENTS characters, none a control character."""
    return (isinstance(value, str) and 0 < len(value) <= MAX_DOCUMENTS
            and not any(unicodedata.category(ch) == "Cc" for ch in value))


def window_spec(digest: str, documents: str | None, tag: str | None = None) -> dict:
    """The setup window's container, whole: the manager's image by `digest`, the image's own command, Docker's socket
    and the manager's own volume, port WINDOW_PORT on this computer only, a read-only filesystem but /tmp, no
    capability and no new privileges. It is kept when it stops and nothing restarts it but a person. Its one variable
    is `documents`, the person's Documents folder as the pasted line named it. Its label says which release it is of:
    `tag`, the release tag of the image it is made from (the launcher's own, or the one a hand-over checked the
    signature for), or "1" with none. ValueError for a digest that isn't a sha256 digest, a folder that isn't in that
    shape or a tag that isn't a release tag; nothing else is ever part of it."""
    if not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
        raise ValueError("the window is made only from a sha256 digest")
    if documents is not None and not documents_ok(documents):
        raise ValueError("the Documents folder isn't in its shape")
    if tag is not None and not (isinstance(tag, str) and TAG_RE.fullmatch(tag)):
        raise ValueError("the window's release is a release tag")
    port = f"{WINDOW_PORT}/tcp"
    return {"Image": f"{MANAGER_IMAGE}@{digest}",
            "Env": [f"STEWARD_HOST_DOCUMENTS={documents}"] if documents is not None else [],
            "Labels": {WINDOW_LABEL: tag or "1"}, "ExposedPorts": {port: {}},
            "Tty": False, "OpenStdin": False, "AttachStdin": False, "AttachStdout": False, "AttachStderr": False,
            "HostConfig": {"Binds": [f"{SOCKET}:{SOCKET}", "steward-manager:/state"],
                           "PortBindings": {port: [{"HostIp": "127.0.0.1", "HostPort": str(WINDOW_PORT)}]},
                           "ReadonlyRootfs": True, "Tmpfs": {"/tmp": ""}, "CapDrop": ["ALL"],
                           "SecurityOpt": ["no-new-privileges"], "RestartPolicy": {"Name": "no"},
                           "AutoRemove": False}}


def _checked_env(cmd: ExecCmd, env: Mapping[str, str]) -> list[str]:
    """`env` as Docker takes it, once every name is one `cmd` may be given and every value is in its shape. A name it
    may not be given is a TypeError; a value out of its shape a ValueError."""
    allowed = ALLOWED_ENV[cmd]
    for name, value in env.items():
        if name not in allowed:
            raise TypeError(f"{cmd.name} isn't given {name}")
        if not isinstance(value, str) or "\0" in value:
            raise ValueError(f"{name} isn't text")
        if name in PATH_ENV and not valid_path(value):
            raise ValueError(f"{name} isn't a plain absolute path")
        if name in STAMP_ENV and not STAMP_RE.fullmatch(value):
            raise ValueError(f"{name} isn't a backup stamp")
        if name == NOTICE_ENV and len(value.encode("utf-8", "replace")) > MAX_NOTICE:
            raise ValueError(f"{name} is over {MAX_NOTICE} bytes")
    return [f"{k}={v}" for k, v in env.items()]


def _frames(stream: bytes) -> Iterator[tuple[int, bytes]]:
    """Docker's multiplexed stream: each frame is one byte for the stream (1 stdout, 2 stderr), three zero bytes, a
    big-endian length, then that many bytes."""
    at = 0
    while at < len(stream):
        if len(stream) - at < 8:
            raise EngineError(502, "Docker's output stream was cut short")
        kind, zero, size = struct.unpack_from(">B3sL", stream, at)
        if kind not in (1, 2) or zero != b"\0\0\0" or len(stream) - at - 8 < size:
            raise EngineError(502, "Docker's output stream couldn't be read")
        yield kind, stream[at + 8:at + 8 + size]
        at += 8 + size


def demux(stream: bytes) -> tuple[bytes, bytes]:
    """Split Docker's multiplexed stream into (stdout, stderr)."""
    out, err = bytearray(), bytearray()
    for kind, data in _frames(stream):
        (out if kind == 1 else err).extend(data)
    return bytes(out), bytes(err)


def _id(value: object) -> str:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise ValueError("not a Docker id")
    return value


def _name(row: dict) -> str:
    """A container's first name, as `docker ps` shows it; its short id when Docker gives none."""
    names = row.get("Names") or ()
    first = names[0] if names and isinstance(names[0], str) else ""
    return first.removeprefix("/") or str(row["Id"])[:12]


def _health(row: dict) -> Literal["healthy", "unhealthy", "starting"] | None:
    """The healthcheck's verdict in the list's Status ("Up 2 minutes (healthy)"), without inspecting the container."""
    status = row.get("Status")
    m = HEALTH_RE.search(status) if isinstance(status, str) else None
    if m is None:
        return None
    return "starting" if m[1] == "health: starting" else m[1]


def _image(value: str) -> str:
    """An image pinned by digest: a repository@sha256:... or a local image ID, sha256:..."""
    if not isinstance(value, str) or not (PINNED_RE.fullmatch(value) or DIGEST_RE.fullmatch(value)):
        raise ValueError("only an image pinned by digest")
    return value


def _unix_connect() -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(SOCKET)
    except BaseException:
        s.close()
        raise
    return s


def _field(answer: object, key: str) -> object:
    return answer.get(key) if isinstance(answer, dict) else None


def _code(answer: object, key: str) -> int:
    code = _field(answer, key)
    if not isinstance(code, int) or isinstance(code, bool):
        raise EngineError(502, "Docker gave no exit code")
    return code


def _error(r: httpx2.Response) -> EngineError:
    try:
        message = r.json().get("message")
    except (ValueError, AttributeError):
        message = None
    return EngineError(r.status_code, message if isinstance(message, str) else r.reason_phrase or "error")


class Engine:
    def __init__(self, transport: httpx2.BaseTransport | None = None,
                 connect: Callable[[], socket.socket] | None = None) -> None:
        # trust_env=False: no proxy or .netrc from the environment, whatever transport is given.
        self._http = httpx2.Client(transport=transport or httpx2.HTTPTransport(uds=SOCKET), base_url="http://docker",
                                   trust_env=False, timeout=TIMEOUT_S, follow_redirects=False)
        self._connect = connect or _unix_connect      # a raw socket to Docker, for an exec that takes input

    # Requests

    def _send(self, method: str, path: str, **kw) -> httpx2.Response:
        try:
            r = self._http.request(method, API + path, **kw)
        except (httpx2.ConnectError, httpx2.ConnectTimeout):
            raise DockerUnreachable() from None
        except httpx2.TimeoutException:
            raise EngineError(504, "Docker took too long to answer") from None
        except httpx2.TransportError:
            raise DockerUnreachable() from None
        if r.status_code >= 400:
            raise _error(r)
        return r

    def _json(self, method: str, path: str, **kw):
        r = self._send(method, path, **kw)
        try:
            return r.json()
        except ValueError:
            raise EngineError(502, "Docker's answer couldn't be read") from None

    # Reading

    def info(self) -> EngineInfo:
        d = self._json("GET", "/info")
        try:
            return EngineInfo(cpus=int(d["NCPU"]), memory_bytes=int(d["MemTotal"]), arch=str(d["Architecture"]),
                              kernel=str(d["KernelVersion"]), desktop=d.get("OperatingSystem") == "Docker Desktop")
        except (KeyError, TypeError, ValueError, AttributeError):
            raise EngineError(502, "Docker's facts couldn't be read") from None

    def containers(self) -> list[Container]:
        """Every container, stopped ones included."""
        rows = self._json("GET", "/containers/json", params={"all": "true"})
        try:
            return [Container(id=c["Id"], image=c["Image"], labels=dict(c.get("Labels") or {}), state=c["State"],
                              mounts=tuple(Mount(type=m["Type"], name=m.get("Name"), source=m.get("Source", ""),
                                                 destination=m["Destination"]) for m in c.get("Mounts") or ()),
                              name=_name(c), image_id=str(c.get("ImageID") or ""), health=_health(c))
                    for c in rows]
        except (KeyError, TypeError, AttributeError):
            raise EngineError(502, "Docker's list of containers couldn't be read") from None

    def volumes(self) -> list[Volume]:
        d = self._json("GET", "/volumes")
        try:
            return [Volume(name=v["Name"], labels=dict(v.get("Labels") or {})) for v in d.get("Volumes") or ()]
        except (KeyError, TypeError, AttributeError):
            raise EngineError(502, "Docker's list of volumes couldn't be read") from None

    def logs(self, container_id: str, tail: int = 40) -> str:
        """The container's last `tail` lines, stdout and stderr in the order they were written."""
        _id(container_id)
        if not isinstance(tail, int) or tail < 1:
            raise ValueError("tail is a positive number of lines")
        r = self._send("GET", f"/containers/{container_id}/logs",
                       params={"stdout": "true", "stderr": "true", "tail": str(tail)})
        return b"".join(data for _, data in _frames(r.content)).decode("utf-8", "replace")

    # Images

    def pull(self, repo: str, digest: str, on_progress: Callable[[int, int], None]) -> None:
        """Pull `repo@digest`, calling on_progress(bytes done, bytes known so far) as layers download."""
        if not REPO_RE.fullmatch(repo) or not DIGEST_RE.fullmatch(digest):
            raise ValueError("pull takes a repository and a sha256 digest")
        layers: dict[str, tuple[int, int]] = {}
        try:
            with self._http.stream("POST", API + "/images/create", params={"fromImage": f"{repo}@{digest}"},
                                   timeout=httpx2.Timeout(PULL_READ_S, connect=TIMEOUT_S)) as r:
                if r.status_code >= 400:
                    r.read()
                    raise _error(r)
                for line in r.iter_lines():
                    if line.strip() and _progress(line, layers):
                        on_progress(sum(d for d, _ in layers.values()), sum(t for _, t in layers.values()))
        except (httpx2.ConnectError, httpx2.ConnectTimeout):
            raise DockerUnreachable() from None
        except httpx2.TimeoutException:
            raise EngineError(504, "Docker's download stopped answering") from None
        except httpx2.TransportError:
            raise DockerUnreachable() from None

    def remove_image(self, ref: str) -> None:
        """Remove an image by its pinned reference (repo@sha256:...) or its digest."""
        if not (PINNED_RE.fullmatch(ref) or DIGEST_RE.fullmatch(ref)):
            raise ValueError("remove_image takes a pinned reference")
        self._send("DELETE", f"/images/{ref}")

    # Running

    def exec(self, container_id: str, cmd: ExecCmd, *, env: Mapping[str, str] = _NO_ENV,
             timeout_s: float = TIMEOUT_S) -> ExecResult:
        if not isinstance(cmd, ExecCmd):
            raise TypeError("exec runs only an ExecCmd")
        _id(container_id)
        checked = _checked_env(cmd, env)
        body: dict = {"Cmd": list(cmd.value), "AttachStdin": False, "AttachStdout": True, "AttachStderr": True,
                      "Tty": False}
        if checked:
            body["Env"] = checked
        exec_id = _id(_field(self._json("POST", f"/containers/{container_id}/exec", json=body), "Id"))
        r = self._send("POST", f"/exec/{exec_id}/start", json={"Detach": False, "Tty": False},
                       timeout=httpx2.Timeout(timeout_s, connect=TIMEOUT_S))
        stdout, stderr = demux(r.content)
        return ExecResult(_code(self._json("GET", f"/exec/{exec_id}/json"), "ExitCode"), stdout, stderr)

    def exec_stdin(self, container_id: str, cmd: ExecCmd, data: bytes, timeout_s: float = TIMEOUT_S) -> ExecResult:
        """Run a command that takes input, with `data` on its standard input and nowhere else: not in its arguments, its
        environment, a log or an exception. Docker's exec start is hijacked on a raw socket, the input written and the
        socket half-closed, so the command reads the input to its end."""
        if not isinstance(cmd, ExecCmd) or cmd not in TAKES_INPUT:
            raise TypeError("only a command that takes input is given input")
        if not isinstance(data, bytes):
            raise TypeError("input is bytes")
        _id(container_id)
        body = {"Cmd": list(cmd.value), "AttachStdin": True, "AttachStdout": True, "AttachStderr": True, "Tty": False}
        exec_id = _id(_field(self._json("POST", f"/containers/{container_id}/exec", json=body), "Id"))
        stdout, stderr = demux(self._hijacked(exec_id, data, timeout_s))
        return ExecResult(_code(self._json("GET", f"/exec/{exec_id}/json"), "ExitCode"), stdout, stderr)

    def _hijacked(self, exec_id: str, data: bytes, timeout_s: float) -> bytes:
        """Start the exec on a raw socket, write `data`, half-close, and read its multiplexed output to the end."""
        deadline = time.monotonic() + timeout_s
        payload = json.dumps({"Detach": False, "Tty": False}).encode()
        head = (f"POST {API}/exec/{exec_id}/start HTTP/1.1\r\nHost: docker\r\nContent-Type: application/json\r\n"
                f"Connection: Upgrade\r\nUpgrade: tcp\r\nContent-Length: {len(payload)}\r\n\r\n").encode()
        try:
            sock = self._connect()
        except OSError:
            raise DockerUnreachable() from None
        try:
            def recv() -> bytes:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError
                sock.settimeout(left)
                return sock.recv(65536)

            sock.settimeout(max(deadline - time.monotonic(), 0.001))
            sock.sendall(head + payload)
            answer = b""
            while b"\r\n\r\n" not in answer:
                chunk = recv()
                if not chunk or len(answer) > 65536:
                    raise EngineError(502, "Docker's answer to the exec couldn't be read")
                answer += chunk
            headers, _, rest = answer.partition(b"\r\n\r\n")
            parts = headers.split(b"\r\n", 1)[0].split(b" ", 2)       # HTTP/1.1 101 UPGRADED
            status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
            if status not in (101, 200):
                raise _raw_error(status, parts[2] if len(parts) > 2 else b"", rest)
            sock.sendall(data)
            sock.shutdown(socket.SHUT_WR)
            out = bytearray(rest)
            while chunk := recv():
                out.extend(chunk)
                if len(out) > MAX_OUTPUT:
                    raise EngineError(502, "The exec's output was too long")
            return bytes(out)
        except TimeoutError:
            raise EngineError(504, "Docker took too long to answer") from None
        except OSError:
            raise DockerUnreachable() from None
        finally:
            sock.close()

    def probe(self, image: str, entrypoint: tuple[str, ...], *, gpu: bool, timeout_s: float = TIMEOUT_S) -> ExecResult:
        """Run `entrypoint` once in a throwaway container of an image pinned by digest or by its local ID, and remove it:
        no network, no ports, no mounts, no capabilities, a read-only filesystem."""
        _image(image)
        if not entrypoint or not all(isinstance(a, str) and a for a in entrypoint):
            raise ValueError("a probe needs an entrypoint")
        host: dict = {"NetworkMode": "none", "ReadonlyRootfs": True, "CapDrop": ["ALL"],
                      "SecurityOpt": ["no-new-privileges:true"], "Mounts": [], "Binds": [], "AutoRemove": False}
        if gpu:
            host["DeviceRequests"] = [{"Driver": "nvidia", "Count": -1, "Capabilities": [["gpu"]]}]
        return self._run_removed({"Image": image, "Entrypoint": list(entrypoint), "Cmd": [], "Env": [], **_QUIET,
                                  "HostConfig": host}, timeout_s)

    def run_once(self, image: str, cmd: ExecCmd, *, volumes_from: str, env: Mapping[str, str] = _NO_ENV,
                 timeout_s: float = 900) -> ExecResult:
        """Run `cmd` once in a runner of Steward's image beside its stopped container, borrowing that container's
        mounts and nothing else: no network, no ports, no capabilities, a read-only filesystem but /tmp, the image's own
        user. Removed whatever happens."""
        if not isinstance(cmd, ExecCmd):
            raise TypeError("a runner runs only an ExecCmd")
        _image(image)
        _id(volumes_from)
        checked = _checked_env(cmd, env)
        host = {"NetworkMode": "none", "VolumesFrom": [f"{volumes_from}:rw"], "ReadonlyRootfs": True,
                "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=64m"}, "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true"], "Mounts": [], "Binds": [], "AutoRemove": False}
        return self._run_removed({"Image": image, "Cmd": list(cmd.value), "Env": checked,
                                  "Labels": {RUNNER_LABEL: "1"}, **_QUIET, "HostConfig": host}, timeout_s)

    def folder_probe(self, image: str, source: str, timeout_s: float = TIMEOUT_S) -> ExecResult:
        """Prove Steward's user can write to the folder at `source` (as Docker's engine names it): FOLDER_SCRIPT in one
        container of Steward's image with that folder bound at /backups and nothing else. Exit 0 is writable, 3 not.
        Removed whatever happens."""
        _image(image)
        if not valid_path(source):
            raise ValueError("the folder is a plain absolute path")
        host = {"NetworkMode": "none", "ReadonlyRootfs": True, "CapDrop": ["ALL"],
                "CapAdd": ["CHOWN", "SETUID", "SETGID"], "SecurityOpt": ["no-new-privileges:true"],
                "Mounts": [{"Type": "bind", "Source": source, "Target": "/backups",
                            "BindOptions": {"CreateMountpoint": True}}],
                "Binds": [], "AutoRemove": False}
        return self._run_removed({"Image": image, "User": "0:0", "Cmd": ["python", "-c", FOLDER_SCRIPT], "Env": [],
                                  **_QUIET, "HostConfig": host}, timeout_s)

    def folder_look(self, image: str, source: str, timeout_s: float = TIMEOUT_S) -> ExecResult:
        """Look at the folder at `source` (as Docker's engine names it) as Steward's user: LOOK_SCRIPT in one container
        of Steward's image with that folder bound read-only at /restore-from and nothing else. A folder that isn't
        there is Docker's error, and none is made. Exit 0 lists it, 3 can't. Removed whatever happens."""
        _image(image)
        if not valid_path(source):
            raise ValueError("the folder is a plain absolute path")
        host = {"NetworkMode": "none", "ReadonlyRootfs": True, "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true"],
                "Mounts": [{"Type": "bind", "Source": source, "Target": "/restore-from", "ReadOnly": True}],
                "Binds": [], "AutoRemove": False}
        return self._run_removed({"Image": image, "User": f"{STEWARD_UID}:{STEWARD_UID}",
                                  "Cmd": ["python", "-c", LOOK_SCRIPT], "Env": [], **_QUIET, "HostConfig": host},
                                 timeout_s)

    def folder_free(self, image: str, source: str, timeout_s: float = TIMEOUT_S) -> int | None:
        """The bytes free on the disk the folder at `source` (as Docker's engine names it) is on: FREE_SCRIPT in one
        container of a release image pinned by digest, with that folder bound read-only at /look and nothing else. A
        folder that isn't there is Docker's refusal, and none is made. The figure when the container exits 0 and
        prints 1 to 15 digits and nothing else; None for anything else, a refused bind and a Docker that doesn't
        answer included. Removed whatever happens."""
        if not isinstance(image, str) or not PINNED_RE.fullmatch(image):
            raise ValueError("only an image pinned by digest")
        if not valid_path(source):
            raise ValueError("the folder is a plain absolute path")
        host = {"NetworkMode": "none", "ReadonlyRootfs": True, "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true"],
                "Mounts": [{"Type": "bind", "Source": source, "Target": "/look", "ReadOnly": True}],
                "Binds": [], "AutoRemove": False}
        try:
            r = self._run_removed({"Image": image, "Cmd": ["python", "-c", FREE_SCRIPT], "Env": [], **_QUIET,
                                   "HostConfig": host}, timeout_s)
        except EngineError:
            return None
        return int(r.stdout) if r.code == 0 and FREE_RE.fullmatch(r.stdout) else None

    def read_files(self, image: str, path: str, names: frozenset[str], max_bytes: int = 1_000_000) -> dict[str, bytes]:
        """The regular files named in `names` (paths under `path`) of an image, each at most `max_bytes`, read from a
        container of it that is never started. A link, a name not asked for or a file too big is left out."""
        _image(image)
        if not valid_path(path) or path == "/":
            raise ValueError("files are read from a plain absolute folder")
        if not all(isinstance(n, str) and n and not n.startswith("/") and valid_path("/" + n) for n in names):
            raise ValueError("each name is a plain path under the folder")
        container_id = self._look_only(image)
        try:
            archive = self._archive(container_id, path)
        except BaseException:
            with contextlib.suppress(EngineError):
                self._remove(container_id)
            raise
        self._remove(container_id)
        return _files_in(archive, path.rstrip("/").rsplit("/", 1)[-1], names, max_bytes)

    def has_image(self, image: str) -> bool:
        """Whether Docker has this image, asked of the image itself: a container of it is created, never started, and
        removed. Creating a container never pulls, so an image Docker doesn't have is its 404 and nothing is fetched.
        EngineError when Docker can't answer."""
        _image(image)
        try:
            container_id = self._look_only(image)
        except EngineError as e:
            if e.status == 404:
                return False
            raise
        self._remove(container_id)
        return True

    def bind_there(self, image: str, source: str) -> bool:
        """Whether Docker has a folder at `source` (as its engine names it) to bind, asked without making one: a
        container of `image` is created with the folder as a read-only bind and no CreateMountpoint, never started,
        and removed. A folder that isn't there is Docker's 400, and nothing is made. EngineError when Docker can't
        answer."""
        _image(image)
        if not valid_path(source):
            raise ValueError("the folder is a plain absolute path")
        try:
            container_id = self._look_only(image, source)
        except EngineError as e:
            if e.status == 400:
                return False
            raise
        self._remove(container_id)
        return True

    def create_window(self, digest: str, documents: str | None, *, name: str = WINDOW_NAMES[1],
                      tag: str | None = None) -> str:
        """Make the setup window from `window_spec`, never started here, and answer its id. `name` is the window's
        own (the launcher's, for a fresh one) or, by default, the one a successor waits under; ValueError for any
        other. `tag` is the release the image is of, for the window's label. A name already taken is Docker's 409."""
        if name not in WINDOW_NAMES[:2]:
            raise ValueError("a window is made under its own name or the next one's")
        created = self._json("POST", "/containers/create", params={"name": name},
                             json=window_spec(digest, documents, tag))
        return _id(_field(created, "Id"))

    def rename(self, container_id: str, name: str) -> None:
        """Give a container one of the window's three names; ValueError for any other. A name already taken is
        Docker's 409."""
        _id(container_id)
        if not isinstance(name, str) or name not in WINDOW_NAMES:
            raise ValueError("a container is renamed only to one of the window's names")
        self._send("POST", f"/containers/{container_id}/rename", params={"name": name})

    def remove_window(self, container_id: str) -> None:
        """Remove a setup window that has stopped. Never forced, so Docker refuses a running one (409), and never
        with its volumes."""
        _id(container_id)
        self._send("DELETE", f"/containers/{container_id}")

    def stop(self, container_id: str, timeout_s: int = 30) -> None:
        """Stop a container, giving it `timeout_s` to stop on its own. One already stopped is no error."""
        _id(container_id)
        if not isinstance(timeout_s, int) or isinstance(timeout_s, bool) or timeout_s < 0:
            raise ValueError("timeout_s is a whole number of seconds")
        self._send("POST", f"/containers/{container_id}/stop", params={"t": str(timeout_s)},
                   timeout=httpx2.Timeout(timeout_s + TIMEOUT_S, connect=TIMEOUT_S))

    def start(self, container_id: str) -> None:
        """Start a stopped container. One already running is no error."""
        _id(container_id)
        self._send("POST", f"/containers/{container_id}/start")

    # Behind

    def _look_only(self, image: str, bind: str | None = None) -> str:
        """A container of `image` made only to look at it, never started: no network, and a tmpfs at each path its
        Dockerfile declares a VOLUME for (LOOK_ONLY_VOLUMES), so Docker makes no anonymous volume that removing the
        container would leave behind. With `bind`, that folder is named as a read-only bind at BIND_THERE, with no
        CreateMountpoint: Docker refuses the create when the folder isn't there, and makes none. ValueError for an
        image whose volumes aren't known."""
        repo = image.rsplit("@", 1)[0] if "@" in image else None
        if repo not in LOOK_ONLY_VOLUMES:
            raise ValueError("only a release image, whose volumes are known, is looked at")
        mounts: list[dict] = [{"Type": "tmpfs", "Target": path} for path in LOOK_ONLY_VOLUMES[repo]]
        if bind is not None:
            mounts.append({"Type": "bind", "Source": bind, "Target": BIND_THERE, "ReadOnly": True})
        created = self._json("POST", "/containers/create", json={
            "Image": image, "NetworkDisabled": True, "HostConfig": {"NetworkMode": "none", "Mounts": mounts,
                                                                    "Binds": []}})
        return _id(_field(created, "Id"))

    def _run_removed(self, create: dict, timeout_s: float) -> ExecResult:
        """Create a container, start it, wait for it to stop, read its output, and remove it whatever happens."""
        create = {**create, "HostConfig": _no_anonymous_volumes(create["HostConfig"])}
        container_id = _id(_field(self._json("POST", "/containers/create", json=create), "Id"))
        try:
            self._send("POST", f"/containers/{container_id}/start")
            code = _code(self._json("POST", f"/containers/{container_id}/wait", params={"condition": "not-running"},
                                    timeout=httpx2.Timeout(timeout_s, connect=TIMEOUT_S)), "StatusCode")
            r = self._send("GET", f"/containers/{container_id}/logs", params={"stdout": "true", "stderr": "true"})
            result = ExecResult(code, *demux(r.content))
        except BaseException:
            with contextlib.suppress(EngineError):   # the first failure is the one to report
                self._remove(container_id)
            raise
        self._remove(container_id)
        return result

    def _archive(self, container_id: str, path: str) -> bytes:
        """Docker's tar of `path` in a container, refused past MAX_OUTPUT."""
        out = bytearray()
        try:
            with self._http.stream("GET", API + f"/containers/{container_id}/archive", params={"path": path}) as r:
                if r.status_code >= 400:
                    r.read()
                    raise _error(r)
                for chunk in r.iter_bytes():
                    out.extend(chunk)
                    if len(out) > MAX_OUTPUT:
                        raise EngineError(502, "The image's files were too big to read")
        except (httpx2.ConnectError, httpx2.ConnectTimeout):
            raise DockerUnreachable() from None
        except httpx2.TimeoutException:
            raise EngineError(504, "Docker took too long to answer") from None
        except httpx2.TransportError:
            raise DockerUnreachable() from None
        return bytes(out)

    def _remove(self, container_id: str) -> None:
        self._send("DELETE", f"/containers/{container_id}", params={"force": "true"})


# Where a never-started container names the folder Engine.bind_there asks Docker about.
BIND_THERE = "/there"

# The paths each release image's Dockerfile declares a VOLUME for (tests keep this equal to them), given a tmpfs in a
# container made only to look at the image.
LOOK_ONLY_VOLUMES: dict[str, tuple[str, ...]] = {
    "ghcr.io/steward-money/steward": ("/data",),
    "ghcr.io/steward-money/steward-proxy": (),
    "ghcr.io/steward-money/steward-gateway": ("/etc/steward-gateway", "/var/lib/steward-gateway",
                                              "/var/cache/steward-gateway"),
    "ghcr.io/steward-money/steward-manager": ("/state",),
}

VOLUME_PATHS: tuple[str, ...] = tuple(sorted({p for paths in LOOK_ONLY_VOLUMES.values() for p in paths}))


def _no_anonymous_volumes(host: dict) -> dict:
    """`host` with an empty tmpfs at every path a release image declares a VOLUME for that nothing else mounts, so a
    run-once container leaves no anonymous volume behind when it is removed (no volume is ever removed). A container
    that borrows another's mounts (VolumesFrom) is left as it is: those mounts are the volumes. The image may be given
    by its local ID, so it is every known path, not only that image's."""
    if host.get("VolumesFrom"):
        return host
    mounts = list(host.get("Mounts", []))
    taken = {m["Target"] for m in mounts}
    return {**host, "Mounts": mounts + [{"Type": "tmpfs", "Target": p} for p in VOLUME_PATHS if p not in taken]}


# A container that takes no input and attaches nothing.
_QUIET = {"Tty": False, "OpenStdin": False, "AttachStdin": False, "AttachStdout": False, "AttachStderr": False,
          "NetworkDisabled": True}


def _files_in(archive: bytes, top: str, names: frozenset[str], max_bytes: int) -> dict[str, bytes]:
    """The regular files of a tar of folder `top` whose path under it is in `names`, each at most `max_bytes`; the
    first of a name wins. Nothing is extracted to disk."""
    files: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
            for m in tar:
                first, _, name = m.name.partition("/")
                if first != top or name not in names or name in files or not m.isreg() or m.size > max_bytes:
                    continue
                f = tar.extractfile(m)
                if f is not None:
                    files[name] = f.read()
    except (tarfile.TarError, EOFError):
        raise EngineError(502, "The image's files couldn't be read") from None
    return files


def _raw_error(status: int, reason: bytes, body: bytes) -> EngineError:
    """Docker's refusal of a hijacked start: its own message when the body holds one, else the reason phrase."""
    try:
        message = json.loads(body).get("message")
    except (ValueError, AttributeError):
        message = None
    return EngineError(status, message if isinstance(message, str) else reason.decode("latin-1") or "error")


_DONE = frozenset({"Download complete", "Verifying Checksum", "Extracting", "Pull complete"})


def _progress(line: str, layers: dict[str, tuple[int, int]]) -> bool:
    """Fold one line of a pull into `layers` (id -> bytes done, total); True when the sums changed. An error line is an
    EngineError."""
    try:
        msg = json.loads(line)
    except ValueError:
        raise EngineError(502, "Docker's download progress couldn't be read") from None
    if not isinstance(msg, dict):
        raise EngineError(502, "Docker's download progress couldn't be read")
    if "error" in msg:
        raise EngineError(500, str(msg["error"]))
    layer, status, detail = msg.get("id"), msg.get("status"), msg.get("progressDetail") or {}
    if not isinstance(layer, str) or not isinstance(detail, dict):
        return False
    if status == "Downloading":
        current, total = detail.get("current"), detail.get("total")
        if not (isinstance(current, int) and isinstance(total, int) and total > 0):
            return False
        done = max(layers.get(layer, (0, 0))[0], min(current, total))
        layers[layer] = (done, total)
        return True
    if status in _DONE and layer in layers and layers[layer][0] != layers[layer][1]:
        layers[layer] = (layers[layer][1], layers[layer][1])
        return True
    return False
