"""What the manager asks Steward's own container, through `exec`: is it answering, a first-account link, a timing of
its jobs, and saving the machine check; and the run a backup wrote, read from its output.

Steward's answers are read as untrusted: each must be one line of JSON of the expected shape, and a setup link must be
a link to this computer's own Steward, http://localhost:8420/setup#<token>, and nothing else. Nothing here logs, and no
exception carries what Steward printed: the setup token is in it."""
import json
import math
import re
from typing import Literal

from steward_manager.engine import SAVE_ENV, Container, Engine, EngineError, ExecCmd
from steward_manager.existing import COMPOSE_PROJECT
from steward_manager.project import LABEL, PROJECT

LOCAL_SETUP = re.compile(r"http://localhost:8420/setup#[A-Za-z0-9_-]{20,128}")
FROM_MANAGER = "?from=manager"
RESTORE_MARK = "&restore=1"      # the setup link of a restore on a new computer opens on that screen
COMPOSE_SERVICE = "com.docker.compose.service"
TIME_S = 120
MAX_LINE = 16 * 1024            # more than any answer here needs; the machine check's own limit
ALREADY = 3                     # `steward setup --json`'s exit code once anyone has an account
PAGES = frozenset({"home", "spending", "review", "plan"})
TIMING_KEYS = frozenset({"pages_ms", "plan_ms", "pdf", "machine", "cpus"})
PDF_KEYS = frozenset({"confined", "seccomp", "walled", "probe", "canary", "reason"})
BACKUP_STAMP = re.compile(r"steward-directory-(\d{8}-\d{6})\.db$", re.ASCII)   # a backup run's directory copy
MAX_BACKUP_OUTPUT = 1024 * 1024


class AlreadySetUp(Exception):
    """Steward already has an account, so it makes no first-account link."""


class BadAnswer(Exception):
    """Steward's answer couldn't be used. It says nothing of what Steward printed."""


SERVICES = ("steward", "tailscale", "gateway", "ollama-gpu", "ollama-pull")


def find_service(engine: Engine, service: Literal["steward", "tailscale", "gateway", "ollama-gpu", "ollama-pull"]
                 ) -> Container | None:
    """A service's container in the project the manager made: its label, the project named steward, that service
    (Steward, the Tailscale sidecar of phone access, or Ask's gateway, Ollama on an NVIDIA card and its one-shot pull).
    A running one first, when there are more."""
    if service not in SERVICES:
        raise ValueError("the manager finds only Steward, its Tailscale sidecar, the gateway and Ollama")
    mine = [c for c in engine.containers() if c.labels.get(LABEL) == "1" and c.labels.get(COMPOSE_PROJECT) == PROJECT
            and c.labels.get(COMPOSE_SERVICE) == service]
    mine.sort(key=lambda c: c.state != "running")
    return mine[0] if mine else None


def find_steward(engine: Engine) -> Container | None:
    """Steward's container in the project the manager made."""
    return find_service(engine, "steward")


def healthy(engine: Engine, c: Container) -> bool:
    """Steward answers its health check from inside its container. Docker refusing the exec (a container still
    starting, or stopped) is not answering."""
    try:
        return engine.exec(c.id, ExecCmd.HEALTH).code == 0
    except EngineError:
        return False


def one_line(stdout: bytes) -> object:
    """The one line of JSON Steward printed, with its newline; anything else is a BadAnswer."""
    if len(stdout) > MAX_LINE:
        raise BadAnswer("Steward's answer was too long")
    try:
        text = stdout.decode("utf-8")
    except UnicodeDecodeError:
        raise BadAnswer("Steward's answer wasn't text") from None
    line = text.removesuffix("\n").removesuffix("\r")
    if not line or "\n" in line or "\r" in line:
        raise BadAnswer("Steward's answer wasn't one line")
    try:
        return json.loads(line)
    except ValueError:
        raise BadAnswer("Steward's answer wasn't JSON") from None


