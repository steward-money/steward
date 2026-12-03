"""What Steward's setup window tells Steward: a newer release whose signature the window checked, and the day
Tailscale signs phone access out. Steward connects to nothing to learn either. The window hands over one JSON value
through `steward window-notice save`, which reads it from one environment name.

That value comes from outside Steward, so it is read strictly: at most MAX_BYTES bytes, one object with exactly four
keys, each value in its shape. Anything else is a BadNotice whose words never repeat what arrived, and nothing is
stored. What is stored is written here from the parsed fields, never the text that arrived."""
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from steward.db.directory_models import DirectoryMeta

ENV = "STEWARD_WINDOW_NOTICE"             # where `window-notice save` reads its payload
MAX_BYTES = 1024
KEY = "window_notice"                     # directory_meta row, JSON text
VERSION_RE = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}", re.ASCII)
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
_KEYS = {"v", "at", "update", "phone_expires"}
_MAX_AT = 48                              # longer than any ISO time with a zone
_AHEAD = timedelta(days=1)                # how far past Steward's clock the window's may be
_FIRST_DAY = date(2020, 1, 1)
_YEARS = 10


class BadNotice(ValueError):
    """A notice that isn't in its shape. The message is the same for every one and holds none of it."""

    def __init__(self) -> None:
        super().__init__("The notice isn't in its shape.")


@dataclass(frozen=True)
class Notice:
    at: datetime                   # when the window said it
    update: str | None             # a newer release whose signature the window checked, "0.3.0"
    phone_expires: date | None     # the day Tailscale signs the sidecar out; None: not known, or expiry is off


def _once(pairs: list[tuple[str, object]]) -> dict:
    """A JSON object's keys, each given once (json.loads alone keeps the last of two)."""
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError
    return d


def _refuse(_: str) -> None:
    raise ValueError               # NaN and Infinity are not JSON


def _last_day(now: datetime) -> date:
    today = now.date()
    try:
        return today.replace(year=today.year + _YEARS)
    except ValueError:             # 29 February, ten years before a year without one
        return today.replace(year=today.year + _YEARS, day=28)


def _fields(raw: object, now: datetime) -> Notice:
    if not isinstance(raw, str) or len(raw) > MAX_BYTES or len(raw.encode("utf-8")) > MAX_BYTES:
        raise ValueError
    d = json.loads(raw, object_pairs_hook=_once, parse_constant=_refuse)
    if not isinstance(d, dict) or set(d) != _KEYS or type(d["v"]) is not int or d["v"] != 1:
        raise ValueError
    at, update, expires = d["at"], d["update"], d["phone_expires"]
    if not isinstance(at, str) or len(at) > _MAX_AT or not at.isascii():
        raise ValueError
    when = datetime.fromisoformat(at)
    if when.utcoffset() is None or when > now + _AHEAD:
        raise ValueError
    if update is not None and not (isinstance(update, str) and VERSION_RE.fullmatch(update)):
        raise ValueError
    day = None
    if expires is not None:
        if not isinstance(expires, str) or not _DATE_RE.fullmatch(expires):
            raise ValueError
        day = date.fromisoformat(expires)
        if not _FIRST_DAY <= day <= _last_day(now):
            raise ValueError
    return Notice(at=when, update=update, phone_expires=day)


def parse(raw: str, now: datetime) -> Notice:
    """The notice in `raw`, or BadNotice. It must be at most MAX_BYTES bytes of UTF-8 and a JSON object, each key given
    once, with exactly the keys v, at, update and phone_expires: v the integer 1 (true is not 1); at an ISO time with
    a zone, no more than a day after `now`; update null or a version that fullmatches VERSION_RE; phone_expires null
    or an ISO date (YYYY-MM-DD) from 2020-01-01 to ten years after `now`."""
    try:
        return _fields(raw, now)
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise BadNotice() from None


def _text(notice: Notice) -> str:
    return json.dumps({"v": 1, "at": notice.at.isoformat(), "update": notice.update,
                       "phone_expires": notice.phone_expires.isoformat() if notice.phone_expires else None},
                      separators=(",", ":"))


def store(ddb: Session, notice: Notice) -> None:
    """Keep `notice` in place of the one before."""
    value = _text(notice)
    row = ddb.get(DirectoryMeta, KEY)
    if row is None:
        ddb.add(DirectoryMeta(key=KEY, value=value))
    else:
        row.value = value
    ddb.commit()


def read(ddb: Session, now: datetime) -> Notice | None:
    """The stored notice, or None when none is stored or the stored one no longer parses."""
    row = ddb.get(DirectoryMeta, KEY)
    if row is None:
        return None
    try:
        return parse(row.value, now)
    except BadNotice:
        return None
