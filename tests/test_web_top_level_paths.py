"""The web app writes every book route as /api/<name> and api() puts the open book into it; the routes that belong to no
book are listed in web/src/api/book.ts (TOP_LEVEL). A top-level route missing from that list is asked for under
/api/b/<book>/ and answers 404 in the browser while every API test passes (the card on Home and the machine check did,
until the e2e run on an install the setup window made found it). This holds the two lists together: every top-level
route the server has is one the web list leaves alone."""
import re
from pathlib import Path

from tests.test_isolation_sweep import TOP_LEVEL

BOOK_TS = Path(__file__).resolve().parents[1] / "web/src/api/book.ts"
# Routes the web app never calls through api(): a manager's own, or ones it reaches by another way.
NOT_THROUGH_API = {
    "/api/csp-report",            # the browser's own report, posted by the page's policy, not by api()
    "/api/books/sample", "/api/books/sample/restore",       # under /api/books, which the list holds
}


def web_list() -> list[str]:
    text = BOOK_TS.read_text()
    block = re.search(r"const TOP_LEVEL = \[(.*?)\];", text, re.S)
    assert block, "web/src/api/book.ts has no TOP_LEVEL list"
    return re.findall(r"'(/api/[^']+)'", block.group(1))


def left_alone(path: str, listed: list[str]) -> bool:
    return any(path == p or path.startswith(f"{p}/") or path.startswith(f"{p}?") for p in listed)


def test_every_top_level_route_is_one_the_web_app_leaves_alone():
    listed = web_list()
    missing = sorted(p for p in (re.sub(r"\{[^}]+\}", "1", t) for t in TOP_LEVEL)
                     if p not in NOT_THROUGH_API and not left_alone(p, listed))
    assert missing == [], f"web/src/api/book.ts TOP_LEVEL lacks the prefix of: {missing}"


def test_the_check_finds_a_route_that_is_missing():
    assert not left_alone("/api/install-health", ["/api/install", "/api/setup"])     # a prefix of words is not a prefix of a path
    assert left_alone("/api/install/settings", ["/api/install"])
