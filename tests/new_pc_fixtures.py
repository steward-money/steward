"""A restore on a new computer (simple install 3c, Task 1): an old install, with alex's account, a book with rows and a
stored file, backed up into a folder of its own; and this test's own fresh, empty install pointed at that folder by
STEWARD_RESTORE_FROM. The keys are made by ensure_key in tmp folders: none of them is a real key."""
import hashlib
from datetime import date, datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from steward.books.registry import BookRegistry, open_books
from steward.books.run_lock import LOCK_NAME
from steward.books.service import create_book
from steward.db.directory_models import User
from steward.db.engine import make_engine
from steward.db.keys import directory_key, ensure_key, read_key
from steward.services import backup as bk
from steward.services import restore as rs
from steward.services.new_pc_restore import PENDING_DIR
from steward.settings import Settings
from tests.factories import make_account, make_person, make_txn
from tests.test_restore import Vault, put_file

STAMP, OLDER = "20261120-030000", "20261119-030000"
NOW = datetime(2026, 11, 27, 18, 0, tzinfo=timezone.utc)
DAY = date(2026, 11, 2)
OTHER = "ab12" * 16


def tree(folder, skip=()):
    """{relative path: sha256} for every file but the empty lock files and anything under `skip`'s names."""
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*"))
            if p.is_file() and p.name not in (LOCK_NAME, rs.KEPT_LOCK)
            and p.relative_to(folder).parts[0] not in skip}


def run_backup(s: Settings, stamp: str) -> None:
    old = bk._stamp
    bk._stamp = lambda: stamp
    books = BookRegistry(s)
    try:
        bk.backup_all(books, s.backups_dir)
    finally:
        bk._stamp = old
        books.dispose()


def usernames(s: Settings) -> list[str]:
    eng = make_engine(s.directory_path, directory_key(read_key(s.key_path)))
    try:
        with Session(eng) as db:
            return list(db.scalars(select(User.username).order_by(User.username)))
    finally:
        eng.dispose()


def rows(s: Settings) -> dict:
    return Vault(s).rows()


def has_people(s: Settings):
    """The question serve asks before a pending restore is finished: does the directory, under this install's key,
    hold anyone?"""
    def ask() -> bool:
        return bool(usernames(s))
    return ask


@pytest.fixture
def restore_from(tmp_path_factory):
    return tmp_path_factory.mktemp("restore-from")


@pytest.fixture
def old_install(settings, tmp_path_factory, restore_from) -> Settings:
    s = settings.model_copy(update={"data_dir": tmp_path_factory.mktemp("old-data"), "backup_dir": restore_from})
    ensure_key(s.key_path)
    books = open_books(s)
    try:
        ours = books.book("ours")
        with Session(books.engine_for(ours)) as db:
            a = make_account(db, "Checking")
            make_txn(db, a, date(2026, 10, 1), -4321, "PRIVATE DESCRIPTION")
        with Session(books.directory) as ddb:
            kit = create_book(books, ddb, name="Kit", kind="parent", owner_labels=["Kit"])
            make_person(ddb, "alex", [(ours.id, "manager")])
        put_file(books, kit, 1, b"%PDF-1.4 one")
    finally:
        books.dispose()
    run_backup(s, STAMP)
    return s


@pytest.fixture
def old_key(old_install) -> str:
    return read_key(old_install.key_path)


@pytest.fixture
def pointed(settings, restore_from, monkeypatch) -> Settings:
    """This test's settings with STEWARD_RESTORE_FROM set to the folder of backups."""
    monkeypatch.setenv("STEWARD_RESTORE_FROM", str(restore_from))
    s = Settings(_env_file=None)
    assert s.restore_from == restore_from and s.data_dir == settings.data_dir
    return s


def pending_key_file(s: Settings):
    return s.data_dir / PENDING_DIR / "key"
