"""Property tests for the outgoing text rule and the fingerprint scan (spec 4.5). All data is generated.

What they hold the code to, from steward_boundary/text.py's docstrings and the final privacy review of
2026-10-24 (F1, F2, F6):

- Both paths are stable: redacting the redacted text changes nothing.
- A known number of more than 4 digits, written with any separators, as digits, as digit words, or half and half,
  and with the joining words dictation writes ("and", "then", "dash"), leaves at most 4 of its digits on either path
  (a digit word counts as a digit), and the fingerprint scan finds it.
- A number the book does not hold, 5 or more digits in 2 or more groups, leaves at most 4 digits on the question path.
- Both paths mask a number spoken with any joining words, and the stored path never lets more through than the
  question path.
"""
from __future__ import annotations

import re

from hypothesis import assume, event, example, given, strategies as st

from steward_boundary.fingerprint import hashes_for, scan
from steward_boundary.normal import plain
from steward_boundary.text import _EXTRA_KEEP, is_question_safe, is_stored_safe, question_text, stored_text

SALT = "0" * 32
WORDS = "zero one two three four five six seven eight nine".split()
WORD_OF = {str(i): w for i, w in enumerate(WORDS)}
# Between two tokens of one number: nothing but separators (no letter, digit or bullet).
SEPARATORS = [" ", "-", "/", ".", ",", " - ", " / ", ", ", "(", ")", "#", "_", "‐", " ", " .. ", ")-(", "–"]
JOINERS = ["and", "then", "dash"]
FRAMES = ["", "call ", "my number is ", "the account is ", "Is ", "ok "]
TAILS = ["", " please", " ok?", ".", " today"]


@st.composite
def written_numbers(draw):
    """A number of 5 to 16 digits and one way to write it: (digits, text). Each piece of it is a group of digits or
    its digit words, in any case, with separators between tokens and, in a number written wholly in words, sometimes
    a joining word. The written number has 3 or more tokens unless it is wholly digits: where the rule starts to
    call a chain of words and digits one number (CHAIN, final review F6). Two shapes it leaves out are pinned below
    as defects: a mixed chain of 2 tokens, and a joining word inside a mixed chain."""
    digits = draw(st.text("0123456789", min_size=5, max_size=16))
    cuts = sorted(draw(st.sets(st.integers(1, len(digits) - 1), max_size=len(digits) - 1)))
    parts = [digits[a:b] for a, b in zip([0, *cuts], [*cuts, len(digits)])]
    out: list[str] = []
    kinds: list[str] = []
    for part in parts:
        if draw(st.booleans()):
            case = draw(st.sampled_from([str.lower, str.upper, str.title]))
            for d in part:
                out.append(case("oh" if d == "0" and draw(st.booleans()) else WORD_OF[d]))
                kinds.append("word")
        else:
            out.append(part.translate(FULLWIDTH) if draw(st.booleans()) else part)
            kinds.append("digits")
    mixed = "word" in kinds and "digits" in kinds
    assume(len(out) >= 3 or "word" not in kinds)
    text = out[0]
    for i in range(1, len(out)):
        sep = draw(st.sampled_from(SEPARATORS))
        if "digits" not in kinds and draw(st.integers(0, 4)) == 0:
            joiner = draw(st.sampled_from(JOINERS))
            text += sep + joiner + draw(st.sampled_from([" ", "-", ", ", " / "])) + out[i]
        else:
            text += sep + out[i]
    event("mixed" if mixed else "words" if "digits" not in kinds else "digits")
    return digits, draw(st.sampled_from(FRAMES)) + text + draw(st.sampled_from(TAILS))


FULLWIDTH = {ord(str(i)): chr(0xFF10 + i) for i in range(10)}
# A digit word touching a letter, a digit or a mask "•" is part of another word, as in the rule itself (text.py _EDGE).
DIGIT_WORD = re.compile(r"(?<![^\W_]|•)(?:zero|one|two|three|four|five|six|seven|eight|nine|oh)(?![^\W_]|•)",
                        re.IGNORECASE)

def digits_left(text: str) -> int:
    """Digits a text still carries, as digits or as digit words."""
    text = plain(text)
    return sum(c.isdigit() for c in text) + len(DIGIT_WORD.findall(text))


