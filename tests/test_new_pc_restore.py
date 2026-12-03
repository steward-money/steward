"""Restore on a new computer (simple install 3c, Task 1; claim S26). The spare key is checked against the whole run
before anything is written; a good one is written as a pending key, and the next start restores the books, puts the
key in the key file with one rename and removes the empty install it replaced. A restore cut off at any step ends with
the old books under their key, or the fresh install untouched. An install with an account is never replaced, and no
log, exception, backup or kept set carries the key."""
import ast
import contextlib
import json
import logging
import os
import re
import shutil
import stat
import traceback
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import settings as hsettings
from hypothesis import strategies as st
from pydantic import ValidationError
from sqlalchemy import update
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from steward.app import create_app
from steward.auth import setup_link
from steward.auth.spare_key import file_text, groups
from steward.books.guard import read_layout
from steward.books.registry import BookRegistry, open_books
from steward.books.sample import make_sample
from steward.cli import app as cli_app
from steward.db.directory_models import Book
from steward.db.keys import ensure_key, read_key
from steward.services import new_pc_restore as npr
from steward.services import restore
from steward.services.new_pc_restore import (
    ARMED_MINUTES, MAX_KEY_TEXT, PENDING_DIR, WORDS, Refused, arm, finish, parse_key, pending, runs, status,
)
from steward.settings import Settings
from tests.new_pc_fixtures import (  # noqa: F401  (fixtures)
    DAY, NOW, OLDER, OTHER, STAMP, has_people, old_install, old_key, pending_key_file, pointed, restore_from, rows,
    run_backup, tree, usernames,
)

ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()


@pytest.fixture
def fresh(pointed) -> Settings:
    """The new computer's empty install: a key, empty books and an open setup link, and nobody yet."""
    ensure_key(pointed.key_path)
    books = open_books(pointed)
    try:
        with Session(books.directory) as ddb:
            setup_link.issue(ddb, NOW)
    finally:
        books.dispose()
    return pointed


class Crash(BaseException):
    """A cut: the process stops here. finish catches Exception, never this."""


# -- the key's shape --------------------------------------------------------------------------------------------------

@hsettings(max_examples=300)
@given(key=st.binary(min_size=32, max_size=32).map(bytes.hex), day=st.dates(),
       how=st.sampled_from(["file", "groups", "upper", "dashes", "one", "crlf", "bom"]), junk=st.text(max_size=200))
def test_a_key_typed_or_loaded_any_plain_way_parses_and_nothing_else_does(key, day, how, junk):
    text = {"file": file_text(key, day), "groups": " ".join(groups(key)), "upper": " ".join(groups(key)).upper(),
            "dashes": "-".join(groups(key)), "one": key, "crlf": file_text(key, day).replace("\n", "\r\n"),
            "bom": "\ufeff" + file_text(key, day)}[how]
    assert parse_key(text) == key
    got = parse_key(junk)
    assert got is None or re.fullmatch(r"[0-9a-f]{64}", got)
    for bad in (key[:-1], key + "a", key + "\n" + key, key.replace("0", "O", 1) if "0" in key else key[:-1], 5, None,
                "k" * 5000, key + " " * MAX_KEY_TEXT, file_text(key, day) + key, b"\x89PNG" + key.encode()):
        assert parse_key(bad) is None


def test_the_settings_take_a_folder_and_how_the_person_knows_it(settings, monkeypatch):
    for blank in ("", "  "):
        monkeypatch.setenv("STEWARD_RESTORE_FROM", blank)
        monkeypatch.setenv("STEWARD_RESTORE_FROM_SHOWN", blank)
        s = Settings(_env_file=None)
        assert s.restore_from is None and s.restore_from_shown is None
    monkeypatch.setenv("STEWARD_RESTORE_FROM", "/restore-from")
    monkeypatch.setenv("STEWARD_RESTORE_FROM_SHOWN", "C:\\Users\\alex\\Documents\\Steward backups")
    s = Settings(_env_file=None)
    assert s.restore_from == Path("/restore-from") and s.restore_from_shown == "C:\\Users\\alex\\Documents\\Steward backups"
    for bad in ("x" * 401, "C:\\Users\\alex\x07"):
        monkeypatch.setenv("STEWARD_RESTORE_FROM_SHOWN", bad)
        with pytest.raises(ValidationError) as e:
            Settings(_env_file=None)
        assert bad not in str(e.value)


def test_every_code_has_one_plain_sentence():
    assert WORDS["bad_key"] == "A spare key is 64 letters and numbers, in 16 groups of 4."
    assert WORDS["wrong_key"] == "That key doesn't open this backup. Nothing changed."
    assert WORDS["running"] == WORDS["no_kept"] == "The restore couldn't run. Nothing changed."
    for code in npr.Code.__args__:
        assert WORDS[code].endswith(".") and "\n" not in WORDS[code]
        assert Refused(code).code == code and Refused(code).message == WORDS[code] == str(Refused(code))


# -- arming -----------------------------------------------------------------------------------------------------------

def test_a_wrong_key_changes_nothing(fresh, old_install):
    before = tree(fresh.data_dir)
    for text, code in ((OTHER, "wrong_key"), ("not a key", "bad_key"), ("", "bad_key")):
        with pytest.raises(Refused) as e:
            arm(fresh, text, None, NOW)
        assert e.value.code == code and e.value.message == WORDS[code]
        assert tree(fresh.data_dir) == before and not pending(fresh)
        assert not (fresh.data_dir / PENDING_DIR).exists()
    assert status(fresh) == {"state": "none", "refused": None, "stamp": None, "without": None}


def test_a_good_key_is_checked_before_anything_is_written(fresh, old_install, old_key, monkeypatch):
    seen = []
    real = restore.check

    def check(settings, source, *, master):
        seen.append((settings.backups_dir, source, (fresh.data_dir / PENDING_DIR).exists()))
        return real(settings, source, master=master)

    monkeypatch.setattr(restore, "check", check)
    assert arm(fresh, file_text(old_key, DAY), None, NOW) == STAMP
    assert seen == [(old_install.backups_dir, restore.Source("stamp", STAMP), False)]
    folder = fresh.data_dir / PENDING_DIR
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE(pending_key_file(fresh).stat().st_mode) == 0o600
    assert pending_key_file(fresh).read_text().strip() == old_key
    assert json.loads((folder / "PENDING.json").read_text()) == {"stamp": STAMP, "armed_at": NOW.isoformat()}
    assert pending(fresh) and status(fresh) == {"state": "waiting", "refused": None, "stamp": STAMP, "without": None}
    assert fresh.key_path.read_text().strip() != old_key            # the key file is the fresh one until the start


def test_arming_again_replaces_the_earlier_pending_restore(fresh, old_install, old_key):
    run_backup(old_install, OLDER)
    arm(fresh, old_key, STAMP, NOW)
    assert arm(fresh, " ".join(groups(old_key)), OLDER, NOW + timedelta(minutes=1)) == OLDER
    assert json.loads((fresh.data_dir / PENDING_DIR / "PENDING.json").read_text())["stamp"] == OLDER
    assert pending_key_file(fresh).read_text().strip() == old_key


def test_a_stamp_that_isnt_a_run_or_no_folder_is_refused(fresh, old_install, old_key):
    for stamp in ("20261101-000000", "../x", 5, ""):
        with pytest.raises(Refused) as e:
            arm(fresh, old_key, stamp, NOW)
        assert e.value.code == "no_copy"
    unset = fresh.model_copy(update={"restore_from": None})
    gone = fresh.model_copy(update={"restore_from": fresh.data_dir / "nowhere"})
    for s in (unset, gone):
        with pytest.raises(Refused) as e:
            arm(s, old_key, None, NOW)
        assert e.value.code == "no_folder"
        assert runs(s) == []
    shutil.rmtree(old_install.backups_dir)
    old_install.backups_dir.mkdir()
    with pytest.raises(Refused) as e:
        arm(fresh, old_key, None, NOW)
    assert e.value.code == "no_copy" and not pending(fresh)


