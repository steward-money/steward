"""The trace parser, on strace's own line shapes. The trace itself runs in CI (pdf-sandbox.yml), where strace is."""
import json
import subprocess

import pytest

from tests import pdf_trace
from tests.pdf_trace import CANARY_TEXT, MARK, departs, filter_on, listed, parse, unread

LINES = f"""\
100 openat(AT_FDCWD, "/usr/lib/python3.12/os.py", O_RDONLY|O_CLOEXEC) = 3
100 newfstatat(AT_FDCWD, "{MARK}", 0xffffd1c0, 0) = -1 ENOENT (No such file or directory)
100 read(0,  <unfinished ...>
101 futex(0xaaaa, FUTEX_WAIT_PRIVATE, 0, NULL <unfinished ...>
100 <... read resumed>"%PDF-1.4", 15728641) = 8
100 clone3({{flags=CLONE_VM|CLONE_THREAD, ...}}, 88) = -1 ENOSYS (Function not implemented)
100 clone(child_stack=0xffff8000, flags=CLONE_VM|CLONE_THREAD) = 102
102 socket(AF_INET, SOCK_STREAM, 0) = -1 EPERM (Operation not permitted)
101 <... futex resumed>)             = 0
100 --- SIGCHLD {{si_signo=SIGCHLD}} ---
100 exit_group(0)                     = ?
100 +++ exited with 0 +++
"""


def test_only_calls_after_the_mark_count_and_refusals_are_listed():
    calls, refused = parse(LINES, lambda line: MARK in line)
    assert calls == ["clone", "clone3", "exit_group", "futex", "newfstatat", "read", "socket"]
    assert refused == [("clone3", "ENOSYS"), ("socket", "EPERM")]


def test_a_trace_with_no_mark_lists_nothing():
    assert parse(LINES, lambda line: False) == ([], [])


def test_a_refusal_that_arrives_on_a_resumed_line_is_listed():
    text = (f'7 newfstatat(AT_FDCWD, "{MARK}", 0x1, 0) = -1 ENOENT (No such file or directory)\n'
            "7 connect(3, {sa_family=AF_UNIX}, 110 <unfinished ...>\n"
            "8 getpid() = 8\n"
            "7 <... connect resumed>) = -1 EPERM (Operation not permitted)\n")
    assert parse(text, lambda line: MARK in line) == (["connect", "getpid", "newfstatat"], [("connect", "EPERM")])


def test_a_line_that_is_no_call_is_an_error_not_a_gap():
    """A list with a hole in it would read as "the reader never asks for that"."""
    with pytest.raises(ValueError, match="can't read"):
        parse(f'7 newfstatat(AT_FDCWD, "{MARK}", 0x1, 0) = 0\nstrace: something else\n', lambda line: MARK in line)


CONFINED = """\
100 landlock_restrict_self(3, 0)      = 0
100 seccomp(SECCOMP_GET_ACTION_AVAIL, 0, [SECCOMP_RET_KILL_PROCESS]) = 0
100 seccomp(SECCOMP_SET_MODE_FILTER, SECCOMP_FILTER_FLAG_TSYNC, {len=438, filter=0xaaaae0}) = 0
100 prctl(PR_GET_SECCOMP)             = 2
100 read(0, "%PDF-1.4", 15728641)     = 8
100 clone3({flags=CLONE_VM|CLONE_THREAD, ...}, 88) = -1 ENOSYS (Function not implemented)
100 exit_group(0)                     = ?
100 +++ exited with 0 +++
"""


def test_the_confined_trace_starts_after_the_filter_goes_on():
    """The filter judges what comes after seccomp returns, so the call that installs it isn't on the list; neither is
    Landlock's, nor a seccomp call that installs nothing."""
    calls, refused = parse(CONFINED, filter_on, after=True)
    assert calls == ["clone3", "exit_group", "prctl", "read"] and refused == [("clone3", "ENOSYS")]


