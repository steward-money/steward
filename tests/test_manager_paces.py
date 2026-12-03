"""The machine check's rows (simple install 3a): each pace comes from a timing in Steward's container or is marked as an
estimate, the thresholds are paces.py's named numbers, and a timing that failed says not measured."""
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from steward_manager.contract import FOUR, PACES, row_problem
from steward_manager.paces import (
    NAMES_MEMORY_GB, NEEDS_CARD, PAGES_MS, PLAN_MS, TOO_SLOW, ask_row, build, names_row, pace_of, pdf_row, sorting_row,
    steward_row)

AT = "2026-11-25T09:30:00Z"
FACTS = {"memory_gb": 16.0, "cpus": 8, "disk_free_gb": 10.0, "laptop": None, "gpu": None}


def timings_strategy():
    ms = st.floats(0, 60_000, allow_nan=False)
    return st.fixed_dictionaries({
        "pages_ms": st.fixed_dictionaries({k: ms for k in ("home", "spending", "review", "plan")}),
        "plan_ms": st.one_of(st.none(), ms),
        "pdf": st.fixed_dictionaries({"confined": st.booleans(), "reason": st.one_of(st.none(), st.just("seccomp"))}),
        "machine": st.sampled_from(["x86_64", "aarch64", "arm64", "riscv64", "i686"]),
        "cpus": st.integers(1, 64)})


def timings(pages=(120, 90, 100, 110), plan=900.0, confined=True, machine="x86_64") -> dict:
    return {"pages_ms": dict(zip(("home", "spending", "review", "plan"), pages)), "plan_ms": plan,
            "pdf": {"confined": confined, "reason": None if confined else "seccomp"}, "machine": machine, "cpus": 8}


@settings(max_examples=300, deadline=None)
@given(timings=st.one_of(st.none(), timings_strategy()), memory=st.floats(0.5, 64), cpus=st.integers(1, 64))
def test_every_row_is_measured_or_an_estimate_and_passes_the_contract(timings, memory, cpus):
    check = build(timings, {"memory_gb": memory, "cpus": cpus, "disk_free_gb": 10.0, "laptop": None, "gpu": None}, AT)
    assert all(row_problem(r) is None for r in check["rows"])
    assert all(r["basis"]["kind"] == ("measured" if r["feature"] == "Steward" else "estimate") for r in check["rows"]
               if r["pace"] in FOUR)
    assert [r["feature"] for r in check["rows"]] == (["Hiding names", "Ask"] if timings is None
                                                     else ["Steward", "Reading PDFs", "Hiding names", "Ask"])
    for r in check["rows"]:
        assert set(r) <= {"feature", "pace", "number_text", "needs_text", "basis"} and len(r["number_text"]) <= 80


@pytest.mark.parametrize("ms, pace", [(150, "swift"), (150.1, "brisk"), (300, "brisk"), (600, "steady"),
                                      (600.1, "unhurried")])
def test_the_page_thresholds_are_the_named_numbers(ms, pace):
    assert pace_of(ms, PAGES_MS) == pace


@pytest.mark.parametrize("ms, pace", [(0, "swift"), (1000, "swift"), (1000.5, "brisk"), (2000, "brisk"),
                                      (4000, "steady"), (4001, "unhurried")])
def test_the_plan_thresholds_are_the_named_numbers(ms, pace):
    assert pace_of(ms, PLAN_MS) == pace


def test_the_slower_of_pages_and_plan_decides():
    fast_pages_slow_plan = steward_row(timings(pages=(100, 120, 90, 140), plan=3000), AT)
    assert fast_pages_slow_plan == {"feature": "Steward", "pace": "steady", "number_text": "Pages in 0.1 s, a plan in 3.0 s",
                                    "basis": {"kind": "measured", "at": AT}}
    slow_pages_fast_plan = steward_row(timings(pages=(100, 700, 90, 140), plan=900), AT)
    assert slow_pages_fast_plan["pace"] == "unhurried"
    assert slow_pages_fast_plan["number_text"] == "Pages in 0.7 s, a plan in 0.9 s"


def test_without_a_plan_solve_the_pages_decide_alone():
    row = steward_row(timings(pages=(200, 260, 180, 190), plan=None), AT)
    assert row["pace"] == "brisk" and row["number_text"] == "Pages in 0.3 s"


def test_seconds_are_one_decimal_and_never_below_a_tenth():
    assert steward_row(timings(pages=(1, 2, 3, 4), plan=0.2), AT)["number_text"] == "Pages in 0.1 s, a plan in 0.1 s"
    assert steward_row(timings(pages=(1, 2, 3, 12_345), plan=None), AT)["number_text"] == "Pages in 12.3 s"


