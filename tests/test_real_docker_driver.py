"""The real-Docker pass's driver (tests/real_docker), the parts that touch nothing: it refuses to run off a runner,
its checks and its report, what it compares, and that the words and numbers it expects are still Steward's own. The
scenarios themselves run only on GitHub's runners (.github/workflows/real-docker.yml)."""
import ast
import json
import re
import shlex
import socket
import threading
from pathlib import Path

import pytest

from tests.real_docker import __main__ as driver
from tests.real_docker import fake_anthropic, harness, release, stage1, windows
from tests.test_upgrade_from_0_1_2 import VARIANTS

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "tests" / "real_docker"
STDLIB_ONLY = {"ast", "collections", "ctypes", "hashlib", "http", "json", "os", "re", "shlex", "shutil", "ssl",
               "subprocess", "sys", "threading", "time", "traceback", "urllib", "dataclasses", "pathlib", "__future__",
               "winreg"}
# The two modules outside the driver it may import: where a test's waiting and its timing live
# (tests/test_determinism_ratchet.py). Each is held to the standard library alone, as the driver is.
SHARED = {"tests.waiting": "tests/waiting.py", "tests.perf.stopwatch": "tests/perf/stopwatch.py"}


def test_it_refuses_to_run_off_a_runner(monkeypatch):
    for env in ({}, {"GITHUB_ACTIONS": "true"}, {"RUNNER_TEMP": "/tmp/x"}, {"GITHUB_ACTIONS": "1", "RUNNER_TEMP": "/t"}):
        with pytest.raises(SystemExit, match="only on a GitHub runner"):
            harness.require_runner(env)
    harness.require_runner({"GITHUB_ACTIONS": "true", "RUNNER_TEMP": "/home/runner/work/_temp"})
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    ran = []
    monkeypatch.setattr(harness, "sh", lambda *a, **k: ran.append(a))
    monkeypatch.setattr(stage1, "sh", lambda *a, **k: ran.append(a))
    for scenario in (["install"], ["books"], ["upgrade", "lan"], ["release", "window"], ["pasted-line"]):
        with pytest.raises(SystemExit, match="only on a GitHub runner"):
            driver.main(scenario)
    assert ran == []


@pytest.mark.parametrize("argv", [[], ["everything"], ["upgrade", "lan", "extra"], ["install; rm -rf /"]])
def test_an_unknown_scenario_is_refused_before_anything(argv):
    with pytest.raises(SystemExit, match="usage"):
        driver.main(argv)


def test_pytest_collects_nothing_of_the_driver_and_it_needs_nothing_installed():
    """No test_ module, so a suite run on the desk never starts a scenario; and standard library only at the top of
    each module (the manager is imported inside the functions that check its reading of the line)."""
    files = sorted(p for p in HERE.iterdir() if p.suffix == ".py")
    assert files and not [p.name for p in files if p.name.startswith("test_") or p.name.endswith("_test.py")]
    assert (ROOT / "tests/__init__.py").read_text() == (ROOT / "tests/perf/__init__.py").read_text() == ""
    for p in files + [ROOT / file for file in SHARED.values()]:
        for node in ast.parse(p.read_text()).body:
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module] if isinstance(node, ast.ImportFrom) else []
            for name in names:
                own = p.parent == HERE and (name.startswith("tests.real_docker") or name in SHARED)
                assert name.split(".")[0] in STDLIB_ONLY or own, (p.name, name)