# Text in the shapes the rule reads: digits, digit words, joiners, separators, money, masks, brackets, ordinary words.
PIECES = st.sampled_from(
    [*"0123456789", *WORDS, "oh", "and", "then", "dash", "and", "the", "paid", "$", "$12", "1,200", "12.5%", "2026",
     "•", "[number]", "Account 12", "Person 1", " ", " ", "-", "/", ".", ",", "(", ")", "‐", "k", "x", "_"])
MESSY = st.lists(PIECES, max_size=24).map("".join) | st.lists(PIECES.map(lambda p: p + " "), max_size=16).map("".join)
ISSUED = frozenset({"Account 12", "Person 1"})


@given(MESSY)
def test_the_question_path_is_stable(text):
    out = question_text(text, issued=ISSUED)
    assert question_text(out, issued=ISSUED) == out
    assert is_question_safe(out, issued=ISSUED)


@given(MESSY)
def test_the_stored_path_is_stable_and_holds_at_most_4_digits(text):
    out = stored_text(text)
    assert stored_text(out) == out
    assert is_stored_safe(out)
    assert sum(c.isdigit() for c in out) <= 4


@given(written_numbers())
def test_a_known_number_written_any_way_keeps_at_most_4_digits_on_the_question_path(case):
    digits, text = case
    out = question_text(text, known={digits})
    assert digits_left(out) <= 4, (digits, text, out)


@given(written_numbers())
def test_a_known_number_written_any_way_keeps_at_most_4_digits_on_the_stored_path(case):
    digits, text = case
    out = stored_text(text)
    assert digits_left(out) <= 4, (digits, text, out)


@given(written_numbers())
def test_the_fingerprint_scan_finds_a_known_number_written_any_way(case):
    digits, text = case
    assert scan([("$.q", text)], SALT, hashes_for([(digits, False)], SALT)) == "$.q", (digits, text)


@given(MESSY | written_numbers().map(lambda c: c[1]))
def test_the_stored_path_masks_at_least_what_the_question_path_masks(text):
    assert digits_left(stored_text(text)) <= digits_left(question_text(text, issued=ISSUED))


GROUP4 = st.text("0123456789", min_size=4, max_size=12).filter(lambda g: not re.fullmatch(r"19\d\d|20\d\d|2100", g))
SEPS = st.sampled_from([" ", "-", ".", "/", "(", ")", " - ", ") ", "-("])


@given(st.lists(GROUP4, min_size=2, max_size=3), st.lists(SEPS, min_size=2, max_size=2))
def test_a_number_the_book_does_not_hold_keeps_at_most_4_digits_when_its_groups_are_long(groups, seps):
    """No `known`: the rule alone. (Groups of 1 to 3 digits are the first defect below; a 4-digit group next to a year
    is the keep-list's, so year-like groups are left out.)"""
    text = groups[0] + "".join(s + g for s, g in zip(seps, groups[1:]))
    out = question_text(text)
    assert sum(c.isdigit() for c in out) <= 4, (text, out)


# Defects found by the properties above. Each one was pinned with the smallest input Hypothesis shrank it to, strict,
# so the suite failed the day it was fixed and the marker had to come off. The cases kept as @example are the pins.

SMALL = st.text("0123456789", min_size=1, max_size=3)
ANY_GROUP = st.text("0123456789", min_size=1, max_size=12)
JOIN = st.sampled_from([" ", "-", "/", ".", "(", ")", " - ", ") "])


@given(SMALL, JOIN, ANY_GROUP, st.booleans())
@example("00", " ", "000", True)
@example("555", "-", "0102", True)
@example("12", "-", "3456789", True)
@example("0", " ", "0000", False)
def test_a_small_group_of_digits_and_another_are_one_number(small, sep, other, small_first):
    assume(len(small) + len(other) >= 5)
    # A year-like group is the keep-list's: beside a group of 1 or 2 digits it keeps its exemption ("1900 0"), and a
    # tax form's number right after it ("2026 529") does too (the optional year rule; revert this with it).
    if re.fullmatch(r"19\d\d|20\d\d|2100", other):
        assume(len(small) > 2 and not (not small_first and sep == " " and small in ("529", "457")))
    text = small + sep + other if small_first else other + sep + small
    # The optional keep rules (a plain amount "000.00", a month and year "1/2025", a fiscal pair "2025-26") keep a
    # token that stands alone; revert them with their commit.
    assume(not any(rx.fullmatch(text) for rx in _EXTRA_KEEP))
    out = question_text(text)
    assert sum(c.isdigit() for c in out) <= 4, (text, out)


