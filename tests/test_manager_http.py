"""The manager's HTTP boundary (simple install 3a): it holds the Docker socket, so it answers only at this computer's
own address, only with the token it printed, and only from its own page. Docker is the fake in tests/manager_fakes.py;
nothing here reaches a real daemon."""
import ast
import asyncio
import logging
import re
import threading
from dataclasses import replace
from datetime import datetime, timezone
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st

from steward_manager import server
from steward_manager.engine import Engine
from steward_manager.http_guard import LOOPBACK, TOKEN_HEADER, host_ok, origin_ok, token_ok
from steward_manager.registry import Registry
from steward_manager.server import PORT, Deps, create_app, start_lines
from tests.manager_fakes import FakeUvicorn as Uvicorn
from tests.manager_fakes import fake_verify
from tests.waiting import wait_until

TOKEN = "t" * 43
HTML = b"<!doctype html><title>Steward setup</title>"
JS = b"console.log('setup')"
CSP = ("default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'")
EVERY = {"content-security-policy": CSP, "x-frame-options": "DENY", "referrer-policy": "no-referrer",
         "x-content-type-options": "nosniff"}
SAME_ORIGIN = {TOKEN_HEADER: TOKEN, "Origin": "http://127.0.0.1:8425"}


@pytest.fixture
def dist(tmp_path):
    """A built setup window: manager.html and one asset, with a file beside the build that must never be served."""
    d = tmp_path / "dist-manager"
    (d / "assets").mkdir(parents=True)
    (d / "manager.html").write_bytes(HTML)
    (d / "assets" / "manager-abc123.js").write_bytes(JS)
    (d / ".env").write_text("SECRET=1\n")
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    return d


@pytest.fixture
def deps(tmp_path, dist, fake_docker, fake_compose, fake_registry):
    return Deps(engine=Engine(transport=fake_docker.transport), compose=fake_compose,
                registry=Registry(transport=fake_registry.transport), verify=fake_verify(True),
                state_dir=tmp_path / "state", shipped_dir=tmp_path / "shipped", dist_dir=dist, token=TOKEN,
                release_tag="v0.2.0", now=lambda: datetime(2026, 11, 25, tzinfo=timezone.utc))


@pytest.fixture
def client(deps):
    """client(host=...) -> a TestClient on the manager's app, sending that Host by default."""
    def make(host: str = "127.0.0.1:8425", app=None) -> TestClient:
        return TestClient(app or create_app(deps), base_url=f"http://{host}", raise_server_exceptions=False)
    return make


# Host

@pytest.mark.parametrize("host", ["evil.example", "localhost.evil.example", "127.0.0.1.nip.io", "192.168.1.20:8425",
                                  "steward-manager:8425", "", "127.0.0.1:8425, evil.example"])
@pytest.mark.parametrize("path", ["/", "/api/state"])
def test_a_request_from_anywhere_but_this_computers_address_is_refused(host, path, client, fake_docker):
    r = client().get(path, headers={"Host": host, TOKEN_HEADER: TOKEN})
    assert r.status_code == 400 and fake_docker.paths == []
    assert r.json() == {"error": "Open Steward's setup at the address it printed."}


@pytest.mark.parametrize("host", ["127.0.0.1:8425", "localhost:8425", "[::1]:8425", "127.0.0.1", "localhost:8445"])
def test_this_computers_own_names_are_answered(host, client):
    r = client(host).get("/api/state", headers={TOKEN_HEADER: TOKEN})
    assert r.status_code == 200


def test_two_host_headers_are_refused(client, fake_docker):
    r = client().get("/api/state", headers=[("Host", "127.0.0.1:8425"), ("Host", "127.0.0.1:8425"),
                                            (TOKEN_HEADER, TOKEN)])
    assert r.status_code == 400 and fake_docker.paths == []


@pytest.mark.parametrize("host", ["127.0.0.1:", "127.0.0.1:84a5", "127.0.0.1:123456", "LOCALHOST", "::1",
                                  "[::1]:", "127.0.0.1:\u0668\u0664\u0662\u0665", "127.0.0.1 ", " 127.0.0.1", "127.0.0.1:8425/", "127.0.0.1\t"])
def test_a_loopback_name_written_any_other_way_is_refused(host):
    assert not host_ok([host])


