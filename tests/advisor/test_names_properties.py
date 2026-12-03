"""Property tests for names (spec 4.3, 4.4). All names are generated syllables, never real people.

- The exact pass (advisor/redact.exact_redact, with advisor/identifiers.Identifier) never lets a name the book holds
  survive in a question: members, children and contacts by their parts of 2 letters or more as well as their full
  names, payees and institutions by their whole names, whatever the case, punctuation or possessive around them
  (public issue #2; PRIV-4 in the 0.1.0 privacy review).
- A bank line with a payment app or a transfer word and a name the book doesn't hold goes out as "<title> to [name]"
  unless the manager ticks the row (advisor/tools/merchant._store; PRIV-2). The tick is not held to offering the name:
  the payee parser drops a lone name after a star ("PYPL*VOR" parses as "Pypl").
"""
from __future__ import annotations

import re

import pytest
from hypothesis import assume, example, given, strategies as st

from steward.advisor.identifiers import Identifier
from steward.advisor.redact import Refused, exact_redact, survives
from steward.advisor.tools import merchant as M
from steward.watch.payees import payee
from steward.watch.vocab import METHOD_TITLES
from steward_boundary.fingerprint import hashes_for, scan, tokens
from steward_boundary.vocab import GENERIC_WORDS

SYLLABLES = ["vor", "kel", "dun", "zab", "mik", "tro", "wen", "qua", "fex", "lom", "nab", "pri", "sul", "tek", "yan"]
SHORT = ["xo", "zu", "qi", "vu", "ky", "wu", "bo", "ng", "ju", "ze"]       # two-letter parts ("Li Wei")
APOSTROPHE_PREFIXES = ["O", "D", "L"]
ALIASES = ["Person 2", "Person 3", "Child 1", "[name]"]


@st.composite
def word(draw, *, short: bool = True):
    """A made-up name part: 1 to 3 syllables, or a two-letter one."""
    if short and draw(st.integers(0, 4)) == 0:
        return draw(st.sampled_from(SHORT))
    return "".join(draw(st.lists(st.sampled_from(SYLLABLES), min_size=1, max_size=3)))


@st.composite
def person_names(draw, *, apostrophe: bool | None = None):
    """"Vor Kelzab", "Xo Vordun Nab", "O'Kelzab"; the last part carries a leading "O'" when asked."""
    parts = [draw(word()) for _ in range(draw(st.integers(1, 3)))]
    if draw(st.booleans()) if apostrophe is None else apostrophe:
        parts[-1] = draw(st.sampled_from(APOSTROPHE_PREFIXES)) + "'" + parts[-1]
    parts = [p[:1].upper() + p[1:] for p in parts]
    return " ".join(parts)


def parts_of(name: str) -> list[str]:
    """The parts the exact pass must hide: words of 2 letters or more that aren't everyday words."""
    return [t for t in tokens(name) if len(t) >= 2 and t not in GENERIC_WORDS]


CASES = [str, str.lower, str.upper, str.title, str.swapcase]
BEFORES = ["", "(", '"', "- ", "Did ", "Is ", "re: ", "'"]
AFTERS = ["", "'s", "’s", "s'", ",", ".", "?", "!", ")", '"', ":", " -", "...", "'s?", "’s,"]
FRAMES = ["{} paid the bill", "How much did {} spend on groceries", "Ask {} about it", "{}", "Is {} coming? And {}",
          "what about {}'s car, {} or not", "{} and {} agree"]


@st.composite
def questions(draw, name: str, *, whole: bool):
    """The name, or one of its parts, in a question, in a variant of case, punctuation and possessive."""
    target = name
    if not whole:
        target = draw(st.sampled_from(name.split()))
    target = draw(st.sampled_from(CASES))(target)
    typed = draw(st.sampled_from(BEFORES)) + target + draw(st.sampled_from(AFTERS))
    return draw(st.sampled_from(FRAMES)).replace("{}", typed)


def exact(text: str, idents: list[Identifier]) -> str:
    try:
        return exact_redact(text, idents)[0]
    except Refused:
        pytest.fail(f"the pass refused a question holding only a known name: {text!r}")


