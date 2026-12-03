"""The names and flags of Steward's two cookies: the session, and the device the sign-in page marks (issue #7).

Issue #14: on an https STEWARD_BASE_URL each name takes the __Host- prefix, so the browser keeps the cookie only when
it is Secure, on path /, and has no Domain: no other host on the domain can set or shadow it. A plain-http install
(the demo on localhost) keeps the plain names, since a __Host- cookie must come over a secure connection. 0.1.0 set
the plain session name everywhere; 0.1.1 still signed in with it and moved it to the new name. From 0.1.2 a session
is read only under the install's own name, so a plain-named cookie another host on the domain plants signs no one in.
Signing in and signing out still clear a left-over plain one. Every cookie here is Secure, HttpOnly and SameSite=Lax,
as the session cookie always was.

Simple install project 5 (decision 1): with phone access on, STEWARD_BASE_URL is the tailnet name over https, while
the PC keeps opening Steward at http://localhost, where a __Host- cookie can't be relied on. So the name follows where
the request came from, not only the base URL: a request from this computer (api/local.py's on_this_machine: one
loopback Host and no proxy's headers) gets the plain names, and any other the base URL's names. The two addresses
never share a cookie: localhost reads only the plain name and the tailnet only the __Host- one, so a cookie carried
from one to the other signs no one in, and a Host of localhost that came through the tailnet proxy is not this
computer."""
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import Response

from steward.api.local import on_this_machine

SESSION = "steward_session"
HOST_SESSION = "__Host-steward_session"
DEVICE = "steward_device"
HOST_DEVICE = "__Host-steward_device"
FLAGS = {"path": "/", "secure": True, "httponly": True, "samesite": "lax"}


def https(base_url: str) -> bool:
    return urlsplit(base_url.strip()).scheme.lower() == "https"


def session_name(base_url: str) -> str:
    return HOST_SESSION if https(base_url) else SESSION


def device_name(base_url: str) -> str:
    return HOST_DEVICE if https(base_url) else DEVICE


def _base(request: Request) -> str:
    return request.app.state.settings.base_url


def plain_here(request: Request) -> bool:
    """Whether this request takes the plain names: it came from a browser on this computer."""
    return on_this_machine(request)


def session_name_for(request: Request) -> str:
    return SESSION if plain_here(request) else session_name(_base(request))


def device_name_for(request: Request) -> str:
    return DEVICE if plain_here(request) else device_name(_base(request))


def read_session(request: Request) -> tuple[str | None, str | None]:
    """The session token and the name it came under: only the name for where this request came from (0.1.0's plain
    name no longer counts on an https install away from this computer)."""
    name = session_name_for(request)
    token = request.cookies.get(name)
    return (token, name) if token else (None, None)


def set_session(request: Request, response: Response, token: str, max_age: int) -> None:
    name = session_name_for(request)
    response.set_cookie(name, token, max_age=max_age, **FLAGS)
    if name != SESSION and request.cookies.get(SESSION):
        response.delete_cookie(SESSION, **FLAGS)     # a left-over plain name from 0.1.0


def clear_session(request: Request, response: Response) -> None:
    for name in dict.fromkeys((session_name(_base(request)), SESSION)):
        response.delete_cookie(name, **FLAGS)
