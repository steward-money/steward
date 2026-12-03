"""The machine check's rows, from Steward's timings and Docker's facts. The only place the pace numbers live: each pace
shown is measured in Steward's container (the Steward row) or marked as an estimate (the rest), and never graded."""
import math

from steward_manager.contract import FOUR, MachineCheck, PaceRow

# Server time inside Steward's container for the slowest of Home, Spending, Review and Plan (median of three),
# and for one plan solve. Provisional: the phase 18 budgets (500 to 900 ms) are end to end on the NAS over Wi-Fi,
# so server time sits below them. JR's VM and laptop runs (Task 16) replace them (C17).
PAGES_MS = (150, 300, 600)        # <= swift, <= brisk, <= steady; above is unhurried
PLAN_MS = (1000, 2000, 4000)
NAMES_MEMORY_GB = 6               # 2 GB for Steward and 4 more for the name check (spec 6.3)
# The name check: 84 ms a question on 4 CPUs, 151 ms on 2 threads (spec 6.3).
NAMES = ((4, "brisk", "About 0.1 s a question"), (2, "steady", "About 0.15 s a question"),
         (1, "unhurried", "About 0.3 s a question"))
# Once Ask is on, the two short evals measure these. A question's median read: 84 ms on 4 CPUs is Brisk, 151 ms on 2
# threads Steady, as the estimates said.
NAMES_MS = (50, 110, 200)
SORT_BATCH_MS = (5000, 15000, 30000)      # 50 rows; 5 s is the eval's own budget
SORT_LIMIT_MS = 60000                     # Steward's wait for one batch (STEWARD_CATEGORIZER_BATCH_TIMEOUT_S)
ASK_ESTIMATE = ("steady", "About 10 s a question")     # the 0.1.0 gate's figure
NEEDS_CARD = "Needs a graphics card. Your rules and Review sort without one."
TOO_SLOW = "Too slow here to sort in time. Your rules and Review sort instead."
MAX_FIGURE_MS = 3_600_000                  # an hour: a figure past it is no measurement of ours
# steward_pdf.confine.SUPPORTED (the manager's image has no steward_pdf; a test keeps the two equal): the machines the
# PDF sandbox runs on. Whether the kernel lets it is the timings' say. On arm64 under Docker Desktop that is Docker's
# kernel, which may have Landlock switched off, so the line says what is needed and doesn't guess "newer". On any other
# machine the sandbox doesn't run at all, and the line names the system: i686 and armv8l are 32-bit systems on a 64-bit
# processor, and a line that named the processor would ask them for what they have.
PDF_MACHINES = frozenset({"x86_64", "aarch64"})
NEEDS_SYSTEM = "Needs a 64-bit Intel, AMD or ARM system"
NEEDS_KERNEL = "Needs a Linux kernel that can confine the PDF reader"
ESTIMATE = {"kind": "estimate"}


def pace_of(ms: float, bounds: tuple[float, float, float]) -> str:
    for pace, bound in zip(FOUR, bounds):
        if ms <= bound:
            return pace
    return FOUR[3]


def _slower(a: str, b: str) -> str:
    return max(a, b, key=FOUR.index)


def _seconds(ms: float) -> str:
    return f"{max(0.1, round(ms / 1000, 1)):.1f}"


def _pages_pace(t: dict) -> str:
    return pace_of(max(t["pages_ms"].values()), PAGES_MS)


def steward_row(t: dict, at: str) -> PaceRow:
    """The slower of the pages' pace and the plan's, measured at `at`."""
    slowest = max(t["pages_ms"].values())
    pace, text = _pages_pace(t), f"Pages in {_seconds(slowest)} s"
    if t["plan_ms"] is not None:
        pace = _slower(pace, pace_of(t["plan_ms"], PLAN_MS))
        text += f", a plan in {_seconds(t['plan_ms'])} s"
    return {"feature": "Steward", "pace": pace, "number_text": text, "basis": {"kind": "measured", "at": at}}