def test_it_waits_for_what_happens_and_marks_time_by_dockers_clock(monkeypatch):
    """No sleep and no clock of the driver's own (tests/test_determinism_ratchet.py): a wait is wait_until()'s, and
    where docker events, docker logs and the daemon's journal are read from is a mark the daemon gave."""
    seen = iter([None, 0, "up"])
    assert harness.wait_for("it", lambda: next(seen), timeout=5, every=0) == "up"

    def refused():
        raise OSError("refused")
    with pytest.raises(RuntimeError, match=r"it: not within 0 s \(last: OSError\('refused'\)\)"):
        harness.wait_for("it", refused, timeout=0, every=0)
    assert harness.happens("it", lambda: True, timeout=0)
    assert not harness.happens("it", lambda: False, timeout=0) and not harness.happens("it", refused, timeout=0)

    mark, ran = "2026-11-30T07:26:49.123456789Z", []
    monkeypatch.setattr(harness, "sh", lambda *a, **k: ran.append(a) or harness.Ran(0, mark + "\n", ""))
    assert harness.docker_now() == mark and ran == [("docker", "info", "--format", "{{.SystemTime}}")]
    harness.events(mark, "event=exec_create")
    assert ran[-1] == ("docker", "events", "--since", mark, "--until", mark, "--filter", "event=exec_create")
    harness.daemon_log(mark)
    assert ran[-1] == ("sudo", "journalctl", "-u", "docker", "--since", "2026-11-30 07:26:49 UTC", "--no-pager")
    assert harness.recent_days() == ("11/24/2026", "11/26/2026", "11/28/2026")
    for other in ("2026-11-30T08:26:49.5+01:00", "1795000000", "", "2026-11-30T07:26:49Z\nWARNING"):
        monkeypatch.setattr(harness, "sh", lambda *a, **k: harness.Ran(0, other, ""))
        with pytest.raises(RuntimeError, match="not as a UTC timestamp"):
            harness.docker_now()
    monkeypatch.setattr(harness, "sh", lambda *a, **k: harness.Ran(0, "2026-11-30T07:26:49Z\n", ""))
    assert harness.docker_now() == "2026-11-30T07:26:49Z"
    # The watcher beside a restore waits the same way, and never sleeps between two looks.
    assert "from tests.waiting import wait_until" in stage1.CUT and "every=0)" in stage1.CUT


@pytest.mark.parametrize("answer, spoke", [
    (b"\x15\x03\x03\x00\x02\x02\x50", True),      # a TLS alert, internal_error: Caddy with no certificate for the name
    (b"", False),                                  # taken and dropped: Docker's forwarder with nothing behind it
    (None, False),                                 # nothing listens
])
def test_a_proxy_is_up_once_it_answers_a_tls_hello_in_tls(answer, spoke):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    if answer is None:
        listener.close()
        assert harness.speaks_tls(f"https://127.0.0.1:{port}/") is spoke
        return
    listener.listen(1)

    def serve():
        conn, _ = listener.accept()
        with conn:
            if answer:
                conn.recv(4096)
                conn.sendall(answer)
    served = threading.Thread(target=serve, daemon=True)
    served.start()
    try:
        assert harness.speaks_tls(f"https://127.0.0.1:{port}/") is spoke
    finally:
        served.join(5)
        listener.close()


