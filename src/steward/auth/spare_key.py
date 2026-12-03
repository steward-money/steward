"""Simple install spec 8.3: the spare key, a copy of Steward's encryption key (steward.key) for the person to keep away
from this computer. It opens a backup if the computer is lost; it signs no one in.

The server never writes the key to a file, so it can't land beside a backup (claim S2): the browser makes the file from
file_text. The record keeps only when the key was last shown (SHOWN_AT), never the key."""
from datetime import date, datetime

from sqlalchemy.orm import Session

from steward.db.directory_models import DirectoryMeta

SHOWN_AT = "spare_key_shown_at"     # directory_meta: an ISO time
FILE_NAME = "steward-spare-key.txt"


def groups(key: str) -> list[str]:
    """The 64 hex characters as 16 groups of 4, lower case, for reading aloud or typing back in."""
    k = key.strip().lower()
    return [k[i:i + 4] for i in range(0, len(k), 4)]


def file_text(key: str, on: date) -> str:
    g = groups(key)
    lines = "\n".join(" ".join(g[i:i + 4]) for i in range(0, len(g), 4))
    return (f"Steward spare key\nSaved {on:%B} {on.day}, {on.year}\n\n{lines}\n\n"
            "A copy of Steward's encryption key. With a backup, it opens your books\n"
            "if the computer Steward runs on is ever lost. Keep it away from that computer.\n")


def shown_at(ddb: Session) -> datetime | None:
    row = ddb.get(DirectoryMeta, SHOWN_AT)
    return datetime.fromisoformat(row.value) if row is not None else None


def record_shown(ddb: Session, now: datetime) -> None:
    ddb.merge(DirectoryMeta(key=SHOWN_AT, value=now.isoformat()))
    ddb.commit()