def pdf_row(t: dict, steward_pace: str) -> PaceRow:
    """In its sandbox, reading a statement runs at Steward's pages' pace (an estimate); without the sandbox it can't
    run at all."""
    if t["pdf"]["confined"]:
        return {"feature": "Reading PDFs", "pace": steward_pace, "number_text": "Statements from known banks",
                "basis": dict(ESTIMATE)}
    machine = t["machine"]
    needs = NEEDS_KERNEL if machine in PDF_MACHINES else NEEDS_SYSTEM
    return {"feature": "Reading PDFs", "pace": "cannot", "number_text": "", "needs_text": needs}


def _figure(measured: dict | None, key: str) -> float | None:
    """One figure of an eval's answer: a finite number, not negative; anything else is no measurement."""
    v = measured.get(key) if isinstance(measured, dict) else None
    return v if type(v) in (int, float) and math.isfinite(v) and 0 <= v <= MAX_FIGURE_MS else None


def names_row(memory_gb: float, cpus: int, measured: dict | None = None, at: str | None = None) -> PaceRow:
    """Hiding names: measured from the eval's median question once there is one (`at` says when), else an estimate."""
    if memory_gb < NAMES_MEMORY_GB:
        return {"feature": "Hiding names", "pace": "cannot", "number_text": "",
                "needs_text": f"Needs {NAMES_MEMORY_GB} GB of memory for Docker"}
    ms = _figure(measured, "question_p50_ms")
    if ms is not None and at is not None:
        return {"feature": "Hiding names", "pace": pace_of(ms, NAMES_MS), "number_text": f"{ms / 1000:.2f} s a question",
                "basis": {"kind": "measured", "at": at}}
    _, pace, text = next(n for n in NAMES if cpus >= n[0])
    return {"feature": "Hiding names", "pace": pace, "number_text": text, "basis": dict(ESTIMATE)}


def ask_row(on: bool = False) -> PaceRow:
    if on:
        return {"feature": "Ask", "pace": ASK_ESTIMATE[0], "number_text": ASK_ESTIMATE[1], "basis": dict(ESTIMATE)}
    return {"feature": "Ask", "pace": "later", "number_text": ""}


def sorting_row(choices: dict, have: bool, measured: dict | None, at: str | None) -> PaceRow:
    """Sorting by a local model: what it needs, then (once the model is there) one batch of 50 rows measured."""
    if not choices.get("docker") and not choices.get("app"):
        return {"feature": "Sorting", "pace": "cannot", "number_text": "", "needs_text": NEEDS_CARD}
    ms = _figure(measured, "batch_ms")
    if not have or ms is None or at is None:
        return {"feature": "Sorting", "pace": "later", "number_text": ""}
    if ms > SORT_LIMIT_MS:
        return {"feature": "Sorting", "pace": "cannot", "number_text": "", "needs_text": TOO_SLOW}
    return {"feature": "Sorting", "pace": pace_of(ms, SORT_BATCH_MS), "number_text": f"50 rows in {_seconds(ms)} s",
            "basis": {"kind": "measured", "at": at}}


def _at(figures: dict | None, default: str) -> str:
    at = figures.get("at") if isinstance(figures, dict) else None
    return at if isinstance(at, str) else default


def build(t: dict | None, facts: dict, at: str, *, ask: dict | None = None) -> MachineCheck:
    """The check, its rows in the mockup's order. With no timing (it failed) the check is not measured and has no row
    that a timing would back. `ask` is given when Ask is on or was: {"on", "names", "choices", "have", "sorting"}, the
    two evals' figures (each may carry its own "at"); without it, exactly the rows before Ask."""
    if ask is None:
        rows = [names_row(facts["memory_gb"], facts["cpus"]), ask_row()]
    else:
        names, sorting = ask.get("names"), ask.get("sorting")
        rows = [names_row(facts["memory_gb"], facts["cpus"], names, _at(names, at)), ask_row(bool(ask.get("on")))]
        if ask.get("on"):
            rows.append(sorting_row(ask.get("choices") or {}, bool(ask.get("have")), sorting, _at(sorting, at)))
    if t is None:
        return {"state": "not_measured", "rows": rows, "facts": facts}
    return {"state": "measured", "rows": [steward_row(t, at), pdf_row(t, _pages_pace(t)), *rows], "facts": facts}