@pytest.mark.parametrize("line, on", [
    ("7 seccomp(SECCOMP_SET_MODE_FILTER, SECCOMP_FILTER_FLAG_TSYNC, {len=438, filter=0x1}) = 0", True),
    ("7 <... seccomp resumed>)            = 0", True),
    ("7 seccomp(SECCOMP_SET_MODE_FILTER, SECCOMP_FILTER_FLAG_TSYNC, {len=438, filter=0x1}) = -1 EINVAL (Invalid argument)",
     False),
    ("7 seccomp(SECCOMP_SET_MODE_FILTER, SECCOMP_FILTER_FLAG_TSYNC, {len=438, filter=0x1} <unfinished ...>", False),
    ("7 seccomp(SECCOMP_GET_ACTION_AVAIL, 0, [SECCOMP_RET_KILL_PROCESS]) = 0", False),
    ('7 openat(AT_FDCWD, "/seccomp(SECCOMP_SET_MODE_FILTER) = 0", O_RDONLY) = 0', False),
    ("7 prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, 0x1) = 0", False),
])
def test_only_a_filter_that_went_on_starts_the_confined_trace(line, on):
    assert filter_on(line) is on


def test_a_filter_that_never_went_on_lists_nothing():
    """An unconfined child's trace must read as no trace at all, never as a list with nothing refused."""
    assert parse(CONFINED.replace("SET_MODE_FILTER", "GET_ACTION_AVAIL"), filter_on, after=True) == ([], [])


FIXTURE = """\
# a header line
call clone
call clone3
call read

refused clone3 ENOSYS
"""


def test_a_fixture_is_its_call_and_refused_lines():
    assert listed(FIXTURE) == ({"clone", "clone3", "read"}, {("clone3", "ENOSYS")})
    for bad in ("call\n", "call a b\n", "refused clone3\n", "allowed read\n", "refused clone3 ENOSYS extra\n"):
        with pytest.raises(ValueError, match="fixture"):
            listed(bad)


def test_the_check_passes_on_the_fixtures_own_calls_or_fewer_and_the_same_refusals():
    assert departs(FIXTURE, ["clone", "clone3", "read"], [("clone3", "ENOSYS")]) == []
    assert departs(FIXTURE, ["clone3", "read"], [("clone3", "ENOSYS")]) == []       # a call one run didn't need


def test_the_check_fails_on_a_new_call_and_on_any_change_in_what_is_refused():
    assert departs(FIXTURE, ["clone3", "read", "socket"], [("clone3", "ENOSYS")]) == [
        "called, and not in the fixture: socket"]
    assert departs(FIXTURE, ["clone3", "read"], [("clone3", "ENOSYS"), ("read", "EPERM")]) == [
        "refused, and not in the fixture: read EPERM"]
    assert departs(FIXTURE, ["read"], []) == ["in the fixture as refused, and not refused here: clone3 ENOSYS"]


# ---- the confined trace is of a child that read the files

def _answer(argv: list[str], data: bytes) -> bytes:
    """What the child prints for this file, worked out in this process: no filter, no wall, no strace."""
    from steward_pdf import sandbox
    try:
        out = sandbox.render_page(data, int(argv[1])) if argv else sandbox.read_pdf(data)
    except sandbox.Refused as e:
        out = {"error": e.key}
    return json.dumps(out, ensure_ascii=False).encode()


def _stub(monkeypatch, answer):
    """confined() with strace and both children stubbed: the trace is CONFINED's, each child prints answer(argv, data)."""
    from steward_pdf import sandbox

    def run(cmd, *, input, **_kw):                                  # noqa: A002 - subprocess.run's own name
        with open(cmd[cmd.index("-o") + 1], "w") as f:
            f.write(CONFINED)
        return subprocess.CompletedProcess(cmd, 0, stdout=answer(cmd[cmd.index(sandbox.MODULE) + 1:], input), stderr=b"")

    monkeypatch.setattr(pdf_trace.shutil, "which", lambda _name: "/usr/bin/strace")
    monkeypatch.setattr(pdf_trace.subprocess, "run", run)
    monkeypatch.setattr(sandbox, "_run", lambda argv, data, *_a: (answer(argv, data), 0, False))


