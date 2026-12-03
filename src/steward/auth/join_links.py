"""Invite links (simple install project 5): a manager names someone, and Steward makes a link that adds them to the
book with a passkey and no password.

- The token is 32 random bytes (secrets.token_urlsafe), carried in the link's fragment so it never reaches a server
  log, and kept only as its SHA-256: the directory, and every backup of it, holds no usable link.
- A link works once and for TTL_HOURS, and only at the tailnet address over https, where a passkey binds. With phone
  access off (the base URL isn't https) no link is made.
- A link is gone, in one sentence for every reason, once it is used, expired or cancelled, once its book is archived,
  once its maker no longer manages that book, and, for an invite again, once the person has left the book or the
  maker may no longer reset them.
- Someone new gets an account with no email and a password nobody knows (password_set False). Its id is reserved
  when the link is made, at random as invite() does, so the next ids in line never tell anyone who joined.
- Inviting again is for a lost phone. It follows the rule a manager's password reset does (users.can_reset), and it
  starts clean when the link is made, not when it is used: the person's passkeys go and every session ends at once
  (reset.start_clean), so whoever holds the lost phone is out before the new link is even passed on."""
import hashlib
import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from steward import clock
from steward.api.origin import origin_of
from steward.auth import reset
from steward.auth.passwords import hash_password
from steward.auth.users import NOT_YOURS_TO_RESET, can_reset, find_user
from steward.books.sample_guard import SAMPLE_REFUSED
from steward.books.service import NO_SUCH_INVITE, MemberRefused, add_membership
from steward.db.directory_models import ROLES, Book, JoinLink, Membership, User

TTL_HOURS = 24
MAX_TOKEN = 128
MAX_NAME = 80               # user.display_name and join_link.display_name
MAX_USERNAME = 32
NAME_RULE = "Enter a name, up to 80 characters."
GONE = "This invite link has expired or was already used. Ask for a new one."
PHONE_OFF = "Inviting someone needs phone access first."
CHOOSE_ROLE = "Choose manager or viewer."
NO_SUCH_BOOK = "No such book."


class LinkGone(ValueError):
    """The token is no open link's, for any reason; the message is always GONE."""


class NotReady(ValueError):
    """The base URL isn't https with a host, so phone access is off and a link would bind no passkey."""


@dataclass(frozen=True)
class Issued:
    id: int
    token: str
    link: str
    expires_at: datetime
    name: str
    role: str
    again: bool


@dataclass(frozen=True)
class Opened:
    row: JoinLink
    book: Book
    inviter: str
    name: str
    again: bool


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def ready(base_url: object) -> bool:
    """https with a host: the tailnet address phone access gives."""
    if not isinstance(base_url, str):
        return False
    try:
        u = urlsplit(base_url.strip())
        return u.scheme == "https" and bool(u.hostname)
    except ValueError:
        return False


def clean_name(name: object) -> str:
    """A name as typed, trimmed: 1 to 80 characters with no control character."""
    clean = name.strip() if isinstance(name, str) else ""
    if not clean or len(clean) > MAX_NAME or any(unicodedata.category(c) == "Cc" for c in clean):
        raise MemberRefused(NAME_RULE)
    return clean


def username_from(ddb: Session, name: str) -> str:
    """A username from a name: its letters, digits, dots, underscores and dashes, lowercased, at most 32, or "person"
    when none are left. A clash is numbered, shortening the name to stay within 32."""
    base = re.sub(r"[^a-z0-9._-]", "", name.lower())[:MAX_USERNAME] or "person"
    username, n = base, 2
    while find_user(ddb, username) is not None:
        suffix = str(n)
        username, n = base[:MAX_USERNAME - len(suffix)] + suffix, n + 1
    return username


def _link(base_url: str, token: str) -> str:
    return f"{origin_of(base_url)}/join#{token}"


def _real_book(ddb: Session, book_id: int) -> Book:
    """The book a link may be made for: not archived, and not a Sample (as real_book_only refuses one)."""
    book = ddb.get(Book, book_id)
    if book is None or book.archived_at is not None:
        raise MemberRefused(NO_SUCH_BOOK, 404)
    if book.sample_of is not None:
        raise MemberRefused(SAMPLE_REFUSED, 403)
    return book


def _reserve_id(ddb: Session) -> int:
    """A random id, as invite() reserves one, that no account and no link holds."""
    while True:
        user_id = secrets.randbelow(2**40) + 2**20
        if ddb.get(User, user_id) is None and ddb.scalar(
                select(JoinLink.id).where(JoinLink.user_id == user_id).limit(1)) is None:
            return user_id


def _make(ddb: Session, base_url: str, book_id: int, role: str, name: str, user_id: int, again: bool, *, by: int,
          now: datetime) -> Issued:
    token = secrets.token_urlsafe(32)
    row = JoinLink(book_id=book_id, role=role, display_name=name, user_id=user_id, again=again,
                   token_hash=_h(token), created_by=by, created_at=now, expires_at=now + timedelta(hours=TTL_HOURS))
    ddb.add(row)
    ddb.flush()
    return Issued(row.id, token, _link(base_url, token), row.expires_at, name, role, again)


