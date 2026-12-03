"""Property tests for money (CLAIMS and the spending spec's "What counts as spending"). All data is generated.

- parse_cents reads back any amount formatted the ways banks write them.
- parse_ofx reads back what an OFX file holds, whatever the amounts, dates and names.
- flow_months: a month's categories add up to the month's money in and out, and a paired transfer or card payment
  leaves the month as it was.
- Importing the same file twice adds no rows (imports: already in Steward, by bank id or by date, amount and
  description).
"""
from __future__ import annotations

import html
from contextlib import contextmanager
from datetime import date, timedelta

import pytest
from hypothesis import HealthCheck, example, given, settings, strategies as st
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from steward.db.models import (CATEGORIES, Account, AccountType, Base, CategorySource, Institution, Owner, Source,
                               Transaction)
from steward.services import spending as sp
from steward.services.importers.money import parse_cents
from steward.services.importers.ofx import parse_ofx
from steward.services.transfers import pair_transfers
from tests.factories import login, make_account, make_person
from tests.import_helpers import import_file

CENTS = st.integers(-10**13, 10**13)


# --- parse_cents ----------------------------------------------------------------------------------------------------

def formatted(cents: int, *, grouped: bool, dollar: bool, space: str, shorten: bool, parens: bool, plus: bool) -> str:
    """One way a bank writes `cents`: "-$1,234.56", "(1,234.56)", "+12.5", ".05", "12"."""
    whole, frac = divmod(abs(cents), 100)
    dollars = f"{whole:,}" if grouped else str(whole)
    if frac == 0 and shorten:
        number = dollars
    elif frac % 10 == 0 and shorten:
        number = f"{dollars}.{frac // 10}"
    elif whole == 0 and shorten:
        number = f".{frac:02d}"
    else:
        number = f"{dollars}.{frac:02d}"
    body = ("$" + space if dollar else "") + number
    if cents < 0:
        return f"({body})" if parens else "-" + space + body
    return "+" + space + body if plus else body


@given(CENTS, st.booleans(), st.booleans(), st.sampled_from(["", " "]), st.booleans(), st.booleans(), st.booleans(),
       st.sampled_from(["", " ", "\t"]))
@example(0, False, False, "", False, False, False, "")
@example(-1, True, True, " ", True, True, False, " ")
@example(10**13, True, True, "", False, False, True, "")
def test_parse_cents_round_trips_any_formatted_amount(cents, grouped, dollar, space, shorten, parens, plus, pad):
    text = pad + formatted(cents, grouped=grouped, dollar=dollar, space=space, shorten=shorten, parens=parens,
                           plus=plus) + pad
    assert parse_cents(text) == cents, text


@given(st.integers(0, 10**13), st.integers(0, 99))
def test_parse_cents_is_exact_to_the_cent(whole, frac):
    """No float in it: a large amount comes back to the cent."""
    assert parse_cents(f"{whole}.{frac:02d}") == whole * 100 + frac
    assert parse_cents(f"-{whole}.{frac:02d}") == -(whole * 100 + frac)


# --- OFX ------------------------------------------------------------------------------------------------------------

NAME_CHARS = st.text("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 #*&.'-/,", min_size=1, max_size=30)
ofx_rows = st.lists(st.tuples(st.dates(date(2020, 1, 1), date(2030, 12, 31)), CENTS, NAME_CHARS,
                              st.one_of(st.none(), NAME_CHARS),
                              st.text("ABCDEFGHIJ0123456789", min_size=1, max_size=12),
                              st.sampled_from(["", "000000", "120000.000[-5:EST]", "000000[0:GMT]"])),
                    min_size=1, max_size=8)


def ofx_text(rows, *, xml: bool) -> str:
    out = ["<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKTRANLIST>"]
    for posted, cents, name, memo, fitid, clock in rows:
        amount = f"{'-' if cents < 0 else ''}{abs(cents) // 100}.{abs(cents) % 100:02d}"
        fields = [("TRNTYPE", "DEBIT"), ("DTPOSTED", posted.strftime("%Y%m%d") + clock), ("TRNAMT", amount),
                  ("FITID", fitid), ("NAME", html.escape(name))]
        if memo is not None:
            fields.append(("MEMO", html.escape(memo)))
        body = "".join(f"<{t}>{v}</{t}>" if xml else f"<{t}>{v}\n" for t, v in fields)
        out.append(f"<STMTTRN>{body}</STMTTRN>")
    out.append("</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>")
    return "\n".join(out)


