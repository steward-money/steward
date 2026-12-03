"""The routes of a restore on a new computer (simple install 3c, Task 1; claim S26): /api/setup/restore answers only on
the computer Steward runs on, only with a working setup link and only while no account exists; tries are limited per
address on a door of their own; the key is taken only from the body, and no answer carries it.

The clients speak plain http, as the browser on that computer does at http://localhost:8420, and at the names a phone
or another computer reaches Steward at (tests/test_spare_key.py's AWAY)."""
from datetime import timedelta

import pytest
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from steward import clock
from steward.api.first_run import passes
from steward.api import spare_key
from steward.api.setup_restore import NOT_HERE
from steward.app import create_app
from steward.auth import setup_link
from steward.auth.ratelimit import WINDOW, RateLimiter
from steward.auth.spare_key import file_text, groups
from steward.services import new_pc_restore as npr
from steward.services.new_pc_restore import WORDS, finish, pending
from steward.settings import Settings
from tests.factories import make_person
from tests.new_pc_fixtures import (  # noqa: F401  (fixtures)
    DAY, OTHER, STAMP, old_install, old_key, pointed, restore_from, usernames,
)

AWAY = ("steward.tail1234.ts.net", "192.168.1.20", "nas.lan")
SHOWN = "C:\\Users\\alex\\Documents\\Steward backups"


@pytest.fixture(autouse=True)
def other_names(monkeypatch):
    monkeypatch.setenv("STEWARD_ALLOWED_HOSTS", ",".join(AWAY))


@pytest.fixture
def restarts():
    return []


@pytest.fixture
def fresh(pointed, books) -> Settings:
    return pointed


@pytest.fixture
def app(fresh, books, old_install, restarts):
    a = create_app(fresh, books)
    a.state.restart = lambda: restarts.append(1)
    return a


@pytest.fixture
def local(app):
    return TestClient(app, base_url="http://localhost")


@pytest.fixture
def away(app):
    return TestClient(app, base_url=f"http://{AWAY[0]}")


@pytest.fixture
def link(books):
    with Session(books.directory) as ddb:
        return setup_link.issue(ddb, clock.now())


def test_restoring_needs_the_setup_link_this_computer_and_no_account(local, away, link, books, old_key, app):
    good = {"token": link, "key": old_key}
    gone = {"error": setup_link.LINK_GONE}
    for body in ({"key": old_key}, {"token": "nope", "key": old_key}, {"token": 5, "key": old_key}):
        for path in ("/api/setup/restore", "/api/setup/restore/look"):
            r = local.post(path, json=body)
            assert (r.status_code, r.json()) == (400, gone), (path, body)
    for host in AWAY:
        c = TestClient(app, base_url=f"http://{host}")
        for path in ("/api/setup/restore", "/api/setup/restore/look"):
            r = c.post(path, json=good)
            assert (r.status_code, r.json()) == (403, {"error": NOT_HERE})
        assert c.get("/api/setup/restore").status_code == 403
    for header in ("X-Forwarded-For", "Forwarded", "X-Real-IP", "Tailscale-User-Login"):
        r = local.post("/api/setup/restore", json=good, headers={header: "100.101.102.103"})
        assert (r.status_code, r.json()) == (403, {"error": NOT_HERE})
    with Session(books.directory) as ddb:
        newer = setup_link.issue(ddb, clock.now())          # the first link is closed: used
    r = local.post("/api/setup/restore", json=good)
    assert (r.status_code, r.json()) == (400, gone)
    with Session(books.directory) as ddb:
        make_person(ddb, "alex")
    for path in ("/api/setup/restore", "/api/setup/restore/look"):
        r = local.post(path, json={"token": newer, "key": old_key})
        assert (r.status_code, r.json()) == (409, {"error": setup_link.ALREADY})
    assert not pending(app.state.settings)


