"""steward restore (simple-install 3b, task 2): a whole backup run put back with this install's key, the books it
replaced kept in replaced/<id>, and a restore cut off at any move finished by resume. Real SQLCipher files in tmp_path;
nothing else in the data folder is touched."""
import hashlib
import json
import os
import shutil
import socket
from datetime import date, datetime, timezone

import pytest
from hypothesis import HealthCheck, given
from hypothesis import settings as hsettings
from hypothesis import strategies as st
from sqlalchemy import update
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from steward.books import guard
from steward.books.registry import BookRegistry, open_books
from steward.books.run_lock import LOCK_NAME, hold
from steward.books.service import create_book
from steward.cli import app
from steward.db.directory_models import Book
from steward.db.engine import make_engine
from steward.db.keys import directory_key, ensure_key, new_key, read_key
from steward.db.migrate import directory_head, directory_revisions
from steward.db.models import StoredFile
from steward.services import backup as bk
from steward.services import restore as rs
from steward.services.restore import (
    CHECK_PREFIX, JOURNAL, KEPT_DIR, KEPT_NOTE, LIVE, STAGE_DIR, RestoreRefused, Source, check, kept, newest,
    remove_kept, restore, resume,
)
from steward.settings import Settings
from tests.factories import make_account, make_person, make_txn

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
LATER = datetime(2026, 11, 21, 12, 5, tzinfo=timezone.utc)
MON, TUE = "20261116-030000", "20261117-030000"
NOW_ID, LATER_ID = "20261121-120000", "20261121-120500"
SIDES = ("", "-wal", "-shm")
LIVE_NAMES = {f"{n}{s}" for n in LIVE for s in (SIDES if n.endswith(".db") else ("",))}


def snapshot(folder):
    """{relative path: sha256} for every file. The run lock and the kept-set lock are left out: empty files serve and
    restore make, which the guard ignores."""
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file() and p.name not in (LOCK_NAME, rs.KEPT_LOCK)}


def live_part(snap):
    return {k: v for k, v in snap.items() if k.split("/")[0] in LIVE_NAMES}


