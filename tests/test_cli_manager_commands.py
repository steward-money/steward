"""The commands the setup window reads (simple-install 3b, task 1)."""
import json
from datetime import datetime

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from steward import cli
from steward.books.run_lock import RUNNING, hold
from steward.cli import app
from steward.services import backup as svc
from tests.factories import login, make_person


def one_line(r):
    assert r.exit_code == 0, r.output
    lines = r.output.strip().splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])


@pytest.fixture
def runner(settings):
    return CliRunner()


def test_paths_names_the_three_folders_and_opens_nothing(runner, settings, monkeypatch, tmp_path):
    import steward.db.engine as eng

    def boom(*a, **k):
        raise AssertionError("paths must open nothing")

    monkeypatch.setattr(eng, "make_engine", boom)
    monkeypatch.setenv("STEWARD_BACKUP_DIR", "/backups")
    monkeypatch.setenv("STEWARD_KEY_FILE", str(tmp_path / "k" / "steward.key"))
    out = one_line(runner.invoke(app, ["paths", "--json"]))
    assert out == {"data_dir": str(settings.data_dir), "key_path": str(tmp_path / "k" / "steward.key"),
                   "backups_dir": "/backups"}
    assert not (tmp_path / "k").exists()


def test_capabilities_lists_the_commands_the_manager_may_call(runner):
    out = one_line(runner.invoke(app, ["capabilities", "--json"]))
    assert out == {"commands": ["paths", "backups", "restore", "remove-kept", "reset-password-stdin", "people-json",
                           "restore-new", "window-notice"]}
    assert out["commands"] == cli.CAPABILITIES


def test_backups_lists_runs_newest_first_and_never_opens_a_copy(runner, books, settings, tmp_path, monkeypatch):
    dest = tmp_path / "out"
    stamps = iter(["20261101-030000", "20261102-030000"])
    monkeypatch.setattr(svc, "_stamp", lambda: next(stamps))
    with Session(books.directory) as ddb:
        make_person(ddb, "alex")                                         # an install with no account isn't backed up
    svc.backup_all(books, dest)
    svc.backup_all(books, dest)
    (dest / "notes.txt").write_text("hi")
    (dest / "steward-ours-20261031-030000.db").write_bytes(b"x")       # a lone copy, no directory copy: no run
    (dest / "steward-directory-20261102-030000.db").write_bytes(b"garbage")
    out = one_line(runner.invoke(app, ["backups", "--json", "--dir", str(dest)]))
    assert out["folder"] == str(settings.backups_dir) and out["kept"] == []
    assert [r["stamp"] for r in out["runs"]] == ["20261102-030000", "20261101-030000"]
    assert out["runs"][0]["files"] == 2
    assert datetime.fromisoformat(out["runs"][0]["made_at"]).utcoffset() is not None
    text = runner.invoke(app, ["backups", "--dir", str(dest)])
    assert text.exit_code == 0 and len(text.output.strip().splitlines()) == 2


def test_backups_with_no_folder_is_an_empty_list(runner, settings):
    assert one_line(runner.invoke(app, ["backups", "--json"]))["runs"] == []


def test_people_json_matches_the_text_output(runner, settings):
    assert runner.invoke(app, ["init-key"]).exit_code == 0
    assert runner.invoke(app, ["migrate"]).exit_code == 0
    assert runner.invoke(app, ["create-user", "alex", "a@x.com", "Alex", "--password", "pw-one-two-3"]).exit_code == 0
    assert runner.invoke(app, ["create-user", "kit", "k@x.com", "Kit", "--password", "pw-one-two-3"]).exit_code == 0
    text = runner.invoke(app, ["book", "people"]).output.strip().splitlines()
    rows = one_line(runner.invoke(app, ["book", "people", "--json"]))
    assert [(r["person"], r["display_name"], r["username"], r["role"]) for r in rows] == \
        [tuple(line.split("\t")[:4]) for line in text]
    assert {"username", "display_name", "role", "person"} == set(rows[0])