def test_the_restore_route_says_where_to_restore_in_its_own_words():
    assert NOT_HERE == "Restore on the computer Steward runs on, at http://localhost:8420."
    assert NOT_HERE != spare_key.NOT_HERE and "Save" not in NOT_HERE


def test_away_from_this_computer_it_is_refused_before_anything_is_read(away, link, old_key, monkeypatch):
    monkeypatch.setattr(setup_link, "check", lambda *a, **k: pytest.fail("the link was checked"))
    monkeypatch.setattr(npr, "arm", lambda *a, **k: pytest.fail("the key was read"))
    monkeypatch.setattr(npr, "runs", lambda *a, **k: pytest.fail("the folder was read"))
    for _ in range(12):                 # more than the limit's 10: none of them counts
        for path in ("/api/setup/restore", "/api/setup/restore/look"):
            r = away.post(path, json={"token": link, "key": old_key})
            assert (r.status_code, r.json()) == (403, {"error": NOT_HERE})
        r = away.post("/api/setup/restore", content=b"{not json", headers={"content-type": "application/json"})
        assert r.status_code == 403


def test_a_good_key_answers_202_and_asks_for_a_restart_once(local, link, old_key, restarts, app):
    r = local.post("/api/setup/restore", json={"token": link, "key": file_text(old_key, DAY)})
    assert (r.status_code, r.json()) == (202, {"restoring": True, "stamp": STAMP})
    assert r.headers["cache-control"] == "no-store"
    assert restarts == [1] and pending(app.state.settings)
    r = local.post("/api/setup/restore", json={"token": link, "key": " ".join(groups(old_key)), "stamp": STAMP})
    assert r.status_code == 202 and restarts == [1, 1]          # pressed twice: one pending restore, re-armed


def test_a_wrong_key_says_so_and_asks_for_no_restart(local, link, restarts, app):
    for key, code in ((OTHER, "wrong_key"), ("not a key", "bad_key"), (None, "bad_key"), (["ab12"], "bad_key")):
        r = local.post("/api/setup/restore", json={"token": link, "key": key})
        assert (r.status_code, r.json()) == (422, {"error": WORDS[code], "code": code})
    r = local.post("/api/setup/restore", json={"token": link, "key": OTHER, "stamp": "20261101-000000"})
    assert r.json()["code"] == "no_copy"
    assert restarts == [] and not pending(app.state.settings)


def test_look_lists_the_runs_and_the_folder_as_the_person_knows_it(local, link, fresh, books, old_install, restore_from):
    r = local.post("/api/setup/restore/look", json={"token": link})
    assert r.status_code == 200
    assert r.json()["folder"] == str(restore_from)
    assert [x["stamp"] for x in r.json()["runs"]] == [STAMP]
    assert set(r.json()["runs"][0]) == {"stamp", "made_at", "files"} and r.json()["runs"][0]["files"] == 3
    shown = create_app(fresh.model_copy(update={"restore_from_shown": SHOWN}), books)
    r = TestClient(shown, base_url="http://localhost").post("/api/setup/restore/look", json={"token": link})
    assert r.json()["folder"] == SHOWN
    unset = create_app(fresh.model_copy(update={"restore_from": None}), books)
    r = TestClient(unset, base_url="http://localhost").post("/api/setup/restore/look", json={"token": link})
    assert r.json() == {"folder": None, "runs": []}


def test_ten_tries_then_a_wait_and_the_account_form_keeps_its_own(local, link, fake_clock):
    for i in range(10):
        path = "/api/setup/restore/look" if i % 2 else "/api/setup/restore"
        assert local.post(path, json={"token": link, "key": OTHER}).status_code in (200, 422)
    r = local.post("/api/setup/restore", json={"token": link, "key": OTHER})
    assert r.status_code == 429 and "Retry-After" in r.headers
    assert local.post("/api/setup/restore/look", json={"token": link}).status_code == 429
    assert local.post("/api/setup/check", json={"token": link}).status_code == 200     # the account form's own door
    fake_clock.advance(WINDOW + timedelta(seconds=1))
    assert local.post("/api/setup/restore", json={"token": link, "key": OTHER}).status_code == 422


