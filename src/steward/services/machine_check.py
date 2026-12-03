"""The machine check (simple install, "This computer"): how each job runs on this computer, in the calm words Swift,
Brisk, Steady and Unhurried, never graded. This is the contract project 3's install manager fills; web/src/ui/
machineCheck/contract.ts is its twin (tests/test_machine_check.py keeps the two in step). Until real timings exist the
answer is NOT_MEASURED, and nothing here invents a pace."""
import json
import math
from datetime import datetime
from typing import Literal, NotRequired, TypedDict

from sqlalchemy.orm import Session

from steward.db.directory_models import DirectoryMeta

# The same six, in the same order, as `Pace` in the web contract.
PACES = ("swift", "brisk", "steady", "unhurried", "later", "cannot")
FOUR = PACES[:4]


class Measured(TypedDict):
    kind: Literal["measured"]
    at: str


class Estimate(TypedDict):
    kind: Literal["estimate"]


class PaceRow(TypedDict):
    feature: str
    pace: Literal["swift", "brisk", "steady", "unhurried", "later", "cannot"]
    number_text: str
    needs_text: NotRequired[str]
    basis: NotRequired[Measured | Estimate]


class Gpu(TypedDict):
    name: str
    memory_gb: float


class Facts(TypedDict):
    memory_gb: float
    cpus: int
    disk_free_gb: float | None
    laptop: bool | None
    gpu: Gpu | None


class MachineCheck(TypedDict):
    state: Literal["measured", "not_measured"]
    rows: list[PaceRow]
    facts: NotRequired[Facts]
    checked_at: NotRequired[str]


NOT_MEASURED: MachineCheck = {"state": "not_measured", "rows": []}


def row_problem(row: PaceRow) -> str | None:
    """A pace of one of the four needs a basis (measured, with its time, or an estimate); a `cannot` row needs
    `needs_text`. Either missing is a problem and the row is shown as not measured."""
    if row["pace"] in FOUR and not row.get("basis"):
        return "no_basis"
    if row["pace"] == "cannot" and not row.get("needs_text"):
        return "no_needs"
    return None


KEY = "machine_check"                     # directory_meta row, JSON text
ENV = "STEWARD_MACHINE_CHECK"             # where `machine-check save` reads its payload
MAX_BYTES = 16 * 1024
MAX_ROWS = 12


class BadCheck(ValueError):
    """A machine check that cannot be stored; the message is one plain sentence."""


def _keys(d: object, allowed: set[str], required: set[str], what: str) -> dict:
    if not isinstance(d, dict):
        raise BadCheck(f"The machine check's {what} is not an object.")
    extra = set(d) - allowed
    if extra:
        raise BadCheck(f"The machine check's {what} has a key that isn't allowed: {sorted(extra)[0]}.")
    missing = required - set(d)
    if missing:
        raise BadCheck(f"The machine check's {what} is missing {sorted(missing)[0]}.")
    return d


def _text(v: object, what: str, low: int, high: int) -> str:
    if not isinstance(v, str) or not low <= len(v) <= high:
        raise BadCheck(f"The machine check's {what} must be text of {low} to {high} characters." if low
                       else f"The machine check's {what} must be text of at most {high} characters.")
    return v


def _number(v: object, what: str, integer: bool = False) -> float:
    ok = isinstance(v, int) and not isinstance(v, bool) if integer else isinstance(v, (int, float)) and not isinstance(v, bool)
    try:
        good = ok and math.isfinite(v) and v >= 0
    except OverflowError:  # an integer too big for a float
        good = False
    if not good:
        raise BadCheck(f"The machine check's {what} must be a number that is not negative.")
    return v


def _iso(v: object, what: str) -> str:
    try:
        datetime.fromisoformat(_text(v, what, 1, 40))
    except ValueError:
        raise BadCheck(f"The machine check's {what} must be a time.") from None
    return v


def _row(r: object) -> None:
    r = _keys(r, {"feature", "pace", "number_text", "needs_text", "basis"}, {"feature", "pace", "number_text"}, "row")
    _text(r["feature"], "feature", 1, 40)
    _text(r["number_text"], "number", 0, 80)
    if "needs_text" in r:
        _text(r["needs_text"], "needs text", 0, 80)
    if r["pace"] not in PACES:
        raise BadCheck("The machine check has a pace that isn't one of the six.")
    if "basis" in r:
        b = r["basis"]
        if isinstance(b, dict) and b.get("kind") == "estimate":
            _keys(b, {"kind"}, {"kind"}, "basis")
        elif isinstance(b, dict) and b.get("kind") == "measured":
            _keys(b, {"kind", "at"}, {"kind", "at"}, "basis")
            _iso(b["at"], "measured time")
        else:
            raise BadCheck("The machine check has a basis that is neither an estimate nor a measurement.")
    problem = row_problem(r)  # type: ignore[arg-type]
    if problem:
        raise BadCheck(f"The machine check's row for {r['feature']} is incomplete ({problem.replace('_', ' ')}).")


def _facts(f: object) -> None:
    f = _keys(f, {"memory_gb", "cpus", "disk_free_gb", "laptop", "gpu"}, {"memory_gb", "cpus"}, "facts")
    _number(f["memory_gb"], "memory")
    _number(f["cpus"], "processor count", integer=True)
    if f.get("disk_free_gb") is not None:
        _number(f["disk_free_gb"], "free disk")
    if f.get("laptop") is not None and not isinstance(f["laptop"], bool):
        raise BadCheck("The machine check's laptop answer must be yes, no or unknown.")
    g = f.get("gpu")
    if g is not None:
        g = _keys(g, {"name", "memory_gb"}, {"name", "memory_gb"}, "graphics card")
        _text(g["name"], "graphics card name", 1, 80)
        _number(g["memory_gb"], "graphics card memory")


def validate(data: object) -> MachineCheck:
    """The check as given, or BadCheck with one plain sentence. `checked_at` is ours to set, so it is not accepted."""
    d = _keys(data, {"state", "rows", "facts"}, {"state", "rows"}, "top level")
    if d["state"] not in ("measured", "not_measured"):
        raise BadCheck("The machine check's state must be measured or not_measured.")
    if not isinstance(d["rows"], list) or len(d["rows"]) > MAX_ROWS:
        raise BadCheck(f"The machine check needs a list of at most {MAX_ROWS} rows.")
    for r in d["rows"]:
        _row(r)
    if "facts" in d:
        _facts(d["facts"])
    try:
        size = len(json.dumps(d, allow_nan=False).encode())
    except ValueError:
        raise BadCheck("The machine check has a number that isn't finite.") from None
    if size > MAX_BYTES:
        raise BadCheck("The machine check is over 16 KB.")
    return d  # type: ignore[return-value]


def load(ddb: Session) -> MachineCheck:
    """The stored check, or NOT_MEASURED when none is stored or the stored one no longer validates."""
    row = ddb.get(DirectoryMeta, KEY)
    if row is None:
        return NOT_MEASURED
    try:
        data = json.loads(row.value)
        checked_at = data.pop("checked_at", None) if isinstance(data, dict) else None
        out = validate(data)
    except (ValueError, TypeError):
        return NOT_MEASURED
    if isinstance(checked_at, str):
        out["checked_at"] = checked_at
    return out


def store(ddb: Session, data: MachineCheck, now: datetime) -> None:
    value = json.dumps({**data, "checked_at": now.isoformat()}, separators=(",", ":"))
    row = ddb.get(DirectoryMeta, KEY)
    if row is None:
        ddb.add(DirectoryMeta(key=KEY, value=value))
    else:
        row.value = value
    ddb.commit()