def table_rows(engine):
    with engine.connect() as c:
        raw = c.connection.driver_connection
        names = [r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {t: sorted((tuple(r) for r in raw.execute(f'SELECT * FROM "{t}"')), key=repr) for t in names}


def _edit(path, key_hex, sql):
    """Changes a copy in place without WAL, as test_restore_check does."""
    import sqlcipher3
    c = sqlcipher3.connect(str(path))
    c.execute(f"PRAGMA key = \"x'{key_hex}'\"")
    c.execute(sql)
    c.commit()
    c.close()


class Vault:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._books = None

    @property
    def data(self):
        return self.settings.data_dir

    @property
    def backups(self):
        return self.settings.backups_dir

    @property
    def master(self):
        return read_key(self.settings.key_path)

    @property
    def books(self) -> BookRegistry:
        if self._books is None:
            self._books = BookRegistry(self.settings)
        return self._books

    def close(self):
        if self._books is not None:
            self._books.dispose()
            self._books = None

    def kit(self):
        return self.books.book("kit")

    def rows(self):
        """Every table's rows in the directory and in every book file it lists, archived ones too."""
        self.close()
        out = {}
        d = make_engine(self.settings.directory_path, directory_key(self.master))
        try:
            out["directory.db"] = table_rows(d)
            with d.connect() as c:
                listed = list(c.exec_driver_sql("SELECT id, file, key_scheme FROM book ORDER BY id"))
        finally:
            d.dispose()
        from steward.db.keys import book_key
        for book_id, file, scheme in listed:
            path = self.data / file
            if not path.exists():
                out[file] = None
                continue
            e = make_engine(path, self.master if scheme == "raw" else book_key(self.master, book_id))
            try:
                out[file] = table_rows(e)
            finally:
                e.dispose()
        return out

    def add_transactions(self, n):
        with Session(self.books.engine_for(self.books.book("ours"))) as db:
            a = make_account(db, "Savings")
            for i in range(n):
                make_txn(db, a, date(2026, 11, 1 + i), -100 * (i + 1), f"LATER {i}")
        self.close()

    def add_file(self, file_id=3):
        put_file(self.books, self.kit(), file_id, b"%PDF-1.4 later")
        self.close()

    def run(self, stamp=MON):
        old = bk._stamp
        bk._stamp = lambda: stamp
        try:
            bk.backup_all(self.books, self.backups)
        finally:
            bk._stamp = old
            self.close()

    def restore(self, source=None, now=NOW, master=None):
        self.close()
        return restore(self.settings, source or newest(self.settings), master=master or self.master, now=now)


def put_file(books, info, file_id, data):
    books.file_store(info).write(file_id, data)
    with Session(books.engine_for(info)) as s:
        s.add(StoredFile(id=file_id, name="secret-name.pdf", content_type="application/pdf", size=len(data),
                         sha256="0" * 64, uploaded_by=1))
        s.commit()


def build(settings) -> Vault:
    ensure_key(settings.key_path)
    books = open_books(settings)
    try:
        with Session(books.engine_for(books.book("ours"))) as db:
            a = make_account(db, "Checking")
            make_txn(db, a, date(2026, 10, 1), -4321, "PRIVATE DESCRIPTION")
        with Session(books.directory) as ddb:
            kit = create_book(books, ddb, name="Kit", kind="parent", owner_labels=["Kit"])
            make_person(ddb, "alex", [(books.book("ours").id, "manager")])    # an install with no account isn't backed up
        put_file(books, kit, 1, b"%PDF-1.4 one")
        put_file(books, kit, 2, b"%PDF-1.4 two")
    finally:
        books.dispose()
    (settings.data_dir / "notes.txt").write_text("mine")
    return Vault(settings)


@pytest.fixture
def vault(settings):
    v = build(settings)
    yield v
    v.close()


@pytest.fixture
def runner(settings):
    return CliRunner()


def test_directory_revisions_know_the_head():
    assert directory_head() in directory_revisions() and len(directory_revisions()) > 1


def test_a_restore_brings_back_exactly_the_run(vault):
    vault.run()
    before = vault.rows()
    vault.add_transactions(5)
    vault.add_file()
    assert vault.rows() != before
    r = vault.restore()
    assert vault.rows() == before
    assert (r.books, r.files, r.files_missing, r.kept, r.restored) == (2, 2, 0, NOW_ID, Source("stamp", MON))
    assert not (vault.data / STAGE_DIR).exists()
    assert not (vault.data / "books/kit/files/3").exists()          # uploaded after the run: only in the kept set
    assert (vault.data / KEPT_DIR / NOW_ID / "books/kit/files/3").is_file()


def test_the_key_the_token_and_everything_else_in_the_folder_are_untouched(vault):
    vault.run()
    (vault.data / "advisor.token").write_text("t")
    keep = {"steward.key", "advisor.token", "backups", "notes.txt"}
    before = {k: v for k, v in snapshot(vault.data).items() if k.split("/")[0] in keep}
    vault.restore()
    after = {k: v for k, v in snapshot(vault.data).items() if k.split("/")[0] in keep}
    assert after == before


def test_files_are_private_and_folders_are_0700(vault):
    vault.run()
    vault.restore()
    for p in [vault.data / KEPT_DIR, vault.data / KEPT_DIR / NOW_ID, vault.data / KEPT_DIR / NOW_ID / KEPT_NOTE,
              *(vault.data / "books").rglob("*"), vault.data / "directory.db", vault.data / "steward.db"]:
        assert p.stat().st_mode & 0o777 == (0o700 if p.is_dir() else 0o600), p


def test_the_replaced_books_are_kept_and_undo_puts_them_back(vault):
    vault.run()
    run_rows = vault.rows()
    vault.add_transactions(3)
    changed = vault.rows()
    live_before = live_part(snapshot(vault.data))
    vault.restore()
    sets = kept(vault.settings)
    assert sets == [{"id": NOW_ID, "made_at": NOW.isoformat(), "restored": f"stamp:{MON}"}]
    assert {k.removeprefix(f"{KEPT_DIR}/{NOW_ID}/"): v for k, v in snapshot(vault.data).items()
            if k.startswith(f"{KEPT_DIR}/{NOW_ID}/") and not k.endswith(KEPT_NOTE)} == live_before
    r = vault.restore(Source("kept", NOW_ID), now=LATER)
    assert vault.rows() == changed and r.restored == Source("kept", NOW_ID) and r.kept == LATER_ID
    assert not (vault.data / KEPT_DIR / NOW_ID).exists()            # the emptied set is gone
    assert [k["id"] for k in kept(vault.settings)] == [LATER_ID]
    assert kept(vault.settings)[0]["restored"] == f"kept:{NOW_ID}"
    vault.restore(Source("kept", LATER_ID), now=NOW)                # and the undo of the undo
    assert vault.rows() == run_rows


def _spoil(vault, how):
    kit = f"steward-kit-{MON}.db"
    if how == "no_run":
        return
    vault.run(MON)
    if how == "directory_from_another_night":
        vault.run(TUE)
        (vault.backups / f"steward-kit-{TUE}.db").unlink()
    elif how == "a_book_copy_missing":
        (vault.backups / f"steward-ours-{MON}.db").unlink()
    elif how == "truncated_copy":
        p = vault.backups / kit
        size = p.stat().st_size
        assert size > 8192
        with open(p, "r+b") as f:
            f.truncate((size // 2) // 4096 * 4096)
    elif how == "newer_schema":
        from steward.db.keys import book_key
        kit_id = vault.kit().id
        vault.close()
        _edit(vault.backups / kit, book_key(vault.master, kit_id), "UPDATE alembic_version SET version_num = 'ffffffffffff'")
    elif how == "book_file_outside_the_folder":
        _edit(vault.backups / f"steward-directory-{MON}.db", directory_key(vault.master),
              "UPDATE book SET file = '../outside.db' WHERE slug = 'kit'")


@pytest.mark.parametrize("spoil, code", [
    ("directory_from_another_night", "incomplete"),
    ("a_book_copy_missing", "incomplete"), ("another_key", "wrong_key"), ("truncated_copy", "damaged"),
    ("newer_schema", "newer"), ("no_run", "no_copy"), ("book_file_outside_the_folder", "damaged")])
def test_a_run_that_cannot_be_restored_whole_changes_nothing(vault, spoil, code):
    _spoil(vault, spoil)
    vault.close()
    before = snapshot(vault.data)
    master = new_key() if spoil == "another_key" else vault.master
    with pytest.raises(RestoreRefused) as e:
        restore(vault.settings, newest(vault.settings), master=master, now=NOW)
    assert e.value.code == code, e.value.message
    assert snapshot(vault.data) == before
    assert master not in e.value.message and "steward.key" not in e.value.message
    assert e.value.message.endswith(".") and "\n" not in e.value.message
    with pytest.raises(RestoreRefused) as again:                     # check says the same, beside a running Steward
        check(vault.settings, newest(vault.settings), master=master)
    assert again.value.code == code
    assert snapshot(vault.data) == before


def test_a_stamp_that_isnt_a_run_is_no_copy(vault):
    vault.run()
    for stamp in ("20261101-000000", "../x", f"{MON}/../x", ""):
        with pytest.raises(RestoreRefused) as e:
            vault.restore(Source("stamp", stamp))
        assert e.value.code == "no_copy"


def test_too_little_space_is_refused_before_anything_moves(vault, monkeypatch):
    vault.run()
    before = snapshot(vault.data)
    monkeypatch.setattr(rs.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10**9, 10**9 - 1024, 1024))
    with pytest.raises(RestoreRefused) as e:
        vault.restore()
    assert e.value.code == "disk" and snapshot(vault.data) == before


def test_a_running_steward_is_refused(vault):
    vault.run()
    with hold(vault.data):
        before = snapshot(vault.data)
        with pytest.raises(RestoreRefused) as e:
            vault.restore()
        assert e.value.code == "running" and snapshot(vault.data) == before
        _journal(vault)
        with pytest.raises(RestoreRefused) as e:
            resume(vault.settings)
        assert e.value.code == "running"


def test_no_key_is_no_install(vault):
    vault.run()
    vault.settings.key_path.unlink()
    with pytest.raises(RestoreRefused) as e:
        restore(vault.settings, newest(vault.settings), master=new_key(), now=NOW)
    assert e.value.code == "no_install"


def test_a_damaged_live_directory_doesnt_stop_a_restore(vault):
    vault.run()
    before = vault.rows()
    (vault.data / "directory.db").write_bytes(b"x" * 4096)
    r = vault.restore()
    assert vault.rows() == before and r.books == 2
    assert (vault.data / KEPT_DIR / NOW_ID / "directory.db").read_bytes() == b"x" * 4096


def test_a_file_the_run_no_longer_holds_is_carried_over(vault):
    vault.run()
    (vault.backups / "steward-kit-files" / "1").unlink()
    want = (vault.data / "books/kit/files/1").read_bytes()
    r = vault.restore()
    assert (vault.data / "books/kit/files/1").read_bytes() == want
    assert (r.files, r.files_missing) == (2, 0)


def test_a_file_in_neither_place_is_counted_missing(vault):
    vault.run()
    (vault.backups / "steward-kit-files" / "1").unlink()
    (vault.data / "books/kit/files/1").unlink()
    r = vault.restore()
    assert (r.files, r.files_missing) == (1, 1)
    assert not (vault.data / "books/kit/files/1").exists()


def test_a_gone_mark_is_never_restored(vault):
    vault.run()
    (vault.backups / "steward-kit-files" / "1.gone").write_text(NOW.isoformat())
    vault.restore()
    assert sorted(p.name for p in (vault.data / "books/kit/files").iterdir()) == ["1", "2"]


def test_an_archived_books_file_is_carried_over(vault):
    with Session(vault.books.directory) as ddb:
        ddb.execute(update(Book).where(Book.slug == "kit").values(archived_at=NOW))
        ddb.commit()
    vault.close()
    vault.run()
    assert not (vault.backups / f"steward-kit-{MON}.db").exists()
    want = {k: v for k, v in snapshot(vault.data).items() if k.startswith("books/kit/")}
    assert "books/kit/book.db" in want and "books/kit/files/1" in want
    r = vault.restore()
    assert r.books == 1 and r.files_missing == 0
    assert {k: v for k, v in snapshot(vault.data).items() if k.startswith("books/kit/")} == want


def test_check_writes_nothing_but_its_own_folder_and_removes_it(vault, monkeypatch):
    vault.run()
    before = snapshot(vault.data)
    opened = []
    real = rs.make_engine

    def recording(path, key):
        opened.append(path)
        return real(path, key)

    monkeypatch.setattr(rs, "make_engine", recording)
    with hold(vault.data):                                          # it runs beside a running Steward
        assert check(vault.settings, newest(vault.settings), master=vault.master) == 2
    assert snapshot(vault.data) == before
    assert opened and all(p.relative_to(vault.data).parts[0].startswith(CHECK_PREFIX) for p in opened)
    assert not any(p.name.startswith(CHECK_PREFIX) for p in vault.data.iterdir())


def test_leftover_staging_and_check_folders_are_removed_by_the_next_restore(vault):
    vault.run()
    (vault.data / STAGE_DIR).mkdir()
    (vault.data / STAGE_DIR / "directory.db").write_bytes(b"half")
    (vault.data / f"{CHECK_PREFIX}abc").mkdir()
    vault.restore()
    assert not (vault.data / STAGE_DIR).exists() and not (vault.data / f"{CHECK_PREFIX}abc").exists()


class Crash(Exception):
    pass


@pytest.fixture
def vault_factory(vault, tmp_path_factory):
    """Fresh copies of one vault: run MON made, then 2 more transactions, and one mirrored file lost (so the restore
    carries it over). factory.run_rows are the run's rows; factory.live the live set before any restore."""
    vault.run(MON)
    run_rows = vault.rows()
    vault.add_transactions(2)
    (vault.backups / "steward-kit-files" / "2").unlink()
    live_rows = vault.rows()
    vault.close()
    made = []

    def make():
        root = tmp_path_factory.mktemp("v")
        shutil.copytree(vault.data, root, dirs_exist_ok=True)
        v = Vault(Settings(_env_file=None, data_dir=root))
        made.append(v)
        return v

    make.run_rows = run_rows
    make.live_rows = live_rows
    make.live = live_part(snapshot(vault.data))
    yield make
    for v in made:
        v.close()


@hsettings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(cut=st.integers(min_value=0, max_value=40), after=st.booleans(), kind=st.sampled_from(["stamp", "kept"]))
def test_a_restore_cut_off_at_any_move_finishes_on_resume(vault_factory, cut, after, kind):
    """A run put back (kind "stamp"), or the kept set that restore made put back again (kind "kept", Undo), cut off at
    any copy or move: resume, or a fresh restore when the cut came before the journal, ends in the same place."""
    v = vault_factory()
    if kind == "kept":
        restore(v.settings, Source("stamp", MON), master=v.master, now=NOW)
        v.close()
        return _cut_kept_restore(v, vault_factory, cut, after)
    before = snapshot(v.data)
    calls = {"n": 0}
    real_replace, real_copy = os.replace, shutil.copyfile

    def tick(fn, *a, **k):
        n = calls["n"]
        calls["n"] += 1
        if n == cut and not after:
            raise Crash
        out = fn(*a, **k)
        if n == cut:
            raise Crash
        return out

    master = v.master
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(os, "replace", lambda *a, **k: tick(real_replace, *a, **k))
        mp.setattr(shutil, "copyfile", lambda *a, **k: tick(real_copy, *a, **k))
        try:
            restore(v.settings, Source("stamp", MON), master=master, now=NOW)
        except Crash:
            pass
    r = resume(v.settings)
    if r is None:                       # cut before the journal: nothing moved, so a restore starts again cleanly
        if calls["n"] > cut:
            assert snapshot(v.data) == before
            r = restore(v.settings, Source("stamp", MON), master=master, now=NOW)
        else:
            r = None                    # the restore finished without a cut
    assert v.rows() == vault_factory.run_rows
    kept_set = {k.removeprefix(f"{KEPT_DIR}/{NOW_ID}/"): h for k, h in snapshot(v.data).items()
                if k.startswith(f"{KEPT_DIR}/{NOW_ID}/") and not k.endswith(KEPT_NOTE)}
    assert kept_set == vault_factory.live
    assert not (v.data / STAGE_DIR).exists()
    assert not [p for p in v.data.rglob("*") if p.name.endswith(("-wal", "-shm", ".partial"))]
    assert (v.data / "books/kit/files/2").is_file()                 # carried over from the kept set
    assert kept(v.settings)[0]["restored"] == f"stamp:{MON}"
    if r is not None:
        assert r.files_missing == 0 and r.books == 2


def _cut_restore(v, source, now, cut, after):
    """restore(source) with a Crash at copy or move number `cut` (before it runs, or after with `after`), then
    resume; a cut before the journal leaves the folder as it was, and restore runs again. The restore's Result."""
    before = snapshot(v.data)
    calls = {"n": 0}
    real_replace, real_copy = os.replace, shutil.copyfile

    def tick(fn, *a, **k):
        n = calls["n"]
        calls["n"] += 1
        if n == cut and not after:
            raise Crash
        out = fn(*a, **k)
        if n == cut:
            raise Crash
        return out

    master = v.master
    finished = None
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(os, "replace", lambda *a, **k: tick(real_replace, *a, **k))
        mp.setattr(shutil, "copyfile", lambda *a, **k: tick(real_copy, *a, **k))
        try:
            finished = restore(v.settings, source, master=master, now=now)
        except Crash:
            pass
    r = resume(v.settings)
    if r is None and finished is None:          # cut before the journal: nothing moved
        assert snapshot(v.data) == before
        r = restore(v.settings, source, master=master, now=now)
    return r or finished


def _cut_kept_restore(v, vault_factory, cut, after):
    run_set = live_part(snapshot(v.data))       # what restoring the run left live, which Undo keeps
    r = _cut_restore(v, Source("kept", NOW_ID), LATER, cut, after)
    assert v.rows() == vault_factory.live_rows
    assert r.restored == Source("kept", NOW_ID) and r.kept == LATER_ID and r.books == 2 and r.files_missing == 0
    kept_set = {k.removeprefix(f"{KEPT_DIR}/{LATER_ID}/"): h for k, h in snapshot(v.data).items()
                if k.startswith(f"{KEPT_DIR}/{LATER_ID}/") and not k.endswith(KEPT_NOTE)}
    assert kept_set == run_set
    assert live_part(snapshot(v.data)) == vault_factory.live          # byte for byte what was live before the run
    assert not (v.data / KEPT_DIR / NOW_ID).exists() and not (v.data / STAGE_DIR).exists()
    assert not [p for p in v.data.rglob("*") if p.name.endswith(("-wal", "-shm", ".partial"))]
    assert [(k["id"], k["restored"]) for k in kept(v.settings)] == [(LATER_ID, f"kept:{NOW_ID}")]


def _journal(vault):
    (vault.data / STAGE_DIR).mkdir()
    (vault.data / STAGE_DIR / JOURNAL).write_text(json.dumps(
        {"source": f"stamp:{MON}", "kept": NOW_ID, "state": "moving_out", "carry": [], "books": 2, "files": 2,
         "made_at": NOW.isoformat()}))


@pytest.mark.parametrize("argv", [["serve"], ["migrate"], ["backup"], ["restore-check"], ["book", "list"],
                                  ["book", "people", "--json"], ["seed-demo"], ["setup"], ["reset-password", "alex",
                                                                                  "--password", "pw-one-two-3"]])
def test_serve_and_every_command_refuse_an_interrupted_restore(runner, vault, argv, monkeypatch):
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("served")))
    vault.run()
    _journal(vault)
    r = runner.invoke(app, argv)
    assert r.exit_code == 1, r.output
    assert guard.RESTORE_INTERRUPTED in r.output


