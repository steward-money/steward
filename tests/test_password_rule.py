"""Simple install spec 7.4, claim S19: a new password is 12 to 1,024 characters and not on the list of common and
leaked passwords that ships inside Steward (src/steward/data/common-passwords.txt, digests of the listed passwords:
auth/common_passwords.py says why). The check runs in Steward's process: no password, or anything made from one,
leaves the computer. Every place a password is set gets the rule, because users.create_user and users.set_password
both call it."""
import importlib.util
import pathlib
import re
import socket
import unicodedata

import pytest
from fastapi.testclient import TestClient
from hypothesis import given, settings as hsettings, strategies as st
from typer.testing import CliRunner

from steward import clock
from steward.api.body import NOT_UNDERSTOOD
from steward.app import create_app
from steward.auth import common_passwords, setup_link
from steward.auth.common_passwords import digest, is_common, normal
from steward.auth.ratelimit import PASSWORD_CHECK
from steward.auth.users import (MAX_PASSWORD_LEN, MIN_PASSWORD_LEN, TOO_COMMON, TOO_LONG, TOO_SHORT, WeakPassword,
                                check_new_password, create_user)
from steward.cli import app as cli
from tests.factories import make_person

ROOT = pathlib.Path(__file__).resolve().parent.parent
LIST_FILE = ROOT / "src" / "steward" / "data" / "common-passwords.txt"
LISTED = sorted(common_passwords._load())        # the shipped set, as digests
# The most common entries of 12 or more characters in the source, by its rank: what the list must refuse. This file
# holds them on purpose, so the scan for test passwords below leaves it out.
KNOWN = ("123qweasdzxc", "1qaz2wsx3edc", "q1w2e3r4t5y6", "1q2w3e4r5t6y", "qazwsxedcrfv", "123456qwerty",
         "qwerty123456", "qwertyqwerty", "123456654321", "leavemealone", "qazwsxedc123", "zxcasdqwe123",
         "sonyericsson", "123456789qwe", "qwerasdfzxcv", "123456123456", "112233445566", "unbelievable",
         "finalfantasy", "administrator", "needforspeed", "123456789012", "supernatural", "counterstrike")
FULLWIDTH = {c: c + 0xFEE0 for c in range(0x21, 0x7F)}      # ! to ~ as their full-width forms
GOOD = "a long quiet evening walk"


def test_the_rule_says_its_limits_in_plain_words():
    assert (MIN_PASSWORD_LEN, MAX_PASSWORD_LEN) == (12, 1024)
    assert TOO_SHORT == "Use at least 12 characters."
    assert TOO_LONG == "Use at most 1,024 characters."
    assert TOO_COMMON == "That password is on a list of common ones. A short sentence works well."


def _refused_as_common(pw):
    with pytest.raises(WeakPassword) as e:
        check_new_password(pw)
    assert str(e.value) == TOO_COMMON


@st.composite
def listed_in_any_case_or_width(draw):
    """A known entry with each character in its own case and width: what someone might type for it."""
    pw = draw(st.sampled_from(KNOWN))
    out = []
    for ch in pw:
        ch = ch.upper() if draw(st.booleans()) else ch
        out.append(ch.translate(FULLWIDTH) if draw(st.booleans()) else ch)
    return "".join(out)


@hsettings(max_examples=500, deadline=None)
@given(st.one_of(st.text(min_size=MIN_PASSWORD_LEN, max_size=MAX_PASSWORD_LEN), listed_in_any_case_or_width()))
def test_every_listed_password_is_refused_and_any_other_long_one_is_accepted(pw):
    if is_common(pw):
        _refused_as_common(pw)
    else:
        check_new_password(pw)                       # whatever its characters


@hsettings(max_examples=300, deadline=None)
@given(listed_in_any_case_or_width())
def test_a_listed_password_is_refused_in_any_mix_of_case_and_width(pw):
    _refused_as_common(pw)


@pytest.mark.parametrize("pw", KNOWN)
def test_listed_passwords_are_refused(pw):
    _refused_as_common(pw)


def test_listed_passwords_are_refused_in_any_case_or_width():
    for pw in KNOWN:
        for variant in (pw.upper(), pw.title(), unicodedata.normalize("NFKC", pw).translate(FULLWIDTH)):
            _refused_as_common(variant)


@pytest.mark.parametrize("pw", ["😀" * 12, "́" * 12, " " * 12, "a" * 11 + "é", "x" * 1024, "😀" * 1024])
def test_unusual_passwords_follow_the_same_rule(pw):
    assert MIN_PASSWORD_LEN <= len(pw) <= MAX_PASSWORD_LEN     # "a" * 11 + "é" is 12 code points
    if is_common(pw):
        _refused_as_common(pw)
    else:
        check_new_password(pw)