@given(st.sampled_from(sorted(LOOPBACK)),
       st.one_of(st.text(), st.text(alphabet=st.characters(categories=["Nd"]), min_size=1).map(lambda d: ":" + d)))
def test_a_loopback_name_takes_nothing_after_it_but_a_port(name, tail):
    assert host_ok([name + tail]) == (tail == "" or re.fullmatch(r":[0-9]{1,5}", tail, re.ASCII) is not None)


def test_no_host_header_is_refused():
    assert not host_ok([])


# Token

@pytest.mark.parametrize("given", [None, "", "wrong", TOKEN[:-1], TOKEN + "t", TOKEN.upper()])
def test_the_api_needs_the_token(given, client, fake_docker):
    r = client().get("/api/state", headers={TOKEN_HEADER: given} if given is not None else {})
    assert r.status_code == 401 and fake_docker.paths == []
    assert client().get("/api/state", headers={TOKEN_HEADER: TOKEN}).status_code == 200


def test_the_token_sent_twice_is_refused(client, fake_docker):
    r = client().get("/api/state", headers=[(TOKEN_HEADER, TOKEN), (TOKEN_HEADER, TOKEN)])
    assert r.status_code == 401 and fake_docker.paths == []


def test_an_empty_expected_token_matches_nothing():
    assert not token_ok("", "") and not token_ok(None, "") and not token_ok("x", "")
    assert token_ok(TOKEN, TOKEN) and not token_ok("é", TOKEN)


@pytest.mark.parametrize("path", ["/api", "/api/", "/api/nothing-here", "/api/state/"])
def test_every_api_path_needs_the_token_even_where_nothing_answers(path, client):
    assert client().get(path).status_code == 401


def test_the_token_is_checked_before_the_origin(client):
    r = client().post("/api/start", headers={"Origin": "http://evil.example"})
    assert r.status_code == 401


RESTORE_FROM_ROUTES = [("GET", "/api/restore-from"), ("PUT", "/api/restore-from"), ("POST", "/api/restore-from/link")]


@pytest.mark.parametrize(("method", "path"), RESTORE_FROM_ROUTES)
def test_the_restore_folder_routes_need_the_token(method, path, client, fake_docker):
    r = client().request(method, path, json={"path": "/home/alex/Old backups"})
    assert r.status_code == 401 and fake_docker.paths == []


@pytest.mark.parametrize(("method", "path"), [r for r in RESTORE_FROM_ROUTES if r[0] != "GET"])
@pytest.mark.parametrize("origin", ["http://evil.example", "null", None])
def test_a_cross_origin_or_originless_restore_folder_write_is_refused(method, path, origin, client, fake_docker):
    r = client().request(method, path, json={"path": "/home/alex/Old backups"},
                         headers={TOKEN_HEADER: TOKEN, **({"Origin": origin} if origin else {})})
    assert r.status_code == 403 and fake_docker.paths == []


# Origin

@pytest.mark.parametrize("origin", ["http://evil.example", "null", "http://localhost:9999", None])
def test_a_cross_origin_or_originless_write_is_refused(origin, client, fake_compose):
    r = client().post("/api/start", headers={TOKEN_HEADER: TOKEN, **({"Origin": origin} if origin else {})})
    assert r.status_code == 403 and fake_compose.calls == []


@pytest.mark.parametrize("origin", ["http://evil.example", "null", "https://127.0.0.1:8425", "http://localhost:8425"])
def test_a_read_from_another_origin_is_refused(origin, client, fake_docker):
    r = client().get("/api/state", headers={TOKEN_HEADER: TOKEN, "Origin": origin})
    assert r.status_code == 403 and fake_docker.paths == []


@pytest.mark.parametrize("origin", ["http://evil.example", None])
def test_a_write_off_the_api_is_held_to_the_origin_too(origin, client):
    r = client().post("/", headers={"Origin": origin} if origin else {})
    assert r.status_code == 403


def test_two_origins_are_refused(client):
    r = client().post("/api/start", headers=[(TOKEN_HEADER, TOKEN), ("Origin", "http://127.0.0.1:8425"),
                                             ("Origin", "http://127.0.0.1:8425")])
    assert r.status_code == 403


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_only_a_read_may_come_with_no_origin(method):
    assert not origin_ok(None, "127.0.0.1:8425", method)
    assert origin_ok(None, "127.0.0.1:8425", "GET") and origin_ok(None, "127.0.0.1:8425", "HEAD")