def test_an_interrupted_restore_refuses_another_and_resumes(runner, vault, monkeypatch):
    vault.run()
    run_rows = vault.rows()
    vault.add_transactions(2)

    def cut(settings, journal):
        raise Crash

    with monkeypatch.context() as mp:
        mp.setattr(rs, "_finish", cut)
        with pytest.raises(Crash):
            vault.restore()
    assert (vault.data / STAGE_DIR / JOURNAL).is_file()
    r = runner.invoke(app, ["restore", "--json"])
    assert r.exit_code == 1 and json.loads(r.output)["refused"] == "interrupted"
    with pytest.raises(RestoreRefused) as e:
        remove_kept(vault.settings, NOW_ID)
    assert e.value.code == "interrupted"
    assert guard.RESTORE_INTERRUPTED in runner.invoke(app, ["book", "list"]).output
    out = one_line(runner.invoke(app, ["restore", "--resume", "--json"]))
    assert out == {"restored": f"stamp:{MON}", "kept": NOW_ID, "books": 2, "files": 2, "files_missing": 0}
    assert vault.rows() == run_rows
    assert runner.invoke(app, ["book", "list"]).exit_code == 0


def test_no_kept_set_a_cut_off_restore_needs_can_be_removed(vault, monkeypatch):
    """Why the setup window's DELETE /api/kept/{id} takes no claim (manager issue #212): a restore cut off once its
    journal is written needs the books it staged, the kept set it is moving the live books into and, for an Undo,
    its source. remove_kept refuses every set while that journal is there. Cut off before the journal, nothing has
    moved and resume reads no kept set at all. The window's own Finish runs only `steward restore --resume`."""
    vault.run()
    vault.restore(now=NOW)                                          # NOW_ID: the books as they were
    real_finish, real_replace = rs._finish, os.replace
    moves = {"n": 0}

    def one_move_then_cut(*a, **k):
        if moves["n"] == 1:
            raise Crash("cut off between two moves")
        moves["n"] += 1
        return real_replace(*a, **k)

    def finish_cut(settings, j):
        with monkeypatch.context() as mp:
            mp.setattr(os, "replace", one_move_then_cut)
            return real_finish(settings, j)

    with monkeypatch.context() as mp:
        mp.setattr(rs, "_finish", finish_cut)
        with pytest.raises(Crash):
            vault.restore(Source("kept", NOW_ID), now=LATER)        # Undo, cut off with one live file moved out
    journal = json.loads((vault.data / STAGE_DIR / JOURNAL).read_text())
    assert (journal["source"], journal["kept"], journal["state"]) == (f"kept:{NOW_ID}", LATER_ID, "moving_out")
    before = snapshot(vault.data)
    for needed in (NOW_ID, LATER_ID):                               # its source, and the set it fills
        with pytest.raises(RestoreRefused) as e:
            remove_kept(vault.settings, needed)
        assert e.value.code == "interrupted"
    assert snapshot(vault.data) == before
    r = resume(vault.settings)
    assert (r.restored, r.kept) == (Source("kept", NOW_ID), LATER_ID)

    # Cut off before its journal: staged copies only. Removing the set is allowed, and resume needs none.
    (vault.data / STAGE_DIR).mkdir()
    (vault.data / STAGE_DIR / "directory.db").write_bytes(b"half")
    remove_kept(vault.settings, LATER_ID)
    assert resume(vault.settings) is None