def test_a_report_counts_what_failed_and_ends_the_run_with_it(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    r = harness.Report("books")
    assert r.check("one", True) and r.equal("two", [1], [1])
    r.skip("three", "needs a sign-in")
    r.timed("four", 61.25)
    r.note("five", "a | b")
    r.finish()
    assert r.failed == [] and "| SKIP | three | needs a sign-in |" in (tmp_path / "summary.md").read_text()
    assert "| NOTE | five | a / b |" in r.markdown() and "| TIME | four | 61.2 s |" in r.markdown()
    assert not r.equal("six", {"rows": 2}, {"rows": 3})
    assert r.failed == ["six"] and r.rows[-1] == ("FAIL", "six", "got {'rows': 2}, expected {'rows': 3}")
    with pytest.raises(SystemExit, match="FAILED: six"):
        r.finish()
    assert "books: 2 passed, 1 failed, 1 skipped" in capsys.readouterr().out


def test_a_scenario_that_raises_is_a_failed_check_not_a_green_run(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_TEMP", "/nonexistent")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def boom(r):
        r.check("before it", True)
        raise RuntimeError("docker compose up exited 1")
    monkeypatch.setattr(stage1, "books", boom)
    with pytest.raises(SystemExit, match="FAILED: the scenario ran to its end"):
        driver.main(["books"])


def test_a_snapshot_keeps_what_must_not_change_and_nothing_else():
    books = [{"slug": "ours", "name": "Ours", "kind": "household", "role": "manager", "welcome": "first", "chat": False}]
    accounts = {"ours": [{"id": 2, "name": "Card", "type": "credit", "owner": "joint", "balance_cents": 0,
                          "stale_days": 0, "owner_label": "Joint"},
                         {"id": 1, "name": "Checking", "type": "checking", "owner": "joint", "balance_cents": 123456}]}
    rows = {"ours": [{"id": 1, "posted_at": "2026-11-25", "amount_cents": -6418, "raw_description": "HARBOR GROCERY ONE",
                      "category": "groceries", "reviewed_at": None}]}
    one = harness.snapshot(books, accounts, rows)
    assert one == {"books": [("ours", "Ours", "household", "manager")],
                   "accounts": {"ours": [(1, "Checking", "checking", "joint", 123456), (2, "Card", "credit", "joint", 0)]},
                   "transactions": {"ours": [(1, "2026-11-25", -6418, "HARBOR GROCERY ONE")]}}
    assert harness.counts(one) == "1 book(s), 2 account(s), 1 row(s)"
    # A newer Steward's extra field or another label changes nothing; a row gone, an amount or a book does.
    newer = [{**books[0], "welcome": None, "install": True}]
    assert harness.snapshot(newer, accounts, {"ours": [{**rows["ours"][0], "category": "food", "nickname": None}]}) == one
    assert harness.snapshot(books, accounts, {"ours": []}) != one
    assert harness.snapshot(books, accounts, {"ours": [{**rows["ours"][0], "amount_cents": -6419}]}) != one
    assert harness.snapshot(books + [{**books[0], "slug": "theirs"}], accounts, rows) != one


def test_a_secret_is_found_whole_or_by_any_eight_characters_of_it():
    key = 4 * "0123456789abcdef"            # the count first, so the export's secret scan reads no key here
    texts = {"log": "INFO started", "inspect": 'Env: ["X=9abcdef0"]', "events": f"exec_create: steward {key}"}
    assert harness.holding(key, texts) == ["events", "inspect"]
    assert harness.holding(stage1.NEW_PASSWORD, {"log": "the pier", "argv": "…small boats…"}) == ["argv", "log"]
    assert harness.holding("short pw", {"a": "a short pw here", "b": "short"}) == ["a"]
    with pytest.raises(ValueError):
        harness.holding("", {"a": ""})
    assert len(stage1.NEW_PASSWORD) >= 12 and " " in stage1.NEW_PASSWORD and not stage1.NEW_PASSWORD.isascii()


def test_the_rows_it_imports_are_a_card_export_steward_reads():
    text = harness.csv_rows("ONE", [("11/23/2026", "HARBOR GROCERY", "-64.18")])
    assert text == ("Transaction Date,Post Date,Description,Category,Type,Amount,Memo\n"
                    "11/23/2026,11/23/2026,HARBOR GROCERY ONE,Shopping,Sale,-64.18,\n")
    assert harness.recent_days("2026-11-18") == ("11/12/2026", "11/14/2026", "11/16/2026")
    assert harness.recent_days("2027-01-03T00:00:01Z") == ("12/28/2026", "12/30/2026", "01/01/2027")


def test_what_it_reads_out_of_command_output():
    assert stage1.last_json('Container steward-1 Started\n{"restored": "20261129-030000", "kept": "k1"}\n') == {
        "restored": "20261129-030000", "kept": "k1"}
    assert stage1.last_json("no json here") is None
    line = ("2026-11-29T10:00:00.000000000Z container exec_create: steward reset-password --stdin-json "
            + "ab" * 32 + " (com.docker.compose.project=steward, execID=" + "cd" * 32 + ", name=steward-steward-1)")
    assert stage1.EXEC_CREATE.search(line)[1] == "steward reset-password --stdin-json"
    assert stage1.lasting(["directory.db", "directory.db-wal", "books/ours.db-shm", "steward.key"]) == [
        "directory.db", "steward.key"]
    assert stage1.cgroup_kills("ab" * 32) == [f"/sys/fs/cgroup/system.slice/docker-{'ab' * 32}.scope/cgroup.kill",
                                             f"/sys/fs/cgroup/docker/{'ab' * 32}/cgroup.kill"]
    assert harness.SETUP_TOKEN.search("    https://steward.lan/setup#" + "t" * 43 + "\n")[1] == "t" * 43
    compile(stage1.CUT, "cut", "exec")


def test_the_words_and_numbers_it_expects_are_stewards_own():
    """A check here that drifts from the product would fail on the runner for the wrong reason, twenty minutes in."""
    from steward.auth import setup_link
    from steward.books import guard
    from steward_manager import engine, server, window
    from steward_manager import release as manager_release

    from steward_manager import steward_exec

    # the pattern the release mode takes the window's link apart with, held to the three shapes setup_link returns
    plain = "http://localhost:8420/setup#" + "t" * 43
    for restore in (False, True):
        mark = steward_exec.FROM_MANAGER + (steward_exec.RESTORE_MARK if restore else "")
        link = plain.replace("/setup#", f"/setup{mark}#", 1)
        assert release.SETUP_LINK.search(link)[1] == "t" * 43, link
    assert release.SETUP_LINK.search(plain)[1] == "t" * 43
    assert stage1.ALREADY_CLI in setup_link.ALREADY_CLI and guard.CREATED.startswith(stage1.NEW_INSTALL)
    assert (ROOT / "deploy/compose.yml").read_text().count(stage1.BACKUP_LINE) == 1
    assert stage1.VARIANTS == VARIANTS
    token = "A" * 43
    assert stage1.WINDOW_ADDRESS.search(server.start_lines(token))[1] == server.ADDRESS_RE.search(
        server.start_lines(token))[1] == token
    assert stage1.WINDOW_ADDRESS.pattern == server.ADDRESS_RE.pattern
    assert (release.IDLE_S, release.HANDED_S) == (server.IDLE_S, window.HANDED_S)
    assert (release.WINDOW_LABEL, release.WINDOW, release.MANAGER) == (
        engine.WINDOW_LABEL, engine.WINDOW_NAMES[0], manager_release.MANAGER_IMAGE)
    assert (release.IDENTITY, release.ISSUER) == (manager_release.IDENTITY_PREFIX, manager_release.ISSUER)
    assert release.TAG.pattern == manager_release.TAG_RE.pattern
    copy = (ROOT / "web/src/manager/copy.ts").read_text()
    assert "disk space" in re.search(r"disk_full: '([^']+)'", copy)[1]
    assert len(re.findall(r"'([^']+)'", re.search(r"REOPEN_STEPS = \[(.*?)\]", copy, re.S)[1])) == 3
    assert harness.OLD == "0.1.2" and harness.OLD_COMMIT in (
        ROOT / "tests/fixtures/upgrade_0_1_2/make_data.py").read_text()
    assert set(harness.BUILDS) == {"steward", "steward-proxy", "steward-gateway", "steward-manager"}
    assert all((ROOT / file).is_file() for _, file in harness.BUILDS.values())
    from steward_manager.ask import KEY_SHAPE
    assert KEY_SHAPE.fullmatch(release.FAKE_KEY)
    from steward_manager.phone import LOGIN_RE
    assert stage1.LOGIN_LINK.pattern == release.LOGIN_URL.pattern == LOGIN_RE.pattern
    assert stage1.LOGIN_LINK.search("To authenticate, visit:\n\thttps://login.tailscale.com/a/g81258ccde1125af\n")


def test_the_window_the_disk_check_runs_is_the_window_the_manager_makes():
    """stage1._start_in_window types out the setup window's container; it must stay engine.window_spec's, but for
    the image (built here) and the socket and volume it is given."""
    from steward_manager.engine import window_spec
    host = window_spec("sha256:" + "ab" * 32, None)["HostConfig"]
    assert (host["ReadonlyRootfs"], host["CapDrop"], host["SecurityOpt"], host["Tmpfs"]) == (
        True, ["ALL"], ["no-new-privileges"], {"/tmp": ""})
    assert host["PortBindings"] == {"8425/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8425"}]}
    source = (HERE / "stage1.py").read_text()
    for flag in ('"-p", "127.0.0.1:8425:8425"', '"--read-only"', '"--tmpfs", "/tmp"', '"--cap-drop", "ALL"',
                 '"--security-opt", "no-new-privileges"', ':/var/run/docker.sock"', ':/state"'):
        assert flag in source, flag