# -- finishing at the next start --------------------------------------------------------------------------------------

def test_the_restore_puts_back_the_books_and_the_key_and_alex_signs_in(fresh, old_install, old_key):
    arm(fresh, file_text(old_key, DAY), None, NOW)
    assert finish(fresh, NOW, has_people=lambda: False) == "done"
    assert fresh.key_path.read_text().strip() == old_key and stat.S_IMODE(fresh.key_path.stat().st_mode) == 0o600
    assert usernames(fresh) == ["alex"] and rows(fresh) == rows(old_install)
    assert restore.kept(fresh) == [] and not pending(fresh) and status(fresh)["state"] == "done"
    assert status(fresh) == {"state": "done", "refused": None, "stamp": STAMP, "without": 0}
    assert not pending_key_file(fresh).exists()
    assert finish(fresh, NOW, has_people=lambda: True) == "none"     # nothing pending: nothing to do
    books = BookRegistry(fresh)
    with TestClient(create_app(fresh, books), base_url="https://nas.tail1234.ts.net") as c:
        r = c.post("/api/auth/login", json={"username": "alex", "password": "pw-one-two-3"})
        assert r.status_code == 200, r.text


def test_a_restore_that_fails_leaves_the_empty_install_empty(fresh, old_install, old_key):
    arm(fresh, file_text(old_key, DAY), None, NOW)
    key_bytes = fresh.key_path.read_bytes()
    before = tree(fresh.data_dir, skip=(PENDING_DIR,))
    p = old_install.backups_dir / f"steward-kit-{STAMP}.db"
    size = p.stat().st_size
    assert size > 8192
    with open(p, "r+b") as f:
        f.truncate((size // 2) // 4096 * 4096)
    assert finish(fresh, NOW, has_people=lambda: False) == "failed"
    assert status(fresh) == {"state": "failed", "refused": "damaged", "stamp": STAMP, "without": None}
    assert fresh.key_path.read_bytes() == key_bytes and tree(fresh.data_dir, skip=(PENDING_DIR,)) == before
    assert usernames(fresh) == [] and not pending(fresh) and not pending_key_file(fresh).exists()
    books = BookRegistry(fresh)
    try:
        with Session(books.directory) as ddb:
            assert setup_link.has_people(ddb) is False
            assert ddb.query(setup_link.SetupLink).filter_by(used_at=None).count() == 1   # the link still works
    finally:
        books.dispose()


def _outcome(s: Settings, old_key: str, fresh_key: str) -> str:
    key = read_key(s.key_path)
    names = usernames(s)
    if (key, names) == (old_key, ["alex"]):
        return "restored"
    assert (key, names) == (fresh_key, []), (key == old_key, names)
    return "empty"


# The empty install has no books/ folder to move out; the old one's comes in.
CUTS = [("out", "directory.db"), ("out", "steward.db"), *(("in", n) for n in ("directory.db", "steward.db", "books")),
        ("journal", 0), ("journal", 1), ("note", 0), ("stage", 0), ("restored", 0), ("remove_kept", 0), ("last", 0),
        ("key", 0), ("clear", 0)]
OLD_ARM = (NOW - timedelta(hours=2)).isoformat()
NOTES = {"as_written": None, "missing": "", "unreadable": "{", "stale": json.dumps({"stamp": OLDER, "armed_at": OLD_ARM})}


def _settled(s: Settings, old_key: str, fresh_key: str) -> str:
    """One of exactly two states: the restored books under their key in the key file, or the fresh install as it was,
    with no pending key left either way, and the end written down."""
    outcome = _outcome(s, old_key, fresh_key)
    assert not pending(s) and not pending_key_file(s).exists()
    assert restore.kept(s) == [] and not (s.data_dir / restore.KEPT_DIR).exists()
    assert not (s.data_dir / restore.STAGE_DIR).exists()
    assert status(s)["state"] == ("done" if outcome == "restored" else "failed")
    return outcome


@pytest.mark.parametrize("note", NOTES)
@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("cut", CUTS, ids=lambda c: f"{c[0]}-{c[1]}")
def test_a_restore_cut_off_at_any_step_ends_restored_or_empty(fresh, old_install, old_key, monkeypatch, cut, after,
                                                              note):
    """Each os.replace in restore._finish (and the journal's writes), its removal of the staging folder, the restore
    returning, remove_kept, LAST.json's write, the key's rename and the clearing of the pending note: the cut raises
    once, before or after the step is done. Then the note is left as written, removed, made unreadable, or made stale
    (an earlier arm's, for another run and long expired), and finish is called again until it returns. The install
    is then whole one way or the other, never a mix, and no pending key is left."""
    fresh_key = read_key(fresh.key_path)
    arm(fresh, old_key, None, NOW)
    data = fresh.data_dir
    kind, which = cut
    fired, seen = [], {"journal": 0}
    real_replace, real_remove = os.replace, restore.remove_kept
    real_restore, real_rmtree, real_clear = restore.restore, restore.shutil.rmtree, npr._clear_pending

    def cut_here(do):
        """The cut at a call: before it, or after it is done."""
        def wrapped(*a, **k):
            if fired:
                return do(*a, **k)
            fired.append(cut)
            if not after:
                raise Crash
            do(*a, **k)
            raise Crash
        return wrapped

    def rmtree(path, *a, **k):
        if not fired and kind == "stage" and (Path(path) / restore.JOURNAL).exists():
            return cut_here(real_rmtree)(path, *a, **k)
        return real_rmtree(path, *a, **k)

    if kind == "restored":
        monkeypatch.setattr(restore, "restore", cut_here(real_restore))
    if kind == "clear":
        monkeypatch.setattr(npr, "_clear_pending", cut_here(real_clear))
    monkeypatch.setattr(restore.shutil, "rmtree", rmtree)

    def matches(src, dst) -> bool:
        src, dst = Path(src), Path(dst)
        if kind == "out":
            return dst.parent.parent == data / restore.KEPT_DIR and dst.name == which
        if kind == "in":
            return dst == data / which and src.parent.name == restore.STAGE_DIR
        if kind == "journal" and dst.name == restore.JOURNAL:
            seen["journal"] += 1
            return seen["journal"] - 1 == which
        return {"note": dst.name == restore.KEPT_NOTE, "key": dst == fresh.key_path,
                "last": dst.name == "LAST.json"}.get(kind, False)

    def replace(src, dst, *a, **k):
        hit = not fired and matches(src, dst)
        if hit and not after:
            fired.append(cut)
            raise Crash
        out = real_replace(src, dst, *a, **k)
        if hit:
            fired.append(cut)
            raise Crash
        return out

    def remove_kept(settings, kept_id):
        if not fired and kind == "remove_kept":
            fired.append(cut)
            if not after:
                raise Crash
            real_remove(settings, kept_id)
            raise Crash
        return real_remove(settings, kept_id)

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(restore, "remove_kept", remove_kept)
    for _ in range(4):
        try:
            result = finish(fresh, NOW, has_people=has_people(fresh))
            break
        except Crash:
            folder = data / PENDING_DIR
            if NOTES[note] is not None and folder.is_dir():
                (folder / "PENDING.json").unlink(missing_ok=True)
                if NOTES[note]:
                    (folder / "PENDING.json").write_text(NOTES[note])
            continue
    else:
        pytest.fail("finish never returned")
    assert fired == [cut], "the cut never happened: the step isn't where this test looks for it"
    outcome = _settled(fresh, old_key, fresh_key)
    if note == "as_written":
        assert result == ("none" if cut == ("clear", 0) and after else "done") and outcome == "restored"
        assert status(fresh) == {"state": "done", "refused": None, "stamp": STAMP, "without": 0}
    else:
        assert result in (("done", "none") if outcome == "restored" else ("failed",))
        if outcome == "restored":
            assert status(fresh) == {"state": "done", "refused": None, "stamp": STAMP, "without": 0}
        else:
            assert status(fresh)["refused"] in ("interrupted", "expired") and usernames(fresh) == []


def _swapped_then(monkeypatch, then):
    """restore.restore runs whole, then `then` runs, then the process stops: the books are in, and nothing after the
    swap has run."""
    real = restore.restore

    def swap(*a, **k):
        r = real(*a, **k)
        then(r)
        raise Crash
    monkeypatch.setattr(restore, "restore", swap)
    return real


def test_argons_cut_after_the_swap_with_no_kept_set_to_match_ends_restored(fresh, old_install, old_key, monkeypatch):
    """Argon's case: the books swapped, then a cut before anything else was written, and no kept set's note says which
    restore made it. The books open with the pending key, so it finishes; the restored account is not taken for
    someone who signed up while the restore waited."""
    fresh_key = read_key(fresh.key_path)
    arm(fresh, old_key, None, NOW)
    real = _swapped_then(monkeypatch, lambda r: (fresh.data_dir / restore.KEPT_DIR / r.kept / restore.KEPT_NOTE).unlink())
    with pytest.raises(Crash):
        finish(fresh, NOW, has_people=has_people(fresh))
    monkeypatch.setattr(restore, "restore", real)
    assert finish(fresh, NOW, has_people=has_people(fresh)) == "done"
    assert _settled(fresh, old_key, fresh_key) == "restored" and usernames(fresh) == ["alex"]
    assert status(fresh) == {"state": "done", "refused": None, "stamp": STAMP, "without": 0}


def test_a_pending_key_with_no_note_is_removed_and_said(fresh, old_install, old_key, monkeypatch):
    """A cut between the pending key's write and its note's: the next start removes the key, with a plain line."""
    fresh_key = read_key(fresh.key_path)
    before = tree(fresh.data_dir)
    real = npr._write_json

    def cut(path, obj):
        if path.name == "PENDING.json":
            raise Crash
        return real(path, obj)

    monkeypatch.setattr(npr, "_write_json", cut)
    with pytest.raises(Crash):
        arm(fresh, old_key, None, NOW)
    monkeypatch.setattr(npr, "_write_json", real)
    assert pending_key_file(fresh).exists() and pending(fresh)
    assert finish(fresh, NOW, has_people=has_people(fresh)) == "failed"
    assert _settled(fresh, old_key, fresh_key) == "empty"
    assert status(fresh) == {"state": "failed", "refused": "interrupted", "stamp": None, "without": None}
    assert tree(fresh.data_dir, skip=(PENDING_DIR,)) == before


def test_a_pending_key_with_no_note_whose_books_moved_finishes(fresh, old_install, old_key, monkeypatch):
    """The books swapped and the note is gone: they open with the pending key, so the key goes into the key file."""
    fresh_key = read_key(fresh.key_path)
    arm(fresh, old_key, None, NOW)
    real = _swapped_then(monkeypatch, lambda r: (fresh.data_dir / PENDING_DIR / "PENDING.json").unlink())
    with pytest.raises(Crash):
        finish(fresh, NOW, has_people=has_people(fresh))
    monkeypatch.setattr(restore, "restore", real)
    assert finish(fresh, NOW, has_people=has_people(fresh)) == "done"
    assert _settled(fresh, old_key, fresh_key) == "restored"
    assert status(fresh) == {"state": "done", "refused": None, "stamp": STAMP, "without": 0}


def test_an_unreadable_note_beside_a_kept_set_never_drops_the_key_the_books_need(fresh, old_install, old_key,
                                                                                 monkeypatch):
    fresh_key = read_key(fresh.key_path)
    arm(fresh, old_key, None, NOW)
    real = _swapped_then(monkeypatch, lambda r: (fresh.data_dir / PENDING_DIR / "PENDING.json").write_text("{"))
    with pytest.raises(Crash):
        finish(fresh, NOW, has_people=has_people(fresh))
    monkeypatch.setattr(restore, "restore", real)
    assert restore.kept(fresh) != []
    assert npr._drop(fresh, NOW, "interrupted", None) == "failed"          # a drop is refused while they open with it
    assert pending_key_file(fresh).read_text().strip() == old_key
    assert finish(fresh, NOW, has_people=has_people(fresh)) == "done"
    assert _settled(fresh, old_key, fresh_key) == "restored"


def test_a_staging_folder_that_cant_be_removed_after_its_journal_is_gone_finishes(fresh, old_install, old_key,
                                                                                  monkeypatch):
    """restore's last step, removing .restoring, fails after the journal in it went: the swap is done, so the
    restore raises, and the books are what say it moved."""
    fresh_key = read_key(fresh.key_path)
    arm(fresh, old_key, None, NOW)
    real = restore.shutil.rmtree
    stage = fresh.data_dir / restore.STAGE_DIR

    def half(path, *a, **k):
        if Path(path) == stage and (stage / restore.JOURNAL).exists():
            (stage / restore.JOURNAL).unlink()
            raise OSError(5, "Input/output error")
        return real(path, *a, **k)

    monkeypatch.setattr(restore.shutil, "rmtree", half)
    assert finish(fresh, NOW, has_people=has_people(fresh)) == "done"
    assert _settled(fresh, old_key, fresh_key) == "restored"


def test_a_journal_that_isnt_this_restores_is_left_and_the_pending_key_goes(fresh, old_install, old_key):
    """A 3b restore of this install's own books, cut off, beside the pending restore: its journal is not resumed as this
    restore's (its books open with the key file's key, not the pending one), the key file stays, and restore --resume
    is still what finishes it."""
    fresh_key = read_key(fresh.key_path)
    arm(fresh, old_key, None, NOW)
    stage = fresh.data_dir / restore.STAGE_DIR
    stage.mkdir()
    shutil.copyfile(fresh.directory_path, stage / "directory.db")
    journal = {"source": f"stamp:{STAMP}", "kept": "20261127-170000", "state": "moving_out", "carry": [], "books": 1,
               "files": 0, "made_at": NOW.isoformat()}
    (stage / restore.JOURNAL).write_text(json.dumps(journal))
    assert finish(fresh, NOW, has_people=has_people(fresh)) == "failed"
    assert read_key(fresh.key_path) == fresh_key and usernames(fresh) == []
    assert json.loads((stage / restore.JOURNAL).read_text()) == journal
    assert not pending(fresh) and not pending_key_file(fresh).exists()
    assert status(fresh) == {"state": "failed", "refused": "interrupted", "stamp": STAMP, "without": None}


def test_an_install_with_an_account_is_never_replaced(fresh, old_install, old_key):
    arm(fresh, old_key, None, NOW)
    books = BookRegistry(fresh)
    try:
        with Session(books.directory) as ddb:
            from tests.factories import make_person
            make_person(ddb, "kit")                      # someone made an account while the restore waited
    finally:
        books.dispose()
    key_bytes = fresh.key_path.read_bytes()
    before = tree(fresh.data_dir, skip=(PENDING_DIR,))
    assert finish(fresh, NOW, has_people=has_people(fresh)) == "failed"
    assert status(fresh) == {"state": "failed", "refused": "has_account", "stamp": STAMP, "without": None}
    assert fresh.key_path.read_bytes() == key_bytes and tree(fresh.data_dir, skip=(PENDING_DIR,)) == before
    assert usernames(fresh) == ["kit"] and not pending_key_file(fresh).exists() and not pending(fresh)
    assert restore.kept(fresh) == []


def test_a_question_about_people_that_fails_counts_as_an_account(fresh, old_install, old_key):
    arm(fresh, old_key, None, NOW)

    def broken():
        raise RuntimeError("the directory didn't open")

    assert finish(fresh, NOW, has_people=broken) == "failed"
    assert status(fresh)["refused"] == "has_account" and usernames(fresh) == []


def test_a_pending_restore_older_than_30_minutes_is_dropped(fresh, old_install, old_key):
    key_bytes = fresh.key_path.read_bytes()
    arm(fresh, old_key, None, NOW)
    late = NOW + timedelta(minutes=ARMED_MINUTES, seconds=1)
    assert finish(fresh, late, has_people=lambda: False) == "failed"
    assert status(fresh) == {"state": "failed", "refused": "expired", "stamp": STAMP, "without": None}
    assert fresh.key_path.read_bytes() == key_bytes and usernames(fresh) == [] and not pending_key_file(fresh).exists()
    arm(fresh, old_key, None, NOW)                       # in time, it restores
    assert finish(fresh, NOW + timedelta(minutes=ARMED_MINUTES), has_people=lambda: False) == "done"


def test_a_pending_key_that_isnt_a_key_is_dropped(fresh, old_install, old_key):
    arm(fresh, old_key, None, NOW)
    pending_key_file(fresh).write_text("not a key\n")
    assert finish(fresh, NOW, has_people=lambda: False) == "failed"
    assert status(fresh)["refused"] == "bad_key" and usernames(fresh) == []
    arm(fresh, old_key, None, NOW)
    pending_key_file(fresh).unlink()
    assert finish(fresh, NOW, has_people=lambda: False) == "failed"
    assert status(fresh)["refused"] == "bad_key"


def test_notes_of_another_shape_read_as_none(fresh):
    folder = fresh.data_dir / PENDING_DIR
    folder.mkdir()
    for text in ("", "[]", '{"state": "lost"}', '{"state": "done", "refused": "nope", "stamp": null}', "{"):
        (folder / "LAST.json").write_text(text)
        assert status(fresh) == {"state": "none", "refused": None, "stamp": None, "without": None}
    (folder / "PENDING.json").write_text("{")
    assert status(fresh)["state"] == "waiting"
    assert finish(fresh, NOW, has_people=lambda: False) == "failed" and not pending(fresh)
    assert status(fresh)["state"] == "failed"


def test_a_run_that_cannot_be_restored_whole_is_refused_and_earlier_ones_are_offered(fresh, old_install, old_key):
    run_backup(old_install, OLDER)
    newest = "20261121-030000"
    run_backup(old_install, newest)
    (old_install.backups_dir / f"steward-kit-{newest}.db").unlink()     # half synced: a book is missing
    before = tree(fresh.data_dir)
    with pytest.raises(Refused) as e:
        arm(fresh, old_key, None, NOW)
    assert e.value.code == "incomplete" and e.value.message == WORDS["incomplete"]
    assert tree(fresh.data_dir) == before and not pending(fresh)
    assert [r["stamp"] for r in runs(fresh)] == [newest, STAMP, OLDER]
    assert all(set(r) == {"stamp", "made_at", "files"} for r in runs(fresh))
    assert arm(fresh, old_key, STAMP, NOW) == STAMP
    assert finish(fresh, NOW, has_people=lambda: False) == "done" and usernames(fresh) == ["alex"]


def test_runs_are_at_most_thirty(fresh, old_install):
    for i in range(35):
        (old_install.backups_dir / f"steward-directory-202611{i // 10 + 1:02d}-0{i % 10}0000.db").write_bytes(b"x")
    assert len(runs(fresh)) == npr.MAX_RUNS == 30


def test_a_run_that_lists_an_archived_book_and_a_sample_restores_and_steward_opens(fresh, old_install, old_key):
    books = BookRegistry(old_install)
    try:
        with Session(books.directory) as ddb:
            from steward.db.directory_models import User
            alex = ddb.query(User).filter_by(username="alex").one()
            make_sample(books, ddb, alex.id, NOW.date(), NOW)
            ddb.execute(update(Book).where(Book.slug == "kit").values(archived_at=NOW))
            ddb.commit()
    finally:
        books.dispose()
    newer = "20261121-030000"
    run_backup(old_install, newer)
    arm(fresh, old_key, None, NOW)
    assert finish(fresh, NOW, has_people=lambda: False) == "done"
    assert usernames(fresh) == ["alex"]
    books = BookRegistry(fresh)
    with TestClient(create_app(fresh, books), base_url="https://nas.tail1234.ts.net") as c:
        r = c.post("/api/auth/login", json={"username": "alex", "password": "pw-one-two-3"})
        assert r.status_code == 200, r.text
        assert c.get("/api/books").status_code == 200
        assert c.get("/api/b/ours/accounts").status_code == 200


def test_a_key_file_outside_the_data_folder_is_refused(fresh, old_install, old_key, monkeypatch, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("secrets") / "steward.key"
    s = fresh.model_copy(update={"key_file": elsewhere})
    ensure_key(elsewhere)
    monkeypatch.setattr(restore, "check", lambda *a, **k: pytest.fail("checked before the key's place was"))
    with pytest.raises(Refused) as e:
        arm(s, old_key, None, NOW)
    assert e.value.code == "key_elsewhere" and not pending(s)
    assert "docs/guides/backups.md" in e.value.message


def test_the_pending_key_is_in_no_backup_and_no_kept_set(fresh, old_install, old_key, monkeypatch, tmp_path_factory):
    """While the restore waits the install has no account, so `steward backup` makes no copy at all, and says so. Once
    the books are back, a backup holds neither the key nor the pending key."""
    from steward.services.backup import NOTHING
    arm(fresh, old_key, None, NOW)
    out = tmp_path_factory.mktemp("a-backup")
    monkeypatch.setenv("STEWARD_DATA_DIR", str(fresh.data_dir))
    r = runner.invoke(cli_app, ["backup", "--dir", str(out)])
    assert (r.exit_code, r.output) == (0, NOTHING + "\n")
    assert [p for p in out.rglob("*")] == []
    kept_seen = []
    real_remove = restore.remove_kept

    def look_then_remove(settings, kept_id):
        kept_seen.extend(p for p in (settings.data_dir / restore.KEPT_DIR / kept_id).rglob("*") if p.is_file())
        kept_seen[:] = [(p, p.read_bytes()) for p in kept_seen]
        real_remove(settings, kept_id)

    monkeypatch.setattr(restore, "remove_kept", look_then_remove)
    assert finish(fresh, NOW, has_people=lambda: False) == "done"
    assert kept_seen
    r = runner.invoke(cli_app, ["backup", "--dir", str(out)])
    assert r.exit_code == 0, r.output
    written = [p for p in out.rglob("*") if p.is_file()]
    assert written
    spaced = " ".join(groups(old_key)).encode()
    for blob in [p.read_bytes() for p in written] + [b for _, b in kept_seen]:
        assert old_key.encode() not in blob and spaced not in blob and old_key.upper().encode() not in blob


def test_the_guard_ignores_the_pending_folder(fresh, old_install, old_key):
    arm(fresh, old_key, None, NOW)
    assert read_layout(fresh).others == ()
    shutil.rmtree(fresh.data_dir / PENDING_DIR)
    (fresh.data_dir / PENDING_DIR).mkdir()
    assert read_layout(fresh).others == ()


def test_serve_finishes_a_pending_restore_before_it_opens_anything(fresh, old_install, old_key, monkeypatch):
    import uvicorn
    opened = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: opened.append(read_key(fresh.key_path)))
    monkeypatch.setattr("steward.clock.now", lambda: NOW)
    arm(fresh, old_key, None, NOW)
    r = runner.invoke(cli_app, ["serve"])
    assert r.exit_code == 0, r.output
    assert npr.DONE_LINE.format(stamp=STAMP) in r.output and old_key not in r.output
    assert opened == [old_key] and usernames(fresh) == ["alex"]


def test_serve_drops_a_pending_restore_beside_an_account_and_says_why(fresh, old_install, old_key, monkeypatch):
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    monkeypatch.setattr("steward.clock.now", lambda: NOW)
    arm(fresh, old_key, None, NOW)
    books = BookRegistry(fresh)
    try:
        with Session(books.directory) as ddb:
            from tests.factories import make_person
            make_person(ddb, "kit")
    finally:
        books.dispose()
    r = runner.invoke(cli_app, ["serve"])
    assert r.exit_code == 0, r.output
    assert npr.FAILED_LINE.format(why=WORDS["has_account"]) in r.output and old_key not in r.output
    assert usernames(fresh) == ["kit"] and not pending(fresh)


def test_serve_says_a_restore_that_will_go_on_at_the_next_start(fresh, old_install, old_key, monkeypatch):
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    arm(fresh, old_key, None, NOW)
    monkeypatch.setattr(npr, "finish", lambda *a, **k: "failed")      # a step after the books moved didn't finish
    r = runner.invoke(cli_app, ["serve"])
    assert npr.UNFINISHED_LINE in r.output and "Nothing changed" not in r.output and old_key not in r.output


# -- the key stays out of logs and exceptions -------------------------------------------------------------------------

def test_no_log_line_carries_the_key(fresh, old_install, old_key, caplog):
    caplog.set_level(logging.DEBUG)
    for text in (OTHER, old_key):                       # a refused key, then a good one, then the finish
        with contextlib.suppress(Refused):
            arm(fresh, text, None, NOW)
    assert finish(fresh, NOW, has_people=lambda: False) == "done"
    for k in (OTHER, old_key):
        assert k not in caplog.text and " ".join(groups(k)) not in caplog.text


def _all_text(e: BaseException | None) -> str:
    return "" if e is None else str(e) + repr(e) + "".join(traceback.format_exception(e))


@pytest.mark.parametrize("make", [lambda: OSError(28, "No space left on device"), lambda: RuntimeError("boom"),
                                  lambda: restore.RestoreRefused("damaged", "The copy is damaged.")],
                         ids=["oserror", "runtime", "refused"])
@pytest.mark.parametrize("where", ["check", "restore", "replace", "write"])
def test_no_exception_carries_the_key(fresh, old_install, old_key, monkeypatch, caplog, where, make):
    caplog.set_level(logging.DEBUG)

    def boom(*a, **k):
        raise make()

    raised = None
    if where in ("check", "write"):
        monkeypatch.setattr(restore, "check", boom) if where == "check" else monkeypatch.setattr(npr, "_write_key", boom)
        try:
            arm(fresh, file_text(old_key, DAY), None, NOW)
        except BaseException as e:      # noqa: BLE001 - whatever comes out is checked
            raised = e
        assert isinstance(raised, Refused) and not pending(fresh) and not pending_key_file(fresh).exists()
    else:
        arm(fresh, file_text(old_key, DAY), None, NOW)
        if where == "restore":
            monkeypatch.setattr(restore, "restore", boom)
        else:
            real = os.replace
            monkeypatch.setattr(os, "replace", lambda s, d, *a, **k: boom() if Path(d) == fresh.key_path
                                else real(s, d, *a, **k))
        try:
            assert finish(fresh, NOW, has_people=lambda: False) == "failed"
        except BaseException as e:      # noqa: BLE001
            raised = e
        assert raised is None
        if where == "replace":                  # the books moved: the next start goes on, and the page is told so
            assert pending(fresh)
            assert status(fresh) == {"state": "failed", "refused": "unfinished", "stamp": STAMP, "without": None}
    text = _all_text(raised) + caplog.text
    for k in (old_key, " ".join(groups(old_key))):
        assert k not in text


def _calls(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            base = f
            while isinstance(base, ast.Attribute):
                base = base.value
            yield node, f, base.id if isinstance(base, ast.Name) else ""


def test_the_code_that_holds_the_key_logs_nothing_and_raises_only_fixed_words():
    for rel in ("src/steward/services/new_pc_restore.py", "src/steward/api/setup_restore.py"):
        tree = ast.parse((ROOT / rel).read_text(), rel)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
                assert not any("logging" in n or n == "logs" or n.endswith(".logs") for n in names), (rel, node.lineno)
            if isinstance(node, ast.Raise) and node.exc is not None:
                for sub in ast.walk(node.exc):
                    assert not isinstance(sub, ast.JoinedStr), f"{rel}:{node.lineno}: an f-string in a raise"
                    assert not (isinstance(sub, ast.Attribute) and sub.attr == "format"), f"{rel}:{node.lineno}"
                    assert not (isinstance(sub, ast.BinOp) and isinstance(sub.op, (ast.Mod, ast.Add))), \
                        f"{rel}:{node.lineno}: a built string in a raise"
        for call, f, base in _calls(tree):
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            assert name != "print", f"{rel}:{call.lineno}: print"
            assert not ("log" in base.lower() and base != "dialog"), f"{rel}:{call.lineno}: a log call"
            assert name not in ("echo", "secho", "warn"), f"{rel}:{call.lineno}"
            if name == "Refused":
                assert len(call.args) == 1 and not call.keywords, f"{rel}:{call.lineno}: Refused takes only a code"
                arg = call.args[0]
                assert isinstance(arg, ast.Constant) or (isinstance(arg, ast.Attribute) and arg.attr == "code") \
                    or isinstance(arg, ast.Name), f"{rel}:{call.lineno}: Refused is built only from a code"


def test_the_windows_words_for_a_refused_restore_are_stewards():
    """The setup window says each refusal in Steward's own sentence: every one of WORDS is in manager/copy.ts whole,
    under its own code."""
    text = (Path(__file__).resolve().parent.parent / "web" / "src" / "manager" / "copy.ts").read_text(encoding="utf-8")
    block = text[text.index("RESTORE_NEW_WORDS"):]
    block = block[:block.index("};")]
    for code, sentence in npr.WORDS.items():
        quoted = (f"'{sentence}'", f'"{sentence}"')
        assert any(q in block for q in quoted) or (sentence == npr.COULDNT and f"{code}: COULDNT" in block), code
    assert npr.COULDNT in text


# -- the words and small behaviours of the final review (class D) -----------------------------------------------------

def test_a_key_with_a_byte_order_mark_is_accepted_and_the_source_spells_the_mark_out():
    key = "ab12" * 16
    for text in ("\ufeff" + key, "\ufeff" + " ".join(groups(key)), "\ufeff" + file_text(key, DAY)):
        assert parse_key(text) == key
    assert parse_key("\ufeff\ufeff" + key) is None
    assert "\ufeff" not in (ROOT / "src/steward/services/new_pc_restore.py").read_text(encoding="utf-8")


def test_a_key_file_whose_place_cant_be_read_is_one_plain_refusal(fresh, old_install, old_key):
    loop = fresh.data_dir / "loop"
    os.symlink(loop, loop)                                  # resolve() raises on a loop of links
    s = fresh.model_copy(update={"key_file": loop / "steward.key"})
    before = tree(fresh.data_dir)
    with pytest.raises(Refused) as e:
        arm(s, old_key, None, NOW)
    assert e.value.code == "interrupted" and e.value.message == WORDS["interrupted"]
    assert tree(fresh.data_dir) == before and not pending(fresh)


def test_a_second_arm_while_one_writes_is_refused_and_leaves_the_first_alone(fresh, old_install, old_key):
    """Two tabs arming at once: the one that finds the other's lock is refused, so it can't remove the other's key."""
    arm(fresh, old_key, None, NOW)
    folder = fresh.data_dir / PENDING_DIR
    note = (folder / "PENDING.json").read_bytes()
    (folder / npr.ARM_LOCK).write_text("")                  # the first arm is writing
    with pytest.raises(Refused) as e:
        arm(fresh, " ".join(groups(old_key)), None, NOW + timedelta(minutes=1))
    assert e.value.code == "running"
    assert (folder / "PENDING.json").read_bytes() == note and pending_key_file(fresh).read_text().strip() == old_key
    assert (folder / npr.ARM_LOCK).exists()                 # it is the other arm's to remove
    old = NOW.timestamp() - 3600
    os.utime(folder / npr.ARM_LOCK, (old, old))             # an arm killed while it wrote: its lock is stale
    assert arm(fresh, old_key, None, NOW + timedelta(minutes=2)) == STAMP
    assert not (folder / npr.ARM_LOCK).exists()


def test_two_arms_at_once_end_with_one_pending_restore(fresh, old_install, old_key, monkeypatch):
    import threading
    out, real = [], npr._write_key
    gate = threading.Barrier(2)

    def slow(path, key):
        with contextlib.suppress(threading.BrokenBarrierError):
            gate.wait(timeout=2)
        return real(path, key)

    monkeypatch.setattr(npr, "_write_key", slow)

    def one():
        try:
            out.append(arm(fresh, old_key, None, NOW))
        except Refused as e:
            out.append(e.code)

    ts = [threading.Thread(target=one) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(out) in ([STAMP, "running"], [STAMP, STAMP])
    assert pending(fresh) and pending_key_file(fresh).read_text().strip() == old_key
    assert status(fresh) == {"state": "waiting", "refused": None, "stamp": STAMP, "without": None}


def test_serve_removes_check_folders_a_kill_left_behind(fresh, monkeypatch):
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    left = fresh.data_dir / f"{restore.CHECK_PREFIX}abc123"
    (left / "set").mkdir(parents=True)
    (left / "set" / "directory.db").write_bytes(b"a half-made copy")
    other = fresh.data_dir / "notes.txt"
    other.write_text("mine")
    r = runner.invoke(cli_app, ["serve"])
    assert r.exit_code == 0, r.output
    assert not left.exists() and other.read_text() == "mine"


def test_the_done_line_says_how_many_books_came_back_without_their_files(fresh, old_install, old_key, monkeypatch):
    """A run lists archived books and Samples but doesn't hold them; on a new computer there is no copy to carry over,
    so they come back named and without their files, and the end says how many."""
    import uvicorn
    books = BookRegistry(old_install)
    try:
        with Session(books.directory) as ddb:
            from steward.db.directory_models import User
            alex = ddb.query(User).filter_by(username="alex").one()
            make_sample(books, ddb, alex.id, NOW.date(), NOW)
            ddb.execute(update(Book).where(Book.slug == "kit").values(archived_at=NOW))
            ddb.commit()
    finally:
        books.dispose()
    run_backup(old_install, "20261121-030000")
    arm(fresh, old_key, None, NOW)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    monkeypatch.setattr("steward.clock.now", lambda: NOW)
    r = runner.invoke(cli_app, ["serve"])
    assert r.exit_code == 0, r.output
    assert status(fresh) == {"state": "done", "refused": None, "stamp": "20261121-030000", "without": 2}
    assert npr.DONE_LINE.format(stamp="20261121-030000") in r.output
    assert npr.without_line(2) in r.output
    assert npr.without_line(2) == ("2 archived books and Samples came back without their files, since the backup lists "
                                   "them but doesn't hold them.")
    assert npr.without_line(1) == ("1 archived book or Sample came back without its file, since the backup lists it "
                                   "but doesn't hold it.")


def test_a_restore_whose_folder_was_unbound_is_refused_and_never_reads_the_own_backups(fresh, old_install, old_key,
                                                                                       monkeypatch):
    fresh_key = read_key(fresh.key_path)
    arm(fresh, old_key, None, NOW)
    monkeypatch.setattr(restore, "restore", lambda *a, **k: pytest.fail("restored from another folder"))
    unbound = fresh.model_copy(update={"restore_from": None})
    assert finish(unbound, NOW, has_people=lambda: False) == "failed"
    assert status(fresh) == {"state": "failed", "refused": "folder_gone", "stamp": STAMP, "without": None}
    assert WORDS["folder_gone"] == ("The folder of backups is no longer there, so nothing was restored. Choose it "
                                    "again, then enter your spare key.")
    assert read_key(fresh.key_path) == fresh_key and not pending(fresh)


def test_a_cut_off_restore_that_cant_finish_on_its_own_says_what_to_do(fresh, old_install, old_key, monkeypatch):
    import uvicorn
    arm(fresh, old_key, None, NOW)
    real = os.replace

    def cut(src, dst, *a, **k):
        if Path(dst) == fresh.directory_path and Path(src).parent.name == restore.STAGE_DIR:
            raise Crash
        return real(src, dst, *a, **k)

    monkeypatch.setattr(os, "replace", cut)
    with pytest.raises(Crash):
        finish(fresh, NOW, has_people=lambda: False)
    monkeypatch.setattr(os, "replace", real)
    journal = fresh.data_dir / restore.STAGE_DIR / restore.JOURNAL
    journal.write_text(json.dumps({**json.loads(journal.read_text()), "kept": "not a stamp"}))
    assert finish(fresh, NOW, has_people=lambda: False) == "stuck"
    assert pending_key_file(fresh).read_text().strip() == old_key        # kept: the books it moves open with it
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    r = runner.invoke(cli_app, ["serve"])
    assert npr.STUCK_LINE in r.output and npr.UNFINISHED_LINE not in r.output and old_key not in r.output
    assert "next start" not in npr.STUCK_LINE and "docs/guides/backups.md" in npr.STUCK_LINE


# -- a key probe writes nothing (re-review 2, item 3) ----------------------------------------------------------------

def _left_with_a_wal(folder: Path, key: str, book_file: str | None = None) -> Path:
    """A directory in WAL mode whose -wal still holds writes, as a cut-off Steward leaves it: copied while it is open."""
    import sqlcipher3

    from steward.db.keys import directory_key
    live = folder.parent / f"{folder.name}-live"
    live.mkdir()
    conn = sqlcipher3.connect(str(live / "directory.db"))
    conn.execute(f"PRAGMA key = \"x'{directory_key(key)}'\"")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA wal_autocheckpoint = 0")
    conn.execute("CREATE TABLE book (file TEXT)")
    if book_file is not None:
        conn.execute("INSERT INTO book VALUES (?)", (book_file,))
    conn.commit()
    folder.mkdir(exist_ok=True)
    for name in ("directory.db", "directory.db-wal"):
        shutil.copyfile(live / name, folder / name)
    conn.close()
    assert (folder / "directory.db-wal").stat().st_size > 0
    return folder / "directory.db"


def _bytes(folder: Path) -> dict[str, bytes]:
    """Every file in `folder` but a -shm, which a read-only open of a WAL database may make."""
    return {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file() and not p.name.endswith("-shm")}


@pytest.mark.parametrize("which", ["right", "wrong"])
def test_a_key_probe_leaves_the_database_and_its_wal_byte_for_byte(tmp_path, which):
    key = "ab12" * 16
    db = _left_with_a_wal(tmp_path / "left", key)
    before = _bytes(db.parent)
    assert npr._opens(db, key if which == "right" else "cd34" * 16) is (which == "right")
    assert _bytes(db.parent) == before


def test_counting_the_books_without_files_writes_nothing(tmp_path):
    key = "ab12" * 16
    data = tmp_path / "data"
    _left_with_a_wal(data, key, book_file="books/kit/book.db")
    s = Settings(_env_file=None, data_dir=data)
    before = _bytes(data)
    assert npr._without_files(s, key) == 1
    assert _bytes(data) == before


def test_every_open_of_a_directory_here_is_read_only():
    """new_pc_restore opens a database only through _read_only (mode=ro), so no probe ever writes."""
    tree = ast.parse(Path(npr.__file__).read_text())
    fns = {f.name: f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)}
    connects = [c for c in ast.walk(tree) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                and c.func.attr in ("connect", "create_engine", "make_engine")]
    inside = {id(n) for n in ast.walk(fns["_read_only"])}
    assert connects and all(id(c) in inside for c in connects), [c.lineno for c in connects if id(c) not in inside]
    (c,) = connects
    assert "mode=ro" in ast.unparse(c.args[0]) and any(k.arg == "uri" and k.value.value is True for k in c.keywords)


@pytest.mark.parametrize("which", ["right", "wrong"])
def test_a_key_probe_of_a_directory_with_no_wal_leaves_nothing_beside_it(tmp_path, which):
    key = "ab12" * 16
    db = _left_with_a_wal(tmp_path / "left", key)
    (db.parent / "directory.db-wal").unlink()
    before = {p.name: p.read_bytes() for p in db.parent.iterdir()}
    assert npr._opens(db, key if which == "right" else "cd34" * 16) is (which == "right")
    assert {p.name: p.read_bytes() for p in db.parent.iterdir()} == before


# -- a half-done restore stops serve, and the page stops waiting (re-review 2, item 6) --------------------------------

def _cut_swap(fresh, old_key, monkeypatch) -> None:
    """Armed, then the swap cut off after the live books moved out and before the staged ones moved in."""
    arm(fresh, old_key, None, NOW)
    real = os.replace

    def cut(src, dst, *a, **k):
        if Path(dst) == fresh.directory_path and Path(src).parent.name == restore.STAGE_DIR:
            raise Crash
        return real(src, dst, *a, **k)

    monkeypatch.setattr(os, "replace", cut)
    with pytest.raises(Crash):
        finish(fresh, NOW, has_people=lambda: False)
    monkeypatch.setattr(os, "replace", real)
    assert not fresh.directory_path.exists()


@pytest.mark.parametrize("how", ["stuck", "unfinished"])
def test_serve_never_starts_over_a_half_done_restore(fresh, old_install, old_key, monkeypatch, how):
    """A restore journal left after finish (one restore --resume refuses for good, or one this start couldn't finish)
    stops serve with its one line, before anything is opened or made: no fresh directory over the moved-out books."""
    import uvicorn
    _cut_swap(fresh, old_key, monkeypatch)
    journal = fresh.data_dir / restore.STAGE_DIR / restore.JOURNAL
    if how == "stuck":
        journal.write_text(json.dumps({**json.loads(journal.read_text()), "kept": "not a stamp"}))
    else:
        monkeypatch.setattr(restore, "resume", lambda s: (_ for _ in ()).throw(OSError("busy disk")))
    served = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: served.append(1))
    monkeypatch.setattr("steward.clock.now", lambda: NOW)
    r = runner.invoke(cli_app, ["serve"])
    assert r.exit_code == 1, r.output
    assert r.output.splitlines() == [npr.STUCK_LINE if how == "stuck" else npr.UNFINISHED_LINE]
    assert served == [] and not fresh.directory_path.exists() and journal.exists()
    assert status(fresh) == {"state": "failed", "refused": how, "stamp": STAMP, "without": None}


def _halt(fresh, old_key, monkeypatch, how: str, moved_in: bool) -> None:
    """A restore serve left half done: the swap cut off before the staged books moved in, or (`moved_in`) once the
    directory had, and then a start that couldn't finish it: for good (`stuck`), or this time (`unfinished`)."""
    arm(fresh, old_key, None, NOW)
    real = os.replace

    def cut(src, dst, *a, **k):
        staged = Path(src).parent.name == restore.STAGE_DIR
        if staged and Path(dst) == (fresh.data_dir / "steward.db" if moved_in else fresh.directory_path):
            raise Crash
        return real(src, dst, *a, **k)

    monkeypatch.setattr(os, "replace", cut)
    with pytest.raises(Crash):
        finish(fresh, NOW, has_people=lambda: False)
    monkeypatch.setattr(os, "replace", real)
    assert fresh.directory_path.exists() is moved_in
    journal = fresh.data_dir / restore.STAGE_DIR / restore.JOURNAL
    if how == "stuck":
        journal.write_text(json.dumps({**json.loads(journal.read_text()), "kept": "not a stamp"}))
        assert finish(fresh, NOW, has_people=lambda: False) == "stuck"
    else:
        real_resume = restore.resume
        monkeypatch.setattr(restore, "resume", lambda s: (_ for _ in ()).throw(OSError("busy disk")))
        assert finish(fresh, NOW, has_people=lambda: False) == "failed"
        monkeypatch.setattr(restore, "resume", real_resume)
    assert status(fresh)["refused"] == how and journal.exists()


def _swapped_not_ended(fresh, old_key, monkeypatch, halted: bool) -> None:
    """The swap finished and removed its journal, and the start stopped before the end: the old books are in, under
    the pending key, while the key file still holds the fresh install's. Cut there, or (`halted`) the end failed and
    the start said so."""
    arm(fresh, old_key, None, NOW)
    real = npr._complete
    why = OSError("busy disk") if halted else Crash()
    monkeypatch.setattr(npr, "_complete", lambda *a, **k: (_ for _ in ()).throw(why))
    if halted:
        assert finish(fresh, NOW, has_people=lambda: False) == "failed"
    else:
        with pytest.raises(Crash):
            finish(fresh, NOW, has_people=lambda: False)
    monkeypatch.setattr(npr, "_complete", real)
    assert not npr.half_done(fresh) and pending(fresh) and read_key(fresh.key_path) != old_key
    assert npr._opens(fresh.directory_path, old_key)


def _renamed_not_cleared(fresh, old_key, monkeypatch, halted: bool) -> None:
    """The pending key was renamed over the key file and the process died before the note went. With `halted`, what
    an earlier start said of it is still there too."""
    arm(fresh, old_key, None, NOW)
    if halted:
        npr._write_json(fresh.data_dir / PENDING_DIR / npr.HALTED, {"refused": "unfinished", "at": NOW.isoformat()})
    real = npr._clear_pending
    monkeypatch.setattr(npr, "_clear_pending", lambda folder: (_ for _ in ()).throw(Crash()))
    with pytest.raises(Crash):
        finish(fresh, NOW, has_people=lambda: False)
    monkeypatch.setattr(npr, "_clear_pending", real)
    assert read_key(fresh.key_path) == old_key and pending(fresh) and not pending_key_file(fresh).exists()


@pytest.mark.parametrize("halted", [False, True])
def test_a_restore_whose_key_was_renamed_in_says_done_before_the_note_is_gone(fresh, old_install, old_key,
                                                                             monkeypatch, halted):
    """The books are the old ones under the key in the key file: the restore is done, whatever note is left. The
    next start only clears the notes."""
    _renamed_not_cleared(fresh, old_key, monkeypatch, halted)
    done = {"state": "done", "refused": None, "stamp": STAMP, "without": 0}
    assert status(fresh) == done
    said = json.loads(runner.invoke(cli_app, ["restore-new-status", "--json"]).output)
    assert (said["state"], said["refused"], said["journal"]) == ("done", None, False)
    assert finish(fresh, NOW, has_people=has_people(fresh)) == "done"
    assert not pending(fresh) and status(fresh) == done and usernames(fresh) == ["alex"]


@pytest.mark.parametrize("halted", [False, True])
def test_a_swap_that_finished_before_the_end_has_no_journal_and_the_start_ends_it(fresh, old_install, old_key,
                                                                                 monkeypatch, halted):
    """Nothing is left for `restore --resume`: it says there is no restore to finish. Steward's own start is what
    ends this one, and the status says so by naming no journal."""
    _swapped_not_ended(fresh, old_key, monkeypatch, halted)
    said = json.loads(runner.invoke(cli_app, ["restore-new-status", "--json"]).output)
    assert (said["state"], said["refused"], said["journal"]) == (
        ("failed", "unfinished", False) if halted else ("waiting", None, False))
    r = runner.invoke(cli_app, ["restore", "--resume", "--json"])
    assert (r.exit_code, json.loads(r.output)) == (0, {"restored": None})
    assert finish(fresh, NOW, has_people=has_people(fresh)) == "done"
    assert read_key(fresh.key_path) == old_key and usernames(fresh) == ["alex"] and not pending(fresh)


def test_a_key_still_waiting_is_never_called_done_by_an_older_end(fresh, old_install, old_key, monkeypatch):
    """LAST.json says done from the moment the end is written, before the rename: with the pending key still there
    the restore is not done yet."""
    _swapped_not_ended(fresh, old_key, monkeypatch, False)
    npr._write_json(fresh.data_dir / PENDING_DIR / npr.LAST, {"state": "done", "refused": None, "stamp": STAMP,
                                                              "at": NOW.isoformat(), "without": 0})
    assert status(fresh)["state"] == "waiting"


def _bytes_and_times(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): (p.stat().st_mtime_ns, p.read_bytes())
            for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.mark.parametrize("moved_in", [False, True])
@pytest.mark.parametrize("how", ["stuck", "unfinished"])
def test_restore_new_status_says_a_half_done_restore_and_opens_no_books(fresh, old_install, old_key, monkeypatch,
                                                                       how, moved_in):
    """The setup window asks this of a runner while Steward is down (private #219). The books are partly moved, and
    once the directory is in it opens only with the pending key: the command opens nothing, says someone's books
    are here, and leaves every file as it was."""
    from steward import cli
    _halt(fresh, old_key, monkeypatch, how, moved_in)
    monkeypatch.setattr(cli, "_books", lambda *a, **k: pytest.fail("the books were opened"))
    before = _bytes_and_times(fresh.data_dir)
    r = runner.invoke(cli_app, ["restore-new-status", "--json"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.output) == {"people": True, "state": "failed", "refused": how, "folder": True, "runs": 1,
                                    "newest": runs(fresh)[0]["made_at"], "journal": True}
    assert r.output.count("\n") == 1 and old_key not in r.output
    assert _bytes_and_times(fresh.data_dir) == before


def test_restore_new_status_opens_no_books_while_a_restore_waits_for_the_start(fresh, old_install, old_key,
                                                                              monkeypatch):
    """Armed, and Steward about to start again or in the middle of that start: the books may be moving, and between
    the swap and the key's rename they open only with the pending key. A runner asking then opens nothing. Nobody
    had an account when the key was taken, and that is what it says."""
    from steward import cli
    arm(fresh, old_key, None, NOW)
    monkeypatch.setattr(cli, "_books", lambda *a, **k: pytest.fail("the books were opened"))
    before = _bytes_and_times(fresh.data_dir)
    r = runner.invoke(cli_app, ["restore-new-status", "--json"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.output) == {"people": False, "state": "waiting", "refused": None, "folder": True, "runs": 1,
                                    "newest": runs(fresh)[0]["made_at"], "journal": False}
    assert _bytes_and_times(fresh.data_dir) == before


@pytest.mark.parametrize("moved_in", [False, True])
def test_restore_resume_beside_a_stopped_steward_finishes_a_restore_that_start_then_completes(
        fresh, old_install, old_key, monkeypatch, moved_in):
    """What the window's Finish the restore runs: `steward restore --resume` with no key, then Steward's own start,
    which finds the books open with the pending key and ends the restore."""
    _halt(fresh, old_key, monkeypatch, "unfinished", moved_in)
    r = runner.invoke(cli_app, ["restore", "--resume", "--json"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["restored"] == f"stamp:{STAMP}" and old_key not in r.output
    assert not npr.half_done(fresh) and pending(fresh)
    assert json.loads(runner.invoke(cli_app, ["restore-new-status", "--json"]).output)["people"] is True
    assert finish(fresh, NOW, has_people=lambda: False) == "done"
    assert usernames(fresh) == ["alex"] and read_key(fresh.key_path) == old_key and not pending(fresh)
    assert status(fresh) == {"state": "done", "refused": None, "stamp": STAMP, "without": 0}


def test_restore_resume_refuses_a_restore_stuck_for_good_with_a_code_and_changes_nothing(fresh, old_install, old_key,
                                                                                         monkeypatch):
    _halt(fresh, old_key, monkeypatch, "stuck", True)
    before = _bytes_and_times(fresh.data_dir)
    r = runner.invoke(cli_app, ["restore", "--resume", "--json"])
    assert r.exit_code == 1 and json.loads(r.output)["refused"] == "interrupted" and old_key not in r.output
    after = _bytes_and_times(fresh.data_dir)
    assert {k: v[1] for k, v in after.items()} == {k: v[1] for k, v in before.items()}


def test_status_says_a_restore_this_start_couldnt_finish_and_a_new_arm_clears_it(fresh, old_install, old_key,
                                                                                  monkeypatch):
    """Books that open with neither key: finish touches nothing and keeps the pending key. The page is told, rather
    than "waiting" while Steward serves, and arming again starts afresh."""
    arm(fresh, old_key, None, NOW)
    with monkeypatch.context() as m:
        m.setattr(npr, "_opens", lambda db, key: False)
        assert finish(fresh, NOW, has_people=lambda: False) == "failed"
        assert pending(fresh)
        assert status(fresh) == {"state": "failed", "refused": "unfinished", "stamp": STAMP, "without": None}
    arm(fresh, old_key, None, NOW)
    assert status(fresh) == {"state": "waiting", "refused": None, "stamp": STAMP, "without": None}


def test_the_halted_codes_have_their_own_sentences():
    assert WORDS["stuck"] == ("The restore stopped partway and cannot finish on its own. Nothing was deleted. "
                              "Follow \"A restore that stopped partway\" in docs/guides/backups.md.")
    assert WORDS["unfinished"] == ("The restore didn't finish this time. Nothing was deleted. Steward tries again "
                                   "when it next starts.")
    assert npr.HALTED_CODES == {"stuck", "unfinished"}


def test_the_page_and_the_window_know_the_halted_codes():
    root = Path(__file__).resolve().parent.parent / "web" / "src"
    codes = ", ".join(f"'{c}'" for c in sorted(npr.HALTED_CODES))
    assert f"const HALTED = new Set([{codes}]);" in (root / "screens/setup/Restore.tsx").read_text()
    assert f"RESTORE_NEW_HALTED: ReadonlySet<string> = new Set([{codes}]);" in (root / "manager/copy.ts").read_text()
