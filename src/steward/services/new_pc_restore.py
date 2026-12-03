"""Restore on a new computer (simple install 3c, decisions 1 to 10; claim S26). A person whose computer is lost installs
Steward on a new one; the setup window binds their folder of backups read-only (STEWARD_RESTORE_FROM), and they type
their spare key into Steward's first run.

arm() checks the key against the whole run with 3b's restore.check before anything is written, and only then writes it
as a pending key in <data>/PENDING_DIR (the folder 0700, the key 0600), beside the key file and in the same volume.
Steward then stops itself, and restart: unless-stopped starts it again. serve calls finish() before it opens anything:
the books are restored with the pending key (3b's journal finishes a swap that was cut off), the kept set of the empty
install is removed (books nobody signed in to, under a key about to be gone, so they could never be opened), and the
pending key is renamed over the key file. Each step can be cut off. Where it stands is read from the books, never from
a note: the directory opens with the pending key once the books moved, and with the key file's key while they haven't.
So the next start ends with the old books under their key, or with the fresh install as it was and no pending key,
whatever the note says or whether it is there. A pending key is never deleted while the books open with it. An install
with an account is never replaced.

The key is never in a log line, an exception's text or an answer: nothing here logs, and every refusal is a Refused
built from a code alone, its words one fixed sentence (WORDS)."""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Literal
from urllib.parse import quote

import sqlcipher3

from steward.db.keys import KeyMissing, directory_key, read_key
from steward.services import restore
from steward.services.backup import list_runs
from steward.settings import Settings

PENDING_DIR = ".new-pc-restore"
PENDING = "PENDING.json"            # {"stamp", "armed_at"}: what arm chose, never where the restore stands
KEY = "key"
LAST = "LAST.json"                  # {"state": "done" | "failed", "refused", "stamp", "at", "without"}
HALTED = "HALTED.json"              # {"refused": "stuck" | "unfinished", "at"}: a start that kept the pending restore
HALTED_CODES = frozenset({"stuck", "unfinished"})
ARM_LOCK = "ARM.lock"               # held by one arm while it writes, so a second can't remove the first one's key
ARM_STALE_S = 60                    # an arm writes in well under a second; a lock older than this is a killed arm's
ARMED_MINUTES = 30
MAX_KEY_TEXT = 4096
MAX_RUNS = 30
LOG_LEVELS = frozenset({"NONE", "ERROR", "WARN", "INFO", "DEBUG", "TRACE"})     # SQLCipher's cipher_log_level
BOM = "\ufeff"

Code = Literal["bad_key", "no_folder", "key_elsewhere", "has_account", "expired", "running", "interrupted",
               "no_install", "no_copy", "incomplete", "wrong_key", "damaged", "linked", "newer", "disk",
               "no_kept", "folder_gone", "stuck", "unfinished"]
CODES: frozenset[str] = frozenset(Code.__args__)

