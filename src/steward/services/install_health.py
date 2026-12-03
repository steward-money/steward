"""The card on Home for whoever looks after Steward (simple install, project 8): what needs them, and nothing else.

Each line is a function of facts Steward already holds: its own version and release day, the setup window's notice
(window_notice.py), whether the spare key was shown, and where backups go. Nothing here asks the network. A line the
person puts off is hidden by one stored value, so each comes back by itself (a new release, a month) or never.
Only an install made by the setup window gets a card; a hand install has none."""
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from sqlalchemy.orm import Session

from steward.db.directory_models import DirectoryMeta
from steward.services.window_notice import VERSION_RE, Notice

AGE_DAYS, LATER_DAYS, EXPIRY_SOON_DAYS = 60, 30, 30
SYNCED = ("onedrive", "dropbox", "google drive", "icloud")      # a folder with one of these in its name is copied elsewhere
NOTES = "https://github.com/steward-money/steward/releases/tag/v{version}"
TS_MACHINES = "https://login.tailscale.com/admin/machines"
LATER = "install_health_later"            # directory_meta: a JSON object, key -> the value that hides its line

SUFFIX_RE = re.compile(r"[0-9A-Za-z.]{1,24}", re.ASCII)      # a release candidate's part after the dash: "rc.1"

Key = Literal["phone", "backups_inside", "spare_key", "update", "age", "backups_here"]
CAN_WAIT = frozenset({"spare_key", "update", "age", "backups_here"})

# The date is the one the setup window last read (it reads it while its phone step is open or a phone run goes), so
# both lines say whose reading it is and how to have it read again; neither says what Tailscale has done.
PHONE_OUT = ("When Steward's setup window last looked, Tailscale was due to sign this computer out on {day}. "
             "If phones can't reach Steward, turn phone access on again in the setup window. "
             "Its Reach it from your phone step reads the date again.")
PHONE_SOON = ("When Steward's setup window last looked, Tailscale was due to sign this computer out on {day}. "
              "Phones stop reaching Steward then, unless key expiry is turned off for steward in Tailscale's admin "
              "console. The setup window's Reach it from your phone step reads the date again.")
INSIDE_DOCKER = "Backups are kept inside Docker, beside your books. Choose a folder in Steward's setup window."
SPARE_KEY = ("Your spare key isn't saved yet. If this computer is lost or Docker Desktop is reset, a backup can't be "
             "opened without it.")
UPDATE = "Steward {version} is out."
AGE = "This Steward is from {when}. The setup window can check for a newer one."
BACKUPS_HERE = "Backups are in {folder}, on this computer. Keep a copy somewhere else too."
CANT_WAIT = "That line can't be put off."


@dataclass(frozen=True)
class Line:
    key: Key
    text: str
    action: Literal["window", "spare_key"] | None
    link: str | None
    link_text: str | None
    can_wait: bool


def _numbers(version: str) -> tuple[int, ...] | None:
    return tuple(int(p) for p in version.split(".")) if VERSION_RE.fullmatch(version) else None


def newer(a: str, b: str) -> bool:
    """`a`, a final release, is above `b`, each as three whole numbers. `b`, the version running, may be a release
    candidate ("0.2.0-rc.1"), which is below its own final release, as in the setup window's updates._rank. False for
    anything else."""
    numbers, dash, suffix = b.partition("-")
    candidate = bool(dash) and SUFFIX_RE.fullmatch(suffix) is not None
    if dash and not candidate:
        return False
    x, y = _numbers(a), _numbers(numbers)
    return x is not None and y is not None and (x >= y if candidate else x > y)


def _day(d: date) -> str:
    return f"{d:%B} {d.day}"


def _line(key: Key, text: str, action=None, link=None, link_text=None) -> Line:
    return Line(key, text, action, link, link_text, key in CAN_WAIT)


def _hidden_until(value: str | None, today: date) -> bool:
    try:
        return value is not None and date.fromisoformat(value) > today
    except ValueError:
        return False


def lines(*, managed: bool, version: str, released: date, today: date, notice: Notice | None, spare_shown: bool,
          backup_dir_set: bool, backups_shown: str, later: Mapping[str, str]) -> list[Line]:
    out: list[Line] = []
    if not managed:
        return out
    expires = notice.phone_expires if notice else None
    if expires is not None and expires < today:
        out.append(_line("phone", PHONE_OUT.format(day=_day(expires)), action="window"))
    elif expires is not None and expires <= today + timedelta(days=EXPIRY_SOON_DAYS):
        out.append(_line("phone", PHONE_SOON.format(day=_day(expires)), action="window", link=TS_MACHINES,
                         link_text="Tailscale's admin console"))
    if not backup_dir_set:
        out.append(_line("backups_inside", INSIDE_DOCKER, action="window"))
    if not spare_shown and not _hidden_until(later.get("spare_key"), today):
        out.append(_line("spare_key", SPARE_KEY, action="spare_key"))
    told = notice.update if notice else None
    if told is not None and newer(told, version) and later.get("update") != told:
        out.append(_line("update", UPDATE.format(version=told), action="window", link=NOTES.format(version=told),
                         link_text="What's new"))
    elif (today - released).days >= AGE_DAYS and later.get("age") != version:
        when = f"{released:%B}" if released.year == today.year else f"{released:%B %Y}"
        out.append(_line("age", AGE.format(when=when), action="window"))
    if backup_dir_set and not any(w in backups_shown.lower() for w in SYNCED) and "backups_here" not in later:
        out.append(_line("backups_here", BACKUPS_HERE.format(folder=backups_shown)))
    return out


def put_off(later: Mapping[str, str], key: Key, *, today: date, version: str, notice: Notice | None) -> dict[str, str]:
    """`later` with the value that hides `key`'s line. ValueError for a line that can't wait, or an update with none."""
    if key not in CAN_WAIT:
        raise ValueError(key)
    if key == "spare_key":
        value = (today + timedelta(days=LATER_DAYS)).isoformat()
    elif key == "update":
        if notice is None or notice.update is None:
            raise ValueError(key)
        value = notice.update
    elif key == "age":
        value = version
    else:
        value = "1"
    return {**later, key: value}


def bring_back(later: Mapping[str, str], key: Key) -> dict[str, str]:
    return {k: v for k, v in later.items() if k != key}


def load_later(ddb: Session) -> dict[str, str]:
    """What the person put off. A stored value that isn't an object of text is no value."""
    row = ddb.get(DirectoryMeta, LATER)
    try:
        raw = json.loads(row.value) if row is not None else {}
    except ValueError:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(v, str)}


def save_later(ddb: Session, later: Mapping[str, str]) -> None:
    value = json.dumps(dict(later), separators=(",", ":"), sort_keys=True)
    row = ddb.get(DirectoryMeta, LATER)
    if row is None:
        ddb.add(DirectoryMeta(key=LATER, value=value))
    else:
        row.value = value
    ddb.commit()