def test_a_staging_folder_without_a_journal_stops_nothing(runner, vault):
    (vault.data / STAGE_DIR).mkdir()
    assert runner.invoke(app, ["book", "list"]).exit_code == 0


def test_remove_kept_removes_only_that_set(vault):
    vault.run()
    vault.restore(now=NOW)
    vault.restore(now=LATER)
    (vault.data / KEPT_DIR / "20261101-000000").write_text("a file, not a set")
    before = snapshot(vault.data)
    for bad in ("../x", "20261120", "20261101-000000", f"{NOW_ID}/..", "", f"../{KEPT_DIR}/{NOW_ID}"):
        with pytest.raises(RestoreRefused) as e:
            remove_kept(vault.settings, bad)
        assert e.value.code == "no_kept"
    assert snapshot(vault.data) == before
    remove_kept(vault.settings, NOW_ID)
    after = snapshot(vault.data)
    assert {k for k in before if k not in after} == {k for k in before if k.startswith(f"{KEPT_DIR}/{NOW_ID}/")}
    assert all(after[k] == before[k] for k in after)
    assert [k["id"] for k in kept(vault.settings)] == [LATER_ID]


def one_line(r, code=0):
    assert r.exit_code == code, r.output
    lines = r.output.strip().splitlines()
    assert len(lines) == 1, r.output
    return json.loads(lines[0])