def setup_link(engine: Engine, c: Container, *, restore: bool = False) -> str:
    """A first-account link to this computer's Steward, marked as opened by the manager:
    http://localhost:8420/setup?from=manager#<token>; with `restore`, http://localhost:8420/setup?from=manager&restore=1#<token>. Once Steward's address has moved to the tailnet its `link` is
    there, so its `local_link`, when it gives one, is the link taken; either way the one taken must be to this
    computer."""
    try:
        r = engine.exec(c.id, ExecCmd.SETUP_LINK)
    except EngineError:
        raise BadAnswer("Docker couldn't ask Steward") from None
    if r.code == ALREADY:
        if one_line(r.stdout) == {"already": True}:
            raise AlreadySetUp()
        raise BadAnswer("Steward's answer couldn't be used")
    if r.code != 0:
        raise BadAnswer("Steward refused")
    answer = one_line(r.stdout)
    if not isinstance(answer, dict) or not set(answer) <= {"link", "local_link", "zone_set"}:
        raise BadAnswer("Steward's answer couldn't be used")
    link = answer["local_link"] if "local_link" in answer else answer.get("link")
    if not isinstance(link, str) or not LOCAL_SETUP.fullmatch(link):
        raise BadAnswer("Steward's link isn't to this computer")
    return link.replace("/setup#", f"/setup{FROM_MANAGER}{RESTORE_MARK if restore else ''}#", 1)


def _ms(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _scalar(value: object) -> bool:
    return value is None or type(value) in (bool, int) or (isinstance(value, str) and len(value) <= 200)


def _timings_ok(t: object) -> bool:
    if not isinstance(t, dict) or set(t) != TIMING_KEYS:
        return False
    pages, pdf = t["pages_ms"], t["pdf"]
    return (isinstance(pages, dict) and set(pages) == PAGES and all(_ms(v) for v in pages.values())
            and (t["plan_ms"] is None or _ms(t["plan_ms"]))
            and isinstance(pdf, dict) and set(pdf) <= PDF_KEYS and type(pdf.get("confined")) is bool
            and "reason" in pdf and (pdf["reason"] is None or isinstance(pdf["reason"], str))
            and all(_scalar(v) for v in pdf.values())
            and isinstance(t["machine"], str) and 0 < len(t["machine"]) <= 64
            and type(t["cpus"]) is int and 1 <= t["cpus"] <= 4096)


def run_timing(engine: Engine, c: Container) -> dict:
    """`steward machine-check time` in Steward's container, with two minutes to run: its pages, a plan solve, the PDF
    sandbox, the machine and its processors."""
    try:
        r = engine.exec(c.id, ExecCmd.TIME, timeout_s=TIME_S)
    except EngineError:
        raise BadAnswer("Docker couldn't time Steward's jobs") from None
    if r.code != 0:
        raise BadAnswer("Steward couldn't time its jobs")
    timings = one_line(r.stdout)
    if not _timings_ok(timings):
        raise BadAnswer("Steward's timing couldn't be used")
    return timings


def save_check(engine: Engine, c: Container, data: dict) -> None:
    """`steward machine-check save`, given the check in its one environment name. Steward refusing it is a
    BadAnswer."""
    try:
        r = engine.exec(c.id, ExecCmd.SAVE, env={SAVE_ENV: json.dumps(data)})
    except EngineError:
        raise BadAnswer("Docker couldn't save the check in Steward") from None
    if r.code != 0:
        raise BadAnswer("Steward refused the check")


def parse_backup(stdout: bytes) -> tuple[str, list[str]]:
    """`steward backup`'s output, as every version prints it: one path per copy written, then a "Skipped ..." line for
    each book it couldn't copy. The run's stamp comes from its one directory copy; anything but exactly one is a
    BadAnswer."""
    if len(stdout) > MAX_BACKUP_OUTPUT:
        raise BadAnswer("Steward's backup said too much")
    try:
        lines = stdout.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise BadAnswer("Steward's backup output wasn't text") from None
    skipped = [line for line in lines if line.startswith("Skipped ")]
    stamps = [m[1] for line in lines if not line.startswith("Skipped ") and (m := BACKUP_STAMP.search(line))]
    if len(stamps) != 1:
        raise BadAnswer("Steward's backup didn't name one run")
    return stamps[0], skipped
