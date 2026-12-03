"""The sync scheduler (flaky-test audit P14): it runs its job, stops at once even mid-interval, and outlives a job
that raises. Each test waits for the event; none times anything."""
import threading
from datetime import datetime, timedelta, timezone

from steward.scheduler import Scheduler, WallClockTimer
from tests.waiting import CEILING

T0 = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)


def test_scheduler_runs_its_job():
    ran = threading.Event()
    s = Scheduler(0.01, ran.set)
    s.start()
    try:
        assert ran.wait(CEILING)
    finally:
        s.stop()
    assert not s._thread.is_alive()


def test_stop_ends_the_wait_at_once():
    """An hour between runs: stop() must wake the thread, not wait out the interval. stop() joins for up to 5 s, so a
    thread that slept through its interval would still be alive afterwards."""
    s = Scheduler(3600, lambda: None)
    s.start()
    s.stop()
    assert not s._thread.is_alive()


def test_scheduler_survives_job_errors():
    calls, second = [], threading.Event()

    def job():
        calls.append(1)
        if len(calls) == 2:
            second.set()
        raise RuntimeError("boom")

    s = Scheduler(0.01, job)
    s.start()
    try:
        assert second.wait(CEILING), "the job didn't run again after it raised"
    finally:
        s.stop()
    assert not s._thread.is_alive()


def test_due_after_the_interval_of_wall_clock_time():
    t = WallClockTimer(timedelta(hours=6), lambda: T0)
    assert not t.due(T0 + timedelta(hours=5, minutes=59)) and t.due(T0 + timedelta(hours=6))


def test_never_synced_is_due_at_once():
    assert WallClockTimer(timedelta(hours=6), lambda: None).due(T0)


def test_a_clock_set_back_counts_as_due_once():
    t = WallClockTimer(timedelta(hours=6), lambda: T0)
    assert t.due(T0 - timedelta(hours=3))
    t.ran(T0 - timedelta(hours=3))
    assert not t.due(T0 - timedelta(hours=2))


def test_the_last_run_is_read_once():
    calls = []
    t = WallClockTimer(timedelta(hours=6), lambda: calls.append(1) or T0)
    t.due(T0)
    t.due(T0)
    assert calls == [1]