def test_the_cli_reads_the_stamp_from_the_environment_and_prints_one_json_line(runner, vault, monkeypatch):
    vault.run(MON)
    vault.run(TUE)
    vault.close()
    monkeypatch.setenv("STEWARD_RESTORE_STAMP", MON)
    assert one_line(runner.invoke(app, ["restore", "--check", "--json"])) == {"ok": True, "books": 2}
    out = one_line(runner.invoke(app, ["restore", "--json"]))
    assert set(out) == {"restored", "kept", "books", "files", "files_missing"}
    assert out["restored"] == f"stamp:{MON}" and out["books"] == 2 and out["files"] == 2 and out["files_missing"] == 0
    listed = one_line(runner.invoke(app, ["backups", "--json"]))["kept"]
    assert [k["id"] for k in listed] == [out["kept"]] and listed[0]["restored"] == f"stamp:{MON}"
    assert runner.invoke(app, ["restore", "--stamp", MON, "--kept", out["kept"]]).exit_code == 2
    monkeypatch.delenv("STEWARD_RESTORE_STAMP")
    monkeypatch.setenv("STEWARD_RESTORE_KEPT", out["kept"])
    text = runner.invoke(app, ["restore"])
    assert text.exit_code == 0, text.output
    undo_id = text.output.strip().splitlines()[-1].split("replaced/")[1].split(".")[0]
    assert text.output.strip().splitlines()[-1] == (f"Your books as they were are kept in replaced/{undo_id}. "
                                                    f"To put them back: steward restore --kept {undo_id}.")
    monkeypatch.delenv("STEWARD_RESTORE_KEPT")
    monkeypatch.setenv("STEWARD_KEPT_ID", undo_id)
    assert one_line(runner.invoke(app, ["remove-kept", "--json"])) == {"removed": undo_id}
    refused = one_line(runner.invoke(app, ["remove-kept", "../x", "--json"]), code=1)
    assert refused["refused"] == "no_kept" and refused["message"]
    nothing = one_line(runner.invoke(app, ["restore", "--resume", "--json"]))
    assert nothing == {"restored": None}