@given(ofx_rows, st.booleans())
def test_parse_ofx_reads_back_what_the_file_holds(rows, xml):
    got = parse_ofx(ofx_text(rows, xml=xml))
    assert len(got) == len(rows)
    for (posted, cents, name, memo, fitid, _), row in zip(rows, got):
        assert (row.posted_at, row.amount_cents, row.external_id) == (posted, cents, fitid)
        name, memo = name.strip(), (memo or "").strip()
        want = name if not memo or memo == name else f"{name} — {memo}" if name else memo
        assert row.raw_description == want


# --- Spending -------------------------------------------------------------------------------------------------------

TODAY = date(2026, 10, 25)
MONTH_STARTS = [date(2026, m, 1) for m in range(5, 11)]
SPENDING_ROW = st.tuples(st.integers(0, 5), st.integers(0, 27), st.sampled_from(CATEGORIES),
                         st.integers(-500_000, 500_000).filter(bool), st.integers(0, 2))


# The default profile runs 200 examples; an explore run takes the smaller of its own count and 500, so a long
# exploration cannot push one of these four tests into the 120 s timeout.
MEMORY_EXAMPLES = min(settings().max_examples, 500)


@pytest.fixture(scope="module")
def memory():
    """One in-memory book for the module; each example works in a session it rolls back, so none sees another's rows."""
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@contextmanager
def session(engine):
    Base.metadata.create_all(engine)     # a no-op while the tables are there; a pytest-timeout inside a SQLAlchemy call
    with Session(engine) as db:         # drops the connection, and a StaticPool :memory: reconnects to an empty database
        try:
            yield db
        finally:
            db.rollback()


def book(db) -> list[Account]:
    """Three accounts on one household: checking, a card and savings."""
    inst = Institution(name="Manual", source=Source.manual)
    accounts = [Account(institution=inst, name=n, type=t, owner=Owner.joint, source=Source.manual)
                for n, t in (("Checking", AccountType.checking), ("Card", AccountType.credit),
                             ("Savings", AccountType.savings))]
    db.add_all(accounts)
    db.flush()
    return accounts


def txn(db, account: Account, posted: date, cents: int, raw: str, category: str = "uncategorized") -> Transaction:
    t = Transaction(account_id=account.id, posted_at=posted, amount_cents=cents, raw_description=raw,
                    category=category, category_source=CategorySource.none, is_business=False, business_pct=0)
    db.add(t)
    db.flush()
    return t


def add_rows(db, accounts, rows) -> None:
    for month, day, category, cents, which in rows:
        txn(db, accounts[which], MONTH_STARTS[month] + timedelta(days=day), cents, f"ROW {month} {day}", category)


def months(db, n: int = 6) -> list[dict]:
    return sp.flow_months(db, TODAY, n)


@settings(max_examples=MEMORY_EXAMPLES)
@given(st.lists(SPENDING_ROW, max_size=30))
def test_a_months_categories_add_up_to_the_month(memory, rows):
    """The parts of a month are its figures: money in and money out are their categories' sums, and net is their
    difference."""
    with session(memory) as db:
        add_rows(db, book(db), rows)
        got = months(db)
    assert [m["month"] for m in got] == [f"2026-{m:02d}" for m in range(5, 11)]
    for m in got:
        assert sum(c["in_cents"] for c in m["categories"]) == m["in_cents"], m
        assert sum(c["out_cents"] for c in m["categories"]) == m["out_cents"], m
        assert m["net_cents"] == m["in_cents"] - m["out_cents"]
        assert m["in_cents"] >= 0 and m["out_cents"] >= 0


@settings(max_examples=MEMORY_EXAMPLES)
@given(st.lists(SPENDING_ROW, max_size=30))
def test_a_months_money_out_is_the_rows_by_the_spending_rules(memory, rows):
    """An independent count of money out for plain rows on checking, card and savings accounts: each spending category's money out less its
    refunds, never below $0, plus what Not sorted yet paid out; transfers, income and investments don't count."""
    with session(memory) as db:
        add_rows(db, book(db), rows)
        got = months(db)
    for i, m in enumerate(got):
        mine = [r for r in rows if r[0] == i]
        want_out = 0
        for category in {r[2] for r in mine}:
            outs = sum(-c for _, _, cat, c, _ in mine if cat == category and c < 0)
            ins = sum(c for _, _, cat, c, _ in mine if cat == category and c > 0)
            if category in sp.SPENDING_CATEGORIES:
                want_out += max(0, outs - ins)
            elif category == sp.UNSORTED:
                want_out += outs
        assert m["out_cents"] == want_out, (m, mine)


PAIR = st.tuples(st.integers(0, 5), st.integers(0, 22), st.integers(1_000_001, 9_000_000), st.integers(0, 4),
                 st.sampled_from([(0, 1), (0, 2), (2, 0)]))     # checking -> card, checking -> savings, savings -> checking