@pytest.mark.parametrize("host", ["127.0.0.1:8425", "localhost:8425"])
def test_a_same_origin_write_passes(host, deps, client):
    app = create_app(deps)
    writes = []
    app.add_api_route("/api/probe", lambda: writes.append(1) or {}, methods=["POST"])
    r = client(host, app).post("/api/probe", headers={TOKEN_HEADER: TOKEN, "Origin": f"http://{host}"})
    assert r.status_code == 200 and writes == [1]


# Headers

def test_every_answer_carries_the_headers(deps, client):
    app = create_app(deps)

    def broken():
        raise RuntimeError("a bug")
    app.add_api_route("/api/broken", broken)
    c = client(app=app)
    answers = {
        "page": c.get("/"),
        "asset": c.get("/assets/manager-abc123.js"),
        "state": c.get("/api/state", headers={TOKEN_HEADER: TOKEN}),
        "wrong host": c.get("/", headers={"Host": "evil.example"}),
        "no token": c.get("/api/state"),
        "cross origin": c.post("/api/start", headers={TOKEN_HEADER: TOKEN, "Origin": "http://evil.example"}),
        "not found": c.get("/nothing-here"),
        "a bug": c.get("/api/broken", headers={TOKEN_HEADER: TOKEN}),
    }
    assert [r.status_code for r in answers.values()] == [200, 200, 200, 400, 401, 403, 404, 500]
    for what, r in answers.items():
        assert {k: r.headers.get(k) for k in EVERY} == EVERY, what
    for what in ("state", "no token", "cross origin", "a bug"):
        assert answers[what].headers["cache-control"] == "no-store", what
    assert "no-store" not in answers["page"].headers.get("cache-control", "")


# What is served

def raw_get(app, path: str) -> tuple[int, bytes]:
    """GET `path` exactly as written, the way uvicorn hands it on: an HTTP client would drop its dot segments first."""
    raw = path.encode()
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
             "path": unquote(path), "raw_path": raw, "query_string": b"", "root_path": "",
             "headers": [(b"host", b"127.0.0.1:8425")], "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8425)}
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent[0]["status"], b"".join(m.get("body", b"") for m in sent[1:])


def test_the_built_app_is_served(client):
    c = client()
    page = c.get("/")
    assert page.status_code == 200 and page.content == HTML and page.headers["content-type"].startswith("text/html")
    asset = c.get("/assets/manager-abc123.js")
    assert asset.status_code == 200 and asset.content == JS and "javascript" in asset.headers["content-type"]


@pytest.mark.parametrize("path", ["/assets/../../pyproject.toml", "/assets/%2e%2e/%2e%2e/pyproject.toml",
                                  "/assets/%2e%2e/manager.html", "/assets/..%2f..%2fpyproject.toml",
                                  "/manager.html/..", "/manager.html/%2e%2e", "/manager.html", "/etc/passwd",
                                  "/assets/%2fetc%2fpasswd", "/assets//etc/passwd", "/assets/", "/assets",
                                  "/.env", "/assets/../.env", "/assets/%2e%2e/.env", "/docs", "/openapi.json",
                                  "/redoc", "/assets/manager-abc123.js/"])
def test_only_the_built_app_is_served(path, deps):
    status, body = raw_get(create_app(deps), path)
    assert status == 404, body
    assert b"SECRET" not in body and b"[project]" not in body and b"root:" not in body


def test_a_link_out_of_the_assets_folder_is_not_followed(dist, client):
    (dist / "assets" / "out.toml").symlink_to(dist.parent / "pyproject.toml")
    assert client().get("/assets/out.toml").status_code == 404


def test_no_build_answers_not_found_rather_than_failing(deps, client, dist):
    (dist / "manager.html").unlink()
    assert client().get("/").status_code == 404


# /api/state

def test_state_says_the_release_and_whether_docker_answers(client, fake_docker):
    state = client().get("/api/state", headers={TOKEN_HEADER: TOKEN}).json()
    assert (state["tag"], state["docker"]) == ("v0.2.0", True)
    assert fake_docker.paths[0] == "/v1.44/info"          # the rest of the state is tests/test_manager_start.py's