@given(st.text("0123456789", min_size=1, max_size=3), JOIN, st.text("0123456789", min_size=1, max_size=3), st.booleans())
@example("4", ".", "5", True)
@example("6", ".", "25", True)
@example("12", "-", "34", True)
def test_a_joined_number_of_at_most_4_digits_is_unchanged_on_the_question_path(a, sep, b, framed):
    """Two groups with a separator are one number, and the cap is on its combined digits: 4 or fewer come back whole."""
    assume(len(a) + len(b) <= 4)
    text = ("rates of " if framed else "") + a + sep + b
    assert question_text(text) == text, text


@given(st.text("0123456789", min_size=5, max_size=12), st.booleans())
@example("00000", True)
def test_one_digit_word_and_one_group_are_one_number_on_the_stored_path(digits, word_first):
    word, rest = WORD_OF[digits[0]], digits[1:]
    text = f"{word} {rest}" if word_first else f"{rest} {word}"
    assert digits_left(stored_text(text)) <= 4, (digits, text, stored_text(text))


@st.composite
def mixed_then_joiner_then_word(draw):
    """A mixed number whose last digit is after a joining word: '0 00 zero and zero' (digits, then words, "and",
    one more word). The digits before the words are one group or two."""
    digits = draw(st.text("0123456789", min_size=5, max_size=9))
    lead = draw(st.integers(1, len(digits) - 3))
    head = digits[:lead]
    cut = draw(st.integers(0, lead - 1)) if lead > 1 and draw(st.booleans()) else 0
    groups = [g for g in (head[:cut], head[cut:]) if g]
    words = [WORD_OF[d] for d in digits[lead:-1]]
    return digits, " ".join([*groups, *words]) + " and " + WORD_OF[digits[-1]]


@given(mixed_then_joiner_then_word())
@example(("00000", "0 00 zero and zero"))
@example(("0019000", "zero zero and 1900 0"))
def test_a_joining_word_inside_a_mixed_number_does_not_split_it(case):
    digits, text = case
    assert digits_left(question_text(text, known={digits})) <= 4, (digits, text)
    assert scan([("$.q", text)], SALT, hashes_for([(digits, False)], SALT)) == "$.q", (digits, text)


@st.composite
def spoken_with_digits_after_a_joiner(draw):
    """The F6 example: 'nine zero zero and 12 3456' for 900123456: words, a joining word, then digit groups."""
    digits = draw(st.text("0123456789", min_size=6, max_size=12))
    lead = draw(st.integers(2, 4))
    rest = digits[lead:]
    cut = draw(st.integers(1, len(rest) - 1))
    return digits, " ".join(WORD_OF[d] for d in digits[:lead]) + " and " + rest[:cut] + " " + rest[cut:]


@given(spoken_with_digits_after_a_joiner())
@example(("900123456", "nine zero zero and 12 3456"))
def test_a_known_number_spoken_then_a_joiner_then_digits_is_masked_and_found(case):
    digits, text = case
    assert digits_left(question_text(text, known={digits})) <= 4, (digits, text)
    assert scan([("$.q", text)], SALT, hashes_for([(digits, False)], SALT)) == "$.q", (digits, text)


@st.composite
def spoken_with_two_joiners(draw):
    """5 to 9 digit words with a run of two joining words ("and then") between two of them."""
    words = [WORD_OF[d] for d in draw(st.text("0123456789", min_size=5, max_size=9))]
    at = draw(st.integers(1, len(words) - 1))
    joiners = draw(st.lists(st.sampled_from(JOINERS), min_size=2, max_size=2))
    return " ".join([*words[:at], *joiners, *words[at:]])


@given(spoken_with_two_joiners())
@example("one two three and then four five")
def test_two_joining_words_in_a_row_do_not_split_a_spoken_number(text):
    assert digits_left(question_text(text)) <= 4, text
    assert digits_left(stored_text(text)) <= 4, text


# A keep-list amount with its own suffix ("$12 k"): the question path chains it with the digits around it; the stored
# path used to chain digit runs only, so the k split the chain. The case is kept as a regression test.
@given(st.just("0 zero $12 k 0 "))
@example("0 zero $12 k 0 ")
def test_a_keep_list_amount_with_a_suffix_inside_a_mixed_chain(text):
    assert digits_left(stored_text(text)) <= digits_left(question_text(text))
