"""What the setup window tells Steward (simple install, project 8): a newer release it verified, through one fixed
exec into the window's own Steward, with one setting. An older Steward and an adopted install are sent nothing, a
failed send changes nothing, and none of it reaches a log. Docker, ghcr.io and cosign are the fakes in
tests/manager_fakes.py."""
import json
import logging
import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from steward_manager import notice, updates
from steward_manager.engine import NOTICE_ENV, ExecCmd
from steward_manager.project import Install, PhoneSetting, read_install, write_install
from steward_manager.update import Updater
from tests.manager_fakes import NEW_STEWARD_ID, RESTORE_COMMANDS, STEWARD_ID, UpdateWorld
from tests.test_manager_adopt import build_world
from tests.waiting import wait_until

MANAGER_DIGEST = "sha256:" + "c" * 64
CAPS = [*RESTORE_COMMANDS, "restore-new", "window-notice"]
AT = "2026-11-25T09:30:00Z"                 # the world's clock


def text(update: str | None) -> str:
    return json.dumps({"v": 1, "at": AT, "update": update, "phone_expires": None}, separators=(",", ":"))


def can(world, commands=CAPS) -> None:
    world.exec_answers[ExecCmd.CAPABILITIES] = (0, json.dumps({"commands": commands}) + "\n")


def own(world, commands=CAPS) -> None:
    """The window's own install of 0.2.0, with Steward running and saying what it can do."""
    write_install(world.state, Install("v0.2.0", world.digest, "2026-11-25T09:00:00Z", "2026-11-25T09:00:00Z"))
    world.steward_up()
    can(world, commands)


def sent(world) -> list[dict]:
    return [e for e in world.docker.execs if e["cmd"] is ExecCmd.NOTICE]


def check_ran(world) -> None:
    assert world.client.get("/api/update").json()["checking"] is True
    wait_until(lambda: not world.client.get("/api/update").json()["checking"], "the check to finish")


# The text

def test_the_text_is_one_compact_object_of_four_keys():
    at = datetime(2026, 11, 28, 4, 59, 30, 250000, tzinfo=timezone(timedelta(hours=-8)))
    assert notice.build(at=at, update="0.3.0", phone_expires="2027-05-20") == \
        '{"v":1,"at":"2026-11-28T12:59:30Z","update":"0.3.0","phone_expires":"2027-05-20"}'
    assert notice.build(at=at, update=None, phone_expires=None) == \
        '{"v":1,"at":"2026-11-28T12:59:30Z","update":null,"phone_expires":null}'
    assert notice.CAP == "window-notice"


@pytest.mark.parametrize("update, phone_expires", [
    ("0.3", None), ("0.3.0-rc.1", None), ("v0.3.0", None), ("0.3.0\n", None), ("", None), (3, None),
    ('0.3.0","x":"1', None), ("0.٣.0", None),
    (None, "tomorrow"), (None, "2027-5-20"), (None, "2027-05-20T00:00:00Z"), (None, "2027-13-01"), (None, ""),
    (None, date(2027, 5, 20)), (None, '2027-05-20","x":"1')])
def test_the_text_is_never_built_from_a_version_or_a_date_of_another_shape(update, phone_expires):
    with pytest.raises(ValueError):
        notice.build(at=datetime(2026, 11, 28, tzinfo=timezone.utc), update=update, phone_expires=phone_expires)


def test_the_text_needs_a_time_with_a_zone():
    with pytest.raises(ValueError):
        notice.build(at=datetime(2026, 11, 28), update=None, phone_expires=None)


def test_what_the_window_sends_is_what_steward_accepts(world):
    """The two halves agree: the manager's text is parsed by Steward's own parser (imported in the test only)."""
    from steward.services.window_notice import parse
    own(world)
    world.keep_update("0.3.0", MANAGER_DIGEST)
    got = parse(notice.current(world.deps), world.now)
    assert (got.update, got.phone_expires, got.at) == ("0.3.0", None, world.now)


