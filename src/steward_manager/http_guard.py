"""The manager's HTTP boundary. It holds the Docker socket, so it answers only a browser on this computer, at this
computer's own address, from its own page, with the token it printed when it started.

On every request, in this order: exactly one Host header, naming 127.0.0.1, localhost or [::1] with an optional port
(else 400; a page on another name pointed at 127.0.0.1, DNS rebinding, carries its own name here); for /api/ the token
(else 401); then the Origin (else 403): a write must come from http://<that Host>, and a read may come with no Origin
at all. Every header is read from the raw list, so a repeated Host, Origin or token is refused, not resolved.

Every answer, a refusal included, carries the CSP, X-Frame-Options, Referrer-Policy and nosniff; /api/ answers are
never cached. Pure ASGI, so nothing behind it runs for a refused request.

The window closes itself when it isn't used, and only a request with the token is use: `seen` is called once for each
/api/ request whose Host and token have both passed, before its Origin is looked at. The page, an asset and any
request without the token never call it, so nothing but the person's own open window keeps it running."""
import hmac
import json
import re
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from starlette.datastructures import MutableHeaders

LOOPBACK = frozenset({"127.0.0.1", "localhost", "[::1]"})
TOKEN_HEADER = "x-steward-setup-token"
WRONG_HOST = "Open Steward's setup at the address it printed."
HEADERS = (
    ("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
                                "form-action 'none'; frame-ancestors 'none'"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Content-Type-Options", "nosniff"),
)
NO_STORE = ("Cache-Control", "no-store")
# ASCII only: [0-9], not \d, which would also take digits from other scripts.
_HOST_RE = re.compile("(?:" + "|".join(re.escape(n) for n in sorted(LOOPBACK)) + ")(?::[0-9]{1,5})?", re.ASCII)

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


def host_ok(hosts: list[str]) -> bool:
    """Exactly one Host, whose name is in LOOPBACK, with an optional numeric port."""
    return len(hosts) == 1 and _HOST_RE.fullmatch(hosts[0]) is not None


def origin_ok(origin: str | None, host: str, method: str) -> bool:
    """No Origin is fine for GET and HEAD only; any Origin given must be this page's own, http://<Host>."""
    if origin is None:
        return method in ("GET", "HEAD")
    return origin == f"http://{host}"


def token_ok(given: str | None, expected: str) -> bool:
    """The token, compared in constant time. An empty token matches nothing, not even an empty one."""
    if not given or not expected:
        return False
    return hmac.compare_digest(given.encode(), expected.encode())


def on_api(path: str) -> bool:
    """Whether a path is the API's. A target that isn't origin-form counts too: uvicorn's h11 parser leaves an
    absolute-form target ("http://other/api/...") whole in the path."""
    return path == "/api" or path.startswith("/api/") or not path.startswith("/")


def _values(scope: Scope, name: bytes) -> list[str]:
    return [v.decode("latin-1") for k, v in scope["headers"] if k == name]


class Guard:
    def __init__(self, app: ASGIApp, token: str, seen: Callable[[], None] | None = None) -> None:
        self.app = app
        self.token = token
        self.seen = seen

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":                 # no websockets: nothing here speaks them
            return await send({"type": "websocket.close", "code": 1008})
        api = on_api(scope["path"])

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in HEADERS:
                    headers[name] = value
                if api:
                    headers[NO_STORE[0]] = NO_STORE[1]
            await send(message)

        hosts = _values(scope, b"host")
        if not host_ok(hosts):
            return await _refuse(with_headers, 400, WRONG_HOST)
        if api:
            tokens = _values(scope, TOKEN_HEADER.encode())
            if len(tokens) != 1 or not token_ok(tokens[0], self.token):
                return await _refuse(with_headers, 401, "token")
            if self.seen is not None:
                self.seen()
        origins = _values(scope, b"origin")
        if len(origins) > 1 or not origin_ok(origins[0] if origins else None, hosts[0], scope["method"]):
            return await _refuse(with_headers, 403, "origin")
        await self.app(scope, receive, with_headers)


async def _refuse(send: Send, status: int, error: str) -> None:
    body = json.dumps({"error": error}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
