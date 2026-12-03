"""Simple install project 5, Task 3: invite links. A manager names someone and gets a link that works once, for a day,
at the tailnet address only
whoever opens it joins with a passkey and no password. Only the token's SHA-256 is kept.
Inviting again (a lost phone) removes the person's passkeys and ends their sessions when the link is made, under the
rule a manager's password reset follows."""
import re
from datetime import datetime, timedelta, timezone

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from steward.auth import sessions
from steward.auth.join_links import (
    GONE, MAX_TOKEN, NAME_RULE, LinkGone, NotReady, cancel, claim, clean_name, issue, issue_again, open_link,
    open_rows, ready, username_from,
)
from steward.auth.users import NOT_YOURS_TO_RESET, BadCredentials, can_reset, check_password
from steward.books.service import MemberRefused, remove_member, set_role
from steward.db.directory_models import Book, DirectoryBase, JoinLink, Membership, Passkey, Session as DbSession, User
from tests.factories import make_person

T0 = datetime(2026, 11, 24, 18, 0, tzinfo=timezone.utc)
BASE = "https://steward.tail1234.ts.net"
OURS = 1
ALEX = 1
USERNAME = re.compile(r"[a-z0-9._-]{1,32}")


@pytest.fixture(autouse=True)
def alex(ddb, ours):
    """alex manages Ours."""
    u = make_person(ddb, "alex", [(ours.id, "manager")])
    assert (u.id, ours.id) == (ALEX, OURS)
    return u


@pytest.fixture
def ddb_factory():
    """A fresh directory for each Hypothesis example, in memory: Ours, with alex managing it."""
    made = []

    def make() -> Session:
        eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        DirectoryBase.metadata.create_all(eng)
        s = Session(eng)
        made.append((eng, s))
        s.add(Book(id=OURS, slug="ours", name="Ours", kind="household", owner_names="[]", file="steward.db",
                   key_scheme="raw", created_at=T0))
        s.add(User(id=ALEX, username="alex", email="alex@x.com", display_name="Alex", password_hash="x",
                   created_at=T0))
        s.add(Membership(user_id=ALEX, book_id=OURS, role="manager", created_at=T0))
        s.commit()
        return s

    yield make
    for eng, s in made:
        s.close()
        eng.dispose()


def members_of(ddb, book_id):
    return set(ddb.scalars(select(User.username).join(Membership, Membership.user_id == User.id)
                           .where(Membership.book_id == book_id)))


def passkeys_of(ddb, user_id):
    return list(ddb.scalars(select(Passkey.id).where(Passkey.user_id == user_id)))


def live_sessions_of(ddb, user_id):
    return list(ddb.scalars(select(DbSession.id).where(DbSession.user_id == user_id, DbSession.revoked_at.is_(None))))


def join(ddb, name="kit", role="viewer", at=T0):
    u = claim(ddb, open_link(ddb, issue(ddb, BASE, OURS, name, role, by=ALEX, now=at).token, at), name.title(), at)
    ddb.commit()
    return u


def join_kit_with_a_passkey_and_two_sessions(ddb):
    kit = join(ddb)
    ddb.add(Passkey(user_id=kit.id, credential_id=b"cred-kit", public_key=b"pk-kit", label="Phone"))
    sessions.create_session(ddb, kit, "Phone", T0, 30)
    sessions.create_session(ddb, kit, "Laptop", T0, 30)
    ddb.commit()
    assert len(passkeys_of(ddb, kit.id)) == 1 and len(live_sessions_of(ddb, kit.id)) == 2
    return kit


def test_a_link_works_once(ddb):
    i = issue(ddb, BASE, OURS, "kit", "viewer", by=ALEX, now=T0)
    claim(ddb, open_link(ddb, i.token, T0), "Kit", T0)
    ddb.commit()
    with pytest.raises(LinkGone, match="expired or was already used"):
        open_link(ddb, i.token, T0)
    assert members_of(ddb, OURS) == {"alex", "kit"}


def test_the_link_carries_its_token_in_the_fragment_at_the_base_address(ddb):
    i = issue(ddb, BASE + "/", OURS, "kit", "viewer", by=ALEX, now=T0)
    assert i.link == f"{BASE}/join#{i.token}"
    assert (i.name, i.role, i.again, i.expires_at) == ("kit", "viewer", False, T0 + timedelta(hours=24))


@pytest.mark.parametrize("later, works", [(timedelta(hours=24) - timedelta(seconds=1), True),
                                          (timedelta(hours=24), False)])
def test_a_link_lasts_a_day(ddb, later, works):
    i = issue(ddb, BASE, OURS, "kit", "viewer", by=ALEX, now=T0)
    ddb.commit()
    if works:
        claim(ddb, open_link(ddb, i.token, T0 + later), "Kit", T0 + later)
        ddb.commit()
        assert members_of(ddb, OURS) == {"alex", "kit"}
    else:
        with pytest.raises(LinkGone, match=re.escape(GONE)):
            open_link(ddb, i.token, T0 + later)