def test_eleven_and_1025_are_refused_with_plain_words():
    for pw, words in (("x" * 11, TOO_SHORT), ("😀" * 11, TOO_SHORT), ("x" * 1025, TOO_LONG), ("😀" * 1025, TOO_LONG)):
        with pytest.raises(WeakPassword) as e:
            check_new_password(pw)
        assert str(e.value) == words


def test_the_hash_is_of_the_password_as_typed(ddb):
    from steward.auth.passwords import verify_password
    typed = "Ｆｕｌｌ ｗｉｄｔｈ ｅｖｅｎｉｎｇ ｗａｌｋ"
    u = create_user(ddb, "alex", None, "Alex", typed)
    assert verify_password(u.password_hash, typed)
    assert not verify_password(u.password_hash, normal(typed))


def test_checking_a_password_opens_no_connection(monkeypatch, client):
    def refuse(*a, **k):
        raise AssertionError("a connection was opened")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    common_passwords._load.cache_clear()             # the list is read again, from disk, with the sockets refused
    check_new_password(GOOD)
    assert client.post("/api/password-check", json={"password": KNOWN[0]}).json() == {"common": True}
    assert client.post("/api/password-check", json={"password": GOOD}).json() == {"common": False}


@pytest.mark.parametrize("body", [{}, {"password": 12}, {"password": None}, {"password": ["x"]}])
def test_the_password_check_refuses_a_body_it_cannot_read(client, body):
    r = client.post("/api/password-check", json=body)
    assert (r.status_code, r.json()) == (422, {"error": NOT_UNDERSTOOD})