@given(st.data(), person_names(), st.sampled_from(ALIASES), st.booleans())
def test_a_known_person_never_survives_the_exact_pass(data, name, alias, whole):
    """A member, child or contact: the full name, or any part of 2 letters or more, in any variant."""
    assume(parts_of(name))
    idents = [Identifier(name, "name", alias, name=True)]
    text = data.draw(questions(name, whole=whole))
    if not whole:
        assume(any(t in parts_of(name) for t in tokens(text)))
    out = exact(text, idents)
    assert not survives(out, idents), (name, text, out)
    left = set(tokens(out)) & set(parts_of(name))
    assert not left, (name, text, out, left)


@given(st.data(), person_names(), person_names(), st.sampled_from(["payee", "institution", "account"]))
def test_a_known_payee_or_institution_never_survives_whole(data, name, other, kind):
    """Payees, institutions and accounts are matched whole ("Vor Kelzab"), not by their parts; a part alone is a
    different payee, so it is left, and only the whole name is checked."""
    assume(len(name.split()) >= 2 and parts_of(name) and not set(parts_of(name)) & set(parts_of(other)))
    idents = [Identifier(name, kind, "[payee]"), Identifier(other, "name", "Person 2", name=True)]
    text = data.draw(questions(name, whole=True))
    out = exact(text, idents)
    assert not survives(out, idents), (name, text, out)
    toks, want = tokens(out), tokens(name)
    assert not any(toks[i:i + len(want)] == want for i in range(len(toks))), (name, text, out)


@given(st.data(), st.lists(person_names(), min_size=2, max_size=5, unique=True))
def test_every_name_the_book_holds_is_replaced_in_one_question(data, names):
    """Several names at once, as a household's book holds them: each is replaced, and the question is clean."""
    assume(all(parts_of(n) for n in names))
    parts = [parts_of(n) for n in names]
    assume(len({p for ps in parts for p in ps}) == sum(len(ps) for ps in parts))      # no part shared between two
    idents = [Identifier(n, "name", f"Person {i + 2}", name=True) for i, n in enumerate(names)]
    typed = [data.draw(st.sampled_from(CASES))(n) + data.draw(st.sampled_from(AFTERS)) for n in names]
    out = exact("Did " + ", ".join(typed) + " pay?", idents)
    assert not survives(out, idents), (names, out)
    assert not set(tokens(out)) & {p for ps in parts for p in ps}, (names, out)


@given(person_names(apostrophe=True), st.sampled_from(CASES))
@example("Ben O'Brien", str)
def test_a_name_with_an_apostrophe_leaves_nothing_of_its_start(name, case):
    idents = [Identifier(name, "name", "[name]", name=True)]
    last = name.split()[-1]
    out = exact(f"Did {case(last)} pay?", idents)
    assert not re.search(r"(?<![A-Za-z])[A-Za-z]'(?=\[|Person|Child)", out), (name, out)


@given(person_names(apostrophe=True), st.sampled_from(CASES), st.sampled_from(["", " "]))
@example("Ben O'Brien", str, "")
def test_a_name_typed_without_its_apostrophe_is_still_the_name(name, case, replacement):
    idents = [Identifier(name, "name", "[name]", name=True)]
    last = name.split()[-1]
    typed = case(last).replace("'", replacement)
    out = exact(f"Did {typed} pay?", idents)
    joined = "".join(tokens(last))
    assert joined not in tokens(out), (name, typed, out)
    hashes = hashes_for([(name, True)], "0" * 32)
    assert scan([("$.q", f"Did {typed} pay?")], "0" * 32, hashes) == "$.q", (name, typed)


@pytest.mark.parametrize("typed", ["O'Brien", "OBrien", "Obrien", "O Brien", "o'brien", "O\u2019Brien"])
def test_a_name_with_an_apostrophe_is_replaced_whole_however_it_is_typed(typed):
    idents = [Identifier("Ben O'Brien", "name", "[name]", name=True)]
    out = exact(f"Did {typed} pay?", idents)
    assert out == "Did [name] pay?", (typed, out)
    hashes = hashes_for([("Ben O'Brien", True)], "0" * 32)
    assert scan([("$.q", f"Did {typed} pay?")], "0" * 32, hashes) == "$.q", typed