def test_pdfs_follow_the_sandbox():
    est = {"kind": "estimate"}
    for machine in ("x86_64", "aarch64"):
        assert pdf_row(timings(confined=True, machine=machine), "brisk") == {
            "feature": "Reading PDFs", "pace": "brisk", "number_text": "Statements from known banks", "basis": est}
        # Review Focus 2: an arm64 kernel with Landlock off (Docker Desktop's may be) is told the kernel, not "newer"
        assert pdf_row(timings(confined=False, machine=machine), "swift") == {
            "feature": "Reading PDFs", "pace": "cannot", "number_text": "",
            "needs_text": "Needs a Linux kernel that can confine the PDF reader"}
    # one line for every other machine: a 32-bit system on a 64-bit processor (i686, armv8l) has the processor, so
    # the line names the system it needs, which is also true of a processor the sandbox has no table for
    for machine in ("armv7l", "armv8l", "arm64", "i686", "i386", "riscv64", "ppc64le", "s390x", "aarch64_be", ""):
        assert pdf_row(timings(confined=False, machine=machine), "swift")["needs_text"] == \
            "Needs a 64-bit Intel, AMD or ARM system"


def test_the_manager_names_the_machines_the_sandbox_is_built_for():
    from steward_manager import paces
    from steward_pdf import confine
    # where the sandbox runs: a change to SUPPORTED forces the manager's words to follow
    assert paces.PDF_MACHINES == confine.SUPPORTED == frozenset(confine.MACHINES)
    assert not hasattr(paces, "ARM_MACHINES") and not hasattr(paces, "NEEDS_PROCESSOR")    # no line names a processor
    assert all(len(text) <= 80 and "for now" not in text for text in (paces.NEEDS_SYSTEM, paces.NEEDS_KERNEL))  # the cap


def test_the_pdf_row_follows_the_pages_not_the_plan():
    rows = build(timings(pages=(100, 100, 100, 100), plan=5000), FACTS, AT)["rows"]
    assert [r["pace"] for r in rows[:2]] == ["unhurried", "swift"]


def test_names_need_six_gb_and_follow_the_processors():
    assert NAMES_MEMORY_GB == 6
    assert names_row(5.9, 8) == {"feature": "Hiding names", "pace": "cannot", "number_text": "",
                                 "needs_text": "Needs 6 GB of memory for Docker"}
    est = {"kind": "estimate"}
    assert names_row(6.0, 4) == {"feature": "Hiding names", "pace": "brisk", "number_text": "About 0.1 s a question",
                                 "basis": est}
    assert names_row(16, 64)["pace"] == "brisk"
    assert names_row(8, 3) == {"feature": "Hiding names", "pace": "steady", "number_text": "About 0.15 s a question",
                               "basis": est}
    assert names_row(8, 2)["pace"] == "steady"
    assert names_row(8, 1) == {"feature": "Hiding names", "pace": "unhurried", "number_text": "About 0.3 s a question",
                               "basis": est}


def test_a_measured_check_has_its_rows_in_the_mockups_order_and_its_facts():
    check = build(timings(), {**FACTS, "laptop": True}, AT)
    assert check["state"] == "measured" and check["facts"] == {**FACTS, "laptop": True}
    assert check["rows"][-1] == {"feature": "Ask", "pace": "later", "number_text": ""}


def test_a_failed_timing_says_not_measured_and_shows_no_steward_row():
    check = build(None, FACTS, AT)
    assert check["state"] == "not_measured" and check["facts"] == FACTS
    assert check["rows"] == [names_row(16.0, 8), {"feature": "Ask", "pace": "later", "number_text": ""}]


# Once Ask is on (simple install 6)

EST = {"kind": "estimate"}
MEASURED = {"kind": "measured", "at": AT}
CH = {"docker": True, "app": False, "scans": False}


@pytest.mark.parametrize("ms, pace", [(40, "swift"), (84, "brisk"), (151, "steady"), (400, "unhurried")])
def test_hiding_names_is_measured_once_ask_is_on(ms, pace):
    r = names_row(8.0, 4, {"question_p50_ms": ms}, AT)
    assert (r["pace"], r["basis"]) == (pace, MEASURED)


def test_a_measured_question_reads_in_two_decimals_and_memory_still_comes_first():
    assert names_row(8.0, 4, {"question_p50_ms": 84.0}, AT)["number_text"] == "0.08 s a question"
    assert names_row(4.0, 4, {"question_p50_ms": 84.0}, AT)["pace"] == "cannot"


@pytest.mark.parametrize("bad", [{"question_p50_ms": "fast"}, {"question_p50_ms": -1}, {"question_p50_ms": True},
                                 {"question_p50_ms": float("nan")}, {"question_p50_ms": float("inf")}, {}, None])
def test_a_figure_of_another_shape_leaves_the_estimate(bad):
    assert names_row(8.0, 4, bad, AT) == names_row(8.0, 4)


