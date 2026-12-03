"""Simple install spec 8.3 and claim S18: the spare key (a copy of steward.key) is shown only on the computer Steward
runs on, only to a manager of the household book, and only after their password and a confirm, each time. No log or
other answer carries it.

The clients here speak plain http, as the browser on that computer does at http://localhost:8420. The session cookie is
Secure, which a browser on localhost sends back over http and httpx doesn't, so signed_in puts it back by hand."""
import logging
import re
from pathlib import Path
from datetime import date, datetime, timedelta

import pytest
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from steward.api.spare_key import CONFIRM, NOT_HERE
from steward.auth.ratelimit import WINDOW
from steward.auth.spare_key import FILE_NAME, SHOWN_AT, file_text, groups
from steward.books.sample import make_sample
from steward.books.service import create_book
from steward.db.directory_models import DirectoryBase, DirectoryMeta
from steward.deps import INSTALL_ONLY
from tests.factories import make_person

WEB_COPY = Path(__file__).resolve().parents[1] / "web/src/screens/sparekey/copy.ts"
PW = "pw-one-two-3"
OK = {"password": PW, "confirm": True}
AWAY = ("steward.tail1234.ts.net", "192.168.1.20", "nas.lan")


@pytest.fixture(autouse=True)
def other_names(monkeypatch):
    """The names a phone or another computer reaches Steward at; the API answers there (STEWARD_ALLOWED_HOSTS)."""
    monkeypatch.setenv("STEWARD_ALLOWED_HOSTS", ",".join(AWAY))


@pytest.fixture
def people(client, books, ddb, ours):
    """alex manages the household and kit views it; robin manages only a parent book."""
    mom = create_book(books, ddb, name="Mom", kind="parent", owner_labels=["Lee"])
    make_person(ddb, "alex", [(ours.id, "manager")])
    make_person(ddb, "kit", [(ours.id, "viewer")])
    make_person(ddb, "robin", [(mom.id, "manager")])
    return client


def signed_in(app, host: str, username: str) -> TestClient:
    c = TestClient(app, base_url=f"http://{host}")
    r = c.post("/api/auth/login", json={"username": username, "password": PW})
    assert r.status_code == 200, r.text
    kept = dict(c.cookies.items())
    c.cookies.clear()
    for name, value in kept.items():
        c.cookies.set(name, value)     # without Secure, so httpx sends them over http as a browser on localhost does
    return c


@pytest.fixture
def key(app):
    return app.state.books.master


@pytest.fixture
def manager(app, people):
    return signed_in(app, "localhost", "alex")


@pytest.fixture
def viewer(app, people):
    return signed_in(app, "localhost", "kit")


@pytest.fixture
def manager_at(app, people):
    return lambda host: signed_in(app, host, "alex")


@pytest.fixture
def sample_only_manager(app, people, books, ddb, fake_clock):
    """sam manages only their own Sample book, a household book made up for trying Steward out."""
    sam = make_person(ddb, "sam")
    t = fake_clock.now()
    make_sample(books, ddb, sam.id, t.date(), t)
    return signed_in(app, "localhost", "sam")


@pytest.fixture
def parent_only_manager(app, people):
    return signed_in(app, "localhost", "robin")


def every_get_route_without_parameters(app) -> list[str]:
    """Each GET route under /api/ with no path parameter, and each one whose only parameter is the book's slug, filled
    with the household's."""
    found = []
    for rc in iter_route_contexts(app.routes):
        route = rc.original_route
        if not isinstance(route, APIRoute) or "GET" not in rc.methods or not rc.path.startswith("/api/"):
            continue
        params = re.findall(r"\{[^}]+\}", rc.path)
        if set(params) <= {"{slug}"}:
            found.append(rc.path.replace("{slug}", "ours"))
    return sorted(set(found))


def test_the_key_needs_this_machine_a_household_manager_the_password_and_a_confirm_each_time(manager, viewer, key):
    assert viewer.post("/api/spare-key", json=OK).status_code == 404
    unconfirmed = manager.post("/api/spare-key", json={"password": PW})
    assert (unconfirmed.status_code, unconfirmed.json()) == (422, {"error": CONFIRM})
    assert manager.post("/api/spare-key", json={**OK, "confirm": "yes"}).status_code == 422
    wrong = manager.post("/api/spare-key", json={**OK, "password": "wrong-wrong-1"})
    assert wrong.status_code == 403 and wrong.json()["field"] == "password"
    first = manager.post("/api/spare-key", json=OK)
    assert first.status_code == 200 and "".join(first.json()["groups"]) == key
    assert first.headers["cache-control"] == "no-store"
    assert first.json()["file_name"] == FILE_NAME == "steward-spare-key.txt"
    assert re.sub(r"[^0-9a-f]", "", first.json()["file_text"].split("\n\n")[1]) == key
    again = manager.post("/api/spare-key", json={"confirm": True})     # the next time asks again
    assert again.status_code in (403, 422) and again.json()["field"] == "password"
    assert key not in again.text


