"""What the PDF reader asks the kernel for, as strace sees it. Not a test module: pdf-sandbox.yml runs
`python -m tests.pdf_trace observe` and `python -m tests.pdf_trace confined --check <fixture>` on a real kernel of the
processor in question, and tests/test_pdf_trace.py checks the parser on canned lines. `observe` runs the reader with no
filter and no wall, so the list is what it asks for when nothing refuses it; only calls made after the child's preload
count, since the filter goes on after the preload. `confined` traces the real child, `python -I -B -m
steward_pdf.sandbox`, and lists what it calls once its filter is on and which of those calls the filter refused. The
filter is only ever installed in that child, never in the process that runs this module."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

MARK = "/steward-trace-mark"            # the driver stats this once, right after the preload: the trace starts there

CALL = re.compile(r"^(\d+)\s+(\w+)\(")
RESUMED = re.compile(r"^(\d+)\s+<\.\.\. (\w+) resumed>")
OTHER = re.compile(r"^\d+\s+(---|\+\+\+) ")                         # a signal, an exit
REFUSAL = re.compile(r" = -1 (EPERM|ENOSYS) \([^()]*\)$")
# The filter going on: seccomp's own line, or the end of one another thread's line split, with the result 0.
FILTER_ON = re.compile(r"^\d+\s+(?:seccomp\(SECCOMP_SET_MODE_FILTER, .*|<\.\.\. seccomp resumed>.*\))\s+= 0$")

# The child as sandbox.main runs it, minus the filter and the wall, and with the mark after the preload.
DRIVER = f"""
import json, os, sys
from steward_pdf import sandbox
sandbox._limit()
os.umask(0o077)
sandbox.preload()
try:
    os.stat({MARK!r})
except OSError:
    pass
data = sys.stdin.buffer.read(sandbox.MAX_BYTES + 1)
argv = sys.argv[1:]
try:
    if len(argv) == 2 and argv[0] == "--render" and argv[1].isdigit():
        out = sandbox.render_page(data, int(argv[1]))
    else:
        out = sandbox.read_pdf(data)
except sandbox.Refused as e:
    out = {{"error": e.key}}
except Exception:
    out = {{"error": "unreadable"}}