def test_a_link_opened_in_time_and_claimed_too_late_is_gone(ddb):
    i = issue(ddb, BASE, OURS, "kit", "viewer", by=ALEX, now=T0)
    opened = open_link(ddb, i.token, T0)
    with pytest.raises(LinkGone, match=re.escape(GONE)):
        claim(ddb, opened, "Kit", T0 + timedelta(hours=24))
    assert members_of(ddb, OURS) == {"alex"}


def test_two_claims_at_once_make_one_member(ddb):
    i = issue(ddb, BASE, OURS, "kit", "viewer", by=ALEX, now=T0)
    a = open_link(ddb, i.token, T0)
    b = open_link(ddb, i.token, T0)
    claim(ddb, a, "Kit", T0)
    ddb.commit()
    with pytest.raises(LinkGone):
        claim(ddb, b, "Kit 2", T0)
    assert members_of(ddb, OURS) == {"alex", "kit"}


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(guess=st.text(max_size=200))
def test_the_member_has_no_password_and_no_email(ddb_factory, guess):
    ddb = ddb_factory()
    u = claim(ddb, open_link(ddb, issue(ddb, BASE, OURS, "kit", "viewer", by=ALEX, now=T0).token, T0), "Kit", T0)
    assert u.password_set is False and u.email is None and u.is_placeholder is False
    with pytest.raises(BadCredentials):
        check_password(ddb, u, guess, T0)


def test_the_member_is_made_by_the_link_with_the_name_they_typed(ddb):
    i = issue(ddb, BASE, OURS, "kit", "manager", by=ALEX, now=T0)
    u = claim(ddb, open_link(ddb, i.token, T0), "  Kit Ng ", T0)
    ddb.commit()
    assert (u.id, u.username, u.display_name) == (ddb.get(JoinLink, i.id).user_id, "kitng", "Kit Ng")
    m = ddb.get(Membership, (u.id, OURS))
    assert (m.role, m.created_by) == ("manager", ALEX)


def test_a_bad_name_at_claim_leaves_the_link_open(ddb):
    i = issue(ddb, BASE, OURS, "kit", "viewer", by=ALEX, now=T0)
    with pytest.raises(MemberRefused, match=re.escape(NAME_RULE)):
        claim(ddb, open_link(ddb, i.token, T0), "   ", T0)
    claim(ddb, open_link(ddb, i.token, T0), "Kit", T0)
    ddb.commit()
    assert members_of(ddb, OURS) == {"alex", "kit"}


def test_only_the_tokens_hash_is_kept(ddb):
    tokens = [issue(ddb, BASE, OURS, n, "viewer", by=ALEX, now=T0).token for n in ("kit", "robin")]
    claim(ddb, open_link(ddb, tokens[0], T0), "Kit", T0)
    ddb.commit()
    for table in inspect(ddb.get_bind()).get_table_names():
        for row in ddb.execute(text(f'SELECT * FROM "{table}"')).all():
            for value in row:
                for token in tokens:
                    assert token not in (value.decode(errors="replace") if isinstance(value, bytes) else str(value))