def test_another_person_sharing_the_apostrophe_letter_is_not_half_replaced():
    """Only the one-letter-plus-part pair is a form, so a known O'Brien does not take the O off O'Malley."""
    idents = [Identifier("Ben O'Brien", "name", "[name]", name=True)]
    for typed in ("O'Malley", "OMalley", "O Malley"):
        out = exact(f"Did {typed} pay?", idents)
        assert out == f"Did {typed} pay?", (typed, out)
    hashes = hashes_for([("Ben O'Brien", True)], "0" * 32)
    assert scan([("$.q", "Did O'Malley pay?")], "0" * 32, hashes) is None


@pytest.mark.parametrize("held, text", [("Ann C. Ash", "how much cash do we have?"), ("Lee P. Rice", "what's the price of gas"),
                                         ("Jo A. Mount", "what amount did we pay"), ("Ann C. Ash", "Cash App fees")])
def test_a_middle_initial_does_not_make_an_ordinary_word_a_name(held, text):
    """Only an apostrophe in the held name glues its letter to the next part; "Ann C. Ash" does not make "cash" a name."""
    idents = [Identifier(held, "name", "Person 3", name=True)]
    assert exact(text, idents) == text


# --- Bank lines: a payment app or a transfer word with a name -------------------------------------------------------

APP_LINES = ["ZELLE TO {n}", "ZELLE PAYMENT TO {n} {d}", "VENMO PAYMENT {n}", "VENMO {n}", "PYPL*{n}",
             "PAYPAL TRANSFER {n}", "CASH APP*{n}", "SQC*{n}", "APPLE CASH SENT {n}", "GOOGLE PAY {n}",
             "ONLINE TRANSFER TO {n}", "ONLINE TFR TO {n}", "XFER TO {n}", "FEDWIRE DEBIT BNF {n}", "WIRE TO {n}",
             "ACH PAYMENT TO {n}", "DEPOSIT FROM {n}", "CHECK TO {n}", "BILL PAY NAME: {n}", "P2P {n}",
             "WESTERN UNION {n}", "REMITLY SEND {n}", "QUICKPAY {n} {d}"]


@st.composite
def bank_lines(draw):
    """(line, name): a bank line of a payment app or transfer word and a made-up name the book doesn't hold."""
    name = draw(person_names())
    line = draw(st.sampled_from(APP_LINES)).format(n=name, d=draw(st.text("0123456789", min_size=1, max_size=4)))
    return draw(st.sampled_from([str.upper, str.upper, str.title, str.lower]))(line), name


@given(bank_lines(), st.booleans())
def test_a_transfer_or_payment_app_line_goes_out_as_name_unless_ticked(case, money_in):
    line, name = case
    assume(parts_of(name))
    p = payee(line, None)
    shown, ticked = M._store(M._row_text(p, None), p.key, (), line, way="from" if money_in else "to")
    assert not set(tokens(shown)) & set(parts_of(name)), (line, shown)
    # A name of two letters alone ("PYPL*XO") is dropped by the payee parser, which leaves nothing to show or tick.
    # (The tick isn't held to offering the name: for "PYPL*VOR" the parser's name is "Pypl", so a tick offers that.)
    assume(any(len(t) >= 3 for t in parts_of(name)))
    # A line whose parsed payee is only a method ("BILL PAY NAME: VOR" reads as "Bill pay") names no one.
    assert "[name]" in shown or shown in METHOD_TITLES.values(), (line, shown)


@given(bank_lines())
def test_a_transfer_line_to_a_known_member_goes_as_name_with_nothing_to_tick(case):
    line, name = case
    assume(parts_of(name))
    idents = (Identifier(name, "name", "[name]", name=True),)
    p = payee(line, None)
    shown, ticked = M._store(M._row_text(p, None), p.key, idents, line)
    assert not set(tokens(shown)) & set(parts_of(name)), (line, shown)
    assert ticked is None or not set(tokens(ticked)) & set(parts_of(name)), (line, ticked)


@given(bank_lines())
def test_clean_store_never_returns_a_known_name_from_a_bank_line(case):
    line, name = case
    assume(parts_of(name))
    idents = (Identifier(name, "name", "[name]", name=True),)
    out = M.clean_store(line, idents)
    assert not set(tokens(out)) & set(parts_of(name)), (line, out)