def test_state_says_docker_doesnt_answer(client, fake_docker):
    fake_docker.fail_on("GET", "/info", 500, "Docker is starting")
    state = client().get("/api/state", headers={TOKEN_HEADER: TOKEN}).json()
    assert (state["tag"], state["docker"]) == ("v0.2.0", False)


def test_state_with_no_release_tag(deps, client):
    deps.release_tag = None
    assert client().get("/api/state", headers={TOKEN_HEADER: TOKEN}).json()["tag"] is None


# Starting

@pytest.fixture
def no_real_docker(monkeypatch, fake_docker, fake_registry):
    """serve() on the fakes: its Engine and Registry never reach a real daemon or ghcr.io."""
    monkeypatch.setattr(server, "Engine", lambda: Engine(transport=fake_docker.transport))
    monkeypatch.setattr(server, "Registry", lambda: Registry(transport=fake_registry.transport))


def test_the_listen_address_defaults_to_this_computer(monkeypatch, no_real_docker):
    monkeypatch.delenv("STEWARD_MANAGER_LISTEN", raising=False)
    run = Uvicorn()
    monkeypatch.setattr(server.uvicorn, "Server", run)
    server.serve()
    [(_, kw)] = run.calls
    assert kw == {"host": "127.0.0.1", "port": PORT, "access_log": False, "log_config": None}
    assert PORT == 8425


def test_the_listen_address_is_the_containers_only_when_its_dockerfile_says(monkeypatch, no_real_docker):
    monkeypatch.setenv("STEWARD_MANAGER_LISTEN", "0.0.0.0")
    run = Uvicorn()
    monkeypatch.setattr(server.uvicorn, "Server", run)
    server.serve()
    assert run.calls[0][1]["host"] == "0.0.0.0"


def test_the_start_lines():
    assert start_lines(TOKEN) == (
        "Steward's setup is running.\n"
        "Open this address in your browser:\n"
        "\n"
        f"    http://127.0.0.1:8425/#{TOKEN}\n"
        "\n"
        "You can close this terminal. Setup closes itself after 15 minutes with nothing going; Steward keeps running.\n"
        "To open setup again: in Docker Desktop, under Containers, press the play button beside steward-manager,\n"
        "then open the address in its Logs."
    )


def test_the_start_lines_say_how_to_open_it_again_and_carry_the_token_once():
    lines = start_lines(TOKEN)
    assert lines.count(TOKEN) == 1 and lines.count("http://") == 1
    assert "play button beside steward-manager" in lines and "Logs" in lines and "15 minutes" in lines
    assert server.ADDRESS_RE.search(lines)[1] == TOKEN
    assert server.ADDRESS_RE.search(lines.replace(TOKEN, TOKEN[:-1])) is None     # never half a token


def test_the_token_is_printed_once_and_never_logged(capsys, caplog, monkeypatch, no_real_docker):
    caplog.set_level(logging.DEBUG)
    answers = []

    def use(app):
        token = re.search(r"/#(\S+)", capsys.readouterr().out)[1]
        answers.append(token)
        c = TestClient(app, base_url="http://127.0.0.1:8425")
        answers.append(c.get("/api/state", headers={TOKEN_HEADER: token}).status_code)
        answers.append(c.get("/api/state", headers={TOKEN_HEADER: token + "x"}).status_code)
        answers.append(c.post("/api/start", headers={TOKEN_HEADER: token, "Origin": "http://evil.example"}).status_code)

    run = Uvicorn(then=use)
    monkeypatch.setattr(server.uvicorn, "Server", run)
    server.serve()
    token, *codes = answers
    assert codes == [200, 401, 403]
    assert len(token) == 43 and re.fullmatch(r"[A-Za-z0-9_-]+", token)
    out = capsys.readouterr()
    assert token not in out.out + out.err
    assert token not in caplog.text and all(token not in str(r.args) for r in caplog.records)


def test_the_start_lines_are_printed_once_before_serving(capsys, monkeypatch, no_real_docker):
    seen = []
    run = Uvicorn(then=lambda app: seen.append(capsys.readouterr().out))
    monkeypatch.setattr(server.uvicorn, "Server", run)
    server.serve()
    [printed] = seen
    assert printed.count("Steward's setup is running.") == 1 and printed.count("http://127.0.0.1:8425/#") == 1