sys.stdout.write(json.dumps(out, ensure_ascii=False))
sys.stdout.flush()
"""


def filter_on(line: str) -> bool:
    """Whether this strace line is the seccomp call that put a filter on, returning 0."""
    return FILTER_ON.match(line) is not None


def parse(text: str, start: Callable[[str], bool], *, after: bool = False) -> tuple[list[str], list[tuple[str, str]]]:
    """From `strace -f -o` output: the distinct calls on and after the first line `start` accepts (with `after`, only
    the calls after it), and the distinct (call, errno) among them that came back EPERM or ENOSYS. A call split by
    another thread's line (`<unfinished ...>`, then `<... name resumed>`) counts once, with the resumed line's
    result."""
    calls: set[str] = set()
    refused: set[tuple[str, str]] = set()
    started = False
    for line in text.splitlines():
        if not started:
            started = start(line)
            if not started or after:
                continue
        if not line.strip() or OTHER.match(line):
            continue
        m = CALL.match(line) or RESUMED.match(line)
        if m is None:
            raise ValueError(f"a strace line this parser can't read: {line!r}")
        name = m.group(2)
        calls.add(name)
        r = REFUSAL.search(line)
        if r:
            refused.add((name, r.group(1)))
    return sorted(calls), sorted(refused)


def corpus() -> list[tuple[str, list[str], bytes, str | None]]:
    """Label, the child's argv, the PDF, and what a read of it must hold: every kind of file the tests read, as an
    extract and as a render. The bank and card statements and the canary must be read: an extract's text holds the
    words given (the statement's institution, the canary's line), and "" stands for a render, which must hold a
    picture. None is a file the reader may refuse (a receipt, the odd fonts, the broken one)."""
    from steward_gateway.evals.statement_set import BANK_CARD
    from steward_pdf import sandbox
    from tests import statement_files

    out: list[tuple[str, list[str], bytes, str | None]] = []
    for sid in BANK_CARD:
        data, truth = statement_files.pdf(sid)
        out.append((sid, [], data, truth.institution))
    out.append(("receipt", [], statement_files.pdf("receipt")[0], None))
    chase = statement_files.pdf("chase_checking")[0]
    out += [(f"chase_checking page {n}", ["--render", str(n)], chase, "") for n in (1, 2)]
    for label, data, want in (("aes", statement_files.aes_pdf(), None),
                              ("font cid", statement_files.font_pdf("cid"), None),
                              ("font embedded", statement_files.font_pdf("embedded"), None),
                              ("canary", sandbox.canary_pdf(), CANARY_TEXT)):
        out += [(label, [], data, want), (f"{label} page 1", ["--render", "1"], data, None if want is None else "")]
    out.append(("broken", [], b"%PDF-1.4 broken", None))
    return out


CANARY_TEXT = "Steward canary"          # the one line sandbox.canary_pdf draws


def unread(answer: bytes, want: str) -> str | None:
    """Why the child's answer isn't a read of the file, or None when it is. A refusal (`{"error": ...}`) is no read:
    with the wall missing the child refuses every PDF, traced and untraced alike, and its short list of calls would
    pass any fixture. `want` is the text an extract must hold in one cell; "" is a render, which must hold a PNG."""
    try:
        body = json.loads(answer)
    except ValueError:
        return "its answer isn't JSON"
    if not isinstance(body, dict):
        return "its answer isn't an object"
    if "error" in body:
        return f"it refused the file: {body['error']!r}"
    if want == "":
        return None if isinstance(body.get("png"), str) and body["png"] else "its answer holds no picture"
    try:
        cells = [cell["text"] for page in body["pages"] for line in page["lines"] for cell in line["cells"]]
    except (TypeError, KeyError):
        return "its answer holds no pages of lines"
    return None if any(isinstance(text, str) and want in text for text in cells) else f"it didn't read {want!r}"


def observe() -> tuple[list[str], list[tuple[str, str]]]:
    strace = shutil.which("strace")
    if strace is None:
        raise FileNotFoundError("strace")
    calls: set[str] = set()
    refused: set[tuple[str, str]] = set()
    for label, argv, data, _want in corpus():
        with tempfile.TemporaryDirectory(prefix="steward-trace-") as tmp:
            cwd, log = Path(tmp, "cwd"), Path(tmp, "trace")
            cwd.mkdir()
            done = subprocess.run([strace, "-f", "-qq", "-o", str(log), sys.executable, "-I", "-B", "-c", DRIVER, *argv],
                                  input=data, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env={}, cwd=cwd,
                                  timeout=300)
            text = log.read_text(errors="replace") if log.exists() else ""
        if done.returncode != 0:
            raise RuntimeError(f"{label}: the traced reader exited {done.returncode}: {done.stderr[-400:]!r}")
        got, no = parse(text, lambda line: MARK in line)
        if not got:
            raise RuntimeError(f"{label}: the trace never reached the mark, so it proves nothing")
        calls.update(got)
        refused.update(no)
    return sorted(calls), sorted(refused)


def confined() -> tuple[list[str], list[tuple[str, str]]]:
    """The real child, filter and wall up, on every corpus entry: what it calls after its filter goes on, and what the
    filter refused. Each entry is also read untraced, as the parent runs it, and the two answers must be the same
    bytes, so the list is of a child that did its whole job. A child that exits non-zero, or whose filter never went
    on, or that refuses a statement or the canary or reads it without its text, is an error: its trace would say
    nothing about confinement. (The two answers match just as well when both children refuse every file.)"""
    from steward_pdf import sandbox

    strace = shutil.which("strace")
    if strace is None:
        raise FileNotFoundError("strace")
    calls: set[str] = set()
    refused: set[tuple[str, str]] = set()
    for label, argv, data, want in corpus():
        with tempfile.TemporaryDirectory(prefix="steward-trace-") as tmp:
            cwd, log = Path(tmp, "cwd"), Path(tmp, "trace")
            cwd.mkdir(mode=0o700)
            done = subprocess.run([strace, "-f", "-qq", "-o", str(log), sys.executable, "-I", "-B", "-m", sandbox.MODULE,
                                   *argv], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={}, cwd=cwd,
                                  timeout=300)
            text = log.read_text(errors="replace") if log.exists() else ""
        if done.returncode != 0:
            raise RuntimeError(f"{label}: the traced child exited {done.returncode}: {done.stderr[-400:]!r}")
        got, no = parse(text, filter_on, after=True)
        if not got:
            raise RuntimeError(f"{label}: no filter went on in the traced child, so its trace proves nothing")
        plain, code, killed = sandbox._run(argv, data, subprocess.Popen, threading.Timer, sandbox.WALL_S, sandbox.OUT_CAP)
        if code != 0 or killed:
            raise RuntimeError(f"{label}: the untraced child exited {code}")
        if plain != done.stdout:
            raise RuntimeError(f"{label}: the traced child's answer isn't the untraced child's")
        if want is not None and (why := unread(done.stdout, want)) is not None:
            raise RuntimeError(f"{label}: the child's trace is of no read, so it proves nothing: {why}")
        calls.update(got)
        refused.update(no)
    return sorted(calls), sorted(refused)


def listed(text: str) -> tuple[set[str], set[tuple[str, str]]]:
    """A fixture's `call <name>` and `refused <name> <ERRNO>` lines; `#` lines and blank ones are skipped."""
    calls: set[str] = set()
    refused: set[tuple[str, str]] = set()
    for line in text.splitlines():
        words = line.split()
        if not words or line.startswith("#"):
            continue
        if words[0] == "call" and len(words) == 2:
            calls.add(words[1])
        elif words[0] == "refused" and len(words) == 3:
            refused.add((words[1], words[2]))
        else:
            raise ValueError(f"a fixture line that is neither a call nor a refusal: {line!r}")
    return calls, refused