def test_the_line_as_each_windows_shell_must_hand_it_to_docker():
    from steward_manager import pasted
    from steward_manager.backups_folder import documents_problem
    from steward_manager.hostpath import unfilled

    line = pasted.line("powershell", windows.VERSION, windows.DIGEST)
    literal = windows.literal_args(line)
    assert literal[:9] == ["run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt",
                           "no-new-privileges"]
    assert literal[9:13] == ["-v", "//var/run/docker.sock:/var/run/docker.sock", "-e",
                             f"STEWARD_WINDOW_DIGEST=sha256:{windows.DIGEST}"]
    assert literal[-5:] == [f"ghcr.io/steward-money/steward-manager:0.2.0@sha256:{windows.DIGEST}", "python", "-m",
                            "steward_manager", "launch"]
    expression = windows.documents_value(literal)
    assert expression == "$([Environment]::GetFolderPath('MyDocuments'))"
    assert unfilled(expression) and documents_problem(expression) == "command_prompt"
    filled = windows.filled_args(line, r"C:\Users\Zoë Okafor\Documents")
    assert windows.documents_value(filled) == r"C:\Users\Zoë Okafor\Documents"
    assert [i for i, (a, b) in enumerate(zip(literal, filled)) if a != b] == [14] and len(literal) == len(filled) == 20
    assert not unfilled(windows.documents_value(filled))
    with pytest.raises(ValueError):
        windows.literal_args("podman run x")
    with pytest.raises(ValueError):
        windows.filled_args("docker run x", "C:\\")
    assert "package main" in windows.STANDIN and "os.Args[1:]" in windows.STANDIN
    assert shlex.split(pasted.line("bash", "0.2.0", windows.DIGEST))[-4:] == ["python", "-m", "steward_manager", "launch"]