def test_every_compose_serve_makes_turns_profiles_on_from_the_install_record(tmp_path, monkeypatch, no_real_docker):
    from steward_manager.project import Install, PhoneSetting, write_install
    made, apps = [], []

    class Recorded:
        def __init__(self, project_dir, *, profiles):
            made.append((project_dir, profiles))

    monkeypatch.setattr(server, "STATE", tmp_path)
    monkeypatch.setattr(server, "Compose", Recorded)
    monkeypatch.setattr(server.uvicorn, "Server", Uvicorn(then=apps.append))
    server.serve()
    apps[0].state.updater._deps.compose_at(tmp_path / "steward.next")
    [(here, profiles), (there, next_profiles)] = made
    assert (here, there) == (tmp_path / "steward", tmp_path / "steward.next")
    assert profiles() == next_profiles() == ()
    install = Install("v0.2.0", "sha256:" + "d" * 64, "2026-11-24T10:00:00Z", "2026-11-24T10:00:05Z")
    write_install(tmp_path, install)
    assert profiles() == next_profiles() == ()
    write_install(tmp_path, Install(**{**install.__dict__, "phone": PhoneSetting(None, "2026-11-25T09:30:00Z")}))
    assert profiles() == next_profiles() == ("tailscale",)       # read when compose runs, not when it was made


def test_each_start_has_its_own_token(capsys, monkeypatch, no_real_docker):
    monkeypatch.setattr(server.uvicorn, "Server", Uvicorn())
    server.serve()
    server.serve()
    tokens = re.findall(r"/#(\S+)", capsys.readouterr().out)
    assert len(tokens) == 2 and tokens[0] != tokens[1]


def test_python_dash_m_runs_the_server(monkeypatch):
    import runpy
    served = []
    monkeypatch.setattr(server, "serve", lambda: served.append(1))
    runpy.run_module("steward_manager", run_name="__main__")
    assert served == [1]


def test_state_says_whether_this_is_docker_desktop(client, fake_docker):
    assert client().get("/api/state", headers={TOKEN_HEADER: TOKEN}).json()["desktop"] is False
    fake_docker.info.update(OperatingSystem="Docker Desktop")
    assert client().get("/api/state", headers={TOKEN_HEADER: TOKEN}).json()["desktop"] is True
    fake_docker.fail_on("GET", "/info", 500, "Docker is starting")
    assert client().get("/api/state", headers={TOKEN_HEADER: TOKEN}).json()["desktop"] is False


# Project 8: the window closes itself, and only a request with its token keeps it open

class Spy:
    """An Idle that only records."""

    def __init__(self, seen: list) -> None:
        self.seen = seen

    def touch(self) -> None:
        self.seen.append("touch")


def test_a_request_without_the_token_never_keeps_the_window_open(deps):
    seen = []
    app = create_app(replace(deps, idle=Spy(seen)))
    c = TestClient(app, base_url="http://127.0.0.1:8425")
    c.get("/")
    c.get("/assets/manager-abc123.js")
    c.get("/api/busy")
    c.get("/api/busy", headers={TOKEN_HEADER: "x" * 43})
    c.get("/api/busy", headers=[(TOKEN_HEADER, deps.token), (TOKEN_HEADER, deps.token)])
    c.get("/api/busy", headers={TOKEN_HEADER: deps.token, "Host": "evil.example"})
    c.get("/", headers={TOKEN_HEADER: deps.token})                  # the page itself is no use of the window
    assert seen == []
    c.get("/api/busy", headers={TOKEN_HEADER: deps.token})
    assert seen == ["touch"]
    c.post("/api/start", headers={TOKEN_HEADER: deps.token, "Origin": "http://evil.example"})
    assert seen == ["touch", "touch"]           # counted once the Host and the token passed, before the Origin