@given(at=st.datetimes(min_value=datetime(2020, 1, 1), max_value=datetime(2026, 11, 28),
                       timezones=st.integers(-14 * 60, 14 * 60).map(lambda m: timezone(timedelta(minutes=m)))),
       update=st.one_of(st.none(), st.from_regex(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}", fullmatch=True)),
       expires=st.one_of(st.none(), st.dates(min_value=date(2020, 1, 1), max_value=date(2036, 11, 28))))
def test_every_text_the_window_builds_is_one_steward_reads_the_same(at, update, expires):
    from steward.services.window_notice import ENV, MAX_BYTES, parse
    raw = notice.build(at=at, update=update, phone_expires=expires and expires.isoformat())
    got = parse(raw, datetime(2026, 11, 28, 12, tzinfo=timezone.utc))
    assert (got.at, got.update, got.phone_expires) == (at.replace(microsecond=0), update, expires)
    assert len(raw.encode()) <= MAX_BYTES and NOTICE_ENV == ENV


def test_the_update_it_names_is_the_kept_answer_above_the_install(world):
    own(world)
    assert notice.current(world.deps) == text(None)                       # nothing kept
    world.keep_update("0.2.0", MANAGER_DIGEST)
    assert notice.current(world.deps) == text(None)                       # not above the install
    world.keep_update("0.3.0", MANAGER_DIGEST)
    assert notice.current(world.deps) == text("0.3.0")
    world.client.put("/api/settings", json={"update_check": False}, headers=world.write_headers)
    assert notice.current(world.deps) == text(None)                       # switched off, the window announces none


def test_with_no_install_of_its_own_there_is_nothing_to_say(world):
    world.keep_update("0.3.0", MANAGER_DIGEST)
    assert notice.current(world.deps) is None and notice.send(world.deps) is False
    assert world.docker.execs == []


# When it is sent

def test_after_a_check_the_window_tells_steward_of_the_release_it_verified(world):
    own(world)
    world.registry.tags["steward-manager"] = ["0.2.0", "0.3.0"]
    check_ran(world)
    (one,) = sent(world)
    assert one == {"container": STEWARD_ID, "cmd": ExecCmd.NOTICE, "env": [f"{NOTICE_ENV}={text('0.3.0')}"]}
    assert world.verified == [("ghcr.io/steward-money/steward-manager", world.manager_digest("0.3.0"), "v0.3.0")]


def test_a_release_that_didnt_verify_is_never_told(world):
    own(world)
    world.registry.tags["steward-manager"] = ["0.2.0", "0.3.0"]
    world.verify_ok = False
    check_ran(world)
    (one,) = sent(world)
    assert one["env"] == [f"{NOTICE_ENV}={text(None)}"] and len(world.verified) == 1


def test_a_check_that_found_nothing_newer_says_so(world):
    own(world)
    world.registry.tags["steward-manager"] = ["0.2.0"]
    check_ran(world)
    assert [e["env"] for e in sent(world)] == [[f"{NOTICE_ENV}={text(None)}"]]


@pytest.fixture
def update_world(tmp_path, monkeypatch):
    w = UpdateWorld(tmp_path)
    w.record_update(monkeypatch)
    yield w
    w.docker.close()


def test_after_an_update_the_notice_is_cleared(update_world):
    world = update_world
    can(world)
    world.offer("0.3.0")
    assert notice.current(world.deps) == text("0.3.0")
    Updater(world.deps, sleep=world.sleep, monotonic=world.clock).run("0.3.0")
    assert read_install(world.state).release_tag == "v0.3.0"
    (one,) = sent(world)
    assert one == {"container": NEW_STEWARD_ID, "cmd": ExecCmd.NOTICE, "env": [f"{NOTICE_ENV}={text(None)}"]}


def test_an_update_that_was_rolled_back_sends_nothing(update_world):
    world = update_world
    can(world)
    world.offer("0.3.0")
    world.new_steward_healthy = False
    Updater(world.deps, sleep=world.sleep, monotonic=world.clock).run("0.3.0")
    assert read_install(world.state).release_tag == "v0.2.0" and sent(world) == []


def test_the_first_read_of_a_running_steward_sends_once_per_window(world):
    own(world)
    world.keep_update("0.3.0", MANAGER_DIGEST)
    first = world.client.app.state.first_notice
    assert first.thread is None
    assert world.client.get("/api/state").json()["running"] is True
    thread = first.thread
    thread.join(10)
    assert not thread.is_alive() and [e["env"] for e in sent(world)] == [[f"{NOTICE_ENV}={text('0.3.0')}"]]
    world.client.get("/api/state")
    world.client.get("/api/state")
    assert first.thread is thread and len(sent(world)) == 1


def test_a_stopped_steward_is_sent_nothing_until_it_runs(world):
    own(world)
    world.deps.engine.stop(STEWARD_ID)
    first = world.client.app.state.first_notice
    assert world.client.get("/api/state").json()["running"] is False
    assert first.thread is None and sent(world) == []
    world.steward_up()
    world.client.get("/api/state")
    first.thread.join(10)
    assert len(sent(world)) == 1


# Who is sent nothing

def test_an_older_steward_without_the_command_is_sent_nothing(world):
    own(world, commands=[*RESTORE_COMMANDS, "restore-new"])
    world.keep_update("0.3.0", MANAGER_DIGEST)
    assert notice.send(world.deps) is False
    world.client.get("/api/state")
    assert world.client.app.state.first_notice.thread is None and sent(world) == []


def test_a_steward_that_answers_nothing_about_itself_is_sent_nothing(world):
    own(world)
    world.exec_answers[ExecCmd.CAPABILITIES] = (1, b"", b"No such command 'capabilities'.")
    assert notice.send(world.deps) is False and sent(world) == []


def test_an_adopted_install_is_sent_nothing(world):
    build_world(world.docker, "hand_install_bind")                        # 0.1.2, run by hand, then adopted
    assert world.client.post("/api/adopt", json={"name": "steward-steward-1"},
                             headers=world.write_headers).status_code == 200
    can(world)
    world.keep_update("0.3.0", MANAGER_DIGEST)
    assert world.client.get("/api/state").json()["adopted"]["name"] == "steward-steward-1"
    assert notice.current(world.deps) is None and notice.send(world.deps) is False
    updates.Background(world.deps)._body()                                # nor at the end of a check
    assert world.client.app.state.first_notice.thread is None and sent(world) == []


# Best effort

def test_a_sent_notice_is_true_only_when_steward_took_it(world):
    own(world)
    assert notice.send(world.deps) is True
    world.exec_answers[ExecCmd.NOTICE] = (1, b"The notice couldn't be read.\n")
    assert notice.send(world.deps) is False
    assert len(sent(world)) == 2


@pytest.mark.parametrize("how", ["refused", "docker_down", "exec_error", "broken_build", "broken_engine"])
def test_a_failed_send_changes_nothing_and_raises_nothing(world, monkeypatch, how):
    own(world)
    world.keep_update("0.3.0", MANAGER_DIGEST)
    world.client.get("/api/update")
    before = world.state_text()
    with monkeypatch.context() as m:
        if how == "refused":
            world.exec_answers[ExecCmd.NOTICE] = (1, b"The notice couldn't be read.\n")
        elif how == "docker_down":
            m.setattr(world, "docker_down", True)
        elif how == "exec_error":
            m.setattr(world.docker, "_failures", [("POST", re.compile(f"/containers/{STEWARD_ID}/exec"), 500,
                                                   "no such container")])
        elif how == "broken_build":
            m.setattr(notice, "build", lambda **kw: 1 / 0)
        else:
            m.setattr(type(world.deps.engine), "exec", lambda *a, **kw: 1 / 0)
        assert notice.send(world.deps) is False
    assert world.state_text() == before
    assert world.client.get("/api/update").json()["notice"]["version"] == "0.3.0"


def test_nothing_about_the_notice_reaches_a_log(world, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    own(world)
    world.keep_update("0.3.0", MANAGER_DIGEST)
    assert notice.send(world.deps) is True
    world.exec_answers[ExecCmd.NOTICE] = (1, b"The notice couldn't be read.\n", b"Traceback: secret-in-stderr")
    assert notice.send(world.deps) is False
    world.docker_down = True
    assert notice.send(world.deps) is False
    out = capsys.readouterr()
    logged = caplog.text + "".join(str(r.args) for r in caplog.records) + out.out + out.err
    for part in (NOTICE_ENV, '"update"', "0.3.0", "window-notice", "couldn't be read", "secret-in-stderr"):
        assert part not in logged
    assert (out.out, out.err) == ("", "")


def test_the_sign_out_date_is_told_only_while_the_record_has_phone_access_on(update_world):
    world = update_world
    from steward_manager.phone import EXPIRY_FILE
    own(world)
    (world.state / EXPIRY_FILE).write_text('{"expires": "2027-05-20"}\n')
    assert json.loads(notice.current(world.deps))["phone_expires"] is None
    install = read_install(world.state)
    write_install(world.state, replace(install, phone=PhoneSetting(None, AT)))
    assert json.loads(notice.current(world.deps))["phone_expires"] == "2027-05-20"
