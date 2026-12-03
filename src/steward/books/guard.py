"""The first-start guard (simple-install spec 8.5, D25): a key and empty books are made only in a completely empty data
folder, and no command ever makes a key beside existing books. The messages name paths, never the key."""
from dataclasses import dataclass

from steward.books.run_lock import LOCK_NAME
from steward.services.new_pc_restore import PENDING_DIR
from steward.services.restore import JOURNAL, KEPT_LOCK, STAGE_DIR
from steward.settings import Settings

# What a fresh ext4 volume or disk already holds, the empty lock files serve and restore make, and the folder of a
# restore on a new computer (services/new_pc_restore.py), which serve finishes or drops before it opens anything.
IGNORED: frozenset[str] = frozenset({"lost+found", LOCK_NAME, KEPT_LOCK, PENDING_DIR})

NO_KEY_BESIDE_BOOKS = ("Found books in {data_dir} ({found}) but no encryption key at {key_path}. Steward won't make a "
                       "new key beside them, because they would never open with it. Put the original steward.key "
                       "back, then start Steward again.")
BOOKS_WITHOUT_DIRECTORY = ("Found books/ in {data_dir} but no directory.db. Restore directory.db from a backup "
                           "(docs/guides/backups.md), then start Steward again.")
KEY_WITHOUT_BOOKS = ("Found an encryption key at {key_path} but no books in {data_dir}. If your books are somewhere "
                     "else, copy them in first. To start a new, empty Steward with this key, run `steward migrate`, "
                     "then start Steward again.")
NOT_EMPTY = ("{data_dir} holds {found} but no Steward install. Steward starts a new install only in an empty folder. "
             "Move those out, or use an empty folder. Backups to restore: docs/guides/backups.md.")
RESTORE_INTERRUPTED = ("A restore of your books didn't finish. Open Steward's setup window to finish it, or run steward "
                       "restore --resume.")
CREATED = ("New install: made an encryption key and empty books in {data_dir}. Run `steward setup` for the link to "
           "make the first account.")

MAX_FOUND = 5


class PartialInstall(RuntimeError):
    """The data folder holds part of an install. The message says what was found and what to do, never the key."""


@dataclass(frozen=True)
class Layout:
    key: bool                   # settings.key_path exists, in the folder or at STEWARD_KEY_FILE
    directory: bool             # directory.db
    household: bool             # steward.db
    books: bool                 # a books/ folder with anything in it
    others: tuple[str, ...]     # every other name in the folder, sorted, without IGNORED and the key file
    key_in_folder: bool = False  # the key file is one of the folder's names, so the folder isn't empty

    @property
    def empty(self) -> bool:
        """Missing, or nothing but IGNORED. A key at STEWARD_KEY_FILE outside the folder still leaves it empty."""
        return not (self.key_in_folder or self.directory or self.household or self.books or self.others)


def read_layout(settings: Settings) -> Layout:
    folder = settings.data_dir
    names = {p.name for p in folder.iterdir()} - IGNORED if folder.exists() else set()
    key_in_folder = settings.key_path.parent.resolve() == folder.resolve() and settings.key_path.name in names
    books = settings.books_dir.is_dir() and any(settings.books_dir.iterdir())
    known = {"directory.db", "steward.db"} | ({settings.books_dir.name} if books else set()) \
        | ({settings.key_path.name} if key_in_folder else set())
    kp = settings.key_path
    key = kp.is_file()
    others = set(names - known)
    if not key and (kp.is_symlink() or kp.exists()):      # there, but not a key: a broken link, a folder, a device
        others.add(f"{kp.name if key_in_folder else kp} ({'broken link' if kp.is_symlink() and not kp.exists() else 'not a file'})")
    return Layout(key=key, directory="directory.db" in names, household="steward.db" in names,
                  books=books, others=tuple(sorted(others)), key_in_folder=key_in_folder)


def _found(names: list[str], settings: Settings) -> str:
    """At most MAX_FOUND names, folders with a trailing /."""
    shown = [f"{n}/" if (settings.data_dir / n).is_dir() else n for n in names[:MAX_FOUND]]
    more = len(names) - MAX_FOUND
    if not shown:
        return "nothing it recognises (it looked for steward.key, directory.db, steward.db and books/)"
    return ", ".join(shown) + (f" and {more} more" if more > 0 else "")


def _refuse(message: str, settings: Settings, names: list[str] = ()) -> None:
    raise PartialInstall(message.format(data_dir=settings.data_dir, key_path=settings.key_path,
                                        found=_found(list(names), settings)))


def refuse_unsafe(layout: Layout, settings: Settings) -> None:
    """Every command: never a key beside books, never a directory built over books it doesn't know, and nothing at
    all while a restore is half done (its journal is there). A .restoring folder without a journal is a leftover that
    the next restore removes."""
    if (settings.data_dir / STAGE_DIR / JOURNAL).exists():
        raise PartialInstall(RESTORE_INTERRUPTED)
    if not layout.key and (layout.directory or layout.household or layout.books):
        books = [n for n, there in (("directory.db", layout.directory), ("steward.db", layout.household),
                                    (settings.books_dir.name, layout.books)) if there]
        _refuse(NO_KEY_BESIDE_BOOKS, settings, books)
    if layout.key and layout.books and not (layout.directory or layout.household):
        _refuse(BOOKS_WITHOUT_DIRECTORY, settings)


def refuse_partial(layout: Layout, settings: Settings) -> None:
    """serve, on a folder that isn't empty: an install it can start, or a refusal. A key with directory.db or
    steward.db passes; ensure_directory moves a pre-books steward.db and refuses a lost directory."""
    refuse_unsafe(layout, settings)
    if layout.key and not (layout.directory or layout.household):
        _refuse(KEY_WITHOUT_BOOKS, settings)
    if not layout.key:
        _refuse(NOT_EMPTY, settings, list(layout.others))
