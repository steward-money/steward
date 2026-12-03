"""Property tests for labels in the exact pass (Ask, 2026-11-24). A household book named like "Family Finances" turned
"our finances" into "our [name]": the book's name went to the exact pass as a person's, so each of its words was
matched alone. Labels (the household book's name, set-asides, nicknames) now go with label=True
(steward_boundary.everyday). Names here are generated syllables, never real people.

- No form of a label is made only of everyday words, whole, alone or in a window, in either reading of its tokens.
- Everyday words in a question are never replaced because of a label: only where one is a known person's name.
- Every known person's name, and every word of a label that isn't everyday, is still replaced in any casing.
"""
from __future__ import annotations

from hypothesis import example, given, strategies as st

from steward.advisor.identifiers import Identifier
from steward.advisor.redact import exact_redact
from steward_boundary.everyday import EVERYDAY, NAMES, everyday
from steward_boundary.fingerprint import identifier_forms, tokens
from steward_boundary.vocab import GENERIC_WORDS
from tests.advisor.test_names_properties import CASES, exact, parts_of, questions, word


def _plain_in_a_question(w: str) -> bool:
    """Words the question's own rules leave alone (not a digit word, a PIN or password word, a birth word)."""
    typed = f"my {w} is {w} here"
    return exact_redact(typed, [])[0] == typed


DIGIT_WORDS = set("zero one two three four five six seven eight nine oh".split())
WORDS = sorted(w for w in EVERYDAY - NAMES if w.isalpha() and w not in DIGIT_WORDS and _plain_in_a_question(w))
NAME_WORDS = sorted(w for w in NAMES if w not in GENERIC_WORDS)
SEPARATORS = [" ", " and ", " & ", "'s ", "-", ", ", "/"]
LABELLED = [("name", "[name]", True), ("name", "[name]", False), ("payee", "[payee]", False)]   # book, set-aside, nickname


def _cased(draw, w: str) -> str:
    return draw(st.sampled_from(CASES))(w)


@st.composite
def labels(draw, proper: list[str] | None = None):
    """A label of 1 to 8 words: everyday words, with made-up names (or the given ones) among them sometimes."""
    words = [draw(st.sampled_from(WORDS)) for _ in range(draw(st.integers(1, 8)))]
    for p in proper if proper is not None else [draw(word()) for _ in range(draw(st.integers(0, 2)))]:
        words.insert(draw(st.integers(0, len(words))), p)
    out = _cased(draw, words[0])
    for w in words[1:]:
        out += draw(st.sampled_from(SEPARATORS)) + _cased(draw, w)
    return out


@st.composite
def label_identifiers(draw, proper: list[str] | None = None):
    out = []
    for _ in range(draw(st.integers(1, 3))):
        kind, rep, name = draw(st.sampled_from(LABELLED))
        out.append(Identifier(draw(labels(proper)), kind, rep, name=name, label=True))
    return out


@given(labels(), st.booleans())
@example("AlexFinances", True)                  # one token, "alex finances" when split
@example("VorkelHouseholdMoneyForTheYearAhead", True)
@example("Our money for the house and the kids and the dog, Vorkel's too", True)   # windows of 5 tokens
def test_no_form_of_a_label_is_made_only_of_everyday_words(label, name):
    for form in identifier_forms(label, name=name, label=True):
        assert not all(everyday(t) for t in form.split()), (label, form)


@given(st.data(), st.lists(st.sampled_from(WORDS), min_size=1, max_size=12))
def test_everyday_words_stay_in_a_question_unless_they_are_a_known_persons_name(data, asked):
    """Labels built from the same words as the question never replace one. A person whose name is one of them
    (members are matched by every part, whatever it is) replaces exactly that word, wherever it is."""
    idents = data.draw(label_identifiers())
    person = data.draw(st.one_of(st.none(), st.sampled_from([w for w in asked if len(w) >= 2] or [None])))
    if person is not None:      # as identifiers.add loads a member: a name of only generic words is kept as everyday
        idents.append(Identifier(person.title(), "name", "Person 2", name=True, everyday=person in GENERIC_WORDS))
    typed = " ".join(_cased(data.draw, w) for w in asked)
    want = " ".join("Person 2" if person is not None and w.lower() == person else w for w in typed.split())
    assert exact(typed, idents) == want


@given(st.data(), st.lists(st.one_of(word(), st.sampled_from(NAME_WORDS)), min_size=1, max_size=3))
def test_a_known_persons_name_is_still_replaced_in_any_casing_beside_labels(data, parts):
    """Members by every part, as before, among labels that hold the same name and everyday words."""
    name = " ".join(p.title() for p in parts)
    idents = [Identifier(name, "name", "Person 2", name=True)] + data.draw(label_identifiers(proper=parts[:1]))
    typed = data.draw(questions(name, whole=data.draw(st.booleans())))
    left = set(tokens(exact(typed, idents)))
    assert not left & set(parts_of(name)), (typed, name)


@given(st.data(), st.lists(st.one_of(word(), st.sampled_from(NAME_WORDS)), min_size=1, max_size=2))
def test_a_word_of_a_label_that_isnt_everyday_is_matched_alone_in_any_casing(data, proper):
    """The household book "Vorkel and Grace's Finances": "Vorkel" and "Grace" are still replaced alone."""
    label = data.draw(labels(proper=proper))
    idents = [Identifier(label, "name", "[name]", name=True, label=True)]
    target = data.draw(st.sampled_from([p for p in proper if len(p) >= 2]))
    typed = f"How much did {data.draw(st.sampled_from(CASES))(target)} spend on groceries?"
    assert target.lower() not in tokens(exact(typed, idents)), (label, typed)


@given(st.sampled_from(sorted(NAMES)), st.sampled_from(["", "s"]), st.sampled_from(CASES))
def test_a_word_that_is_also_a_name_is_never_everyday_unless_generic(name, plural, case):
    for t in tokens(case(name + plural)):
        assert everyday(t) == (t in GENERIC_WORDS), t