# (method, path, headers) -> status, as 3a set them: Host, then the token for /api/, then the Origin.
GUARD_TABLE = [
    ("GET", "/", {}, 200),
    ("GET", "/", {"Host": "evil.example"}, 400),
    ("GET", "/", {"Origin": "http://evil.example"}, 403),
    ("POST", "/", {}, 403),
    ("GET", "/api/busy", {}, 401),
    ("GET", "/api/busy", {TOKEN_HEADER: "wrong"}, 401),
    ("GET", "/api/busy", {TOKEN_HEADER: TOKEN, "Host": "evil.example"}, 400),
    ("GET", "/api/busy", {TOKEN_HEADER: TOKEN}, 200),
    ("GET", "/api/busy", {TOKEN_HEADER: TOKEN, "Origin": "http://127.0.0.1:8425"}, 200),
    ("GET", "/api/busy", {TOKEN_HEADER: TOKEN, "Origin": "http://evil.example"}, 403),
    ("POST", "/api/stop", {TOKEN_HEADER: TOKEN}, 403),
    ("POST", "/api/stop", {"Origin": "http://127.0.0.1:8425"}, 401),
    ("POST", "/api/stop", SAME_ORIGIN, 202),
]


def test_the_guard_refuses_exactly_what_it_did_before(deps):
    """Counting use changes no answer: the table is the same with and without an Idle, and use is counted for exactly
    the rows whose Host and token passed on /api/."""
    seen = []
    for app in (create_app(deps), create_app(replace(deps, idle=Spy(seen)))):
        c = TestClient(app, base_url="http://127.0.0.1:8425", raise_server_exceptions=False)
        for method, path, headers, status in GUARD_TABLE:
            assert c.request(method, path, headers=headers).status_code == status, (method, path, headers)
    assert len(seen) == 5


def test_no_route_returns_or_takes_a_token(deps, client):
    """The token is made at each start and printed in the start lines; nothing trades anything for it."""
    app = create_app(deps)
    for route in app.routes:
        assert "token" not in route.path.lower()
        for param in getattr(route, "dependant", None) and route.dependant.body_params or ():
            fields = getattr(param.field_info.annotation, "model_fields", {})
            assert not any("token" in name.lower() for name in fields), route.path
        if "GET" in getattr(route, "methods", ()) and "{" not in route.path and route.path.startswith("/api/"):
            r = client(app=app).get(route.path, headers={TOKEN_HEADER: TOKEN})
            assert TOKEN not in r.text and "token" not in r.text.lower(), route.path
    tree = ast.parse(open(server.__file__, encoding="utf-8").read())
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body
            and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    words = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
             and id(n) not in docs and "token" in n.value.lower()]
    assert words == []                          # no path, body field or answer field named for it
    uses = sorted({f.name for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                   for n in ast.walk(f) if (isinstance(n, ast.Attribute) and n.attr in ("token", "_token"))
                   or (isinstance(n, ast.Name) and n.id == "token")})
    assert uses == ["__init__", "build_middleware_stack", "create_app", "serve", "start_lines"]


@pytest.mark.parametrize("who", ["start", "adopt", "backups", "restore_folder", "update", "restore", "phone", "ask",
                                 "models"])
def test_the_window_is_busy_while_any_run_holds_or_waits_on_the_claim(deps, who):
    app = create_app(deps)
    assert app.state.busy() is False
    claim = deps.runs.take(who)
    assert app.state.busy() is True
    claim.let_go()                              # waiting on a person
    assert app.state.busy() is True
    claim.end()
    assert app.state.busy() is False


def test_the_window_is_busy_while_a_machine_check_or_a_gateway_download_goes(deps):
    app = create_app(deps)
    app.state.checker._running = True
    assert app.state.busy() is True
    app.state.checker._running = False
    app.state.models._running = "pull"          # the gateway's pull into Ollama's own app holds no claim
    assert app.state.busy() is True
    app.state.models._running = None
    assert app.state.busy() is False


