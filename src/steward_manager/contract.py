"""The machine check's contract, as the manager fills it: the same as src/steward/services/machine_check.py, which the
manager may not import. tests/test_machine_check.py keeps the two, and the web's, in step."""
from typing import Literal, NotRequired, TypedDict

PACES = ("swift", "brisk", "steady", "unhurried", "later", "cannot")
FOUR = PACES[:4]

Pace = Literal["swift", "brisk", "steady", "unhurried", "later", "cannot"]


class Measured(TypedDict):
    kind: Literal["measured"]
    at: str


class Estimate(TypedDict):
    kind: Literal["estimate"]


class PaceRow(TypedDict):
    feature: str
    pace: Pace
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


def row_problem(row: PaceRow) -> str | None:
    """A pace of one of the four needs a basis; a `cannot` row needs `needs_text`."""
    if row["pace"] in FOUR and not row.get("basis"):
        return "no_basis"
    if row["pace"] == "cannot" and not row.get("needs_text"):
        return "no_needs"
    return None