def test_ask_is_an_estimate_once_on_and_when_youre_ready_before():
    assert ask_row(True) == {"feature": "Ask", "pace": "steady", "number_text": "About 10 s a question", "basis": EST}
    assert ask_row() == ask_row(False) == {"feature": "Ask", "pace": "later", "number_text": ""}


@pytest.mark.parametrize("batch_ms, pace", [(4100, "swift"), (12000, "brisk"), (29000, "steady"), (55000, "unhurried")])
def test_sorting_is_measured_from_one_batch_of_fifty(batch_ms, pace):
    r = sorting_row(CH, True, {"batch_ms": batch_ms}, AT)
    assert (r["feature"], r["pace"], r["basis"]) == ("Sorting", pace, MEASURED)
    assert sorting_row(CH, True, {"batch_ms": 4100}, AT)["number_text"] == "50 rows in 4.1 s"


def test_a_batch_slower_than_stewards_wait_gets_a_plain_line_and_no_pace():
    r = sorting_row({"docker": False, "app": True}, True, {"batch_ms": 61000}, AT)
    assert (r["pace"], r["needs_text"]) == ("cannot", TOO_SLOW) and "basis" not in r
    assert sorting_row(CH, True, {"batch_ms": 60000}, AT)["pace"] == "unhurried"


def test_no_card_and_no_app_says_what_sorting_needs():
    r = sorting_row({"docker": False, "app": False}, False, None, AT)
    assert (r["pace"], r["needs_text"]) == ("cannot", NEEDS_CARD)
    assert sorting_row({"docker": False, "app": False}, True, {"batch_ms": 100}, AT)["pace"] == "cannot"


def test_no_model_yet_or_no_measurement_yet_is_when_youre_ready():
    later = {"feature": "Sorting", "pace": "later", "number_text": ""}
    assert sorting_row(CH, False, None, AT) == sorting_row(CH, False, {"batch_ms": 4100}, AT) == later
    assert sorting_row(CH, True, None, AT) == sorting_row(CH, True, {"batch_ms": "slow"}, AT) == later


def test_without_ask_the_check_is_exactly_as_before():
    assert build(timings(), FACTS, AT, ask=None) == build(timings(), FACTS, AT)
    assert [r["feature"] for r in build(timings(), FACTS, AT)["rows"]] == ["Steward", "Reading PDFs", "Hiding names", "Ask"]


def test_the_sorting_row_appears_only_once_ask_is_on():
    ask = {"names": None, "choices": CH, "have": False, "sorting": None}
    off = build(timings(), FACTS, AT, ask={**ask, "on": False})["rows"]
    on = build(timings(), FACTS, AT, ask={**ask, "on": True})["rows"]
    assert [r["feature"] for r in off] == ["Steward", "Reading PDFs", "Hiding names", "Ask"]
    assert [r["feature"] for r in on] == ["Steward", "Reading PDFs", "Hiding names", "Ask", "Sorting"]
    assert off[-1]["pace"] == "later" and on[-2]["pace"] == "steady"
    assert [r["feature"] for r in build(None, FACTS, AT, ask={**ask, "on": True})["rows"]] == [
        "Hiding names", "Ask", "Sorting"]


def test_a_figures_own_time_is_the_time_shown():
    earlier = "2026-11-20T08:00:00Z"
    rows = build(None, FACTS, AT, ask={"on": True, "choices": CH, "have": True,
                                       "names": {"question_p50_ms": 84, "at": earlier},
                                       "sorting": {"batch_ms": 4100, "at": earlier}})["rows"]
    assert [r["basis"] for r in rows if r["feature"] in ("Hiding names", "Sorting")] == [
        {"kind": "measured", "at": earlier}] * 2


def eval_dicts():
    odd = st.one_of(st.floats(allow_nan=True, allow_infinity=True), st.integers(-5, 10**6), st.text(max_size=5),
                    st.none(), st.booleans())
    return st.fixed_dictionaries({}, optional={"question_p50_ms": odd, "batch_ms": odd, "at": st.text(max_size=5)})


@settings(max_examples=300, deadline=None)
@given(names=st.one_of(st.none(), eval_dicts()), sorting=st.one_of(st.none(), eval_dicts()), on=st.booleans(),
       have=st.booleans(), choices=st.fixed_dictionaries({"docker": st.booleans(), "app": st.booleans()}))
def test_every_pace_shown_is_measured_or_marked_an_estimate_and_never_graded(names, sorting, on, have, choices):
    for row in build(timings(), FACTS, AT, ask={"on": on, "names": names, "choices": choices, "have": have,
                                                "sorting": sorting})["rows"]:
        assert row_problem(row) is None and row["pace"] in PACES and len(row["number_text"]) <= 80