def test_serve_refuses_a_folder_another_steward_holds(runner, settings, monkeypatch):
    import uvicorn
    assert runner.invoke(app, ["init-key"]).exit_code == 0
    assert runner.invoke(app, ["migrate"]).exit_code == 0

    def boom(*a, **k):
        raise AssertionError("must not bind")

    monkeypatch.setattr(uvicorn, "run", boom)
    with hold(settings.data_dir):
        r = runner.invoke(app, ["serve"])
    assert r.exit_code == 1 and RUNNING.format(data_dir=settings.data_dir) in r.output


def test_serve_holds_the_lock_while_it_runs(runner, settings, monkeypatch):
    import uvicorn
    from steward.books.run_lock import held
    assert runner.invoke(app, ["init-key"]).exit_code == 0
    assert runner.invoke(app, ["migrate"]).exit_code == 0
    seen = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: seen.append(held(settings.data_dir)))
    assert runner.invoke(app, ["serve"]).exit_code == 0
    assert seen == [True] and not held(settings.data_dir)


def test_the_backups_row_shows_the_folder_as_the_person_knows_it(client, ddb, ours, settings):
    shown = "C:\\Users\\alex\\Documents\\Steward backups"
    client.app.state.settings.backup_dir_shown = shown
    make_person(ddb, "pat", [(ours.id, "manager")])
    login(client, "pat")
    assert client.get("/api/install/settings").json()["backups"]["dir"] == shown
    row = next(r for r in client.get("/api/b/ours/ready").json()["rows"] if r["key"] == "backups")
    assert row["extra"]["dir"] == shown
    client.app.state.settings.backup_dir_shown = None
    assert settings.backups_dir_label == str(settings.backups_dir)      # unset: the container path


@pytest.mark.parametrize("bad", ["x" * 401, "a\nb", "a\x1bb"])
def test_a_bad_backup_dir_shown_is_one_plain_line(runner, settings, monkeypatch, bad):
    monkeypatch.setenv("STEWARD_BACKUP_DIR_SHOWN", bad)
    r = runner.invoke(app, ["paths", "--json"])
    assert r.exit_code == 1
    assert r.output.strip() == "STEWARD_BACKUP_DIR_SHOWN must be a folder name of at most 400 characters."


def test_a_blank_backup_dir_shown_is_none(settings, monkeypatch):
    from steward.settings import Settings
    monkeypatch.setenv("STEWARD_BACKUP_DIR_SHOWN", "  ")
    assert Settings(_env_file=None).backup_dir_shown is None


# ---- reset-password --stdin-json (task 3)

def _reset_line(runner, obj_or_line, *args):
    line = obj_or_line if isinstance(obj_or_line, str) else json.dumps(obj_or_line)
    return runner.invoke(app, ["reset-password", "--stdin-json", *args], input=line + "\n")


@pytest.fixture
def household(runner, settings, books):
    from sqlalchemy.orm import Session
    with Session(books.directory) as s:
        make_person(s, "alex", [])
        make_person(s, "kit", [])
    return books


def _alex_hash(books):
    from sqlalchemy.orm import Session
    from steward.auth import users
    with Session(books.directory) as s:
        return users.find_user(s, "alex").password_hash


@pytest.mark.parametrize("pw", ["correct horse battery staple", 'quote " and \\ backslash', "naïve café 🌰 long enough",
                                '{"username": "kit"}  padding', "x" * 1024])
def test_stdin_json_sets_exactly_the_password_given(runner, household, pw):
    from steward.auth.passwords import verify_password
    r = _reset_line(runner, {"username": "alex", "password": pw})
    assert r.exit_code == 0 and json.loads(r.stdout) == {"ok": True, "passkeys_removed": 0}
    assert verify_password(_alex_hash(household), pw)
    assert pw not in r.output


def test_a_weak_password_gets_stewards_sentence_and_changes_nothing(runner, household):
    from steward.auth.users import TOO_SHORT
    before = _alex_hash(household)
    r = _reset_line(runner, {"username": "alex", "password": "short"})
    assert r.exit_code == 1 and json.loads(r.stdout) == {"error": "weak", "message": TOO_SHORT}
    assert _alex_hash(household) == before


