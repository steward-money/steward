"""steward restore (simple-install spec, project 3b): puts back one whole backup run, or a kept set, with this install's
key. A run or a kept set is copied into <data>/.restoring and checked there, never where it is (an opened SQLCipher file
replays its -wal and leaves -wal/-shm beside it, as restore_check says): every copy must open with its key, pass
integrity_check and be at a schema this Steward knows. Only then are the live books moved aside into <data>/replaced/<id>
and the staged ones moved in. Every move is os.replace inside the data folder, written down first in
.restoring/JOURNAL.json, so a restore cut off at any point is finished by resume(). Nothing of the books is deleted: a
kept set stays until the person removes it, or until it has been put back. A symlink is never followed. Messages name
folders and stamps, never a key."""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import sqlcipher3
from sqlalchemy import Engine, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from steward.books.run_lock import AlreadyRunning, hold
from steward.db.directory_models import Book
from steward.db.engine import make_engine
from steward.db.keys import book_key, directory_key
from steward.db.migrate import book_revisions, directory_revisions
from steward.db.models import StoredFile
from steward.services.backup import list_runs
from steward.settings import Settings

STAMP_RE = re.compile(r"\d{8}-\d{6}")
KEPT_DIR = "replaced"
STAGE_DIR = ".restoring"
CHECK_PREFIX = ".restore-check-"
JOURNAL = "JOURNAL.json"
KEPT_NOTE = "KEPT.json"
KEPT_LOCK = ".restore.lock"     # held by a restore and by remove_kept, not by serve: a kept set is removed beside it
LIVE = ("directory.db", "steward.db", "books")            # each .db with its -wal and -shm
HEADROOM = 64 * 1024 * 1024
_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_READ_ERRORS = (DBAPIError, sqlcipher3.DatabaseError)

Code = Literal["running", "interrupted", "no_install", "no_copy", "incomplete", "wrong_key", "damaged", "linked", "newer",
               "disk", "no_kept"]