@settings(max_examples=200, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(token=st.one_of(st.none(), st.integers(), st.text(max_size=300)))
def test_any_other_token_is_gone_in_the_same_words(ddb, token):
    with pytest.raises(LinkGone) as gone:
        open_link(ddb, token, T0)
    assert str(gone.value) == GONE


def test_a_token_too_long_is_gone_without_a_lookup(ddb):
    i = issue(ddb, BASE, OURS, "kit", "viewer", by=ALEX, now=T0)
    with pytest.raises(LinkGone, match=re.escape(GONE)):
        open_link(ddb, i.token + "A" * MAX_TOKEN, T0)


def test_a_link_from_someone_who_no_longer_manages_the_book_is_gone(ddb, ours):
    make_person(ddb, "robin", [(ours.id, "manager")])
    i = issue(ddb, BASE, OURS, "kit", "viewer", by=ALEX, now=T0)
    set_role(ddb, OURS, ALEX, "viewer", by=ALEX, now=T0)
    ddb.commit()
    with pytest.raises(LinkGone, match=re.escape(GONE)):
        open_link(ddb, i.token, T0)


def test_an_archived_book_or_a_sample_takes_no_links(ddb):
    i = issue(ddb, BASE, OURS, "kit", "viewer", by=ALEX, now=T0)
    ddb.commit()
    book = ddb.get(Book, OURS)
    book.sample_of = ALEX
    ddb.commit()
    with pytest.raises(MemberRefused) as sample:
        issue(ddb, BASE, OURS, "robin", "viewer", by=ALEX, now=T0)
    assert sample.value.status == 403
    book.sample_of = None
    book.archived_at = T0
    ddb.commit()
    with pytest.raises(MemberRefused) as archived:
        issue(ddb, BASE, OURS, "robin", "viewer", by=ALEX, now=T0)
    assert archived.value.status == 404
    with pytest.raises(LinkGone, match=re.escape(GONE)):
        open_link(ddb, i.token, T0)


@pytest.mark.parametrize("base", ["http://localhost:8420", "http://steward.tail1234.ts.net", "https://", "", None,
                                  "steward.tail1234.ts.net"])
def test_no_link_while_phone_access_is_off(ddb, base):
    assert ready(base) is False
    with pytest.raises(NotReady):
        issue(ddb, base, OURS, "kit", "viewer", by=ALEX, now=T0)
    assert ddb.scalars(select(JoinLink)).all() == []


def test_ready_needs_https_and_a_host():
    assert ready(BASE) and ready("HTTPS://Steward.tail1234.ts.net/") and ready("https://nas.local:8443")


@pytest.mark.parametrize("role", ["owner", "", None, 3])
def test_only_manager_or_viewer(ddb, role):
    with pytest.raises(MemberRefused):
        issue(ddb, BASE, OURS, "kit", role, by=ALEX, now=T0)


def test_a_new_link_for_the_same_name_closes_the_older_one(ddb):
    old = issue(ddb, BASE, OURS, "Kit", "viewer", by=ALEX, now=T0)
    other = issue(ddb, BASE, OURS, "Robin", "viewer", by=ALEX, now=T0)
    new = issue(ddb, BASE, OURS, " kit ", "manager", by=ALEX, now=T0 + timedelta(minutes=1))
    ddb.commit()
    with pytest.raises(LinkGone, match=re.escape(GONE)):
        open_link(ddb, old.token, T0)
    assert open_link(ddb, other.token, T0).name == "Robin"
    assert open_link(ddb, new.token, T0).name == "kit"
    assert [r["display_name"] for r in open_rows(ddb, OURS, T0 + timedelta(minutes=1))] == ["Robin", "kit"]


def test_open_rows_lists_open_links_oldest_first(ddb):
    a = issue(ddb, BASE, OURS, "kit", "viewer", by=ALEX, now=T0)
    issue(ddb, BASE, OURS, "robin", "manager", by=ALEX, now=T0 + timedelta(hours=1))
    ddb.commit()
    rows = open_rows(ddb, OURS, T0 + timedelta(hours=2))
    assert rows[0] == {"status": "Invited", "join_id": str(a.id), "display_name": "kit", "role": "viewer",
                       "expires_at": (T0 + timedelta(hours=24)).isoformat(), "again": False}
    assert [r["display_name"] for r in rows] == ["kit", "robin"]
    assert [r["display_name"] for r in open_rows(ddb, OURS, T0 + timedelta(hours=24, minutes=30))] == ["robin"]


def test_inviting_again_removes_passkeys_and_ends_every_session_at_once(ddb):
    kit = join_kit_with_a_passkey_and_two_sessions(ddb)
    again = issue_again(ddb, BASE, OURS, kit.id, by=ALEX, now=T0)
    ddb.commit()
    assert passkeys_of(ddb, kit.id) == [] and live_sessions_of(ddb, kit.id) == []
    assert (again.again, again.role, again.name) == (True, "viewer", "Kit")
    opened = open_link(ddb, again.token, T0)
    u = claim(ddb, opened, "Somebody Else", T0)
    ddb.commit()
    assert (u.id, u.username, u.display_name, u.password_set) == (kit.id, "kit", "Kit", False)
    assert members_of(ddb, OURS) == {"alex", "kit"}


def test_inviting_again_keeps_a_password_someone_had(ddb, ours):
    robin = make_person(ddb, "robin", [(ours.id, "viewer")])
    u = claim(ddb, open_link(ddb, issue_again(ddb, BASE, OURS, robin.id, by=ALEX, now=T0).token, T0), "x", T0)
    assert u.password_set is True


def test_inviting_again_closes_their_older_links(ddb):
    kit = join(ddb)
    first = issue_again(ddb, BASE, OURS, kit.id, by=ALEX, now=T0)
    issue_again(ddb, BASE, OURS, kit.id, by=ALEX, now=T0)
    ddb.commit()
    with pytest.raises(LinkGone, match=re.escape(GONE)):
        open_link(ddb, first.token, T0)


def test_inviting_again_follows_the_password_reset_rule(ddb, books, ours):
    from steward.books.service import add_membership, create_book
    elsewhere = create_book(books, ddb, name="Margaret Ellis", kind="parent", owner_labels=["Margaret"])
    robin = make_person(ddb, "robin", [(ours.id, "viewer"), (elsewhere.id, "viewer")])
    for person in (ALEX, robin.id):
        with pytest.raises(MemberRefused, match=re.escape(NOT_YOURS_TO_RESET)) as refused:
            issue_again(ddb, BASE, OURS, person, by=ALEX, now=T0)
        assert refused.value.status == 403
    alexs = create_book(books, ddb, name="Alex's parent", kind="parent", owner_labels=["Pat"])
    add_membership(ddb, ALEX, alexs.id, "manager", by=None)
    sam = make_person(ddb, "sam", [(alexs.id, "viewer")])
    assert can_reset(ddb, ALEX, sam.id)
    with pytest.raises(MemberRefused) as not_here:   # alex may reset sam, but sam isn't in Ours
        issue_again(ddb, BASE, OURS, sam.id, by=ALEX, now=T0)
    assert not_here.value.status == 403
    with pytest.raises(NotReady):
        issue_again(ddb, "http://localhost:8420", OURS, join(ddb).id, by=ALEX, now=T0)


def test_a_link_to_invite_again_is_gone_once_the_person_leaves_the_book(ddb):
    kit = join(ddb)
    i = issue_again(ddb, BASE, OURS, kit.id, by=ALEX, now=T0)
    ddb.commit()
    remove_member(ddb, OURS, kit.id, by=ALEX, now=T0)
    ddb.commit()
    with pytest.raises(LinkGone, match=re.escape(GONE)):
        open_link(ddb, i.token, T0)


def test_a_link_to_invite_again_is_gone_once_the_maker_may_no_longer_reset(ddb, books):
    from steward.books.service import add_membership, create_book
    kit = join(ddb)
    i = issue_again(ddb, BASE, OURS, kit.id, by=ALEX, now=T0)
    ddb.commit()
    elsewhere = create_book(books, ddb, name="Margaret Ellis", kind="parent", owner_labels=["Margaret"])
    add_membership(ddb, kit.id, elsewhere.id, "viewer", by=None)
    ddb.commit()
    with pytest.raises(LinkGone, match=re.escape(GONE)):
        open_link(ddb, i.token, T0)


@settings(max_examples=200, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(name=st.text(max_size=120))
def test_names_are_trimmed_and_bounded_and_usernames_are_always_valid(ddb_factory, name):
    ddb = ddb_factory()
    trimmed = name.strip()
    fine = 1 <= len(trimmed) <= 80 and not any(ord(c) < 32 or 127 <= ord(c) < 160 for c in trimmed)
    if fine:
        assert clean_name(name) == trimmed
    else:
        with pytest.raises(MemberRefused, match=re.escape(NAME_RULE)):
            clean_name(name)
    taken = {"alex"}
    for n in range(3):
        u = username_from(ddb, name)
        assert USERNAME.fullmatch(u) and u not in taken
        taken.add(u)
        ddb.add(User(id=100 + n, username=u, email=None, display_name="x", password_hash="x", created_at=T0))
        ddb.flush()


def test_a_username_clash_numbers_within_the_length(ddb_factory):
    ddb = ddb_factory()
    long = "k" * 40
    first = username_from(ddb, long)
    ddb.add(User(id=100, username=first, email=None, display_name="x", password_hash="x", created_at=T0))
    ddb.flush()
    assert (first, username_from(ddb, long)) == ("k" * 32, "k" * 31 + "2")
    assert username_from(ddb, "Alex") == "alex2" and username_from(ddb, "!!!") == "person"


@pytest.mark.parametrize("name", [None, 7, "", "   ", "x" * 81, "Kit\nNg", "Kit\x00"])
def test_clean_name_refuses(name):
    with pytest.raises(MemberRefused, match=re.escape(NAME_RULE)):
        clean_name(name)


def test_cancel_closes_the_link(ddb):
    i = issue(ddb, BASE, OURS, "kit", "viewer", by=ALEX, now=T0)
    ddb.commit()
    cancel(ddb, OURS, i.id, by=ALEX)
    ddb.commit()
    with pytest.raises(LinkGone, match=re.escape(GONE)):
        open_link(ddb, i.token, T0)
    assert open_rows(ddb, OURS, T0) == []
    with pytest.raises(MemberRefused) as again:
        cancel(ddb, OURS, i.id, by=ALEX)
    assert again.value.status == 404


def test_cancel_refuses_another_books_link(ddb, books):
    from steward.books.service import create_book
    elsewhere = create_book(books, ddb, name="Margaret Ellis", kind="parent", owner_labels=["Margaret"])
    i = issue(ddb, BASE, OURS, "kit", "viewer", by=ALEX, now=T0)
    ddb.commit()
    with pytest.raises(MemberRefused) as refused:
        cancel(ddb, elsewhere.id, i.id, by=ALEX)
    assert refused.value.status == 404
    assert open_link(ddb, i.token, T0).name == "kit"