def departs(fixture: str, calls: Iterable[str], refused: Iterable[tuple[str, str]]) -> list[str]:
    """How a trace departs from its fixture, one line each; none when the fixture holds every call the trace made and
    exactly the refusals it met. A call the fixture has and this run didn't make is no departure: a run needn't need
    every call."""
    want_calls, want_refused = listed(fixture)
    got_refused = set(refused)
    return [*(f"called, and not in the fixture: {name}" for name in sorted(set(calls) - want_calls)),
            *(f"refused, and not in the fixture: {name} {err}" for name, err in sorted(got_refused - want_refused)),
            *(f"in the fixture as refused, and not refused here: {name} {err}"
              for name, err in sorted(want_refused - got_refused))]


USAGE = "usage: python -m tests.pdf_trace observe | confined [--check FILE]"


def main(argv: list[str]) -> int:
    check = None
    if len(argv) == 3 and argv[:2] == ["confined", "--check"]:
        check = Path(argv[2])
    elif argv not in (["observe"], ["confined"]):
        print(USAGE)
        return 2
    try:
        calls, refused = observe() if argv[0] == "observe" else confined()
    except FileNotFoundError:
        print("strace isn't installed here; the trace runs in CI (pdf-sandbox.yml)")
        return 2
    for name in calls:
        print(f"OBSERVED {name}")
    for name, err in refused:
        print(f"REFUSED {name} {err}")
    print(f"MACHINE {os.uname().machine}")
    if check is None:
        return 0
    gone = departs(check.read_text(), calls, refused)
    for line in gone:
        print(f"DIFFERS {line}")
    return 1 if gone else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