def issue(ddb: Session, base_url: str, book_id: int, name: object, role: str, *, by: int, now: datetime) -> Issued:
    """A link that adds someone new to the book. An open link in this book for the same name (any case) closes."""
    if not ready(base_url):
        raise NotReady(PHONE_OFF)
    clean = clean_name(name)
    if role not in ROLES:
        raise MemberRefused(CHOOSE_ROLE)
    _real_book(ddb, book_id)
    same = clean.casefold()
    for row in ddb.scalars(select(JoinLink).where(JoinLink.book_id == book_id, JoinLink.used_at.is_(None),
                                                  JoinLink.again.is_(False))):
        if row.display_name.casefold() == same:
            row.used_at = now
    return _make(ddb, base_url, book_id, role, clean, _reserve_id(ddb), False, by=by, now=now)


def issue_again(ddb: Session, base_url: str, book_id: int, person_id: int, *, by: int, now: datetime) -> Issued:
    """A link that lets someone already in the book in again with a new passkey. Their passkeys and sessions end now,
    before the link exists (reset.start_clean commits), and any older link for them closes."""
    if not ready(base_url):
        raise NotReady(PHONE_OFF)
    _real_book(ddb, book_id)
    m = ddb.get(Membership, (person_id, book_id))
    if m is None or not can_reset(ddb, by, person_id):
        raise MemberRefused(NOT_YOURS_TO_RESET, 403)
    person = ddb.get(User, person_id)
    ddb.execute(update(JoinLink).where(JoinLink.user_id == person_id, JoinLink.used_at.is_(None)).values(used_at=now))
    reset.start_clean(ddb, person_id, now)
    return _make(ddb, base_url, book_id, m.role, person.display_name, person_id, True, by=by, now=now)


def open_link(ddb: Session, token: object, now: datetime) -> Opened:
    """The open link a token belongs to, with its book and who made it; LinkGone(GONE) for anything else."""
    if not isinstance(token, str) or not 1 <= len(token) <= MAX_TOKEN:
        raise LinkGone(GONE)
    row = ddb.scalar(select(JoinLink).where(JoinLink.token_hash == _h(token)))
    if row is None or row.used_at is not None or row.expires_at <= now:
        raise LinkGone(GONE)
    book = ddb.get(Book, row.book_id)
    maker = ddb.get(Membership, (row.created_by, row.book_id))
    if book is None or book.archived_at is not None or maker is None or maker.role != "manager":
        raise LinkGone(GONE)
    if row.again and (ddb.get(Membership, (row.user_id, row.book_id)) is None
                      or not can_reset(ddb, row.created_by, row.user_id)):
        raise LinkGone(GONE)
    inviter = ddb.get(User, row.created_by)
    return Opened(row, book, inviter.display_name, row.display_name, row.again)


def claim(ddb: Session, opened: Opened, name: object, now: datetime) -> User:
    """Uses the link, once: someone new becomes a member with the name they typed, no email and no password; an
    invite again leaves the person as they were. Flushes; the caller adds the passkey and commits."""
    row = opened.row
    clean = None if row.again else clean_name(name)   # before the link is used, so a bad name doesn't burn it
    used = ddb.execute(update(JoinLink).where(JoinLink.id == row.id, JoinLink.used_at.is_(None),
                                              JoinLink.expires_at > now).values(used_at=now))
    if used.rowcount != 1:
        raise LinkGone(GONE)
    if row.again:
        person = ddb.get(User, row.user_id)
        if person is None:
            raise LinkGone(GONE)
        ddb.flush()
        return person
    person = User(id=row.user_id, username=username_from(ddb, clean), email=None, display_name=clean,
                  password_hash=hash_password(secrets.token_urlsafe(32)), created_at=now, password_set=False)
    ddb.add(person)
    ddb.flush()
    add_membership(ddb, person.id, row.book_id, row.role, by=row.created_by, now=now)
    return person


def cancel(ddb: Session, book_id: int, link_id: int, *, by: int) -> None:
    """Closes an open link of this book's; anything else is NO_SUCH_INVITE."""
    t = clock.now()
    closed = ddb.execute(update(JoinLink).where(JoinLink.id == link_id, JoinLink.book_id == book_id,
                                                JoinLink.used_at.is_(None), JoinLink.expires_at > t)
                         .values(used_at=t))
    if closed.rowcount != 1:
        raise MemberRefused(NO_SUCH_INVITE, 404)
    ddb.flush()


def open_rows(ddb: Session, book_id: int, now: datetime) -> list[dict]:
    """The book's open links as "Invited" rows, oldest first."""
    return [{"status": "Invited", "join_id": str(r.id), "display_name": r.display_name, "role": r.role,
             "expires_at": r.expires_at.isoformat(), "again": r.again}
            for r in ddb.scalars(select(JoinLink).where(JoinLink.book_id == book_id, JoinLink.used_at.is_(None),
                                                        JoinLink.expires_at > now).order_by(JoinLink.id))]