COULDNT = "The restore couldn't run. Nothing changed."
WORDS: Mapping[str, str] = MappingProxyType({
    "bad_key": "A spare key is 64 letters and numbers, in 16 groups of 4.",
    "no_folder": "Steward isn't pointed at a folder of backups yet.",
    "key_elsewhere": "This install keeps its key outside its data folder. Restore it by hand: docs/guides/backups.md.",
    "has_account": "Steward is already set up. Sign in.",
    "expired": "That took too long, so nothing was restored. Enter your spare key again.",
    "wrong_key": "That key doesn't open this backup. Nothing changed.",
    "no_copy": "There's no backup in that folder.",
    "incomplete": "This backup is missing a book, so it can't be restored whole. Nothing changed.",
    "damaged": "This backup is damaged. Nothing changed.",
    "linked": "This backup holds linked files, and Steward reads only plain copies. Nothing changed. Copy the folder "
              "somewhere as plain files, then choose the copy.",
    "newer": "This backup was made by a newer Steward. Update Steward, then restore.",
    "disk": "There isn't enough free space to restore this backup. Nothing changed.",
    "folder_gone": "The folder of backups is no longer there, so nothing was restored. Choose it again, then enter "
                   "your spare key.",
    "stuck": "The restore stopped partway and cannot finish on its own. Nothing was deleted. Follow \"A restore "
             "that stopped partway\" in docs/guides/backups.md.",
    "unfinished": "The restore didn't finish this time. Nothing was deleted. Steward tries again when it next starts.",
    **{c: COULDNT for c in ("running", "interrupted", "no_install", "no_kept")},
})
DONE_LINE = "Restored your books from backup {stamp}. This computer's empty Steward was replaced."
FAILED_LINE = "Restore from a backup: {why}"
UNFINISHED_LINE = "Restore from a backup: it didn't finish this time. Steward finishes it at its next start."
STUCK_LINE = ("Restore from a backup: it stopped partway and can't finish on its own. Nothing was deleted. Follow "
              "\"A restore that stopped partway\" in docs/guides/backups.md.")


def without_line(n: int) -> str:
    """The end's line for the books a run lists but doesn't hold (archived ones and Samples), back without files."""
    if n == 1:
        return "1 archived book or Sample came back without its file, since the backup lists it but doesn't hold it."
    return (f"{n} archived books and Samples came back without their files, since the backup lists them but doesn't "
            f"hold them.")

_KEY_RE = re.compile(r"[0-9a-f]{64}")
_LINE_RE = re.compile(r"[\s-]*(?:[0-9A-Fa-f]{4}[\s-]*)+")      # one long line of 64 is 16 groups too


class Refused(Exception):
    """Why a restore on a new computer didn't start or finish: a code, and its one fixed sentence. Never built from
    anything that was sent."""

    def __init__(self, code: str):
        self.code = code if code in CODES else "interrupted"
        self.message = WORDS[self.code]
        super().__init__(self.message)


def parse_key(text: object) -> str | None:
    """The 64 hex characters of a spare key typed or loaded in any plain way: the saved file whole, its 16 groups,
    upper case, dashes, one long line, Windows line ends, a byte-order mark. Only lines that hold nothing but groups of
    hex digits count, and theirs must be exactly 64 digits; anything else is None."""
    if not isinstance(text, str) or len(text) > MAX_KEY_TEXT:
        return None
    digits = "".join(re.sub(r"[\s-]", "", line) for line in text.removeprefix(BOM).splitlines()
                     if _LINE_RE.fullmatch(line))
    digits = digits.lower()
    return digits if _KEY_RE.fullmatch(digits) else None


def runs(settings: Settings) -> list[dict]:
    """The runs in the restore folder, newest first, at most MAX_RUNS; [] when it is unset or not a folder."""
    folder = settings.restore_from
    if folder is None or not folder.is_dir():
        return []
    return list_runs(folder)[:MAX_RUNS]


def _from(settings: Settings) -> Settings:
    """The settings restore reads the run with: the restore folder as the backup folder."""
    return settings.model_copy(update={"backup_dir": settings.restore_from})


def _folder(settings: Settings) -> Path:
    return settings.data_dir / PENDING_DIR


def _key_in_data_folder(settings: Settings) -> bool:
    return settings.key_path.parent.resolve() == settings.data_dir.resolve()