def test_the_privileged_daemon_is_only_ever_an_image_pinned_by_digest():
    pinned = "docker:29.10.1-dind@sha256:" + "a" * 64
    assert stage1.small_daemon_image({"SMALL_DAEMON_IMAGE": pinned}) == pinned
    for image in (None, "", "docker:dind", "docker:29.10.1-dind", "docker:dind@sha256:" + "a" * 64,
                  "docker:latest@sha256:" + "a" * 64, "evil/docker:29.10.1-dind@sha256:" + "a" * 64,
                  "docker:29.10.1-dind@sha256:" + "a" * 63, pinned + " --pid=host", pinned + "\n",
                  "ghcr.io/steward-money/steward:src", "-v=/:/host"):
        with pytest.raises(SystemExit):
            stage1.small_daemon_image({} if image is None else {"SMALL_DAEMON_IMAGE": image})


@pytest.mark.parametrize("env, want", [
    ({}, (None, None)), ({"RELEASE_TAG": "", "NEXT_TAG": " "}, (None, None)),
    ({"RELEASE_TAG": "v0.2.0-rc.1"}, ("v0.2.0-rc.1", None)),
    ({"RELEASE_TAG": "v0.2.0-rc.1", "NEXT_TAG": "v0.2.0-rc.2"}, ("v0.2.0-rc.1", "v0.2.0-rc.2"))])
def test_the_release_tags_come_from_the_inputs(env, want):
    assert release.tags(env) == want


@pytest.mark.parametrize("env", [{"RELEASE_TAG": "0.2.0"}, {"RELEASE_TAG": "v0.2.0; docker ps"}, {"RELEASE_TAG": "latest"},
                                 {"RELEASE_TAG": "v0.2.0", "NEXT_TAG": "$(id)"}, {"NEXT_TAG": "v0.2.1"}])
def test_a_tag_that_is_not_a_release_tag_stops_the_run(env):
    with pytest.raises(SystemExit):
        release.tags(env)


@pytest.mark.parametrize("scenario", ["window", "flows", "adopt"])
def test_stage_2_skips_cleanly_with_no_tag(scenario, monkeypatch):
    monkeypatch.delenv("RELEASE_TAG", raising=False)
    monkeypatch.delenv("NEXT_TAG", raising=False)
    monkeypatch.setattr(release, "sh", lambda *a, **k: pytest.fail("nothing runs without a tag"))
    r = harness.Report(f"release {scenario}")
    release.release(r, scenario)
    assert [kind for kind, _, _ in r.rows] == ["SKIP"] and r.failed == []
    r.finish()


def test_the_stand_in_for_anthropic_answers_the_key_checks_two_requests():
    status, counted = fake_anthropic.answer("/v1/messages/count_tokens?beta=true", {"model": "claude-opus-5-5"})
    assert status == 200 and counted["input_tokens"] >= 1
    status, message = fake_anthropic.answer("/v1/messages", {"model": "claude-opus-5-5", "max_tokens": 0})
    assert status == 200 and message["type"] == "message" and message["content"] == [] and set(message["usage"]) == {
        "input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"}
    assert fake_anthropic.answer("/v1/models", {})[0] == 404
    assert "x-api-key" in (HERE / "fake_anthropic.py").read_text() and json.dumps(message)


def test_a_secure_cookie_goes_back_to_localhost_as_a_browser_sends_it_and_to_no_other_plain_address():
    """Steward's cookies are always Secure, and a browser sends one back to http://localhost. Without this the driver
    signed in and was signed out at once (the pass's first run)."""
    for base, sent in (("http://localhost:8420", True), ("http://127.0.0.1:8425", True), ("http://steward.lan", False),
                       ("https://steward.lan", False)):
        assert ("http" in harness.Http(base).jar._policy.secure_protocols) is sent, base