def test_every_place_a_password_is_set_refuses_a_listed_one(client, ddb, ours, app):
    listed = KNOWN[len(KNOWN) // 2]
    token = setup_link.issue(ddb, clock.now())
    first = {"token": token, "username": "casey", "display_name": "Casey", "email": None}
    r = client.post("/api/setup", json=first | {"password": listed})
    assert (r.status_code, r.json()) == (400, {"error": TOO_COMMON, "field": "password"})
    assert client.post("/api/setup", json=first | {"password": GOOD}).status_code == 200     # the link was kept

    r = client.post("/api/auth/password", json={"current_password": GOOD, "new_password": listed})
    assert (r.status_code, r.json()) == (400, {"error": TOO_COMMON, "field": "new_password"})

    kit = make_person(ddb, "kit", [(ours.id, "viewer")])
    r = client.post(f"/api/users/{kit.id}/reset-password", json={"current_password": GOOD, "password": listed})
    assert (r.status_code, r.json()) == (400, {"error": TOO_COMMON, "field": "password"})

    client.cookies.clear()
    assert client.post("/api/auth/forgot", json={"username": "kit"}).status_code == 202
    link = re.search(r"token=(\S+)", app.state.mailer.sent[-1][2]).group(1)
    r = client.post("/api/auth/reset", json={"token": link, "password": listed.upper()})
    assert (r.status_code, r.json()) == (400, {"error": TOO_COMMON, "field": "password"})
    assert client.post("/api/auth/reset", json={"token": link, "password": GOOD}).status_code == 200   # not burnt


def test_a_too_long_password_is_refused_on_its_field(client, signed_in):
    r = client.post("/api/auth/password", json={"current_password": "pw-one-two-3", "new_password": "x" * 1025})
    assert (r.status_code, r.json()) == (400, {"error": TOO_LONG, "field": "new_password"})


def test_the_cli_refuses_a_listed_password(settings):
    runner = CliRunner()
    listed = KNOWN[-1]
    assert runner.invoke(cli, ["init-key"]).exit_code == 0
    assert runner.invoke(cli, ["migrate"]).exit_code == 0
    r = runner.invoke(cli, ["create-user", "alex", "alex@x.com", "Alex", "--password", listed])
    assert r.exit_code == 1 and TOO_COMMON in r.output
    assert runner.invoke(cli, ["create-user", "alex", "alex@x.com", "Alex", "--password", GOOD]).exit_code == 0
    r = runner.invoke(cli, ["reset-password", "alex", "--password", listed])
    assert r.exit_code == 1 and TOO_COMMON in r.output


@pytest.fixture
def gated_client(settings, books):
    with TestClient(create_app(settings, books, first_run_gate=True), base_url="https://nas.tail1234.ts.net") as c:
        yield c


def test_the_password_check_passes_the_first_run_gate_and_is_limited(gated_client):
    assert gated_client.get("/api/auth/me").status_code == 503                 # nobody exists yet: the gate is shut
    for _ in range(PASSWORD_CHECK.tries):
        r = gated_client.post("/api/password-check", json={"password": GOOD})
        assert (r.status_code, r.json()) == (200, {"common": False})
    r = gated_client.post("/api/password-check", json={"password": GOOD})
    assert r.status_code == 429 and r.json()["error"].startswith("Too many tries.")


def test_the_password_check_limit_is_the_planned_one():
    assert (PASSWORD_CHECK.tries, PASSWORD_CHECK.window.total_seconds()) == (120, 15 * 60)


def test_the_password_check_writes_no_password_to_the_log(client, caplog):
    caplog.set_level("DEBUG")
    planted = "zqxwv quiet planted phrase"
    assert client.post("/api/password-check", json={"password": planted}).status_code == 200
    assert planted not in caplog.text and "/api/password-check" in caplog.text


LITERAL = re.compile(r"""(['"`])((?:(?!\1)[^\\\n]){12,1024})\1""")


def _password_literals():
    """Every 12+ character string literal on a line about a password or a sign-in, in the tests, the e2e specs and
    the demo's seed people (this file aside: it holds listed passwords on purpose)."""
    here = pathlib.Path(__file__).resolve()
    files = [*sorted((ROOT / "tests").rglob("*.py")), *sorted((ROOT / "web" / "e2e").rglob("*.ts")),
             ROOT / "src" / "steward" / "demo.py"]
    for path in files:
        if path.resolve() == here:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.search(r"pass|pw|login", line, re.I):
                for m in LITERAL.finditer(line):
                    yield path.relative_to(ROOT), m.group(2)


def test_no_test_or_seed_password_is_on_the_list():
    found = list(_password_literals())
    assert any(text == "pw-demo-alex-2026" for _, text in found)              # the scan sees the seed people
    assert any(text == "pw-viewer-demo-2026" for _, text in found)            # and the e2e specs
    assert [(str(p), text) for p, text in found if is_common(text)] == []


def test_the_list_is_a_sensible_size():
    raw = LIST_FILE.read_bytes()
    assert 1_000 <= len(LISTED) and len(raw) < 1_000_000
    assert b"\r" not in raw and raw.endswith(b"\n")
    lines = raw.decode("ascii").split("\n")[:-1]
    assert lines == sorted(set(lines)) == LISTED
    assert all(re.fullmatch(r"[0-9a-f]{16}", d) for d in lines)
    assert {digest(normal(k)) for k in KNOWN} <= set(LISTED)


def _script():
    spec = importlib.util.spec_from_file_location("make_password_list", ROOT / "scripts" / "make_password_list.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@hsettings(max_examples=200, deadline=None)
@given(st.text(max_size=40))
def test_the_script_writes_what_the_check_reads(word):
    script = _script()
    assert (script.MIN_PASSWORD_LEN, script.DIGITS) == (MIN_PASSWORD_LEN, common_passwords.DIGITS)
    assert script.normal(word) == normal(word) and script.digest(normal(word)) == digest(normal(word))


def test_the_script_keeps_long_entries_once_and_refuses_other_bytes(tmp_path, capsys):
    script = _script()
    raw = "short\r\nQwertyQwerty\nqwertyqwerty\nＱＷＥＲＴＹＱＷＥＲＴＹ\nqwertyuiop12\n".encode()
    assert script.lines(raw) == sorted({digest("qwertyqwerty"), digest("qwertyuiop12")})
    other = tmp_path / "other.txt"
    other.write_bytes(raw)
    before = LIST_FILE.read_bytes()
    assert script.main(["make_password_list.py", str(other)]) == 1
    assert "Refused" in capsys.readouterr().out and LIST_FILE.read_bytes() == before


def _no_normalising(monkeypatch):
    real = unicodedata.normalize

    def refuse(form, s):
        if len(s) > MAX_PASSWORD_LEN:          # pytest itself normalises short report text
            raise AssertionError("normalised a password over the limit")
        return real(form, s)
    monkeypatch.setattr(unicodedata, "normalize", refuse)


def test_a_password_over_the_limit_is_never_normalised(monkeypatch):
    _no_normalising(monkeypatch)
    assert is_common("\ufdfa" * 2000) is False
    with pytest.raises(WeakPassword) as e:
        check_new_password("\ufdfa" * 2000)
    assert str(e.value) == TOO_LONG


def test_a_password_at_the_limit_is_still_checked(monkeypatch):
    calls = []
    real = unicodedata.normalize
    monkeypatch.setattr(unicodedata, "normalize", lambda f, s: calls.append(len(s)) or real(f, s))
    assert is_common("a" * MAX_PASSWORD_LEN) is False
    assert calls == [MAX_PASSWORD_LEN]


def test_the_route_answers_an_oversized_body_without_normalising(client, monkeypatch):
    _no_normalising(monkeypatch)
    r = client.post("/api/password-check", json={"password": "\ufdfa" * 15000})
    assert r.status_code == 200 and r.json() == {"common": False}