def test_the_cli_refuses_in_one_json_line(runner, vault):
    out = one_line(runner.invoke(app, ["restore", "--json"]), code=1)
    assert out["refused"] == "no_copy" and out["message"].endswith(".")


def test_the_cli_takes_another_backup_folder(runner, vault, tmp_path_factory):
    other = tmp_path_factory.mktemp("elsewhere")
    old = vault.settings
    vault.settings = old.model_copy(update={"backup_dir": other})
    vault.run(MON)
    vault.settings = old
    out = one_line(runner.invoke(app, ["restore", "--dir", str(other), "--json"]))
    assert out["restored"] == f"stamp:{MON}"


def test_restore_prints_no_key_and_opens_no_connection(runner, vault, capsys, caplog, monkeypatch):
    from steward import cli

    def no_network(*a, **k):
        raise AssertionError("restore opened a connection")

    def no_books(*a, **k):
        raise AssertionError("restore opened the live books")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(cli, "_books", no_books)
    vault.run()
    master = vault.master
    caplog.set_level("DEBUG")
    outs = [runner.invoke(app, argv) for argv in (["restore", "--check"], ["restore", "--json"], ["restore"],
                                                   ["restore", "--stamp", "20990101-000000"])]
    assert [o.exit_code for o in outs] == [0, 0, 0, 1], [o.output for o in outs]
    text = "".join(o.output for o in outs) + capsys.readouterr().out + caplog.text
    assert master not in text and master.upper() not in text and directory_key(master) not in text