def _fsync_dir(p: Path) -> None:
    fd = os.open(p, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_json(path: Path, obj: dict) -> None:
    tmp = path.with_name(f"{path.name}.partial")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(path.parent)


def _write_key(path: Path, key: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key + "\n")
        f.flush()
        os.fsync(f.fileno())
    _fsync_dir(path.parent)


def _read_json(path: Path) -> dict | None:
    try:
        if path.is_symlink():
            return None
        obj = json.loads(path.read_text())
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return obj if isinstance(obj, dict) else None


def _clear_pending(folder: Path) -> None:
    """The pending key and note, and what a start that kept them said, gone; LAST.json stays."""
    for name in (KEY, PENDING, f"{PENDING}.partial", HALTED, f"{HALTED}.partial"):
        p = folder / name
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink(missing_ok=True)


def _make_folder(settings: Settings) -> Path:
    folder = _folder(settings)
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        folder.unlink()
    folder.mkdir(mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


def arm(settings: Settings, text: object, stamp: str | None, now: datetime) -> str:
    """Checks the key against the whole run (the newest when `stamp` is None) and only then writes it as a pending
    key. Returns the stamp armed; Refused, with nothing written, otherwise."""
    key = parse_key(text)
    try:
        if key is None:
            raise Refused("bad_key")
        folder = settings.restore_from
        if folder is None or not folder.is_dir():
            raise Refused("no_folder")
        source_settings = _from(settings)
        try:
            if not _key_in_data_folder(settings):   # resolve() can raise, on a loop of links: one plain refusal
                raise Refused("key_elsewhere")
            if stamp is None:
                stamp = restore.newest(source_settings).id
            elif stamp not in [r["stamp"] for r in runs(settings)]:
                raise Refused("no_copy")
            restore.check(source_settings, restore.Source("stamp", stamp), master=key)
        except restore.RestoreRefused as e:
            raise Refused(e.code) from None
        except Refused:
            raise
        except Exception:   # noqa: BLE001 - an unreadable folder, say: one plain sentence, never its text
            raise Refused("interrupted") from None
        try:
            pending_folder = _make_folder(settings)
            lock = _take_arm_lock(pending_folder)
        except Refused:
            raise
        except Exception:   # noqa: BLE001
            raise Refused("interrupted") from None
        try:
            _clear_pending(pending_folder)
            _write_key(pending_folder / KEY, key)
            _write_json(pending_folder / PENDING, {"stamp": stamp, "armed_at": now.isoformat()})
            (pending_folder / LAST).unlink(missing_ok=True)
        except Exception:   # noqa: BLE001 - a full disk, say: nothing pending is left behind
            try:
                _clear_pending(pending_folder)              # this arm's own: it holds the lock
            except OSError:
                pass
            raise Refused("interrupted") from None
        finally:
            with suppress(OSError):
                lock.unlink()
        return stamp
    finally:
        key = None


def _take_arm_lock(folder: Path) -> Path:
    """ARM_LOCK, made with O_EXCL, so only one arm writes at a time. Another arm's is waited for by nobody: this one
    is refused, and the person presses Restore again. A lock older than ARM_STALE_S is a killed arm's and is taken."""
    lock = folder / ARM_LOCK
    for _ in range(2):
        try:
            os.close(os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
            return lock
        except FileExistsError:
            try:
                age = time.time() - os.lstat(lock).st_mtime
            except FileNotFoundError:
                continue                                    # the other arm just finished
            if age <= ARM_STALE_S:
                raise Refused("running") from None
            lock.unlink(missing_ok=True)
    raise Refused("running")


def _there(p: Path) -> bool:
    return p.exists() or p.is_symlink()


def pending(settings: Settings) -> bool:
    """A pending key or its note is there: the next start finishes the restore or drops it."""
    folder = _folder(settings)
    return _there(folder / KEY) or _there(folder / PENDING)


def _note(folder: Path) -> dict | None:
    """PENDING.json when it is the shape arm writes; None otherwise."""
    j = _read_json(folder / PENDING)
    if j is None or not isinstance(j.get("stamp"), str) or not restore.STAMP_RE.fullmatch(j["stamp"]):
        return None
    try:
        armed = datetime.fromisoformat(j["armed_at"]) if isinstance(j.get("armed_at"), str) else None
    except ValueError:
        armed = None
    if armed is None or armed.tzinfo is None:
        return None
    return {"stamp": j["stamp"], "armed_at": j["armed_at"], "armed": armed}


def _key_in(p: Path) -> str | None:
    """The key in a file Steward wrote, read without following a link; None when there's none or it isn't one."""
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as f:
            key = f.read(MAX_KEY_TEXT).decode().strip().lower()
    except (OSError, UnicodeDecodeError):
        return None
    return key if _KEY_RE.fullmatch(key) else None


def _pending_key(folder: Path) -> str | None:
    return _key_in(folder / KEY)


def _read_only(db: Path) -> sqlcipher3.Connection:
    """A read-only connection to `db`. It writes nothing to the database or its -wal: a leftover -wal is neither
    checkpointed into the database nor removed on close, whichever key is tried. With a -wal there, SQLite may make a
    -shm beside it to read it; that file only indexes the -wal. With none, the database is opened immutable, so no
    -wal or -shm is made beside it either."""
    wal = db.with_name(f"{db.name}-wal")
    return sqlcipher3.connect(f"file:{quote(str(db))}?mode=ro{'' if _there(wal) else '&immutable=1'}", uri=True)


def _opens(db: Path, key: str | None) -> bool:
    """Whether the directory at `db` opens with `key`, read only (_read_only): a wrong key is refused at the first
    page, and a right one reads only the schema. SQLCipher's own log line for the refusal is kept quiet for the
    probe."""
    if key is None or db.is_symlink() or not db.is_file():
        return False
    conn = _read_only(db)
    try:
        level = conn.execute("PRAGMA cipher_log_level").fetchone()[0]
        conn.execute("PRAGMA cipher_log_level = NONE")
        try:
            conn.execute(f"PRAGMA key = \"x'{directory_key(key)}'\"")
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
            return True
        except sqlcipher3.DatabaseError:
            return False
        finally:
            conn.execute(f"PRAGMA cipher_log_level = {level if level in LOG_LEVELS else 'WARN'}")
    finally:
        conn.close()


def _books_open_with(settings: Settings, key: str | None) -> bool:
    """The live directory, or the one a cut-off swap staged to move in, opens with `key`."""
    return (_opens(settings.directory_path, key)
            or _opens(settings.data_dir / restore.STAGE_DIR / "directory.db", key))


def _journal(settings: Settings) -> bool:
    return _there(settings.data_dir / restore.STAGE_DIR / restore.JOURNAL)


def _stamp_of(tag: object) -> str | None:
    kind, _, ident = tag.partition(":") if isinstance(tag, str) else ("", "", "")
    return ident if kind == "stamp" and restore.STAMP_RE.fullmatch(ident) else None


def _end(settings: Settings, now: datetime, state: str, code: str | None, stamp: str | None) -> None:
    folder = _make_folder(settings)
    _write_json(folder / LAST, {"state": state, "refused": code, "stamp": stamp, "at": now.isoformat()})
    _clear_pending(folder)


def _drop(settings: Settings, now: datetime, code: str, stamp: str | None) -> Literal["failed"]:
    """Nothing has moved: the pending key goes, the fresh key and books stay as they are. Never while the books open
    with the pending key: then nothing is dropped, and the next start finishes the restore."""
    if _books_open_with(settings, _pending_key(_folder(settings))):
        return "failed"
    _end(settings, now, "failed", code, stamp)
    return "failed"


def finish(settings: Settings, now: datetime, *, has_people: Callable[[], bool]
           ) -> Literal["none", "done", "failed", "stuck"]:
    """At start, before anything is opened: finishes a pending restore, or drops it. Never raises an Exception: a
    step that fails returns "failed" and leaves what has moved for the next start to finish. "stuck": a swap was cut
    off and its journal can't be finished by any start (restore.resume refuses it for good); nothing is touched."""
    folder = _folder(settings)
    if not pending(settings):
        return "none"
    try:
        result = _finish(settings, folder, now, has_people)
    except Exception:   # noqa: BLE001 - what moved stays as it is; the next start goes on from there
        result = "failed"
    if result in ("stuck", "failed") and pending(settings):
        with suppress(Exception):   # the page is told why it isn't done, rather than "waiting" while Steward serves
            _write_json(_make_folder(settings) / HALTED,
                        {"refused": "stuck" if result == "stuck" else "unfinished", "at": now.isoformat()})
    return result


def half_done(settings: Settings) -> bool:
    """A swap's journal is there: the books may be partly moved out, so nothing may start over them."""
    return _journal(settings)


def _finish(settings: Settings, folder: Path, now: datetime, has_people: Callable[[], bool]) -> str:
    """Where the restore stands is which key opens the books. The pending key: they moved, so it ends. The key file's
    key: nothing moved, so the note's run is restored, or the pending key is dropped. Neither: nothing is touched."""
    note = _note(folder)
    key = _pending_key(folder)
    try:
        current = read_key(settings.key_path)
    except (KeyMissing, OSError, UnicodeDecodeError):
        current = None
    resumed = None
    if _journal(settings):                          # 1: a swap was cut off, and 3b's journal is what finishes it
        if not _books_open_with(settings, key):     # the books it moves don't open with the pending key: not ours
            return _drop(settings, now, "interrupted", note["stamp"] if note else None)
        try:
            resumed = restore.resume(settings)
        except restore.RestoreRefused as e:
            return "failed" if e.code == "running" else "stuck"
        except OSError:
            return "failed"
    if _opens(settings.directory_path, key):        # 2: the books are the restored ones, whatever the note says
        return _complete(settings, folder, now, key, current, note, resumed)
    if not _opens(settings.directory_path, current):
        return "failed"
    # 3: the books are the fresh install's, under the key file's key.
    if key is None:
        last = _read_json(folder / LAST)
        if not _there(folder / KEY) and last is not None and last.get("state") == "done":
            _clear_pending(folder)                  # the key was renamed in before the note could go
            return "done"
        return _drop(settings, now, "bad_key" if note else "interrupted", note["stamp"] if note else None)
    if note is None:                                # a pending key with no note: the run it was for is unknown
        return _drop(settings, now, "interrupted", None)
    stamp = note["stamp"]
    if settings.restore_from is None or not settings.restore_from.is_dir():
        return _drop(settings, now, "folder_gone", stamp)   # unbound since: never the install's own backup folder
    if not _key_in_data_folder(settings):
        return _drop(settings, now, "key_elsewhere", stamp)
    if now - note["armed"] > timedelta(minutes=ARMED_MINUTES):
        return _drop(settings, now, "expired", stamp)
    try:
        someone = has_people()
    except Exception:   # noqa: BLE001 - a directory that can't say counts as one with people in it
        someone = True
    if someone:
        return _drop(settings, now, "has_account", stamp)
    code = None
    try:
        resumed = restore.restore(_from(settings), restore.Source("stamp", stamp), master=key, now=now)
    except restore.RestoreRefused as e:
        code = e.code
    except Exception:   # noqa: BLE001 - the books say below where it stands
        code = "interrupted"
    if _opens(settings.directory_path, key):        # the books moved, even when a step after the swap failed
        return _complete(settings, folder, now, key, current, note, resumed)
    if _journal(settings):
        return "failed"                             # the swap started: the next start resumes it
    return _drop(settings, now, code or "interrupted", stamp)


def _complete(settings: Settings, folder: Path, now: datetime, key: str, current: str | None, note: dict | None,
              resumed: restore.Result | None) -> str:
    """The books open with the pending key. The end is written down, the empty install's kept set goes, and the pending
    key is renamed over the key file, last. That kept set is the one made by a restore from a run that opens with the
    key file's key, which is about to be gone. The run the end names is the swap's own (a journal's source, which the
    note may disagree with when it is stale), else what that kept set's note says, else an end already written down,
    else the note's."""
    data = settings.data_dir
    empty = []
    if current is not None and current != key:
        empty = [k for k in restore.kept(settings) if (k["restored"] == "" or _stamp_of(k["restored"]))
                 and _opens(data / restore.KEPT_DIR / k["id"] / "directory.db", current)]
    last = _read_json(folder / LAST)
    stamp = ((resumed.restored.id if resumed is not None else None)
             or next((s for k in empty if (s := _stamp_of(k["restored"]))), None)
             or (_stamp_of(f"stamp:{last.get('stamp')}") if last is not None and last.get("state") == "done" else None)
             or (note["stamp"] if note else None))
    folder = _make_folder(settings)
    _write_json(folder / LAST, {"state": "done", "refused": None, "stamp": stamp, "at": now.isoformat(),
                                "without": _without_files(settings, key)})
    for k in empty:
        try:
            restore.remove_kept(settings, k["id"])
        except restore.RestoreRefused as e:
            if e.code != "no_kept":
                return "failed"
    with suppress(OSError):
        (data / restore.KEPT_DIR).rmdir()           # only when nothing else is kept there
    stage = data / restore.STAGE_DIR
    if stage.is_dir() and not stage.is_symlink() and not _journal(settings):
        shutil.rmtree(stage, ignore_errors=True)    # a swap's staging folder its own end couldn't remove
    p = folder / KEY
    if p.is_file() and not p.is_symlink():
        os.replace(p, settings.key_path)
        _fsync_dir(settings.key_path.parent)
    _clear_pending(folder)
    return "done"


def _without_files(settings: Settings, key: str) -> int:
    """How many books the restored directory names whose file isn't in the data folder: archived ones and Samples a
    run lists but doesn't hold, with no copy on this computer to carry over. Read only, as _opens reads."""
    data = settings.data_dir
    conn = _read_only(settings.directory_path)
    try:
        conn.execute(f"PRAGMA key = \"x'{directory_key(key)}'\"")
        files = [r[0] for r in conn.execute("SELECT file FROM book")]
    finally:
        conn.close()
    return sum(1 for f in files if not (isinstance(f, str) and ".." not in Path(f).parts
                                        and (data / f).is_file() and not (data / f).is_symlink()))


def status(settings: Settings) -> dict:
    """{"state": "none" | "waiting" | "done" | "failed", "refused": code | None, "stamp": str | None, "without": the
    books that came back without their files, once done | None}.

    The end is written down as done before the pending key is renamed over the key file, and the notes go after. So
    an end that says done counts once the pending key is no longer there: the rename happened, the books are under
    the key in the key file, and a note or a halt left behind by a process that died then says nothing. While the
    pending key is there, the notes are what it says."""
    folder = _folder(settings)
    last = _read_json(folder / LAST)
    renamed = last is not None and last.get("state") == "done" and not _there(folder / KEY)
    halted = _read_json(folder / HALTED) if pending(settings) and not renamed else None
    if halted is not None and halted.get("refused") in HALTED_CODES:
        note = _note(folder)
        return {"state": "failed", "refused": halted["refused"], "stamp": note["stamp"] if note else None,
                "without": None}
    if (folder / PENDING).is_file() and not renamed:
        note = _note(folder)
        return {"state": "waiting", "refused": None, "stamp": note["stamp"] if note else None, "without": None}
    if last is not None and last.get("state") in ("done", "failed") \
            and (last.get("refused") is None or last.get("refused") in CODES) \
            and (last.get("stamp") is None or (isinstance(last.get("stamp"), str)
                                               and restore.STAMP_RE.fullmatch(last["stamp"]))) \
            and (last["state"] == "failed") == (last.get("refused") is not None):
        n = last.get("without")
        without = n if last["state"] == "done" and type(n) is int and n >= 0 else None
        return {"state": last["state"], "refused": last.get("refused"), "stamp": last.get("stamp"), "without": without}
    return {"state": "none", "refused": None, "stamp": None, "without": None}