@pytest.mark.parametrize("host", AWAY)
def test_away_from_this_machine_it_is_refused_before_the_password(manager_at, manager, host):
    away = manager_at(host)
    r = away.post("/api/spare-key", json=OK)
    assert (r.status_code, r.json()) == (403, {"error": NOT_HERE})
    for _ in range(7):                  # more than the limit's 5 and the lockout's 5: none of them counts
        r = away.post("/api/spare-key", json={**OK, "password": "wrong-wrong-1"})
        assert (r.status_code, r.json()) == (403, {"error": NOT_HERE})
    assert manager.post("/api/spare-key", json=OK).status_code == 200


@pytest.mark.parametrize("header", ["X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded",
                                    "X-Real-IP", "Tailscale-User-Login"])
def test_a_proxied_request_is_never_local_whatever_its_host(manager, header):
    r = manager.post("/api/spare-key", json=OK, headers={header: "100.101.102.103", "Host": "localhost"})
    assert r.status_code == 403 and r.json()["error"] == NOT_HERE
    # project 5: the session this computer made, under its plain cookie name, signs no one in through a proxy
    assert manager.get("/api/spare-key", headers={header: "100.101.102.103"}).status_code == 401


def test_not_here_comes_before_the_sign_in(app, people):
    anyone = TestClient(app, base_url="http://steward.tail1234.ts.net")
    r = anyone.post("/api/spare-key", json=OK)
    assert (r.status_code, r.json()) == (403, {"error": NOT_HERE})
    assert TestClient(app, base_url="http://localhost").post("/api/spare-key", json=OK).status_code == 401


def test_only_a_manager_of_the_household_book_gets_the_key(sample_only_manager, parent_only_manager, viewer):
    for who in (sample_only_manager, parent_only_manager, viewer):
        for r in (who.post("/api/spare-key", json=OK), who.get("/api/spare-key")):
            assert (r.status_code, r.json()) == (404, {"error": INSTALL_ONLY})


def test_status_says_not_here_away_from_this_machine(manager, manager_at):
    assert manager.get("/api/spare-key").json() == {"can_save": True, "here": True, "shown_at": None}
    assert manager_at("steward.tail1234.ts.net").get("/api/spare-key").json() == {
        "can_save": False, "here": False, "shown_at": None}
    shown = manager.post("/api/spare-key", json=OK).json()["shown_at"]
    assert manager.get("/api/spare-key").json()["shown_at"] == shown


def test_the_record_says_when_never_the_key(manager, books, key):
    shown = manager.post("/api/spare-key", json=OK).json()["shown_at"]
    with Session(books.directory) as s:
        row = s.get(DirectoryMeta, SHOWN_AT)
        assert datetime.fromisoformat(row.value) == datetime.fromisoformat(shown)
        for table in DirectoryBase.metadata.sorted_tables:
            for values in s.execute(select(table)):
                text = repr(tuple(values)).lower()
                assert key not in text and " ".join(groups(key)) not in text, table.name


def test_five_tries_then_a_wait(manager, fake_clock):
    for _ in range(5):
        assert manager.post("/api/spare-key", json=OK).status_code == 200
    r = manager.post("/api/spare-key", json=OK)
    assert r.status_code == 429 and "Retry-After" in r.headers
    fake_clock.advance(WINDOW + timedelta(seconds=1))
    assert manager.post("/api/spare-key", json=OK).status_code == 200


def test_the_file_and_the_groups_give_back_the_key_exactly():
    key = 4 * "0123456789abcdef"            # the count first, so the export's secret scan reads no key here
    assert groups(key) == ["0123", "4567", "89ab", "cdef"] * 4
    assert groups(key.upper()) == groups(key)
    assert file_text(key, date(2026, 11, 2)) == (
        "Steward spare key\n"
        "Saved November 2, 2026\n"
        "\n"
        "0123 4567 89ab cdef\n0123 4567 89ab cdef\n0123 4567 89ab cdef\n0123 4567 89ab cdef\n"
        "\n"
        "A copy of Steward's encryption key. With a backup, it opens your books\n"
        "if the computer Steward runs on is ever lost. Keep it away from that computer.\n")
    text = file_text("ab" * 32, date(2026, 11, 22))
    assert re.sub(r"[^0-9a-f]", "", text.split("\n\n")[1]) == "ab" * 32


def test_no_log_and_no_other_answer_carries_the_key(manager, caplog, app, key):
    with caplog.at_level(logging.DEBUG):
        assert manager.post("/api/spare-key", json=OK).status_code == 200
    assert key not in caplog.text and groups(key)[0] + " " + groups(key)[1] not in caplog.text
    paths = every_get_route_without_parameters(app)
    assert "/api/spare-key" in paths and "/api/b/ours/home" in paths
    manager_ = TestClient(app, base_url="http://localhost", raise_server_exceptions=False, cookies=manager.cookies)
    for path in paths:
        text = manager_.get(path).text.lower()
        assert key not in text and " ".join(groups(key)) not in text, path


def test_the_web_copy_says_the_servers_words_for_not_here():
    assert f"'{NOT_HERE}'" in WEB_COPY.read_text()