# Argon's review of 3b: the kept-set lock, a book file of Steward's own layout, a kept set never opened in place, and no
# symlink followed out of the data folder.

def test_remove_kept_refuses_while_a_restore_runs_and_cant_delete_its_source(vault, monkeypatch):
    vault.run()
    vault.restore(now=NOW)
    vault.restore(now=LATER)                                        # two kept sets: NOW_ID and LATER_ID
    seen = []
    real_inspect, real_finish = rs._inspect, rs._finish

    def racing_inspect(settings, source, *a, **k):                  # before the journal: the source is still a kept set
        with pytest.raises(RestoreRefused) as e:
            remove_kept(settings, source.id)
        seen.append(e.value.code)
        return real_inspect(settings, source, *a, **k)

    def racing_finish(settings, j):                                 # moving the live books into a new kept set
        with pytest.raises(RestoreRefused) as e:
            remove_kept(settings, LATER_ID)
        seen.append(e.value.code)
        return real_finish(settings, j)

    monkeypatch.setattr(rs, "_inspect", racing_inspect)
    monkeypatch.setattr(rs, "_finish", racing_finish)
    r = vault.restore(Source("kept", NOW_ID), now=datetime(2026, 11, 21, 12, 10, tzinfo=timezone.utc))
    assert seen == ["running", "running"]
    assert r.restored == Source("kept", NOW_ID) and (vault.data / KEPT_DIR / LATER_ID).is_dir()


def test_remove_kept_runs_beside_a_running_steward(vault):
    """The setup window removes a kept set with an exec in Steward's running container, where serve holds the run lock."""
    vault.run()
    vault.restore(now=NOW)
    with hold(vault.data):
        remove_kept(vault.settings, NOW_ID)
    assert kept(vault.settings) == []


BAD_BOOK_FILES = ["books", "books/kit", "books/kit/files", "books/kit/files/1", "books/ours/book.db",
                  "books/kit/book.db/x", "steward.db/x", "./books/kit/book.db", "books/kit.db", "directory.db"]


@pytest.mark.parametrize("bad", BAD_BOOK_FILES)
@pytest.mark.parametrize("archived", [False, True])
def test_a_book_file_outside_stewards_layout_is_refused_before_any_journal(vault, bad, archived):
    vault.run()
    vault.close()
    sql = f"UPDATE book SET file = '{bad}'" + (", archived_at = '2026-11-01 00:00:00.000000'" if archived else "")
    _edit(vault.backups / f"steward-directory-{MON}.db", directory_key(vault.master), f"{sql} WHERE slug = 'kit'")
    before = snapshot(vault.data)
    for run in (lambda: vault.restore(), lambda: check(vault.settings, Source("stamp", MON), master=vault.master)):
        with pytest.raises(RestoreRefused) as e:
            run()
        assert e.value.code == "damaged" and e.value.message.endswith(".")
        assert snapshot(vault.data) == before and not (vault.data / STAGE_DIR).exists()


def test_a_book_with_no_stored_files_and_a_bad_file_is_refused_too(vault):
    vault.run()
    vault.close()
    _edit(vault.backups / f"steward-directory-{MON}.db", directory_key(vault.master),
          "UPDATE book SET file = 'books' WHERE slug = 'ours'")      # ours has no stored files
    before = snapshot(vault.data)
    with pytest.raises(RestoreRefused) as e:
        vault.restore()
    assert e.value.code == "damaged" and snapshot(vault.data) == before