def test_an_unknown_name_changes_nothing(runner, household):
    before = _alex_hash(household)
    r = _reset_line(runner, {"username": "nobody", "password": "correct horse battery staple"})
    assert r.exit_code == 1 and json.loads(r.stdout) == {"error": "no_user"}
    assert _alex_hash(household) == before


@pytest.mark.parametrize("line", ["", "not json", "[]", '{"username": "alex"}', '{"username": "alex", "password": 1}',
                                  '{"username": "alex", "password": "p", "extra": 1}', "x" * 20_000, "[" * 16_000,
                                  '{"username": "alex", "password": "' + "y" * 16_400 + '"}'])
def test_bad_input_is_refused_and_changes_nothing(runner, household, line):
    before = _alex_hash(household)
    r = _reset_line(runner, line)
    assert r.exit_code == 2 and json.loads(r.stdout) == {"error": "bad_input"}
    assert _alex_hash(household) == before


def test_stdin_json_never_prompts_and_refuses_argv(runner, household):
    good = {"username": "alex", "password": "correct horse battery staple"}
    before = _alex_hash(household)
    for extra in (["alex"], ["--password", "correct horse battery staple"]):
        r = _reset_line(runner, good, *extra)
        assert r.exit_code == 2 and json.loads(r.stdout) == {"error": "bad_input"}
    r = runner.invoke(app, ["reset-password", "--stdin-json"], input="")     # nothing to read: no prompt, no hang
    assert r.exit_code == 2 and "Password:" not in r.output
    assert _alex_hash(household) == before


def test_the_interactive_reset_is_unchanged(runner, household):
    from steward.auth.passwords import verify_password
    r = runner.invoke(app, ["reset-password", "alex"], input="newpass-for-alex-1\nnewpass-for-alex-1\n")
    assert r.exit_code == 0 and "Password updated. Signed out everywhere, and 0 passkeys removed." in r.output
    assert verify_password(_alex_hash(household), "newpass-for-alex-1")
    assert runner.invoke(app, ["reset-password"]).exit_code == 2           # the name is still required


