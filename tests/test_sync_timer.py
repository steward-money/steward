"""The automatic sync counts hours on the wall clock (simple-install spec, fix 1): a computer that slept or was off
past its sync time syncs on the first minute's tick after it wakes, once."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

from steward import app as app_module
from steward.app import create_app
from steward.books.jobs import last_synced
from steward.books.service import create_book
from steward.db.models import SimplefinLink

T0 = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)


def _link(books, book, last_sync_at):
    with Session(books.engine_for(book)) as db:
        db.add(SimplefinLink(access_url="http://demo:demo@testserver/simplefin", claimed_at=T0 - timedelta(days=30),
                             last_sync_at=last_sync_at))
        db.commit()


@pytest.fixture
def ticking(settings, books, ours, monkeypatch):
    """An app whose clock is the last entry of `clock` and whose sync job only counts its runs."""
    _link(books, ours, T0)
    clock, runs = [T0], []
    monkeypatch.setattr(app_module, "now", lambda: clock[-1])
    app = create_app(settings, books)
    app.state.sync_job = lambda: runs.append(clock[-1])
    return app, clock, runs


def test_a_sync_runs_on_the_first_tick_after_an_eight_hour_jump_and_runs_once(ticking):
    app, clock, runs = ticking
    clock.append(T0 + timedelta(minutes=1))
    app.state.sync_tick()
    assert runs == []
    clock.append(T0 + timedelta(hours=8, minutes=1))
    app.state.sync_tick()
    assert runs == [T0 + timedelta(hours=8, minutes=1)]
    clock.append(T0 + timedelta(hours=8, minutes=2))
    app.state.sync_tick()
    assert len(runs) == 1


def test_a_box_started_long_after_its_last_sync_syncs_on_its_first_tick(ticking):
    app, clock, runs = ticking
    clock.append(T0 + timedelta(days=3))
    app.state.sync_tick()
    assert runs == [T0 + timedelta(days=3)]


def test_a_failed_sync_waits_a_full_interval(ticking):
    app, clock, runs = ticking

    def failing():
        runs.append(clock[-1])
        raise RuntimeError("bank down")
    app.state.sync_job = failing
    clock.append(T0 + timedelta(hours=7))
    with pytest.raises(RuntimeError):
        app.state.sync_tick()
    clock.append(T0 + timedelta(hours=7, minutes=1))
    app.state.sync_tick()
    assert runs == [T0 + timedelta(hours=7)]


def test_last_synced_is_the_newest_link_across_books_and_none_without_one(books, ddb, ours):
    assert last_synced(books) is None
    alex = create_book(books, ddb, name="Alex", kind="parent", owner_labels=["Alex"])
    _link(books, alex, None)
    assert last_synced(books) is None    # linked, never synced
    _link(books, ours, T0)
    sam = create_book(books, ddb, name="Sam", kind="parent", owner_labels=["Sam"])
    _link(books, sam, T0 + timedelta(hours=2))
    assert last_synced(books) == T0 + timedelta(hours=2)
    books.unavailable[sam.id] = "broken"
    assert last_synced(books) == T0     # an unavailable book is skipped