def test_a_child_that_refuses_every_pdf_fails_the_confined_trace(monkeypatch):
    """With the wall missing (a kernel without Landlock) the traced child and the untraced one both answer
    unreadable: the answers match, every call is in the fixture, and the trace used to pass."""
    _stub(monkeypatch, lambda _argv, _data: b'{"error": "unreadable"}')
    with pytest.raises(RuntimeError, match="^chase_checking: .*no read.*refused the file: 'unreadable'"):
        pdf_trace.confined()


def test_a_child_that_reads_the_files_passes_the_confined_trace(monkeypatch):
    _stub(monkeypatch, _answer)
    assert pdf_trace.confined() == (["clone3", "exit_group", "prctl", "read"], [("clone3", "ENOSYS")])


def test_a_child_that_refuses_only_the_canary_or_one_render_fails_too(monkeypatch):
    from steward_pdf import sandbox
    canary = sandbox.canary_pdf()
    _stub(monkeypatch, lambda argv, data: b'{"error": "unreadable"}' if data == canary and not argv
          else _answer(argv, data))
    with pytest.raises(RuntimeError, match="^canary: "):
        pdf_trace.confined()
    _stub(monkeypatch, lambda argv, data: b'{"error": "unreadable"}' if argv == ["--render", "2"]
          else _answer(argv, data))
    with pytest.raises(RuntimeError, match="^chase_checking page 2: "):
        pdf_trace.confined()


def test_a_child_that_reads_a_statement_without_its_text_fails(monkeypatch):
    _stub(monkeypatch, lambda argv, data: _answer(argv, data) if argv else b'{"pages": []}')
    with pytest.raises(RuntimeError, match="^chase_checking: .*didn't read 'Lakeshore National Bank'"):
        pdf_trace.confined()


def test_every_statement_and_the_canary_must_be_read_and_the_files_made_to_fail_may_be_refused():
    from steward_gateway.evals.statement_set import BANK_CARD
    want = {label: w for label, _argv, _data, w in pdf_trace.corpus()}
    assert all(want[sid] for sid in BANK_CARD) and want["canary"] == CANARY_TEXT
    assert want["chase_checking page 1"] == want["chase_checking page 2"] == want["canary page 1"] == ""
    assert want["broken"] is None and want["aes"] is None


def test_an_answer_is_a_read_only_with_its_text_or_its_picture():
    page = {"n": 1, "width": 200.0, "height": 200.0, "scan": False,
            "lines": [{"y": 90.5, "cells": [{"x0": 20.0, "x1": 103.4, "text": CANARY_TEXT}]}]}
    assert unread(json.dumps({"pages": [page]}).encode(), CANARY_TEXT) is None
    assert unread(json.dumps({"pages": [{**page, "lines": []}]}).encode(), CANARY_TEXT) == f"it didn't read {CANARY_TEXT!r}"
    assert unread(b'{"pages": []}', CANARY_TEXT) == f"it didn't read {CANARY_TEXT!r}"
    assert unread(b'{"error": "unreadable"}', CANARY_TEXT) == "it refused the file: 'unreadable'"
    assert unread(b'{"error": "unreadable"}', "") == "it refused the file: 'unreadable'"
    assert unread(b'{"png": "iVBORw0KGgo=", "width_px": 1, "height_px": 1, "n": 1}', "") is None
    assert unread(b'{"png": "", "n": 1}', "") == "its answer holds no picture"
    assert unread(b'{"pages": 3}', CANARY_TEXT) == "its answer holds no pages of lines"
    assert unread(b"", CANARY_TEXT) == "its answer isn't JSON" and unread(b"[]", "") == "its answer isn't an object"
