"""Simple install project 5, decision 1: with phone access on, STEWARD_BASE_URL is the tailnet name, while the PC
still opens Steward at http://localhost. A request from this computer (one loopback Host, no proxy's headers) gets
the plain cookie names; any other gets the base URL's names. A cookie made at one address signs no one in at the
other."""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from hypothesis import given, settings as hsettings, strategies as st
from starlette.requests import Request

from steward.api.local import FORWARDING, on_this_machine
from steward.app import create_app
from steward.auth.cookies import device_name_for, session_name_for
from steward.auth.users import create_user
from steward.settings import Settings

TAILNET = "https://steward.tail1234.ts.net"
FORWARDED = {"X-Forwarded-For": "100.64.0.7", "Tailscale-User-Login": "alex@example.com"}
PLAIN_HERE = {"localhost", "localhost:8420", "127.0.0.1", "[::1]:8420", "localhost."}


@pytest.fixture
def tailnet_app(settings, books, monkeypatch):
    monkeypatch.setenv("STEWARD_BASE_URL", TAILNET)
    return create_app(Settings(_env_file=None), books)


def _clients(app):
    return {"localhost": TestClient(app, base_url="http://localhost:8420"),
            "tailnet": TestClient(app, base_url=TAILNET, headers=FORWARDED),
            "forwarded_localhost": TestClient(app, base_url="http://localhost:8420",
                                              headers={"X-Forwarded-For": "100.64.0.7"})}


def login(c, username):
    r = c.post("/api/auth/login", json={"username": username, "password": "pw-one-two-3"})
    assert r.status_code == 200, r.text
    return r


def set_cookie_names(r) -> set[str]:
    return {v.split("=", 1)[0] for k, v in r.headers.multi_items() if k == "set-cookie"}


def session_cookie(r) -> tuple[str, str]:
    """The session cookie the answer set, as (name, value)."""
    name, value = next(v.split(";")[0].split("=", 1) for k, v in r.headers.multi_items()
                       if k == "set-cookie" and "steward_session=" in v and "max-age=0" not in v.lower())
    return name, value


def me(c, name, token):
    """GET /api/auth/me carrying one cookie by hand: a browser sends a Secure cookie back to http://localhost, httpx
    doesn't, so the jar can't carry it here."""
    c.cookies.clear()
    return c.get("/api/auth/me", headers={"cookie": f"{name}={token}"})


def test_the_pc_signs_in_at_localhost_while_the_address_is_the_tailnet(tailnet_app, ddb):
    create_user(ddb, "alex", "alex@x.com", "Alex", "pw-one-two-3")
    c = TestClient(tailnet_app, base_url="http://localhost:8420")
    r = login(c, "alex")
    assert set_cookie_names(r) == {"steward_session", "steward_device"}
    assert me(c, *session_cookie(r)).status_code == 200


def test_the_tailnet_keeps_the_host_prefixed_names(tailnet_app, ddb):
    create_user(ddb, "alex", "alex@x.com", "Alex", "pw-one-two-3")
    c = TestClient(tailnet_app, base_url=TAILNET, headers=FORWARDED)
    r = login(c, "alex")
    assert set_cookie_names(r) == {"__Host-steward_session", "__Host-steward_device"}
    assert c.get("/api/auth/me").status_code == 200


@pytest.mark.parametrize("made_at, used_at", [("localhost", "tailnet"), ("tailnet", "localhost"),
                                              ("localhost", "forwarded_localhost")])
def test_a_session_signs_in_only_where_it_was_made(tailnet_app, ddb, made_at, used_at):
    create_user(ddb, "alex", "alex@x.com", "Alex", "pw-one-two-3")
    clients = _clients(tailnet_app)
    cookie = session_cookie(login(clients[made_at], "alex"))
    assert me(clients[made_at], *cookie).status_code == 200
    assert me(clients[used_at], *cookie).status_code == 401       # the cookie, name and all, carried across


def request_with(hosts: list[str], forwarded: set[str]) -> Request:
    headers = [(b"host", h.encode()) for h in hosts] + [(n.encode(), b"x") for n in sorted(forwarded)]
    app = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(base_url=TAILNET)))
    return Request({"type": "http", "method": "GET", "path": "/api/auth/me", "headers": headers, "app": app})


@hsettings(max_examples=300)
@given(hosts=st.lists(st.sampled_from(["localhost", "localhost:8420", "127.0.0.1", "[::1]:8420", "localhost.",
                                        "steward.tail1234.ts.net", "127.0.0.1.nip.io", "evil.example"]),
                      min_size=0, max_size=2),
       forwarded=st.sets(st.sampled_from([n.decode() for n in FORWARDING])))
def test_the_cookie_name_follows_where_the_request_came_from(hosts, forwarded):
    req = request_with(hosts, forwarded)
    plain = len(hosts) == 1 and hosts[0] in PLAIN_HERE and not forwarded
    assert (session_name_for(req) == "steward_session") == on_this_machine(req) == plain
    assert session_name_for(req) == ("steward_session" if plain else "__Host-steward_session")
    assert device_name_for(req) == ("steward_device" if plain else "__Host-steward_device")
