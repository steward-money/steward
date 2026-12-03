"""Simple install spec 8.3 (C10): whether a request came from a browser on the computer Steward runs on, for the one
route that answers only there, the spare key (api/spare_key.py).

Local means the request has exactly one Host header, that it names a loopback name (localhost, 127.0.0.1, ::1), and
that no proxy added its headers. tailscale serve, steward-proxy's Caddy and most other proxies add X-Forwarded-For or
the like, and Tailscale adds Tailscale-User-Login, so a request that crossed the tailnet or the LAN carries one of them
even when the proxy kept a loopback Host. A header can only make a request less local, never more: none of them is
trusted for anything here, and the check never reads the client address a trusted proxy reports
(tests/test_proxy_trust.py)."""
from fastapi import Request

from steward.api.hosts import LOOPBACK, host_name, the_host

FORWARDING = (b"x-forwarded-for", b"x-forwarded-host", b"x-forwarded-proto", b"forwarded", b"x-real-ip",
              b"tailscale-user-login")


def on_this_machine(request: Request) -> bool:
    headers = request.scope["headers"]
    if any(name in FORWARDING for name, _ in headers):
        return False
    return host_name(the_host(headers)) in LOOPBACK