def test_the_password_never_reaches_a_log(runner, household, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    pw = "a-very-secret-phrase-77"
    r = _reset_line(runner, {"username": "alex", "password": pw})
    assert r.exit_code == 0
    assert pw not in caplog.text and pw not in r.output


NEWEST_STAMP = "20261120-030000"
NEWEST_AT = datetime.strptime(NEWEST_STAMP, "%Y%m%d-%H%M%S").astimezone().isoformat()


@pytest.fixture
def restore_from_with_two_runs(settings, monkeypatch, tmp_path_factory):
    folder = tmp_path_factory.mktemp("restore-from")
    for stamp in ("20261119-030000", NEWEST_STAMP):
        (folder / f"steward-directory-{stamp}.db").write_bytes(b"x")
    monkeypatch.setenv("STEWARD_RESTORE_FROM", str(folder))
    return folder


def _files(folder):
    return {p.relative_to(folder).as_posix(): p.stat().st_mtime_ns for p in sorted(folder.rglob("*")) if p.is_file()}


def test_capabilities_names_restore_new(runner, settings):
    assert "restore-new" in one_line(runner.invoke(app, ["capabilities", "--json"]))["commands"]


def test_restore_new_status_is_one_line_of_the_shape(runner, settings, restore_from_with_two_runs):
    assert one_line(runner.invoke(app, ["restore-new-status", "--json"])) == {
        "people": False, "state": "none", "refused": None, "folder": True, "runs": 2, "newest": NEWEST_AT,
        "journal": False}


def test_restore_new_status_without_a_folder(runner, settings, monkeypatch):
    monkeypatch.delenv("STEWARD_RESTORE_FROM", raising=False)
    assert one_line(runner.invoke(app, ["restore-new-status", "--json"])) == {
        "people": False, "state": "none", "refused": None, "folder": False, "runs": 0, "newest": None,
        "journal": False}


def test_restore_new_status_writes_nothing_and_runs_beside_serve(runner, settings, restore_from_with_two_runs):
    assert runner.invoke(app, ["init-key"]).exit_code == 0
    assert runner.invoke(app, ["migrate"]).exit_code == 0
    with hold(settings.data_dir):
        before = _files(settings.data_dir)
        r = runner.invoke(app, ["restore-new-status", "--json"])
        assert _files(settings.data_dir) == before
    assert r.exit_code == 0, r.output


def test_restore_new_status_says_people_once_alex_exists(runner, settings, restore_from_with_two_runs):
    assert runner.invoke(app, ["init-key"]).exit_code == 0
    assert runner.invoke(app, ["migrate"]).exit_code == 0
    assert one_line(runner.invoke(app, ["restore-new-status", "--json"]))["people"] is False
    assert runner.invoke(app, ["create-user", "alex", "a@x.com", "Alex", "--password", "pw-one-two-3"]).exit_code == 0
    assert one_line(runner.invoke(app, ["restore-new-status", "--json"]))["people"] is True


def test_restore_new_status_plain_lines(runner, settings, restore_from_with_two_runs):
    r = runner.invoke(app, ["restore-new-status"])
    assert r.exit_code == 0 and "runs: 2" in r.output.splitlines()


# What the setup window tells Steward (project 8)

NOTICE = '{"v":1,"at":"%s","update":"0.3.0","phone_expires":"2027-05-20"}'


def _stored(books):
    from steward.deps import now
    from steward.services import window_notice
    with Session(books.directory) as ddb:
        return window_notice.read(ddb, now())


def _a_minute_ago() -> datetime:
    from datetime import timedelta

    from steward.deps import now
    return (now() - timedelta(minutes=1)).replace(microsecond=0)


def test_window_notice_save_reads_only_its_environment_name_and_never_prints_the_value(runner, books, monkeypatch):
    from steward.services.window_notice import ENV
    at = _a_minute_ago()
    raw = NOTICE % at.isoformat()
    monkeypatch.delenv(ENV, raising=False)
    assert runner.invoke(app, ["window-notice", "save", raw]).exit_code == 2       # an argument is a usage error
    r = runner.invoke(app, ["window-notice", "save"])
    assert (r.exit_code, r.output) == (1, "The notice couldn't be read.\n") and _stored(books) is None
    monkeypatch.setenv("STEWARD_MACHINE_CHECK", raw)                               # another name is not read
    assert runner.invoke(app, ["window-notice", "save"]).exit_code == 1 and _stored(books) is None
    monkeypatch.setenv(ENV, raw)
    r = runner.invoke(app, ["window-notice", "save"])
    assert (r.exit_code, r.output) == (0, "Notice saved.\n")
    got = _stored(books)
    assert (got.at, got.update, got.phone_expires.isoformat()) == (at, "0.3.0", "2027-05-20")


@pytest.mark.parametrize("bad", ["", "{not json", "x" * 2000, NOTICE.replace("0.3.0", "<b>0.3.0</b>"),
                                 NOTICE.replace('"v":1', '"v":2'), NOTICE[:-1] + ',"more":1}'])
def test_a_bad_notice_exits_one_and_keeps_the_one_before(runner, books, monkeypatch, bad):
    from steward.services.window_notice import ENV
    at = _a_minute_ago().isoformat()
    monkeypatch.setenv(ENV, NOTICE % at)
    assert runner.invoke(app, ["window-notice", "save"]).exit_code == 0
    before = _stored(books)
    monkeypatch.setenv(ENV, bad % at if "%s" in bad else bad)
    r = runner.invoke(app, ["window-notice", "save"])
    assert (r.exit_code, r.output) == (1, "The notice couldn't be read.\n")
    assert _stored(books) == before and before.update == "0.3.0"


def test_the_capabilities_name_the_notice(runner):
    assert "window-notice" in one_line(runner.invoke(app, ["capabilities", "--json"]))["commands"]