@settings(max_examples=MEMORY_EXAMPLES)
@given(st.lists(SPENDING_ROW, max_size=20), st.lists(PAIR, min_size=1, max_size=4, unique_by=lambda p: p[2]))
@example([], [(0, 0, 1_000_001, 0, (0, 1))])
def test_a_paired_transfer_or_card_payment_nets_to_zero(memory, rows, pairs):
    """A payment out of one account and the same amount into another, a few days apart, is one transfer: adding it
    changes no month's money in, out or categories. (One amount per pair, so a pair can't pair with another.)"""
    with session(memory) as db:
        accounts = book(db)
        add_rows(db, accounts, rows)
        before = months(db)
        ids = []
        for month, day, cents, gap, (src, dst) in pairs:
            posted = MONTH_STARTS[month] + timedelta(days=day)
            ids.append(txn(db, accounts[src], posted, -cents, "TRANSFER OUT").id)
            ids.append(txn(db, accounts[dst], posted + timedelta(days=gap), cents, "TRANSFER IN").id)
        pair_transfers(db, ids)
        assert all(t.transfer_peer_id is not None and t.category == "transfer"
                   for t in db.scalars(select(Transaction).where(Transaction.id.in_(ids)))), "the pair did not pair"
        assert months(db) == before


@settings(max_examples=MEMORY_EXAMPLES)
@given(st.lists(SPENDING_ROW, max_size=20), st.lists(st.tuples(st.integers(0, 5), st.integers(0, 27),
                                                              st.integers(1, 900_000), st.integers(0, 2)), max_size=4))
def test_a_row_sorted_as_a_transfer_leaves_the_month_as_it_was(memory, rows, extra):
    """A card payment the feed didn't pair, categorized transfer, is out of every figure."""
    with session(memory) as db:
        accounts = book(db)
        add_rows(db, accounts, rows)
        before = months(db)
        for month, day, cents, which in extra:
            txn(db, accounts[which], MONTH_STARTS[month] + timedelta(days=day), -cents, "PAYMENT TO CARD", "transfer")
        assert months(db) == before


# --- Import twice ---------------------------------------------------------------------------------------------------

DESCRIPTIONS = st.text("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", min_size=3, max_size=14).map(lambda s: "SHOP " + s)
FILE_ROWS = st.lists(st.tuples(st.dates(date(2026, 1, 1), date(2026, 9, 28)), st.integers(1, 90_000), DESCRIPTIONS),
                     min_size=1, max_size=12)


def csv_file(rows) -> bytes:
    lines = ["Date,Description,Amount"]
    lines += [f"{d:%m/%d/%Y},{desc},-{cents // 100}.{cents % 100:02d}" for d, cents, desc in rows]
    return ("\n".join(lines) + "\n").encode()


def qfx_file(rows) -> bytes:
    body = "".join(f"<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>{d:%Y%m%d}<TRNAMT>-{cents // 100}.{cents % 100:02d}"
                   f"<FITID>F{i}-{d:%Y%m%d}<NAME>{desc}</STMTTRN>\n" for i, (d, cents, desc) in enumerate(rows))
    return ("OFXHEADER:100\nDATA:OFXSGML\n\n<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><ACCTID>0001234567<BANKTRANLIST>\n"
            + body + "</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>\n").encode()


def count(db) -> int:
    db.rollback()
    return db.scalar(select(func.count()).select_from(Transaction))


@settings(max_examples=20, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(FILE_ROWS, st.sampled_from(["csv", "qfx"]))
def test_importing_the_same_file_twice_adds_no_rows(client, db, ddb, ours, rows, kind):
    """One account per example. The second import finds every row already in Steward, by bank id or by date, amount
    and description. (The first may take fewer rows than the file holds: two rows alike in one file are held back
    as a possible duplicate, which is the import's own rule.)"""
    if not db.scalar(select(func.count()).select_from(Account)):
        make_person(ddb, "jr", [(ours.id, "manager")])
        login(client, "jr")
    account = make_account(db, f"Checking {db.scalar(select(func.count()).select_from(Account))}")
    name, raw = ("p.csv", csv_file(rows)) if kind == "csv" else ("p.qfx", qfx_file(rows))
    before = count(db)
    first = import_file(client, name, account.id, raw=raw)
    assert first.status_code == 201, first.text
    after_first = count(db)
    assert 1 <= after_first - before <= len(rows), (first.json(), rows)
    second = import_file(client, name, account.id, raw=raw)
    assert second.status_code == 201, second.text
    assert (second.json()["imported"], second.json()["skipped"]) == (0, len(rows)), (second.json(), rows)
    assert count(db) == after_first, rows