def test_a_journal_from_a_run_that_staged_a_file_named_books_resumes_without_a_traceback(vault):
    """What a restore before the strict check could leave: a regular file named books staged, and a carried file
    under books/. Resume finishes, and the books it replaced are in the kept set."""
    vault.run()
    live = live_part(snapshot(vault.data))
    stage = vault.data / STAGE_DIR
    stage.mkdir()
    shutil.copyfile(vault.backups / f"steward-directory-{MON}.db", stage / "directory.db")
    (stage / "books").write_bytes(b"a book copied to the wrong name")
    (stage / JOURNAL).write_text(json.dumps(
        {"source": f"stamp:{MON}", "kept": NOW_ID, "state": "moving_out", "carry": ["books/kit/files/1"],
         "books": 2, "files": 2, "made_at": NOW.isoformat()}))
    r = resume(vault.settings)
    assert r is not None and r.kept == NOW_ID
    assert not stage.exists() and (vault.data / "books").is_dir()
    assert {k.removeprefix(f"{KEPT_DIR}/{NOW_ID}/"): v for k, v in snapshot(vault.data).items()
            if k.startswith(f"{KEPT_DIR}/{NOW_ID}/") and not k.endswith(KEPT_NOTE)} == live


def _with_wal(path, key_hex, sql):
    """Leaves `path` as a live book is left when Steward stops without a checkpoint: the change `sql` makes only in its
    -wal beside it."""
    import sqlcipher3
    c = sqlcipher3.connect(str(path))
    c.execute(f"PRAGMA key = \"x'{key_hex}'\"")
    c.execute("PRAGMA journal_mode = WAL")
    c.execute("PRAGMA wal_autocheckpoint = 0")
    c.execute(sql)
    c.commit()
    db, wal = path.read_bytes(), (path.parent / f"{path.name}-wal").read_bytes()
    c.close()
    path.write_bytes(db)
    (path.parent / f"{path.name}-wal").write_bytes(wal)
    (path.parent / f"{path.name}-shm").unlink(missing_ok=True)


def _kept_with_wal(vault):
    """A kept set NOW_ID whose directory archives the kit book only in its -wal."""
    vault.run()
    vault.restore(now=NOW)
    x = vault.data / KEPT_DIR / NOW_ID
    _with_wal(x / "directory.db", directory_key(vault.master),
              "UPDATE book SET archived_at = '2026-11-01 00:00:00.000000' WHERE slug = 'kit'")
    assert (x / "directory.db-wal").is_file()
    return x


def test_check_and_restore_agree_on_a_kept_set_with_a_wal(vault):
    _kept_with_wal(vault)
    assert check(vault.settings, Source("kept", NOW_ID), master=vault.master) == 1
    r = vault.restore(Source("kept", NOW_ID), now=LATER)
    assert r.books == 1
    assert not [p for p in vault.data.rglob("*") if p.name.endswith(("-wal", "-shm", ".partial"))]
    assert not (vault.data / KEPT_DIR / NOW_ID).exists()
    with Session(vault.books.directory) as s:
        assert s.query(Book).filter(Book.slug == "kit").one().archived_at is not None


def test_a_refused_kept_set_restore_leaves_the_kept_set_byte_for_byte(vault):
    x = _kept_with_wal(vault)
    vault.close()
    _with_wal(x / "steward.db", vault.master, "UPDATE alembic_version SET version_num = 'ffffffffffff'")
    before = snapshot(x)
    assert "directory.db-wal" in before and "steward.db-wal" in before
    for run in (lambda: vault.restore(Source("kept", NOW_ID), now=LATER),
                lambda: check(vault.settings, Source("kept", NOW_ID), master=vault.master)):
        with pytest.raises(RestoreRefused) as e:
            run()
        assert e.value.code == "newer"
        assert snapshot(x) == before
        assert not (vault.data / STAGE_DIR).exists()


def test_an_archived_books_symlink_out_of_the_data_folder_is_never_followed(vault, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "secret"
    outside.write_bytes(b"not Steward's")
    with Session(vault.books.directory) as ddb:
        ddb.execute(update(Book).where(Book.slug == "kit").values(archived_at=NOW))
        ddb.commit()
    vault.close()
    vault.run()
    os.symlink(outside, vault.data / "books/kit/files/9")
    os.symlink(outside.parent, vault.data / "books/kit/files/linked")
    vault.restore()
    for p in vault.data.rglob("*"):
        assert not (p.is_file() and not p.is_symlink() and p.read_bytes() == b"not Steward's"), p
    assert not _there(vault.data / "books/kit/files/9") and not _there(vault.data / "books/kit/files/linked")


def test_a_kept_sets_symlink_is_never_followed_or_restored(vault, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "secret"
    outside.write_bytes(b"not Steward's")
    vault.run()
    vault.restore(now=NOW)
    x = vault.data / KEPT_DIR / NOW_ID
    os.symlink(outside, x / "books/kit/files/9")
    vault.restore(Source("kept", NOW_ID), now=LATER)
    assert not _there(vault.data / "books/kit/files/9")
    for p in vault.data.rglob("*"):
        assert not (p.is_file() and not p.is_symlink() and p.read_bytes() == b"not Steward's"), p


def _there(p):
    return p.exists() or p.is_symlink()