class RestoreRefused(Exception):
    """Why a restore didn't start, as a code for the setup window and one plain sentence for a person."""

    def __init__(self, code: Code, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Source:
    kind: Literal["stamp", "kept"]
    id: str

    @property
    def tag(self) -> str:
        return f"{self.kind}:{self.id}"

    @property
    def words(self) -> str:
        return f"backup {self.id}" if self.kind == "stamp" else f"kept set {self.id}"


@dataclass(frozen=True)
class Result:
    restored: Source
    kept: str
    books: int
    files: int
    files_missing: int


@dataclass
class _Plan:
    books: int
    files: int                  # the stored files the restored books list
    carry: list[str]            # relative paths the source doesn't hold, copied from the kept set after the swap


def _live_names() -> list[str]:
    return [f"{n}{side}" for n in LIVE for side in (("", "-wal", "-shm") if n.endswith(".db") else ("",))]


def _there(p: Path) -> bool:
    return p.exists() or p.is_symlink()


def _regular(p: Path, root: Path) -> bool:
    """A regular file under `root` reached through no symlink at all, so nothing outside `root` is ever read."""
    try:
        rel = p.relative_to(root)
    except ValueError:
        return False
    return p.is_file() and not p.is_symlink() and p.resolve() == root.resolve() / rel


def _remove(p: Path) -> None:
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    elif _there(p):
        p.unlink()


def _mkdir(p: Path) -> None:
    """A folder and any missing parents, each 0700."""
    if p.is_dir():
        return
    _mkdir(p.parent)
    p.mkdir(mode=0o700)
    os.chmod(p, 0o700)


def _plain(st: os.stat_result) -> bool:
    """A regular file with one name: not a link, a device, a FIFO or a socket, and not a hard link to another file. A
    count of 0 means the folder's file system doesn't count names (Docker Desktop's shares on Windows and a Mac, SMB,
    FUSE) and is taken as one. There a second name can't be told from the count, so a piece is also refused when it
    is one of this install's own files (_own_ids)."""
    return stat.S_ISREG(st.st_mode) and st.st_nlink <= 1


# Where a restore on a new computer keeps the spare key until the next start (new_pc_restore's PENDING_DIR/KEY; a test
# keeps the two equal). Named here so this module needn't import that one, which imports it.
PENDING_KEY = ".new-pc-restore/key"


def _own_ids(settings: Settings | None) -> frozenset[tuple[int, int]]:
    """The (device, inode) of this install's key file, of a spare key waiting for a restore on a new computer, and of
    each of its live databases: the directory, ours and every book, each with its -wal and -shm. A piece of a run that
    is one of them under another name is refused by this, whatever its link count says. A file that isn't there, or
    can't be looked at, has none."""
    if settings is None:
        return frozenset()
    data = settings.data_dir
    paths = [settings.key_path, data / PENDING_KEY, *(data / n for n in _live_names() if n != "books")]
    with suppress(OSError):
        paths += [book.path + "/book.db" + side for book in os.scandir(data / "books") for side in ("", "-wal", "-shm")]
    ids = set()
    for path in paths:
        for follow in (True, False):                # the file a link at the name leads to, and what is at the name
            with suppress(OSError):
                st = os.stat(path, follow_symlinks=follow)
                if stat.S_ISREG(st.st_mode):
                    ids.add((st.st_dev, st.st_ino))
    return frozenset(ids)


def _linked(st: os.stat_result) -> bool:
    """A regular file with a second name: a snapshot tool's copy (rsnapshot, rsync --link-dest, Back In Time, Time
    Machine on HFS+) shares each unchanged file with the snapshot before. Refused all the same, with its own words: a
    second name could be the key's."""
    return stat.S_ISREG(st.st_mode) and st.st_nlink > 1


def _write_from(fd: int, dst: Path) -> None:
    """The open file `fd` copied to `dst`, a new file 0600 (a link already at `dst` is never written through)."""
    _mkdir(dst.parent)
    out = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        while chunk := os.read(fd, 1024 * 1024):
            os.write(out, chunk)
    finally:
        os.close(out)
    os.chmod(dst, 0o600)


def _copy(src: Path, dst: Path) -> None:
    """A file of the data folder (a kept set's, or one carried over) copied without following a link at its name."""
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise FileNotFoundError(src.name)
        _write_from(fd, dst)
    finally:
        os.close(fd)


def _fsync_dir(p: Path) -> None:
    fd = os.open(p, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_json(path: Path, obj: dict) -> None:
    tmp = path.with_name(f"{path.name}.partial")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(path.parent)


@contextmanager
def _locked(settings: Settings) -> Iterator[None]:
    """The data folder's run lock for the whole restore, so serve can't start while books move."""
    data = settings.data_dir
    if not data.is_dir():
        raise RestoreRefused("no_install", f"There's no Steward install in {data}.")
    lock = hold(data)
    try:
        lock.__enter__()
    except AlreadyRunning:
        raise RestoreRefused("running", f"Steward is still running on {data}, so stop it before restoring.") from None
    try:
        with _kept_locked(settings):
            yield
    finally:
        lock.__exit__(None, None, None)


@contextmanager
def _kept_locked(settings: Settings) -> Iterator[None]:
    """KEPT_LOCK, held by a restore for its whole run and by remove_kept for its check and delete, so a kept set is
    never removed while a restore reads it or moves books into a new one. Serve doesn't hold it."""
    fd = os.open(settings.data_dir / KEPT_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RestoreRefused("running", f"A restore, or the removal of a kept set, is running on "
                                            f"{settings.data_dir}; try again when it has finished.") from None
        yield
    finally:
        os.close(fd)


def _journal_path(settings: Settings) -> Path:
    return settings.data_dir / STAGE_DIR / JOURNAL


def _refuse_interrupted(settings: Settings) -> None:
    if _journal_path(settings).exists():
        raise RestoreRefused("interrupted", "A restore of your books didn't finish; run steward restore --resume to "
                                            "finish it first.")


def _refuse_no_install(settings: Settings) -> None:
    if not settings.data_dir.is_dir() or not settings.key_path.is_file():
        raise RestoreRefused("no_install", f"There's no Steward install in {settings.data_dir}: no key at "
                                           f"{settings.key_path}.")


def _kept_folder(settings: Settings, kept_id: str) -> Path:
    p = settings.data_dir / KEPT_DIR / kept_id if isinstance(kept_id, str) and STAMP_RE.fullmatch(kept_id) else None
    if p is None or p.is_symlink() or not p.is_dir():
        raise RestoreRefused("no_kept", f"That isn't a kept set in {settings.data_dir / KEPT_DIR}.")
    return p


class _Run:
    """One backup run in a backup folder, and the only way this module reads one. The run's folder is opened once, as
    named (it may be a mount, or a link the person chose); every piece under it is reached one name at a time from that
    folder's descriptor with O_NOFOLLOW, so no link is followed and nothing outside the folder is read. scan() looks at
    every piece first and refuses the run, before anything is written, when any of them is a link, a device, a FIFO
    or a socket (damaged), a file whose link count says it has a second name (linked), or this install's key file or
    one of its live databases under another name, told by device and inode (damaged). The last is what holds where
    the folder's file system reports no link count. copy() then opens only a piece scan() saw, and checks that what
    it opened is that same plain file and still none of the install's own. Other modules take one from run_in()."""

    def __init__(self, settings: Settings | None, source: Source, folder: Path | None = None):
        self.__folder = folder if folder is not None else settings.backups_dir
        self.__source = source
        self.__own = _own_ids(settings)
        self.__seen: dict[str, tuple[int, int, int]] = {}          # a piece's name in the run -> (dev, ino, size)
        if source.kind != "stamp" or not isinstance(source.id, str) or not STAMP_RE.fullmatch(source.id):
            raise RestoreRefused("no_copy", f"That isn't a backup in {self.__folder}.")

    @staticmethod
    def newest(settings: Settings) -> Source:
        runs = list_runs(settings.backups_dir)
        if not runs:
            raise RestoreRefused("no_copy", f"There's no backup in {settings.backups_dir}.")
        return Source("stamp", runs[0]["stamp"])

    @staticmethod
    def directory(stamp: str) -> str:
        return f"steward-directory-{stamp}.db"

    @staticmethod
    def book(slug: str, stamp: str) -> str:
        return f"steward-{slug}-{stamp}.db"

    @staticmethod
    def file(slug: str, fid: int) -> str:
        return f"steward-{slug}-files/{fid}"

    def __damaged(self) -> RestoreRefused:
        return RestoreRefused("damaged", f"{self.__source.words.capitalize()} holds a link or a file that isn't a "
                                         f"plain copy, so it can't be restored.")

    def __linked(self) -> RestoreRefused:
        return RestoreRefused("linked", f"{self.__source.words.capitalize()} holds linked files, and Steward reads only "
                                        f"plain copies. Nothing changed. Copy the folder somewhere as plain files, then "
                                        f"choose the copy with --dir.")

    def __root(self) -> int:
        try:
            return os.open(self.__folder, os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            raise RestoreRefused("no_copy", f"There's no backup {self.__source.id} in {self.__folder}.") from None

    def scan(self) -> None:
        """Every piece of the run: its copies (steward-*-<stamp>.db, with any -wal or -shm beside one) and the mirrored
        files folders (steward-*-files). A folder in a mirror (a sync tool's) is never read and is let be. Anything
        that isn't a plain file is damaged, and so is a piece that is the install's key file or a live database by
        device and inode; a run whose only fault is files with a second name by their link count is linked."""
        tail = f"-{self.__source.id}.db"
        seen: dict[str, tuple[int, int, int]] = {}
        linked = False

        def plain(st: os.stat_result) -> bool:
            nonlocal linked
            if (st.st_dev, st.st_ino) in self.__own:
                raise self.__damaged()
            linked = linked or _linked(st)
            return _plain(st) or _linked(st)

        root = self.__root()
        try:
            for name in os.listdir(root):
                if not name.startswith("steward-"):
                    continue
                if name.endswith((tail, f"{tail}-wal", f"{tail}-shm")):
                    st = os.stat(name, dir_fd=root, follow_symlinks=False)
                    if not plain(st):
                        raise self.__damaged()
                    if name.endswith(tail):
                        seen[name] = (st.st_dev, st.st_ino, st.st_size)
                elif name.endswith("-files"):
                    st = os.stat(name, dir_fd=root, follow_symlinks=False)
                    if stat.S_ISREG(st.st_mode) and plain(st):
                        continue                    # a file of that name isn't a mirror: its files aren't there
                    if not stat.S_ISDIR(st.st_mode):
                        raise self.__damaged()
                    sub = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
                    try:
                        for f in os.listdir(sub):
                            fs = os.stat(f, dir_fd=sub, follow_symlinks=False)
                            if stat.S_ISDIR(fs.st_mode):
                                continue
                            if not plain(fs):
                                raise self.__damaged()
                            if f.isdigit():
                                seen[f"{name}/{f}"] = (fs.st_dev, fs.st_ino, fs.st_size)
                    finally:
                        os.close(sub)
        except OSError:
            raise self.__damaged() from None
        finally:
            os.close(root)
        if linked:
            raise self.__linked()
        if self.directory(self.__source.id) not in seen:
            raise RestoreRefused("no_copy", f"There's no backup {self.__source.id} in {self.__folder}.")
        self.__seen = seen

    def has(self, name: str) -> bool:
        return name in self.__seen

    def size(self) -> int:
        return sum(size for _, _, size in self.__seen.values())

    def copy(self, name: str, dst: Path) -> None:
        """The piece `name`, which scan() saw, copied to `dst`."""
        dev, ino, _ = self.__seen[name]
        *folders, last = name.split("/")
        fds = [self.__root()]
        try:
            for part in folders:
                fds.append(os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fds[-1]))
            fd = os.open(last, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=fds[-1])
        except OSError:
            raise self.__damaged() from None            # a link where scan() saw a plain file, say
        finally:
            for d in fds:
                os.close(d)
        try:
            st = os.fstat(fd)
            if not _plain(st) or (st.st_dev, st.st_ino) != (dev, ino) or (dev, ino) in self.__own:
                raise self.__damaged()
            _write_from(fd, dst)
        finally:
            os.close(fd)

    def copy_named(self, name: str, dst: Path) -> None:
        """A file straight in the run's folder that isn't one of its pieces (the copy bootstrap takes before the books
        move, pre-books-steward-<stamp>.db), copied to `dst` the same way: no link followed, and refused unless it is
        one plain file."""
        if not name or "/" in name or name in (".", ".."):
            raise self.__damaged()
        root = self.__root()
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=root)
        except OSError:
            raise self.__damaged() from None
        finally:
            os.close(root)
        try:
            st = os.fstat(fd)
            if (st.st_dev, st.st_ino) in self.__own:
                raise self.__damaged()
            if _linked(st):
                raise self.__linked()
            if not _plain(st):
                raise self.__damaged()
            _write_from(fd, dst)
        finally:
            os.close(fd)


def newest(settings: Settings) -> Source:
    """The newest run in the backup folder."""
    return _Run.newest(settings)


def run_in(folder: Path, stamp: str, settings: Settings | None = None) -> _Run:
    """The run `stamp` in `folder` (the nightly restore check's, which may be another folder than the install's), read
    only through _Run: scan() it, then has() and copy() its pieces. With `settings`, a piece that is that install's
    key file or a live database under another name is refused (_own_ids)."""
    return _Run(settings, Source("stamp", stamp), folder)


# -- checking a set ---------------------------------------------------------------------------------------------------

def _open_checked(path: Path, key: str, revisions: set[str], what: str, source: Source) -> Engine:
    """An engine on a copy that opens with `key`, is whole and is at one of `revisions`; RestoreRefused otherwise."""
    eng = make_engine(path, key)
    try:
        with eng.connect() as c:
            c.exec_driver_sql("SELECT count(*) FROM sqlite_master").scalar()
            verdict = c.exec_driver_sql("PRAGMA integrity_check").scalar()
            rev = c.exec_driver_sql("SELECT version_num FROM alembic_version").scalar() if verdict == "ok" else None
    except _READ_ERRORS as e:
        eng.dispose()
        if "not a database" in str(getattr(e, "orig", e)):
            raise RestoreRefused("wrong_key", f"This install's key doesn't open {what} in {source.words}.") from None
        raise RestoreRefused("damaged", f"The copy of {what} in {source.words} is damaged.") from None
    except BaseException:
        eng.dispose()
        raise
    if verdict != "ok":
        eng.dispose()
        raise RestoreRefused("damaged", f"The copy of {what} in {source.words} is damaged.")
    if rev not in revisions:
        eng.dispose()
        raise RestoreRefused("newer", f"{source.words.capitalize()} was made by a newer Steward; update Steward first, "
                                      f"then restore it.")
    return eng


def _book_file(slug: object, file: object, source: Source) -> str:
    """A book's file exactly as Steward lays it out: steward.db, or books/<its slug>/book.db. Anything else (books
    itself, a folder under it, another book's folder, a stored file, a path out of the data folder) is refused as
    damaged before anything is copied or written down."""
    if isinstance(slug, str) and _SLUG.fullmatch(slug) and file in ("steward.db", f"books/{slug}/book.db"):
        return file
    raise RestoreRefused("damaged", f"The directory in {source.words} names a book file that isn't where Steward keeps "
                                    f"books.")


def _stored_file(slug: str, fid: object, source: Source) -> str:
    """A stored file's place, books/<slug>/files/<id>, as the file store makes it."""
    if type(fid) is int and fid > 0:
        return f"books/{slug}/files/{fid}"
    raise RestoreRefused("damaged", f"The copy of the book {slug} in {source.words} is damaged.")


def _kept_files(data: Path, kept_dir: Path) -> Iterator[Path]:
    """A kept set's books, as _stage_kept copies them: each .db with its -wal (never a -shm, which only indexes the
    -wal), and every regular file under books/, reached through no symlink."""
    for n in _live_names():
        p = kept_dir / n
        if n != "books" and not n.endswith("-shm") and _regular(p, data):
            yield p
    books = kept_dir / "books"
    if books.is_dir() and not books.is_symlink():
        for folder, _, names in os.walk(books):
            for name in sorted(names):
                p = Path(folder) / name
                if not name.endswith("-shm") and _regular(p, data):
                    yield p


def _stage_kept(data: Path, kept_dir: Path, root: Path) -> None:
    """A kept set copied into `root`, so it is checked there and never opened where it is: opening it in place would
    replay its -wal into it, and a refusal would leave it changed."""
    for p in _kept_files(data, kept_dir):
        _copy(p, root / p.relative_to(kept_dir))


def _scanned(settings: Settings, source: Source) -> _Run | None:
    """A run, scanned whole before anything is written; None for a kept set (checked as it is staged)."""
    if source.kind != "stamp":
        _kept_folder(settings, source.id)
        return None
    run = _Run(settings, source)
    run.scan()
    return run


def _size(settings: Settings, source: Source, run: _Run | None) -> int:
    """What a copy of the set takes, at most: every piece of the run (or every file of the kept set)."""
    if run is not None:
        return run.size()
    return sum(p.stat().st_size for p in _kept_files(settings.data_dir, _kept_folder(settings, source.id)))


def _archived_carry(data: Path, others: list[tuple[str, str]]) -> list[str]:
    """The live files of books the set lists but doesn't hold (archived ones and Samples), so the swap keeps them.
    `others` are (slug, file) already through _book_file; a file reached through a symlink is never carried."""
    out: list[str] = []
    for slug, rel in others:
        out += [f"{rel}{side}" for side in ("", "-wal", "-shm") if _regular(data / f"{rel}{side}", data)]
        files = data / "books" / slug / "files"
        if files.is_dir() and not files.is_symlink():
            out += sorted(q.relative_to(data).as_posix() for q in files.rglob("*") if _regular(q, data))
    return list(dict.fromkeys(out))


def _inspect(settings: Settings, source: Source, root: Path, master: str, run: _Run | None) -> _Plan:
    """Checks a whole set in `root`: each piece is copied there first (a run's through `run`, scanned already; a kept
    set whole, with each .db's -wal) and opened there, and the -wal/-shm of each copy opened are removed once its
    engine is closed and has checkpointed."""
    data = settings.data_dir
    if shutil.disk_usage(data).free < _size(settings, source, run) + HEADROOM:
        raise RestoreRefused("disk", f"There isn't enough free space in {data} to restore {source.words}.")

    def place(name: str, rel: str) -> Path | None:
        """The piece at `rel` in `root`, copied from the run's `name` first; None when the set doesn't hold it."""
        if run is not None:
            if not run.has(name):
                return None
            run.copy(name, root / rel)
            return root / rel
        return root / rel if _regular(root / rel, root) else None

    engines: list[Engine] = []
    opened: list[Path] = []

    def open_checked(path: Path, key: str, revisions: set[str], what: str) -> Engine:
        opened.append(path)
        eng = _open_checked(path, key, revisions, what, source)
        engines.append(eng)
        return eng

    try:
        _mkdir(root)
        if source.kind == "kept":
            _stage_kept(data, _kept_folder(settings, source.id), root)
        d = place(_Run.directory(source.id), "directory.db")
        if d is None:
            raise RestoreRefused("incomplete", f"{source.words.capitalize()} has no directory, so it can't be "
                                               f"restored whole.")
        dir_eng = open_checked(d, directory_key(master), directory_revisions(), "the directory")
        try:
            with Session(dir_eng) as s:
                rows = [(b.id, b.slug, b.file, b.key_scheme, b.archived_at is None and b.sample_of is None)
                        for b in s.scalars(select(Book).order_by(Book.id))]
        except _READ_ERRORS:
            raise RestoreRefused("damaged", f"The copy of the directory in {source.words} is damaged.") from None
        for row in rows:
            if not isinstance(row[1], str) or not _SLUG.fullmatch(row[1]):
                raise RestoreRefused("damaged", f"The directory in {source.words} names a book it can't use.")
        rels = [_book_file(slug, file, source) for _, slug, file, _, _ in rows]
        if len(set(rels)) != len(rels):
            raise RestoreRefused("damaged", f"The directory in {source.words} names one book file twice.")
        listed = [(r, rel) for r, rel in zip(rows, rels) if r[4]]
        others = [(r, rel) for r, rel in zip(rows, rels) if not r[4]]
        files = 0
        carry: list[str] = []
        for (book_id, slug, _, scheme, _), rel in listed:
            copy = place(_Run.book(slug, source.id), rel)
            if copy is None:
                raise RestoreRefused("incomplete", f"{source.words.capitalize()} has no copy of the book {slug}, so it "
                                                   f"can't be restored whole.")
            eng = open_checked(copy, master if scheme == "raw" else book_key(master, book_id),
                               book_revisions(), f"the book {slug}")
            try:
                with Session(eng) as s:
                    ids = list(s.scalars(select(StoredFile.id).order_by(StoredFile.id)))
            except _READ_ERRORS:
                raise RestoreRefused("damaged", f"The copy of the book {slug} in {source.words} is damaged.") from None
            files += len(ids)
            for fid in ids:
                stored = _stored_file(slug, fid, source)
                if place(_Run.file(slug, fid), stored) is None:
                    carry.append(stored)
        if source.kind == "kept":
            for (book_id, slug, _, scheme, _), rel in others:      # their -wal is replayed in the copy, not moved in
                if (root / f"{rel}-wal").is_file() and (root / rel).is_file():
                    open_checked(root / rel, master if scheme == "raw" else book_key(master, book_id),
                                 book_revisions(), f"the book {slug}")
        carry += _archived_carry(data, [(r[1], rel) for r, rel in others])
        plan = _Plan(books=len(listed), files=files, carry=carry)
    finally:
        for eng in engines:
            eng.dispose()           # the last connection's close checkpoints its -wal into the copy and removes it
        unreplayed = [p for p in opened if (wal := p.parent / f"{p.name}-wal").is_file() and wal.stat().st_size]
        for p in opened:
            for side in ("-wal", "-shm"):
                (p.parent / f"{p.name}{side}").unlink(missing_ok=True)
    if unreplayed:
        raise RestoreRefused("damaged", f"A copy in {source.words} couldn't be checked whole.")
    return plan


def check(settings: Settings, source: Source, *, master: str) -> int:
    """The books a restore of `source` would put back, checked the way restore checks them. It runs beside a running
    Steward (it takes no lock) and writes only a CHECK_PREFIX folder in the data folder, removed before it returns."""
    _refuse_no_install(settings)
    run = _scanned(settings, source)
    root = Path(tempfile.mkdtemp(prefix=CHECK_PREFIX, dir=settings.data_dir))
    try:
        return _inspect(settings, source, root / "set", master, run).books
    finally:
        shutil.rmtree(root, ignore_errors=True)


# -- the swap ---------------------------------------------------------------------------------------------------------

def clear_checks(data: Path) -> None:
    """The check folders a check killed partway left behind (a check removes its own when it returns). serve calls
    this at start, before anything else runs beside it."""
    if not data.is_dir():
        return
    for p in data.iterdir():
        if p.name.startswith(CHECK_PREFIX) and p.is_dir() and not p.is_symlink():
            shutil.rmtree(p, ignore_errors=True)


def _clear_leftovers(data: Path) -> None:
    """A .restoring folder with no journal (a restore that stopped before anything moved) and old check folders."""
    for p in data.iterdir():
        if p.is_dir() and not p.is_symlink() and (p.name == STAGE_DIR or p.name.startswith(CHECK_PREFIX)):
            shutil.rmtree(p)


def _new_kept_id(data: Path, now: datetime) -> str:
    at = (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    while _there(data / KEPT_DIR / at.strftime("%Y%m%d-%H%M%S")):
        at += timedelta(seconds=1)
    return at.strftime("%Y%m%d-%H%M%S")


def restore(settings: Settings, source: Source, *, master: str, now: datetime) -> Result:
    """Puts back the whole of `source`, keeping the books it replaces in replaced/<id>. Nothing moves until every
    piece has been checked; a refusal leaves the data folder as it was."""
    data = settings.data_dir
    with _locked(settings):
        _refuse_interrupted(settings)
        _refuse_no_install(settings)
        run = _scanned(settings, source)
        _clear_leftovers(data)
        stage = data / STAGE_DIR
        kept_id = _new_kept_id(data, now)
        try:
            plan = _inspect(settings, source, stage, master, run)
            journal = {"source": source.tag, "kept": kept_id, "state": "moving_out", "carry": plan.carry,
                       "books": plan.books, "files": plan.files,
                       "made_at": datetime.strptime(kept_id, "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc).isoformat()}
            _write_json(stage / JOURNAL, journal)
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise
        return _finish(settings, journal)


def _source_of(tag: object) -> Source | None:
    kind, _, ident = tag.partition(":") if isinstance(tag, str) else ("", "", "")
    return Source(kind, ident) if kind in ("stamp", "kept") and STAMP_RE.fullmatch(ident) else None


def _finish(settings: Settings, j: dict) -> Result:
    data = settings.data_dir
    source = _source_of(j.get("source"))
    kept_id, carry = j.get("kept"), j.get("carry")
    if (source is None or not isinstance(kept_id, str) or not STAMP_RE.fullmatch(kept_id)
            or (source.kind == "kept" and source.id == kept_id)
            or j.get("state") not in ("moving_out", "moving_in") or not isinstance(carry, list)
            or not all(isinstance(c, str) and ".." not in Path(c).parts and not Path(c).is_absolute() for c in carry)
            or type(j.get("books", 0)) is not int or type(j.get("files", 0)) is not int):
        raise RestoreRefused("interrupted", f"A restore of your books didn't finish, and its notes in "
                                            f"{data / STAGE_DIR} can't be read.")
    kept_dir = data / KEPT_DIR / kept_id
    staged = data / STAGE_DIR
    if j["state"] == "moving_out":
        _mkdir(kept_dir)
        for n in _live_names():
            if _there(data / n) and not _there(kept_dir / n):
                os.replace(data / n, kept_dir / n)
        j = {**j, "state": "moving_in"}
        _write_json(_journal_path(settings), j)
    for n in _live_names():
        p = staged / n
        if (p.is_dir() and not p.is_symlink()) if n == "books" else _regular(p, data):
            os.replace(p, data / n)         # anything else staged under a live name (a run from before) isn't moved in
    missing = 0
    for rel in carry:
        dst, src = data / rel, kept_dir / rel
        if _there(dst):
            continue
        tmp = dst.with_name(f"{dst.name}.partial")
        try:
            if not _regular(src, data):
                raise FileNotFoundError(rel)
            _copy(src, tmp)
            os.replace(tmp, dst)
        except OSError:
            missing += 1                    # not in the kept set, or with nowhere to go: counted, never a traceback
            with suppress(OSError):
                tmp.unlink(missing_ok=True)
    _write_json(kept_dir / KEPT_NOTE, {"made_at": j.get("made_at", ""), "restored": source.tag})
    if source.kind == "kept":               # put back from its copy: the kept set's books go, anything else stays
        put_back = data / KEPT_DIR / source.id
        if put_back.is_dir() and not put_back.is_symlink():
            for n in (*_live_names(), KEPT_NOTE):
                _remove(put_back / n)
            try:
                put_back.rmdir()
            except OSError:
                pass        # something that isn't a book is in it: it stays, and is listed
    shutil.rmtree(staged)
    return Result(source, kept_id, int(j.get("books", 0)), max(int(j.get("files", 0)) - missing, 0), missing)


def resume(settings: Settings) -> Result | None:
    """Finishes a restore that was cut off, from its journal; None when there was none to finish."""
    if not _journal_path(settings).is_file():
        return None
    with _locked(settings):
        try:
            j = json.loads(_journal_path(settings).read_text())
        except (OSError, ValueError):
            j = {}
        return _finish(settings, j if isinstance(j, dict) else {})


# -- kept sets --------------------------------------------------------------------------------------------------------

def kept(settings: Settings) -> list[dict]:
    """The kept sets in replaced/, newest first: [{"id", "made_at", "restored"}]. One whose note can't be read (a
    restore cut off before writing it) is still listed, dated by its id."""
    root = settings.data_dir / KEPT_DIR
    if not root.is_dir():
        return []
    out = []
    for p in sorted(root.iterdir(), key=lambda p: p.name, reverse=True):
        if p.is_symlink() or not p.is_dir() or not STAMP_RE.fullmatch(p.name):
            continue
        try:
            note = json.loads((p / KEPT_NOTE).read_text())
            made, restored = str(note["made_at"]), str(note["restored"])
        except (OSError, ValueError, KeyError, TypeError):
            try:
                made = datetime.strptime(p.name, "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc).isoformat()
            except ValueError:
                made = ""
            restored = ""
        out.append({"id": p.name, "made_at": made, "restored": restored})
    return out


KEEPING = ".keeping"            # in replaced/: a kept set keep() is still copying, renamed to its id once whole
KEEP_NOTE = "copy"              # a kept set's "restored" when keep() made it: no restore replaced those books


def keep(settings: Settings, *, now: datetime) -> str:
    """A kept set of the books as they are, in replaced/<id>, copied the way a restore keeps the books it replaces.
    The setup window makes one before it updates an install with no account yet, which isn't backed up
    (backup.NothingToBackUp), so the update's rollback puts the books back exactly with restore(Source("kept", id)),
    and it removes the set once the update is done. It is in the data folder, never the backup folder: each file is
    copied as it is, encrypted with the install's keys, and no key is read or written. Steward must be stopped. The
    set's id."""
    data = settings.data_dir
    with _locked(settings):
        _refuse_interrupted(settings)
        _refuse_no_install(settings)
        if not _regular(data / "directory.db", data):
            raise RestoreRefused("no_install", f"There's no Steward install in {data}: no directory.")
        files = list(_kept_files(data, data))
        if shutil.disk_usage(data).free < sum(p.stat().st_size for p in files) + HEADROOM:
            raise RestoreRefused("disk", f"There isn't enough free space in {data} to keep a copy of your books.")
        kept_id = _new_kept_id(data, now)
        temp = data / KEPT_DIR / KEEPING
        try:
            _remove(temp)                   # one a keep cut off left
            _mkdir(temp)
            for p in files:
                _copy(p, temp / p.relative_to(data))
            made = datetime.strptime(kept_id, "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc).isoformat()
            _write_json(temp / KEPT_NOTE, {"made_at": made, "restored": KEEP_NOTE})
            os.replace(temp, data / KEPT_DIR / kept_id)
            _fsync_dir(data / KEPT_DIR)
        except OSError:
            shutil.rmtree(temp, ignore_errors=True)
            raise RestoreRefused("disk", f"Your books couldn't be copied into {data / KEPT_DIR}.") from None
        return kept_id


def remove_kept(settings: Settings, kept_id: str) -> None:
    """Deletes one kept set, the only thing of the books this module ever deletes, and only when asked. It holds
    KEPT_LOCK for the check and the delete, so it never runs while a restore reads a kept set or makes one; it doesn't
    need the run lock, so the setup window removes a set beside a running Steward."""
    if not settings.data_dir.is_dir():
        _kept_folder(settings, kept_id)     # refused: there's no kept set, and no lock is made
    with _kept_locked(settings):
        _refuse_interrupted(settings)
        shutil.rmtree(_kept_folder(settings, kept_id))
