"""The setup window closes itself (simple install, project 8): after 15 minutes with no request that carries its token
and no run going, never under a run or one that waits on a person, and never sooner because a laptop slept."""
import pytest

from steward_manager.runs import Runs
from steward_manager.server import IDLE_EVERY_S, IDLE_S, Idle


class Clocks:
    """The two clocks the window reads: one that counts awake time, and the wall's."""

    def __init__(self) -> None:
        self.m, self.w = 1000.0, 1_800_000_000.0

    def mono(self) -> float:
        return self.m

    def wall(self) -> float:
        return self.w

    def advance(self, seconds: float) -> None:
        self.m += seconds
        self.w += seconds

    def advance_wall_only(self, seconds: float) -> None:
        self.w += seconds

    def advance_mono_only(self, seconds: float) -> None:
        self.m += seconds


@pytest.fixture
def clocks():
    return Clocks()


def test_the_window_closes_after_fifteen_minutes_without_a_tokened_request(clocks):
    idle = Idle(busy=lambda: False, monotonic=clocks.mono, wall=clocks.wall)
    clocks.advance(899)
    assert not idle.due()
    clocks.advance(2)
    assert idle.due()
    assert (IDLE_S, IDLE_EVERY_S) == (15 * 60, 30)


def test_a_tokened_request_starts_the_fifteen_minutes_again(clocks):
    idle = Idle(busy=lambda: False, monotonic=clocks.mono, wall=clocks.wall)
    clocks.advance(890)
    idle.touch()
    clocks.advance(890)
    assert not idle.due()
    clocks.advance(11)
    assert idle.due()
    idle.touch()
    assert not idle.due()


def test_the_window_never_closes_under_a_run_or_one_that_waits_on_a_person(clocks):
    runs = Runs()
    claim = runs.take("phone")
    claim.let_go()                                  # waiting on a Tailscale sign-in
    idle = Idle(busy=runs.active, monotonic=clocks.mono, wall=clocks.wall)
    clocks.advance(8 * 3600)
    assert not idle.due()
    claim.end()
    assert idle.due()


def test_how_long_the_window_has_gone_unused_is_said_on_both_clocks(clocks):
    """What a run that waits on a person asks (runs.WAIT_ON_PERSON_S): the time since the last request with the
    token, or since a mark, by whichever clock says less, so neither a sleep nor a clock set forward adds to it."""
    idle = Idle(busy=lambda: True, monotonic=clocks.mono, wall=clocks.wall)
    clocks.advance(100)
    assert idle.unused_for() == 100
    mark = idle.mark()
    clocks.advance_wall_only(8 * 3600)
    assert idle.unused_for() == 100 and idle.elapsed(mark) == 0
    clocks.advance_mono_only(50)
    assert idle.unused_for() == 150 and idle.elapsed(mark) == 50
    idle.touch()
    assert idle.unused_for() == 0 and idle.elapsed(mark) == 50


def test_a_sleep_alone_never_closes_it_early(clocks):
    idle = Idle(busy=lambda: False, monotonic=clocks.mono, wall=clocks.wall)
    clocks.advance_wall_only(8 * 3600)              # the lid was shut: no awake time passed
    assert not idle.due()
    clocks.advance(901)
    assert idle.due()


def test_a_clock_that_jumps_alone_never_closes_it_early(clocks):
    """Where the awake clock counts through a sleep, or the wall clock is set forward, the other one still holds."""
    idle = Idle(busy=lambda: False, monotonic=clocks.mono, wall=clocks.wall)
    clocks.advance_mono_only(8 * 3600)
    assert not idle.due()


def test_leave_in_closes_it_even_under_requests(clocks):
    idle = Idle(busy=lambda: False, monotonic=clocks.mono, wall=clocks.wall)
    idle.leave_in(120)
    clocks.advance(119)
    idle.touch()
    assert not idle.due()
    clocks.advance(1)
    idle.touch()
    assert idle.due()


def test_leave_in_waits_for_a_run_that_is_going_and_closes_once_it_ends(clocks):
    """A window that handed over exits after its two minutes, and never under a run: one that held the claim then
    is waited for, however long, and the window closes at the first look after it ends."""
    runs = Runs()
    claim = runs.take("phone")
    idle = Idle(busy=runs.active, monotonic=clocks.mono, wall=clocks.wall)
    idle.leave_in(120)
    clocks.advance(120)
    assert not idle.due() and idle.stays()
    claim.let_go()                              # it waits on a person: still a run
    clocks.advance(3600)
    idle.touch()
    assert not idle.due() and idle.stays()
    claim.end()
    assert idle.due() and not idle.stays()


def test_watch_calls_close_once_and_returns(clocks):
    idle = Idle(busy=lambda: False, monotonic=clocks.mono, wall=clocks.wall)
    slept, closed = [], []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        clocks.advance(seconds)

    idle.watch(lambda: closed.append(clocks.m), sleep=sleep)
    assert closed == [1000.0 + 900] and slept == [30] * 30


def test_watch_waits_while_a_run_goes(clocks):
    going = [True]
    idle = Idle(busy=lambda: going[0], monotonic=clocks.mono, wall=clocks.wall)
    closed = []

    def sleep(seconds: float) -> None:
        clocks.advance(seconds)
        if clocks.m >= 1000 + 3600:
            going[0] = False

    idle.watch(lambda: closed.append(clocks.m), sleep=sleep, every=60)
    assert closed == [1000.0 + 3600]


def test_watch_returns_without_closing_once_its_server_is_gone(clocks):
    idle = Idle(busy=lambda: True, monotonic=clocks.mono, wall=clocks.wall)
    gone, closed = [False], []

    def sleep(seconds: float) -> None:
        clocks.advance(seconds)
        gone[0] = True

    idle.watch(lambda: closed.append(clocks.m), sleep=sleep, ended=lambda: gone[0])
    assert closed == [] and clocks.m == 1000.0 + IDLE_EVERY_S


def test_a_closed_window_stays_while_a_run_goes_told_to_leave_or_not(clocks):
    going = [True]
    idle = Idle(busy=lambda: going[0], monotonic=clocks.mono, wall=clocks.wall)
    assert idle.stays()
    idle.leave_in(120)
    clocks.advance(119)
    assert idle.stays()
    clocks.advance(1)
    assert idle.stays()                         # leave_in() never closes it under a run
    going[0] = False
    assert not idle.stays()
    idle = Idle(busy=lambda: going[0], monotonic=clocks.mono, wall=clocks.wall)
    assert not idle.stays()
