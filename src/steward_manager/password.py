"""The password reset button (spec C18): the window lists who is in the household and sets a new password for one of
them with Steward's own `steward reset-password --stdin-json`, which also signs them out everywhere and removes their
passkeys.

The password goes from the request body to the exec's standard input and nowhere else: not its arguments or
environment, a file in the manager's volume, a log, an exception or an answer; neither it nor the name is kept past
the call. Steward's answers are read as untrusted, each one line of JSON of the expected shape; only a weak password's
sentence is passed on, and only in its shape. An image without both commands in NEEDS, or a Steward that isn't
running, is offered nothing. Nothing here logs."""
import json
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, get_args

from steward_manager import targets
from steward_manager.engine import EngineError, ExecCmd
from steward_manager.steward_exec import BadAnswer, one_line

if TYPE_CHECKING:
    from steward_manager.server import Deps
    from steward_manager.targets import Target

NEEDS = frozenset({"reset-password-stdin", "people-json"})
MAX_USERNAME = 64
MAX_DISPLAY_NAME = 200
MAX_MESSAGE = 500                  # Steward's sentence for a weak password
MEMBER_KEYS = frozenset({"username", "display_name", "role", "person"})

Outcome = Literal["done", "weak", "no_user", "failed"]
Person = Literal["Person 1", "Person 2", "member"]


@dataclass(frozen=True)
class Member:
    username: str
    display_name: str
    person: str


class NotSupported(Exception):
    """No install, a Steward that isn't running, or an image without the commands in NEEDS."""


def plain(value: object, longest: int) -> bool:
    """A string of 1 to `longest` characters with no control character."""
    return isinstance(value, str) and 0 < len(value) <= longest \
        and not any(unicodedata.category(ch) == "Cc" for ch in value)


def _target(deps: "Deps") -> "Target":
    target = targets.current(deps)
    if target is None or target.container.state != "running" or not NEEDS <= target.caps:
        raise NotSupported()
    return target


def _member(row: object) -> Member | None:
    if not isinstance(row, dict) or set(row) != MEMBER_KEYS or not isinstance(row["role"], str) \
            or row["person"] not in get_args(Person) or not plain(row["username"], MAX_USERNAME) \
            or not plain(row["display_name"], MAX_DISPLAY_NAME):
        return None
    return Member(username=row["username"], display_name=row["display_name"], person=row["person"])


def members(deps: "Deps") -> list[Member]:
    """Who is in the household, oldest first, from `steward book people --json`. An answer of another shape is a
    BadAnswer."""
    c = _target(deps).container
    r = deps.engine.exec(c.id, ExecCmd.PEOPLE)
    if r.code != 0:
        raise BadAnswer("Steward couldn't say who is in the household")
    rows = one_line(r.stdout)
    found = [_member(row) for row in rows] if isinstance(rows, list) else [None]
    if None in found:
        raise BadAnswer("Steward's household couldn't be used")
    return found


def _outcome(code: int, answer: object) -> tuple[Outcome, str | None]:
    if code == 0 and isinstance(answer, dict) and answer.get("ok") is True and set(answer) == {"ok", "passkeys_removed"} \
            and type(answer["passkeys_removed"]) is int:
        return "done", None
    if code == 1 and answer == {"error": "no_user"}:
        return "no_user", None
    if code == 1 and isinstance(answer, dict) and set(answer) == {"error", "message"} and answer["error"] == "weak" \
            and plain(answer["message"], MAX_MESSAGE):
        return "weak", answer["message"]
    return "failed", None


def reset(deps: "Deps", username: str, password: str) -> tuple[Outcome, str | None]:
    """Set `username`'s password with Steward's own reset, the name and password on its standard input only. The
    outcome, with Steward's sentence for a weak password. NotSupported when the install can't run it."""
    c = _target(deps).container
    data = (json.dumps({"username": username, "password": password}) + "\n").encode()
    username = password = None
    try:
        r = deps.engine.exec_stdin(c.id, ExecCmd.RESET_PASSWORD, data)
    except EngineError:
        return "failed", None
    finally:
        data = None
    try:
        return _outcome(r.code, one_line(r.stdout))
    except BadAnswer:
        return "failed", None