def test_serve_counts_use_through_the_guard_and_is_busy_while_a_run_goes(monkeypatch, no_real_docker, capsys):
    made, seen = [], {}

    class Kept(server.Idle):
        def __init__(self, busy, **kw) -> None:
            self.touched = 0
            super().__init__(busy, **kw)
            made.append((self, busy))

        def touch(self) -> None:
            self.touched += 1
            super().touch()

    def use(app):
        (idle, busy), = made
        token = re.search(r"/#(\S+)", capsys.readouterr().out)[1]
        c = TestClient(app, base_url="http://127.0.0.1:8425")
        before = idle.touched
        c.get("/api/busy")
        c.get("/api/busy", headers={TOKEN_HEADER: token})
        seen["touched"] = idle.touched - before
        claim = app.state.updater._deps.runs.take("phone")
        seen["busy"] = busy()
        claim.end()
        seen["free"] = busy()

    monkeypatch.setattr(server, "Idle", Kept)
    monkeypatch.setattr(server.uvicorn, "Server", Uvicorn(then=use))
    server.serve()
    assert seen == {"touched": 1, "busy": True, "free": False}


def test_serve_closes_the_server_once_the_window_is_idle_and_ends(monkeypatch, no_real_docker):
    class Due(server.Idle):
        def due(self) -> bool:
            return True

    run = Uvicorn(then=lambda app: wait_until(lambda: run.servers[0].should_exit, "the window to close itself"))
    monkeypatch.setattr(server, "Idle", Due)
    monkeypatch.setattr(server.uvicorn, "Server", run)
    assert server.serve() is None               # it returns, so the container exits 0 and stays in Docker's list
    assert run.servers[0].should_exit is True


class _IdleAtOnce(server.Idle):
    """The window's Idle with no minutes to wait: due as soon as nothing is going. It counts each touch()."""

    def __init__(self, busy, **kw) -> None:
        self.touched = 0
        super().__init__(busy, idle_s=0, **kw)

    def touch(self) -> None:
        self.touched += 1
        super().touch()


def test_serve_never_returns_under_a_run_that_began_as_the_window_closed(monkeypatch, no_real_docker):
    """A request with the token can land after the window decided to close and before the server's last answer, and
    start a run. serve() then listens again, on a new server, until the run has ended."""
    order, held, made = [], [], []

    class Kept(_IdleAtOnce):
        def __init__(self, busy, **kw) -> None:
            super().__init__(busy, **kw)
            made.append(self)

    def then(app):
        if not held:                            # the first server: closed by the window, then a run takes the claim
            wait_until(lambda: run.servers[0].should_exit, "the window to close itself")
            held.append(app.state.updater._deps.runs.take("update"))
            order.append(("closed", made[0].touched))
        else:                                   # the second: the run ends while it serves
            order.append(("listening again", app.state.busy(), made[0].touched))
            held[0].end()

    run = Uvicorn(then=then)
    monkeypatch.setattr(server, "Idle", Kept)
    monkeypatch.setattr(server.uvicorn, "Server", run)
    server.serve()
    order.append("returned")
    # one touch at the start; listening again counts as use, so the 15 minutes start over
    assert order == [("closed", 1), ("listening again", True, 2), "returned"]
    assert len(run.servers) == 2 and run.calls[0] == run.calls[1]
    wait_until(lambda: not any(t.name == "steward-idle" for t in threading.enumerate()), "the idle watches to end")


def test_serve_returns_when_the_server_is_ended_from_outside_even_under_a_run(monkeypatch, no_real_docker):
    """`docker stop` and Ctrl-C end the server without the window closing itself: serve() returns, as asked."""
    claims = []
    run = Uvicorn(then=lambda app: claims.append(app.state.updater._deps.runs.take("update")))
    monkeypatch.setattr(server.uvicorn, "Server", run)
    server.serve()
    assert len(run.servers) == 1 and run.servers[0].should_exit is False
    claims[0].end()


def test_the_idle_watch_ends_with_the_server(monkeypatch, no_real_docker):
    monkeypatch.setattr(server.uvicorn, "Server", Uvicorn())
    server.serve()
    wait_until(lambda: not any(t.name == "steward-idle" for t in threading.enumerate()), "the idle watch to end")


def test_every_test_that_starts_the_window_stands_in_for_its_server():
    """serve() listens through uvicorn.Server, so a test that calls it and stands in for anything else (uvicorn.run,
    as before the window closed itself) would open a real port and never return. Each such file names the stand-in."""
    from tests.public_docs import ROOT
    for path in sorted((ROOT / "tests").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if re.search(r"^\s*(?:assert )?server\.serve\(\)", text, re.M):
            assert 'server.uvicorn, "Server", ' in text and "server.uvicorn, " + '"run"' not in text, path.name