def test_the_key_is_taken_only_from_the_body(local, link, old_key, restarts, app):
    r = local.post(f"/api/setup/restore?key={old_key}", json={"token": link})
    assert r.json()["code"] == "bad_key"
    r = local.post("/api/setup/restore", json={"token": link}, headers={"key": old_key, "x-key": old_key})
    assert r.json()["code"] == "bad_key"
    r = local.post("/api/setup/restore", data={"token": link, "key": old_key})
    assert r.status_code == 415
    assert local.post(f"/api/setup/restore/{old_key}", json={"token": link}).status_code in (404, 405)
    r = local.get(f"/api/setup/restore?key={old_key}&token={link}")
    assert r.status_code == 200 and r.json()["state"] == "none"
    assert restarts == [] and not pending(app.state.settings)


def test_no_answer_carries_the_key(local, link, old_key, app):
    spaced = " ".join(groups(old_key))
    bodies = [{"json": {"token": link, "key": OTHER}}, {"json": {"token": link, "key": old_key * 80}},
              {"content": b"{not json " + old_key.encode(), "headers": {"content-type": "application/json"}},
              {"json": [old_key]}, {"json": {"token": link, "key": old_key[:-1]}},
              {"json": {"token": old_key, "key": old_key}}, {"json": {"token": link, "key": old_key}}]
    for kw in bodies:
        app.state.rate_limits = RateLimiter()           # each body gets its answers, not the limit's
        for r in (local.post("/api/setup/restore", **kw), local.post("/api/setup/restore/look", **kw),
                  local.get("/api/setup/restore")):
            for k in (old_key, spaced, OTHER, " ".join(groups(OTHER))):
                assert k not in r.text and k.upper() not in r.text
            assert all(old_key not in v for v in r.headers.values())


def test_status_says_waiting_then_done(local, link, old_key, books, app):
    assert local.get("/api/setup/restore").json() == {"state": "none", "refused": None, "stamp": None, "without": None}
    assert local.post("/api/setup/restore", json={"token": link, "key": old_key}).status_code == 202
    assert local.get("/api/setup/restore").json() == {"state": "waiting", "refused": None, "stamp": STAMP, "without": None}
    books.dispose()                     # Steward stops; the next start finishes the restore
    assert finish(app.state.settings, clock.now(), has_people=lambda: False) == "done"
    assert local.get("/api/setup/restore").json() == {"state": "done", "refused": None, "stamp": STAMP, "without": 0}
    assert usernames(app.state.settings) == ["alex"]


def test_the_first_run_gate_lets_the_restore_routes_through_and_nothing_else_new(settings, books, link):
    app = create_app(settings, books, first_run_gate=True)
    c = TestClient(app, base_url="http://localhost")
    assert c.get("/api/setup/restore").status_code == 200
    assert c.post("/api/setup/restore/look", json={"token": link}).json() == {"folder": None, "runs": []}
    assert c.post("/api/setup/restore", json={"token": link, "key": OTHER}).json()["code"] == "no_folder"
    assert c.get("/api/auth/me").status_code == 503
    for method, path in (("GET", "/api/setup/restore"), ("POST", "/api/setup/restore"),
                         ("POST", "/api/setup/restore/look")):
        assert passes(method, path)
    setup_routes = {(m, rc.path) for rc in iter_route_contexts(app.routes) if isinstance(rc.original_route, APIRoute)
                    and rc.path.startswith("/api/setup") for m in rc.methods}
    assert setup_routes == {("POST", "/api/setup"), ("POST", "/api/setup/check"), ("GET", "/api/setup/restore"),
                            ("POST", "/api/setup/restore"), ("POST", "/api/setup/restore/look")}
